"""Исторический курс USD/RUB из открытого XML API Банка России."""

import json
import logging
import os
import re
import ssl
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, DecimalException
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

CBR_DAILY_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
CBR_CHAIN = Path(__file__).with_name("cbr-chain.pem")
TIMEOUT_SECONDS = 4
ATTEMPTS = 2
MAX_CONSECUTIVE_FAILURES = 2
MAX_RESPONSE_BYTES = 256 * 1024

log = logging.getLogger(__name__)


def source_cache() -> dict:
    """Копия публичных ответов. Ошибка чтения не мешает выпуску отчёта."""
    path = os.getenv("PRIME_SOURCE_CACHE")
    if not path:
        return {}
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) <= MAX_RESPONSE_BYTES:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def valid_rate_date(day: date, effective: date) -> bool:
    """В апрельском replay субботний курс действует также в воскресенье и понедельник."""
    return effective == day or (effective.weekday() == 5 and 1 <= (day - effective).days <= 2)


def cached_rate(day: date) -> dict | None:
    """Ищем строго день данных. Не берём ближайшую дату из неполной выгрузки."""
    rates = source_cache().get("rates")
    row = rates.get(day.isoformat()) if isinstance(rates, dict) else None
    if not isinstance(row, dict):
        return None
    try:
        effective = date.fromisoformat(row["effective_date"])
        value = row["rub_per_usd"]
        if not valid_rate_date(day, effective) or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,10})?", value):
            return None
        if Decimal(value) <= 0:
            return None
    except (KeyError, TypeError, ValueError, DecimalException):
        return None
    return {"day": day, "status": "ok", "effective_date": effective.isoformat(),
            "rub_per_usd": value, "origin": "cache"}


def _failure_reason(exc: Exception) -> str:
    """Записать в журнал причину сбоя без URL и тела ответа."""
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, URLError) and isinstance(exc.reason, Exception):
        exc = exc.reason
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"TLS, код {getattr(exc, 'verify_code', '?')}"
    return type(exc).__name__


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

    return effective_date, unit_rate(usd[0])


def unit_rate(node: ElementTree.Element) -> Decimal:
    """У дневных котировок и динамики ЦБ одинаковые поля номинала и стоимости."""
    nominal = int(node.findtext("Nominal", ""))
    text = node.findtext("Value", "").strip().replace(",", ".")
    if nominal <= 0 or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", text):
        raise ValueError("Некорректный курс или номинал")
    rate = Decimal(text) / nominal
    if rate <= 0:
        raise ValueError("Нулевой курс")
    return rate


def _daily_xml(query: str) -> bytes:
    """Дополнительная цепочка действует только для прямого запроса к www.cbr.ru."""
    if not CBR_CHAIN.is_file():
        with urlopen(f"{CBR_DAILY_URL}?{query}", timeout=TIMEOUT_SECONDS) as response:
            return response.read(MAX_RESPONSE_BYTES + 1)

    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=str(CBR_CHAIN))
    # Требуем полную цепочку до доверенного корня, включая проверку имени и срока.
    ctx.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    with closing(HTTPSConnection("www.cbr.ru", timeout=TIMEOUT_SECONDS, context=ctx)) as conn:
        conn.request("GET", f"/scripts/XML_daily.asp?{query}",
                     headers={"Accept": "application/xml", "User-Agent": "PrimeMonitor/0.1"})
        with conn.getresponse() as response:
            if response.status != 200:  # Перенаправления на другие хосты запрещены.
                raise HTTPError(CBR_DAILY_URL, response.status, "ЦБ", response.headers, None)
            return response.read(MAX_RESPONSE_BYTES + 1)


def _fetch_usd(day: date, attempts: int = ATTEMPTS) -> tuple[date, Decimal] | None:
    query = urlencode({"date_req": day.strftime("%d/%m/%Y")})
    for attempt in range(1, attempts + 1):
        try:
            xml = _daily_xml(query)
            if len(xml) > MAX_RESPONSE_BYTES:
                raise ValueError("Ответ ЦБ превышает допустимый размер")
            return _parse_usd(xml, day)
        except (
            OSError, HTTPException, ElementTree.ParseError, DecimalException, LookupError, ValueError,
        ) as exc:
            log.warning("ЦБ USD/RUB за %s, попытка %d/%d: %s",
                        day, attempt, attempts, _failure_reason(exc))
            if attempt < attempts:
                sleep(0.5)
    return None


def load_exchange_rates(days: list[date]) -> list[dict[str, date | str | None]]:
    """Вернуть курс или явный статус недоступности для каждого дня данных."""
    rows = []
    failures = 0
    # В первую очередь получаем курс для последнего дня отчёта.
    for day in reversed(days):
        rate = None
        backup = cached_rate(day)
        if failures < MAX_CONSECUTIVE_FAILURES:
            rate = _fetch_usd(day)
            if rate and backup and rate[0].isoformat() < backup["effective_date"]:
                log.warning("ЦБ USD/RUB за %s вернул более ранний курс, чем сохранённый", day)
                rate = None
            failures = 0 if rate else failures + 1
            if failures == MAX_CONSECUTIVE_FAILURES:
                log.warning("Два дня подряд без курса ЦБ. Остальные запросы в пакете пропускаются.")
        if rate is None and backup:
            log.info("ЦБ USD/RUB за %s из сохранённой копии", day)
            rows.append(backup)
        elif rate is None:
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
