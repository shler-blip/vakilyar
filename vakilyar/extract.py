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


def notice_status(value):
    label = re.sub(r"\s*\(\d{1,4}\)$", "", normalize(value))
    if re.search(r"مشاهده\s*نشده|خوانده\s*نشده|رویت\s*نشده|رؤیت\s*نشده|(?:^|\s)جدید(?:$|\s)", label):
        return "unviewed"
    if re.search(r"مشاهده\s*شده|خوانده\s*شده|رویت\s*شده|رؤیت\s*شده", label):
        return "viewed"
    return "unknown"


def notice_case_number(fields):
    for label, value in fields.items():
        if re.fullmatch(r"(?:شماره|کلاسه)\s*پرونده|کلاسه", label):
            number = identifier(value)
            if number:
                return number
    return None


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
            if kind == "notifications":
                records[record_key]["case_number"] = notice_case_number(fields)
                status = next((notice_status(value) for label, value in fields.items()
                               if re.fullmatch(r"وضعیت(?:\s*(?:مشاهده|ابلاغ|رؤیت|رویت))?", label)
                               and notice_status(value) != "unknown"), "unknown")
                records[record_key]["notice_status"] = status
    return list(records.values()), {"skipped_rows": skipped, "tables": len(tables)}


DETAIL_LABELS = {"overview": "خلاصه پرونده", "workflow": "روند کار پرونده", "subcases": "ردیف‌های فرعی"}
WORKFLOW_DATE = r"1[34]\d{2}[/.-]\d{1,2}[/.-]\d{1,2}"
WORKFLOW_ROW = re.compile(
    r"(?<!\S)(\d{1,5})\s*[-–—.)ـ:]\s*(?=[آ-ی])"
)


def parse_numbered_workflow(lines):
    text = "\n".join(lines)
    numbered = list(WORKFLOW_ROW.finditer(text))
    if not numbered:
        return []
    events = []
    for index, marker in enumerate(numbered):
        end = numbered[index + 1].start() if index + 1 < len(numbered) else len(text)
        description = normalize(text[marker.end():end])
        if not description or SENSITIVE.search(description):
            continue
        event = {"row": marker[1], "description": description}
        notice = re.match(
            rf"ابلاغ(?:یه)?(?:\s+(?:شماره|شناسه)\s*[:：]?\s*(\d{{6,22}})(?!\d))?"
            rf"\s+(?:مورخ|به\s*تاریخ)\s*({WORKFLOW_DATE})",
            description,
        )
        if notice:
            if notice[1]:
                event["notice_id"] = notice[1]
            event["notice_date"] = notice[2]
            delivered = re.search(
                rf"در\s+تاریخ\s+({WORKFLOW_DATE})\s+ابلاغ\s+(?:شد|و\s+به)",
                description,
            )
            if delivered:
                event["served_date"] = delivered[1]
                event["event_date"] = delivered[1]
        else:
            date = re.search(rf"در\s+تاریخ\s+({WORKFLOW_DATE})", description)
            if date:
                event["event_date"] = date[1]
        events.append(event)
    return events


def parse_workflow(tables, lines, raw_lines=()):
    events = []
    for table in tables:
        headers = [normalize(label) for label in table["headers"]]
        columns = {}
        for index, label in enumerate(headers):
            if re.fullmatch(r"ردیف(?:\s*(?:روند|رویداد))?|شماره\s*ردیف", label):
                columns["row"] = index
            elif re.fullmatch(r"شماره\s*ابلاغ(?:یه)?|شناسه\s*ابلاغ(?:یه)?", label):
                columns["notice_id"] = index
            elif re.fullmatch(r"تاریخ\s*ابلاغ(?:یه)?", label):
                columns["notice_date"] = index
            elif re.fullmatch(r"تاریخ\s*(?:روند|رویداد|اقدام)", label):
                columns["event_date"] = index
            elif re.fullmatch(r"(?:شرح|توضیح(?:ات)?)(?:\s*روند(?:\s*کار)?|\s*اقدام)?|روند\s*کار", label):
                columns["description"] = index
        if "description" not in columns or not columns.keys() & {"notice_id", "notice_date", "event_date"}:
            continue
        for row in table["rows"]:
            if len(row) != len(headers):
                continue
            event = {key: normalize(row[index]) for key, index in columns.items()}
            if event["description"] and not SENSITIVE.search(event["description"]) and event not in events:
                events.append(event)
    if events:
        return events
    numbered = parse_numbered_workflow(lines) or parse_numbered_workflow(raw_lines)
    if numbered:
        return numbered
    # Some layouts render numbered blocks instead of a table. Require a
    # numbered block and explicitly labelled values before structuring it.
    blocks = re.split(r"(?m)^(?:شماره\s*)?ردیف(?:\s*روند)?\s*[:：]?\s*(\d{1,5})(?!\d)", "\n".join(lines))
    for row, body in zip(blocks[1::2], blocks[2::2]):
        notice = re.search(r"(?:شماره|شناسه)\s*ابلاغ(?:یه)?\s*[:：]?\s*(\d{6,22})(?!\d)", body)
        date = re.search(r"تاریخ\s*ابلاغ(?:یه)?\s*[:：]?\s*(1[34]\d{2}[/.-]\d{1,2}[/.-]\d{1,2})", body)
        description = re.search(r"(?:شرح|توضیح(?:ات)?)(?:\s*روند)?\s*[:：]\s*(.+)", body)
        if description and (notice or date):
            events.append({"row": row, "notice_id": notice[1] if notice else "",
                           "notice_date": date[1] if date else "",
                           "description": description[1]})
    return events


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
            suppress_next = bool(SENSITIVE.fullmatch(line.rstrip(":： ").strip()) or
                                 (line.endswith((":", "：")) and not re.search(r"\d", line)))
            continue
        clean.append(line)
    text = "\n".join(clean)[:80000]
    subcase = normalize(query.get("subno", [""])[0])
    identity = f"{kind}:{source_id}:{subcase}"
    dates = [{"label": "متن بخش؛ نیازمند تطبیق", "value": f"{int(y):04}/{int(m):02}/{int(d):02}", "status": "needs_review"}
             for y, m, d in DATE.findall(text) if not (int(m) > 6 and int(d) == 31)]
    record = {
        "key": hashlib.sha256(identity.encode()).hexdigest(), "kind": kind,
        "source_id": source_id, "subcase": subcase,
        "fields": {"بخش انتخابی کاربر": DETAIL_LABELS[kind], "متن قابل مشاهده": text},
        "dates": dates,
    }
    if kind == "workflow":
        record["workflow_events"] = parse_workflow(data.get("tables", []), clean, lines)
    return [record]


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
    return [{**record, "fields": redact(record["fields"]),
             **({"workflow_events": redact(record["workflow_events"])} if "workflow_events" in record else {})}
            for record in records]
