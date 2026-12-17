"""Короткая сводка для телефона и однократная отправка через Telegram."""

import json
import os
from datetime import date, timedelta
from hashlib import blake2s
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen


def recipient_tag(chat_id: int) -> str:
    """Стабильная метка для сверки доставки с /help без Telegram ID в журнале."""
    return blake2s(str(chat_id).encode(), digest_size=8, person=b"prime-v1").hexdigest()


def _number(value: float, digits: int = 0, *, signed: bool = False) -> str:
    value = round(value, digits) or 0
    sign = "+" if signed and value else ""
    return f"{value:{sign},.{digits}f}".replace(",", " ").replace(".", ",")


def _metric(row: dict, unit: str = "", digits: int = 0) -> str:
    if row["current"] is None:
        return "нет данных"
    value = _number(row["current"], digits) + unit
    change = row["relative_change_pct"]
    if change is None:
        return value
    return f"{value} ({_number(change, 1, signed=True)}%)"


def format_report(report: dict) -> str:
    """Используем тот же снимок, что и дашборд, в том числе для офлайн-отчёта."""
    day = date.fromisoformat(report["day"])
    report_date = date.fromisoformat(report["report_date"])
    daily = {row["metric"]: row for row in report["daily"]}
    weekly = {row["metric"]: row for row in report["weekly"]}
    lines = [
        f"ПРАЙМ · отчёт на {report_date:%d.%m.%Y}",
        "",
        f"{day:%d.%m} UTC · к предыдущему дню",
    ]
    # Диагностические признаки полноты учтены в итоговой проверке completeness.
    statuses = {
        row["status"] for row in report["checks"]
        if row["check"] not in {"early_end", "historical_volume", "invalid_intervals"}
    }
    if "fail" in statuses:
        lines.append("Есть ошибки качества данных. Подробности на дашборде.")
    elif "not_evaluated" in statuses or not statuses:
        lines.append("Полнота данных за день не подтверждена.")

    lines.extend([
        f"Выручка · {_metric(daily['revenue'], ' ₽')}",
        f"Средний платёж · {_metric(daily['average_payment'], ' ₽', 2)}",
        f"Новые подписки · {_metric(daily['new_subscriptions'])}",
        f"Завершения · {_metric(daily['cancellations'])}",
        f"Активные · {_metric(daily['active_subscriptions'])}",
        "",
        f"{day - timedelta(days=6):%d.%m}–{day:%d.%m} · к предыдущим 7 дням",
        f"Выручка · {_metric(weekly['revenue'], ' ₽')}",
    ])
    factors = report["factors"]
    if factors["status"] == "ok":
        lines.append(f"За счёт числа оплат · {_number(factors['quantity_effect'], signed=True)} ₽")
        lines.append(f"За счёт среднего платежа · {_number(factors['price_effect'], signed=True)} ₽")
    else:
        lines.append(f"Разбор недоступен. {factors['reason']}.")

    rate = report["rate"]
    revenue = daily["revenue"]["current"]
    lines.append("")
    if rate and rate["status"] == "ok":
        rub_per_usd = float(rate["rub_per_usd"])
        source = " (из архива ЦБ)" if rate.get("origin") == "cache" else ""
        lines.append(f"Курс ЦБ на {day:%d.%m} · {_number(rub_per_usd, 2)} ₽ за доллар{source}")
        if revenue is not None:
            lines.append(f"Выручка за день ≈ {_number(revenue / rub_per_usd)} USD")
    else:
        lines.append(f"Курс ЦБ на {day:%d.%m} недоступен.")
    return "\n".join(lines)


class TelegramError(RuntimeError):
    """При неизвестном результате повтор может создать дубликат."""

    def __init__(self, message: str, *, ambiguous: bool = False, code: int | None = None):
        super().__init__(message)
        self.ambiguous = ambiguous
        self.code = code


def send_message(text: str, *, chat_id: int | None = None) -> None:
    """Возвращается только после подтверждения Telegram с идентификатором сообщения."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if chat_id is not None and (type(chat_id) is not int or chat_id <= 0):
        raise TelegramError("Для рассылки нужен личный чат")
    target = os.getenv("TELEGRAM_CHAT_ID", "").strip() if chat_id is None else str(chat_id)
    if not token or not target:
        raise TelegramError("Укажите TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urlencode({"chat_id": target, "text": text}).encode()
    try:
        with urlopen(url, data=data, timeout=10) as response:
            payload = json.loads(response.read())
    except HTTPError as exc:
        # URL содержит токен. Не передаём наружу текст ошибки и тело ответа.
        uncertain = exc.code == 408 or exc.code >= 500
        raise TelegramError(f"Telegram HTTP {exc.code}", ambiguous=uncertain, code=exc.code) from None
    except (OSError, HTTPException, ValueError) as exc:
        raise TelegramError(f"Нет подтверждения Telegram ({type(exc).__name__})",
                            ambiguous=True) from None

    if isinstance(payload, dict) and payload.get("ok") is False:
        code = payload.get("error_code")
        raise TelegramError("Telegram отклонил сообщение", code=code if type(code) is int else None)
    result = payload.get("result") if isinstance(payload, dict) else None
    if (
        not isinstance(result, dict)
        or payload.get("ok") is not True
        or type(result.get("message_id")) is not int
    ):
        raise TelegramError("Некорректный ответ Telegram", ambiguous=True)
