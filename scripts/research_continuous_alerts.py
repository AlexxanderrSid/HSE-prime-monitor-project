
"""Проверка повторных уведомлений при последовательной обработке дней."""

import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from prime.config import load_environment
from prime.analytics_data import load_analytics_data
from prime.metrics import daily_metrics
from prime.anomalies import AnomalyConfig, detect_anomalies
from prime.alerts import (
    business_observations,
    quality_observations,
    process_alerts,
    pending_notifications,
)


load_environment()

path = Path(
    os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3")
)

config = AnomalyConfig()

start = date(2026, 7, 25)
end = date(2026, 8, 30)

days = [
    start + timedelta(days=i)
    for i in range((end - start).days + 1)
]

data, checks = load_analytics_data(
    path, start, end
)

daily = daily_metrics(days, data, checks)

with TemporaryDirectory() as directory:

    alert_path = Path(directory) / "alerts.sqlite3"

    for day in days[config.min_history_days:]:

        report_date = day + timedelta(days=1)

        results = detect_anomalies(
            daily, report_date, config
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

        print(
            f"{day}: новые инциденты — {opened}"
        )

    print("\nИСТОРИЯ БИЗНЕС-ИНЦИДЕНТОВ")

    with sqlite3.connect(alert_path) as conn:

        rows = conn.execute("""
            SELECT
                day,
                alert_key,
                observation_status,
                event_status,
                incident_start
            FROM alert_history
            WHERE category = 'business'
              AND event_status != 'normal'
            ORDER BY day, alert_key
        """).fetchall()

        for row in rows:
            print(*row, sep=" | ")

    notifications = pending_notifications(
        alert_path, end
    )

    print("\nУВЕДОМЛЕНИЯ")

    for item in notifications:
        print(
            item.day,
            item.key,
            sep=" | "
        )

    print(
        "\nВсего уведомлений:",
        len(notifications)
    )

    revenue_alerts = [
        item for item in notifications
        if item.key == "business:revenue_drop"
    ]

    cancellation_alerts = [
        item for item in notifications
        if item.key == "business:cancellations_spike"
    ]

    assert len(revenue_alerts) == 1
    assert len(cancellation_alerts) == 1

    assert revenue_alerts[0].day == "2026-08-23"
    assert cancellation_alerts[0].day == "2026-08-22"

    print("\nOK: повторные уведомления отсутствуют")
