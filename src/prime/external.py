"""Исторический курс USD/RUB из открытого XML API Банка России."""

import logging
from datetime import date, datetime
from decimal import Decimal, DecimalException
from http.client import HTTPException
from time import sleep
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

CBR_DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
TIMEOUT_SECONDS = 4
ATTEMPTS = 2
MAX_CONSECUTIVE_FAILURES = 2
MAX_RESPONSE_BYTES = 256 * 1024

log = logging.getLogger(__name__)


def _parse_usd(xml: bytes, day: date) -> tuple[date, Decimal]:
    root = ElementTree.fromstring(xml)
    if root.tag != "ValCurs":
        raise ValueError("Неожиданный формат ответа ЦБ")

    effective_date = datetime.strptime(root.get("Date", ""), "%d.%m.%Y").date()
    if effective_date > day:
        raise ValueError("Дата курса позже запрошенной")

    usd = root.findall("Valute[CharCode='USD']")
    if len(usd) != 1:
        raise ValueError("Ожидалась одна запись о курсе USD")

    nominal = int(usd[0].findtext("Nominal", ""))
    value = Decimal(usd[0].findtext("Value", "").replace(",", "."))
    if nominal <= 0 or not value.is_finite() or value <= 0:
        raise ValueError("Некорректный курс или номинал")
    return effective_date, value / nominal


def _fetch_usd(day: date) -> tuple[date, Decimal] | None:
    query = urlencode({"date_req": day.strftime("%d/%m/%Y")})
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urlopen(f"{CBR_DAILY_URL}?{query}", timeout=TIMEOUT_SECONDS) as response:
                xml = response.read(MAX_RESPONSE_BYTES + 1)
            if len(xml) > MAX_RESPONSE_BYTES:
                raise ValueError("Ответ ЦБ превышает допустимый размер")
            return _parse_usd(xml, day)
        except (
            OSError, HTTPException, ElementTree.ParseError, DecimalException, LookupError, ValueError,
        ) as exc:
            log.warning("ЦБ USD/RUB за %s, попытка %d/%d: %s",
                        day, attempt, ATTEMPTS, type(exc).__name__)
            if attempt < ATTEMPTS:
                sleep(0.5)
    return None


def load_exchange_rates(days: list[date]) -> list[dict[str, date | str | None]]:
    """Вернуть курс или явный статус недоступности для каждого дня данных."""
    rows = []
    failures = 0
    # В первую очередь получаем курс для последнего дня отчёта.
    for day in reversed(days):
        rate = None
        if failures < MAX_CONSECUTIVE_FAILURES:
            rate = _fetch_usd(day)
            failures = 0 if rate else failures + 1
            if failures == MAX_CONSECUTIVE_FAILURES:
                log.warning("Два дня подряд без курса ЦБ. Остальные запросы в пакете пропускаются.")
        if rate is None:
            rows.append({
                "day": day, "status": "unavailable",
                "effective_date": None, "rub_per_usd": None,
            })
        else:
            effective_date, rub_per_usd = rate
            rows.append({
                "day": day, "status": "ok", "effective_date": effective_date.isoformat(),
                "rub_per_usd": format(rub_per_usd, "f"),
            })
    return rows[::-1]
