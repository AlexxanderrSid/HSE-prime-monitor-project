
"""Формирование и хранение предупреждений системы мониторинга."""

from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import logging
import sqlite3

from prime.anomalies import AnomalyResult
from prime.checks import CheckResult, EXPECTED_FLOWS


logger = logging.getLogger(__name__)


BUSINESS_NAMES = {
    "revenue_drop": "Падение выручки",
    "cancellations_spike": "Рост завершений подписок",
    "average_payment_shift": "Изменение среднего платежа",
}

SOURCE_NAMES = {
    "payments": "Платежи",
    "transactions": "Транзакции",
    "service_usage": "Использование сервисов",
    "subscription_events": "События подписок",
}

CHECK_NAMES = {
    "missing_day": "Отсутствуют данные за день",
    "early_end": "Неполное покрытие дня",
    "invalid_amounts": "Некорректные суммы",
    "invalid_statuses": "Некорректные статусы",
    "orphan_payments": "Нарушение связности платежей",
    "completeness": "Нарушение полноты данных",
    "historical_volume": "Отклонение от исторического объёма",
    "event_availability": "Доступность событий подписок",
}


@dataclass(frozen=True)
class AlertObservation:
    """Результат наблюдения за одним правилом."""

    day: date
    key: str
    category: str
    status: str
    message: str


@dataclass(frozen=True)
class Notification:
    """Подготовленное уведомление."""

    id: int
    day: str
    key: str
    category: str
    message: str


def format_business_message(result: AnomalyResult) -> str:
    """Формирует текст бизнес-предупреждения."""

    name = BUSINESS_NAMES.get(
        result.rule, result.rule
    )

    unit = (
        " руб."
        if result.metric in ("revenue", "average_payment")
        else ""
    )

    lines = [
        f"Бизнес-аномалия: {name}",
        f"Дата данных: {result.day:%d.%m.%Y}",
    ]

    if result.actual is not None:
        lines.append(
            f"Фактическое значение: {result.actual:,.2f}{unit}"
        )

    if result.median is not None:
        lines.append(
            f"Историческая медиана: {result.median:,.2f}{unit}"
        )

    if result.change_pct is not None:
        lines.append(
            f"Отклонение: {result.change_pct:+.2f}%"
        )

    if result.recommendation:
        lines.append(
            f"Что проверить: {result.recommendation}"
        )

    return "\n".join(lines)


def business_observations(
    results: list[AnomalyResult],
) -> list[AlertObservation]:
    """Преобразует результаты анализа в наблюдения."""

    return [
        AlertObservation(
            day=result.day,
            key=f"business:{result.rule}",
            category="business",
            status=result.status,
            message=format_business_message(result),
        )
        for result in results
    ]



def quality_observations(
    checks: list[CheckResult],
    report_date: date,
) -> list[AlertObservation]:
    """Формирует наблюдения по качеству источников."""

    target = report_date - timedelta(days=1)

    sources = set(EXPECTED_FLOWS)
    sources.add("subscription_events")

    sources.update(
        item.source
        for item in checks
        if item.day == target
    )

    observations = []

    for source in sorted(sources):

        relevant = [
            item
            for item in checks
            if item.day == target
            and item.source == source
            and item.check not in {
                "early_end",
                "historical_volume",
                "invalid_intervals",
            }
        ]

        failures = [
            item
            for item in relevant
            if item.status == "fail"
        ]

        name = SOURCE_NAMES.get(source, source)

        required = set()

        if source in EXPECTED_FLOWS:
            required.update(
                ("missing_day", "completeness")
            )

        if source == "subscription_events":
            required.add("event_availability")

        if source == "payments":
            required.update((
                "invalid_amounts",
                "invalid_statuses",
                "orphan_payments",
            ))

        available = {
            item.check for item in relevant
        }

        if failures:

            status = "anomaly"

            lines = [
                "Ошибка качества данных",
                f"Дата данных: {target:%d.%m.%Y}",
                f"Источник: {name}",
            ]

            for item in failures:
                description = CHECK_NAMES.get(
                    item.check, item.check
                )

                lines.append(
                    f"{description}: {item.observed}"
                )

            lines.append(
                "Что проверить: полноту и корректность "
                "загрузки источника."
            )

            message = "\n".join(lines)

        elif (
            not relevant
            or not required.issubset(available)
            or any(
                item.status != "pass"
                for item in relevant
            )
        ):

            status = "unavailable"
            message = (
                f"Качество источника {name} "
                "не подтверждено."
            )

        else:

            status = "normal"
            message = (
                f"Контролируемые проверки источника "
                f"{name} пройдены."
            )

        observations.append(
            AlertObservation(
                day=target,
                key=f"quality:{source}",
                category="data_quality",
                status=status,
                message=message,
            )
        )

    return observations


