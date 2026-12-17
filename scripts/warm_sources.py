"""Подготовить открытые данные для отчётов 10–30 апреля и команды /joke."""

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from decimal import DecimalException
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from prime import external, jokes

START = date(2026, 4, 9)
END = date(2026, 4, 29)
DAYS = [START + timedelta(days=i) for i in range((END - START).days + 1)]
DYNAMIC_URL = "https://www.cbr.ru/scripts/XML_dynamic.asp"
USD_ID = "R01235"


def dynamic_rates() -> dict:
    """Сначала один запрос динамики USD вместо отдельного обращения за каждым днём."""
    first = START - timedelta(days=3)
    query = urlencode({"date_req1": first.strftime("%d/%m/%Y"),
                       "date_req2": END.strftime("%d/%m/%Y"), "VAL_NM_RQ": USD_ID})
    with urlopen(f"{DYNAMIC_URL}?{query}", timeout=external.TIMEOUT_SECONDS) as response:
        raw = response.read(external.MAX_RESPONSE_BYTES + 1)
    if len(raw) > external.MAX_RESPONSE_BYTES:
        raise ValueError("Размер XML")
    root = ElementTree.fromstring(raw)
    if root.tag != "ValCurs" or root.get("ID") != USD_ID:
        raise ValueError("Формат или валюта")
    quotes = {}
    for item in root.findall("Record"):
        day = datetime.strptime(item.get("Date", ""), "%d.%m.%Y").date()
        if (day in quotes or not first <= day <= END
                or item.get("Id", item.get("ID", USD_ID)) != USD_ID):
            raise ValueError("Дубль, дата или валюта")
        quotes[day] = external.unit_rate(item)
    return quotes


def load_rates() -> dict:
    deadline = time.monotonic() + 30
    try:
        quotes = dynamic_rates()
    except (OSError, HTTPException, ElementTree.ParseError, DecimalException, LookupError, ValueError) as exc:
        print(f"ЦБ · динамика недоступна ({external._failure_reason(exc)}). Запрашиваю дни отдельно.", flush=True)
        quotes = {}
    result = {}
    failures = 0
    for day in DAYS:
        effective = day
        if day not in quotes and day.weekday() in (6, 0):
            effective = day - timedelta(days=1 if day.weekday() == 6 else 2)
        value = quotes.get(effective)
        if value is None and failures < 2 and time.monotonic() < deadline:
            time.sleep(0.25)
            daily = external._fetch_usd(day, attempts=1)
            if daily and external.valid_rate_date(day, daily[0]):
                effective, value = daily
                quotes[effective] = value
                failures = 0
            else:
                failures += 1
        if value is not None:
            result[day.isoformat()] = {"effective_date": effective.isoformat(),
                                      "rub_per_usd": format(value, "f")}
    return result


def load_jokes() -> list[str]:
    deadline = time.monotonic() + 18
    failures = 0
    result = []
    for attempt in range(14):
        if len(result) == 8 or failures >= 2 or time.monotonic() >= deadline:
            break
        if attempt:
            time.sleep(0.75)
        try:
            joke = jokes.fetch_joke()  # Уже прошёл clean_joke.
        except (OSError, HTTPException, ValueError, RecursionError):
            failures += 1
            continue
        failures = 0
        if joke and joke not in result:
            result.append(joke)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    path = parser.parse_args().output
    rates = load_rates()
    print(f"ЦБ · сохранено дней {len(rates)} из {len(DAYS)}.", flush=True)
    saved = load_jokes()
    print(f"Анекдоты · сохранено {len(saved)} из 8.", flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        draft = Path(tmp) / "sources.json"
        draft.write_text(json.dumps({"rates": rates, "jokes": saved}, ensure_ascii=False), encoding="utf-8")
        draft.replace(path)


if __name__ == "__main__":
    main()
