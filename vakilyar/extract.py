from __future__ import annotations

import hashlib
import re
import unicodedata
from urllib.parse import parse_qs, urlsplit


def normalize(value: str) -> str:
    text = str(value).translate(str.maketrans("يىك", "ییک"))
    text = "".join(str(unicodedata.digit(c)) if c.isdecimal() else c for c in text)
    return re.sub(r"\s+", " ", text.replace("\u200c", " ")).strip()


SENSITIVE = re.compile(r"کد\s*ملی|شماره\s*ملی|رمز|گذرواژه|کلمه\s*عبور|تلفن|موبایل|کد\s*امنیتی")
DATE = re.compile(r"(?<!\d)(1[34]\d{2})[/.-](0?[1-9]|1[0-2])[/.-](0?[1-9]|[12]\d|3[01])(?!\d)")


def identifier(value: str) -> str | None:
    text = normalize(value).replace(" ", "")
    return text if re.fullmatch(r"\d{6,22}", text) else None


def parse_tables(tables: list[dict], kind: str) -> tuple[list[dict], dict]:
    """Conservative extraction: keep only records with a labelled source ID."""
    records: dict[str, dict] = {}
    skipped = 0
    for table in tables:
        headers = [normalize(h) for h in table.get("headers", [])]
        identity_indices = [
            i for i, header in enumerate(headers)
            if ("شماره پرونده" in header or "کلاسه پرونده" in header or header == "کلاسه")
        ] if kind == "cases" else [
            i for i, header in enumerate(headers)
            if re.search(r"(شماره|شناسه)\s*(ابلاغ|ابلاغیه)", header)
        ]
        if not identity_indices:
            skipped += len(table.get("rows", []))
            continue
        for row in table.get("rows", []):
            if len(row) != len(headers):
                skipped += 1
                continue
            source_id = next((identifier(row[i]) for i in identity_indices if identifier(row[i])), None)
            if source_id is None:
                skipped += 1
                continue
            fields = {}
            for i, (header, value) in enumerate(zip(headers, row)):
                if not header or SENSITIVE.search(header):
                    continue
                name = header if header not in fields else f"{header} ({i + 1})"
                fields[name] = normalize(value)[:4000]
            subcase = next((v for k, v in fields.items() if "ردیف فرعی" in k), "")
            # Branch distinguishes rows when a list does not provide a subcase number.
            branch = next((v for k, v in fields.items() if "شعبه" in k), "")
            identity = f"{kind}:{source_id}:{subcase or branch}" if kind == "cases" else f"{kind}:{source_id}"
            record_key = hashlib.sha256(identity.encode()).hexdigest()
            dates = []
            for label, value in fields.items():
                for match in DATE.finditer(value):
                    y, m, d = map(int, match.groups())
                    if m > 6 and d == 31:
                        continue
                    dates.append({"label": label, "value": f"{y:04}/{m:02}/{d:02}", "status": "needs_review"})
            records[record_key] = {
                "key": record_key, "kind": kind, "source_id": source_id,
                "subcase": subcase, "fields": fields, "dates": dates,
            }
    return list(records.values()), {"skipped_rows": skipped, "tables": len(tables)}


DETAIL_LABELS = {"overview": "خلاصه پرونده", "workflow": "روند کار پرونده", "subcases": "ردیف‌های فرعی"}


def parse_detail(data: dict, kind: str, url: str) -> list[dict]:
    query = {k.lower(): v for k, v in parse_qs(urlsplit(url).query).items()}
    source_id = identifier(query.get("caseno", [""])[0])
    lines = [normalize(line) for line in data.get("lines", []) if normalize(line)]
    joined = "\n".join(lines)
    if not source_id:
        match = re.search(r"(?:شماره|کلاسه)\s*پرونده\s*[:：]?\s*(\d{6,22})(?!\d)", joined)
        source_id = match.group(1) if match else None
    if not source_id or not re.search(r"پرونده|گردش|روند|ردیف|شعبه", joined):
        return []
    # Suppress sensitive labels and their standalone next-line values.
    clean = []
    suppress_next = False
    for line in lines:
        if suppress_next:
            suppress_next = False
            continue
        if SENSITIVE.search(line):
            suppress_next = bool(re.fullmatch(r"[\w\s:：]+", line) and not re.search(r"\d", line))
            continue
        clean.append(line)
    text = "\n".join(clean)[:80000]
    subcase = normalize(query.get("subno", [""])[0])
    identity = f"{kind}:{source_id}:{subcase}"
    dates = [{"label": "متن بخش؛ نیازمند تطبیق", "value": f"{int(y):04}/{int(m):02}/{int(d):02}", "status": "needs_review"}
             for y, m, d in DATE.findall(text) if not (int(m) > 6 and int(d) == 31)]
    return [{
        "key": hashlib.sha256(identity.encode()).hexdigest(), "kind": kind,
        "source_id": source_id, "subcase": subcase,
        "fields": {"بخش انتخابی کاربر": DETAIL_LABELS[kind], "متن قابل مشاهده": text},
        "dates": dates,
    }]


def redact_url_secrets(records: list[dict], urls: list[str]) -> list[dict]:
    secrets = set()
    for url in urls:
        for key, values in parse_qs(urlsplit(url).query).items():
            if re.search(r"password|casepno|token|secret|otp|pwd|session", key, re.I):
                secrets.update(normalize(value) for value in values if len(value) >= 3)

    def redact(value):
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[حذف مقدار محرمانه]")
            return value
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        return value
    # Identifiers are derived from labelled case/notification fields, not passwords.
    return [{**record, "fields": redact(record["fields"])} for record in records]