def initialize_alert_storage(
    conn: sqlite3.Connection,
) -> None:
    """Создаёт таблицы истории и уведомлений."""

    conn.execute("""
        CREATE TABLE IF NOT EXISTS alert_history (
            day TEXT NOT NULL,
            alert_key TEXT NOT NULL,
            category TEXT NOT NULL,
            observation_status TEXT NOT NULL,
            event_status TEXT NOT NULL,
            incident_start TEXT,
            message TEXT NOT NULL,
            PRIMARY KEY (day, alert_key)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS alert_notifications (
            id INTEGER PRIMARY KEY,
            day TEXT NOT NULL,
            alert_key TEXT NOT NULL,
            category TEXT NOT NULL,
            incident_start TEXT NOT NULL,
            message TEXT NOT NULL,
            sent_at TEXT,
            UNIQUE (alert_key, incident_start)
        )
    """)


def process_alerts(
    path: Path,
    observations: list[AlertObservation],
    *,
    enqueue: bool = True,
) -> list[str]:
    """Сохраняет наблюдения и открывает новые инциденты."""

    if not observations:
        return []

    days = {
        item.day for item in observations
    }

    if len(days) != 1:
        raise ValueError(
            "Наблюдения должны относиться к одному дню"
        )

    keys = [
        item.key for item in observations
    ]

    if len(keys) != len(set(keys)):
        raise ValueError(
            "Обнаружены повторяющиеся правила"
        )

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    opened = []

    with closing(sqlite3.connect(path)) as conn, conn:

        conn.execute("BEGIN IMMEDIATE")

        initialize_alert_storage(conn)

        for item in observations:

            day = item.day.isoformat()

            if item.status not in (
                "normal",
                "anomaly",
                "unavailable",
            ):
                raise ValueError(
                    "Неизвестный статус наблюдения"
                )

            existing = conn.execute("""
                SELECT 1
                FROM alert_history
                WHERE day = ? AND alert_key = ?
            """, (day, item.key)).fetchone()

            if existing:
                continue

            previous = conn.execute("""
                SELECT day, incident_start
                FROM alert_history
                WHERE alert_key = ?
                ORDER BY day DESC
                LIMIT 1
            """, (item.key,)).fetchone()

            if previous and previous[0] > day:
                raise ValueError(
                    "Нарушен хронологический порядок "
                    f"обработки правила {item.key}"
                )

            active_start = (
                previous[1] if previous else None
            )

            incident_start = active_start

            if item.status == "anomaly":

                if active_start is None:

                    event = "opened"
                    incident_start = day

                    opened.append(item.key)

                    if enqueue:
                        conn.execute("""
                            INSERT OR IGNORE INTO
                                alert_notifications (
                                    day,
                                    alert_key,
                                    category,
                                    incident_start,
                                    message
                                )
                            VALUES (?, ?, ?, ?, ?)
                        """, (
                            day,
                            item.key,
                            item.category,
                            incident_start,
                            item.message,
                        ))

                else:
                    event = "ongoing"

            elif item.status == "normal":

                event = (
                    "resolved"
                    if active_start is not None
                    else "normal"
                )

                incident_start = None

            else:

                event = "unavailable"

            conn.execute("""
                INSERT INTO alert_history (
                    day,
                    alert_key,
                    category,
                    observation_status,
                    event_status,
                    incident_start,
                    message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                day,
                item.key,
                item.category,
                item.status,
                event,
                incident_start,
                item.message,
            ))

            logger.info(
                "Алёрт: день=%s правило=%s "
                "наблюдение=%s событие=%s",
                day,
                item.key,
                item.status,
                event,
            )

    return opened


def pending_notifications(
    path: Path,
    through_day: date,
) -> list[Notification]:
    """Возвращает ещё не отправленные уведомления."""

    with closing(sqlite3.connect(path)) as conn, conn:

        initialize_alert_storage(conn)

        rows = conn.execute("""
            SELECT id, day, alert_key, category, message
            FROM alert_notifications
            WHERE sent_at IS NULL
              AND day <= ?
            ORDER BY day, id
        """, (through_day.isoformat(),)).fetchall()

    return [
        Notification(*row)
        for row in rows
    ]


def mark_notification_sent(
    path: Path,
    notification_id: int,
) -> None:
    """Отмечает подтверждённую отправку уведомления."""

    with closing(sqlite3.connect(path)) as conn, conn:

        conn.execute("""
            UPDATE alert_notifications
            SET sent_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND sent_at IS NULL
        """, (notification_id,))
