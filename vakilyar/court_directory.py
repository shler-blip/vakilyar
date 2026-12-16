import csv
import io
import json
from pathlib import Path

from .extract import normalize


PROVINCES = json.loads(
    (Path(__file__).with_name("catalog") / "iran-cities-1404.json").read_text(encoding="utf-8")
)


def location_key(value: str) -> str:
    return normalize(value).replace(" ", "")


def parse_units(source: str) -> list[tuple[str, str]]:
    reader = csv.DictReader(io.StringIO(source.lstrip("\ufeff"), newline=""), strict=True)
    try:
        headers = reader.fieldnames or []
    except csv.Error:
        raise ValueError("سرستون‌های فایل CSV خوانده نشدند.") from None
    if set(headers) != {"province", "city", "unit"} or len(headers) != 3:
        raise ValueError("ستون‌های فایل باید province، city و unit باشند.")

    provinces = {location_key(province["name"]): province for province in PROVINCES}
    cities = {}
    for province in PROVINCES:
        for city in province["cities"]:
            cities.setdefault((province["id"], location_key(city["name"])), set()).add(city["id"])
            cities[(province["id"], city["id"])] = {city["id"]}

    units = set()
    try:
        for row in reader:
            if None in row or not all(row.values()) or reader.line_num > 20001:
                raise ValueError(f"ستون‌ها یا تعداد ردیف‌ها در سطر {reader.line_num} معتبر نیست.")
            province = provinces.get(location_key(row["province"]))
            unit = normalize(row["unit"])
            if province is None or not unit or len(unit) > 250:
                raise ValueError(f"استان یا نام واحد در سطر {reader.line_num} معتبر نیست.")
            matches = cities.get((province["id"], location_key(row["city"])), set())
            if len(matches) != 1:
                raise ValueError(f"شهر در سطر {reader.line_num} پیدا نشد یا هم‌نام است. کد چهاررقمی شهر را وارد کنید.")
            units.add((next(iter(matches)), unit))
    except csv.Error:
        raise ValueError(f"فرمت CSV در سطر {reader.line_num} معتبر نیست.") from None
    if not units:
        raise ValueError("فایل هیچ واحد قضایی ندارد.")
    return sorted(units)
