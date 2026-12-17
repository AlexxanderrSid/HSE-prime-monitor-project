
"""Историческая проверка формирования алёртов."""

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import sqlite3

from prime.config import load_environment
from prime.analytics_data import load_analytics_data
from prime.metrics import daily_metrics

from prime.anomalies import (
    AnomalyConfig,
    detect_anomalies,
)

from prime.alerts import (
    business_observations,
    quality_observations,
    process_alerts,
    pending_notifications,
    mark_notification_sent,
)


load_environment()

data_path = Path(
    os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3")
)

config = AnomalyConfig()

report_dates = [
    date(2026, 3, 2),
    date(2026, 4, 15),
    date(2026, 4, 15),
    date(2026, 4, 16),
    date(2026, 4, 17),
    date(2026, 6, 10),
    date(2026, 8, 23),
    date(2026, 8, 31),
]


with TemporaryDirectory() as directory:

    alert_path = Path(directory) / "alerts.sqlite3"

    for report_date in report_dates:

        target = report_date - timedelta(days=1)
        start = target - timedelta(
            days=config.history_days
        )

        days = [
            start + timedelta(days=i)
            for i in range(config.history_days + 1)
        ]

        data, checks = load_analytics_data(
            data_path, start, target
        )

        daily = daily_metrics(
            days, data, checks
        )

        results = detect_anomalies(
            daily,
            report_date,
            config,
            subscription_events=data["subscription_events"],
        )

        observations = (
            business_observations(results)
            + quality_observations(
                checks, report_date
            )
        )

        opened = process_alerts(
            alert_path, observations
        )

        notifications = pending_notifications(
            alert_path, target
        )

        print("\n" + "=" * 60)
        print("Дата отчёта:", report_date)
        print("Новые инциденты:", opened)
        print("Новых уведомлений:", len(notifications))

        for notification in notifications:

            print("\n" + notification.message)

            # Имитация успешной отправки.
            # Реального обращения к Telegram нет.

            mark_notification_sent(
                alert_path, notification.id
            )

    print("\n" + "=" * 60)
    print("ИСТОРИЯ ИНЦИДЕНТОВ")

    with sqlite3.connect(alert_path) as conn:

        rows = conn.execute("""
            SELECT
                day,
                alert_key,
                observation_status,
                event_status,
                incident_start
            FROM alert_history
            WHERE event_status != 'normal'
            ORDER BY day, alert_key
        """).fetchall()

        for row in rows:
            print(*row, sep=" | ")

        total = conn.execute("""
            SELECT COUNT(*)
            FROM alert_notifications
        """).fetchone()[0]

        print("\nВсего уведомлений:", total)
