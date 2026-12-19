"""Два открытых HTTPS-запроса без настроек ПРАЙМ. Запускать на Mac и VPS для сравнения."""

import json
import socket
import ssl
import time
from contextlib import closing
from decimal import Decimal, DecimalException
from http.client import HTTPSConnection, HTTPException
from xml.etree import ElementTree

TIMEOUT = 7


def check_rate(body: bytes) -> str:
    root = ElementTree.fromstring(body)
    usd = root.findall("Valute[CharCode='USD']")
    if root.tag != "ValCurs" or len(usd) != 1:
        return "неожиданный формат XML или нет единственного курса USD"
    if root.get("Date") != "09.04.2026":
        return "дата курса не совпала с 09.04.2026"
    nominal = int(usd[0].findtext("Nominal", ""))
    value = Decimal(usd[0].findtext("Value", "").replace(",", "."))
    if nominal <= 0 or not value.is_finite() or value <= 0:
        return "некорректный курс USD или номинал"
    return "OK, курс USD за 09.04.2026 получен"


def check_joke(body: bytes) -> str:
    data = json.loads(body)
    text = data.get("content") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return "в JSON нет текста анекдота"
    return "OK, получен текст анекдота"


SOURCES = (
    ("ЦБ", "www.cbr.ru", "/scripts/XML_daily.asp?date_req=09%2F04%2F2026", "application/xml",
     256 * 1024, check_rate),
    ("Анекдоты", "rzhunemogu.ru", "/api/randjson?CType=1", "application/json",
     16 * 1024, check_joke),
)


def probe(host, path, accept, limit, check):
    stage = "подключение TCP"
    try:
        # Используем обычное HTTPS-соединение и системное хранилище сертификатов.
        with closing(HTTPSConnection(host, timeout=TIMEOUT)) as conn:
            try:
                conn.connect()
            except OSError:
                # После установки TCP в conn.sock уже есть сокет и начинается TLS.
                if conn.sock is not None:
                    stage = "согласование TLS"
                raise
            stage = "ожидание HTTP-ответа"
            conn.request("GET", path, headers={"Accept": accept, "User-Agent": "PrimeMonitor/0.1"})
            response = conn.getresponse()
            stage = f"HTTP {response.status}"
            if response.status != 200:
                return f"{stage} — сервис не вернул данные"
            stage += ", чтение ответа"
            body = response.read(limit + 1)
            if len(body) > limit:
                return "HTTP 200 — превышен допустимый размер ответа"
            return "HTTP 200 — " + check(body)
    except socket.gaierror:
        return "DNS — не удалось определить адрес сервиса"
    except ssl.SSLCertVerificationError:
        return "TLS — не удалось подтвердить сертификат сервиса"
    except ssl.SSLError:
        return "TLS — сбой защищённого соединения"
    except TimeoutError:
        return f"{stage} — превышено время ожидания"
    except (OSError, HTTPException) as exc:
        return f"{stage} — ошибка связи ({type(exc).__name__})"
    except (ValueError, ElementTree.ParseError, DecimalException, LookupError, RecursionError):
        return "HTTP 200 — неверный формат данных"


def main():
    for name, *params in SOURCES:
        started = time.monotonic()
        result = probe(*params)
        print(f"{name} · {result} · {time.monotonic() - started:.1f} с", flush=True)


if __name__ == "__main__":
    main()
