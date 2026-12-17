"""Журнал отправки. Отдельная квитанция на каждую сводку и каждый инцидент."""

import logging
import os
import sqlite3
from pathlib import Path

from prime.reports import ReportError
from prime.telegram import TelegramError, format_report, recipient_tag, send_message

log = logging.getLogger(__name__)


class PartialDeliveryError(ReportError):
    """Владелец получил рассылку, но доставка команде не завершена."""


def send_once(conn: sqlite3.Connection, report_date: str, key: str, text: str,
              *, first: str | None = None, last: str | None = None,
              chat_id: int | None = None) -> None:
    """Учитываем подтверждения и при более поздней догрузке начала инцидента."""
    row = conn.execute("""
        SELECT report_date, sent_at FROM deliveries
        WHERE kind=? AND report_date BETWEEN ? AND ?
    """, (key, first or report_date, last or report_date)).fetchone()
    if row:
        if row[1] is None:
            raise ReportError(f"Нет подтверждения Telegram. Проверьте чат и выполните "
                              f"prime resolve --date {row[0]} --key {key} --action sent или retry")
        log.info("Уже отправлено %s, %s", row[0], key)
        return

    # Если процесс прервётся между HTTP и записью ответа, не шлём дубль вслепую.
    with conn:
        conn.execute("INSERT INTO deliveries(report_date, kind) VALUES (?, ?)", (report_date, key))
    try:
        if chat_id is None:
            send_message(text)
        else:
            send_message(text, chat_id=chat_id)
    except TelegramError as exc:
        if exc.ambiguous:
            raise ReportError(f"Неизвестен результат отправки {report_date} {key}. "
                              "Проверьте чат перед prime resolve.") from None
        with conn:
            conn.execute("DELETE FROM deliveries WHERE report_date=? AND kind=?", (report_date, key))
        raise
    with conn:
        conn.execute("""
            UPDATE deliveries SET sent_at=CURRENT_TIMESTAMP WHERE report_date=? AND kind=?
        """, (report_date, key))
    log.info("Telegram подтвердил %s, %s", report_date, key)


def deliver(conn: sqlite3.Connection, reports: list[dict], report: dict, *, replay: bool = False) -> None:
    """Ручной report получает владелец, по расписанию доставляем всем подписанным."""
    current = report["report_date"]
    messages = [("summary", format_report(report), current, current)]
    for alert in report["alerts"]:
        # Тихий backfill может уже содержать начало события, у которого ещё нет отправки.
        dates = [item["report_date"] for item in reports for other in item["alerts"]
                 if (other["key"], other["incident_start"]) == (alert["key"], alert["incident_start"])]
        messages.append((alert["key"], alert["message"], dates[0], dates[-1]))

    team_db = os.getenv("PRIME_TEAM_DB") if replay else None
    if not team_db:
        for key, text, first, last in messages:
            send_once(conn, current, key, text, first=first, last=last)
        return

    from prime.members import Members

    if not Path(team_db).is_file():
        raise ReportError("Не найден список подписчиков PRIME_TEAM_DB. Проверьте запуск бота")
    owner = int(os.environ["TELEGRAM_CHAT_ID"])
    members = Members(Path(team_db), owner)
    recipients = members.recipients()
    log.info("Рассылка %s. Число подписчиков: %d", current, len(recipients))
    failed = 0
    owner_delivered = False
    for chat_id in recipients:
        # У владельца сохраняются ключи отправок до подключения команды.
        prefix = "" if chat_id == owner else f"member:{recipient_tag(chat_id)}:"
        for key, text, first, last in messages:
            if not members.status(chat_id):  # Отписка во время рассылки.
                break
            try:
                send_once(conn, current, prefix + key, text, first=first, last=last, chat_id=chat_id)
            except (ReportError, TelegramError) as exc:
                if isinstance(exc, TelegramError) and exc.code == 403:
                    members.subscribe(chat_id, False)
                    log.warning("Telegram HTTP 403. Рассылка отключена для %s", recipient_tag(chat_id))
                else:
                    failed += 1
                    log.error("Ошибка доставки %s, %s: %s", current, prefix + key, exc)
                # Сбой в одном чате не лишает остальных их сводки и предупреждений.
                break
        else:
            if chat_id == owner:
                owner_delivered = True
    if failed:
        error = PartialDeliveryError if owner_delivered else ReportError
        raise error(f"Есть незавершённые доставки ({failed}). Дата не продвинута. "
                    "Проверьте журнал перед повтором replay")


def resolve(conn: sqlite3.Connection, report_date: str, key: str, action: str) -> None:
    """Только для неопределённой отправки, которую пользователь проверил в чате."""
    query = ("UPDATE deliveries SET sent_at=CURRENT_TIMESTAMP" if action == "sent"
             else "DELETE FROM deliveries")
    with conn:
        result = conn.execute(query + " WHERE report_date=? AND kind=? AND sent_at IS NULL",
                              (report_date, key))
        if not result.rowcount:
            raise ReportError("Нет неподтверждённой отправки с такой датой и ключом")
    log.info("Разбор доставки %s, %s: %s", report_date, key, action)
