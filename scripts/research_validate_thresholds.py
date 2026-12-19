
"""Дополнительная историческая валидация порогов аномалий."""

from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import os

from prime.config import load_environment
from prime.analytics_data import load_analytics_data
from prime.metrics import daily_metrics
from prime.anomalies import (
    AnomalyConfig,
    detect_anomalies,
)


load_environment()

path = Path(
    os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3")
)

config = AnomalyConfig()

periods = [
    (date(2026, 2, 1), date(2026, 3, 1)),
    (date(2026, 3, 17), date(2026, 4, 16)),
    (date(2026, 5, 12), date(2026, 6, 9)),
    (date(2026, 7, 25), date(2026, 8, 30)),
]

counts = Counter()
anomalies = []

for start, end in periods:

    days = [
        start + timedelta(days=i)
        for i in range((end - start).days + 1)
    ]

    data, checks = load_analytics_data(
        path, start, end
    )

    daily = daily_metrics(days, data, checks)

    print("\n" + "=" * 60)
    print("Период:", start, "-", end)

    for target in days[config.min_history_days:]:

        report_date = target + timedelta(days=1)

        results = detect_anomalies(
            daily, report_date, config
        )

        for result in results:

            counts[
                (result.rule, result.status)
            ] += 1

            if result.status == "anomaly":

                anomalies.append(result)

                print(
                    result.day,
                    result.rule,
                    f"{result.change_pct:+.2f}%"
                    if result.change_pct is not None
                    else "Нет относительного отклонения",
                    "История:",
                    result.history_count,
                )


print("\n" + "=" * 60)
print("ИТОГИ ВАЛИДАЦИИ")

rules = [
    "revenue_drop",
    "cancellations_spike",
    "average_payment_shift",
]

for rule in rules:

    normal = counts[(rule, "normal")]
    anomaly = counts[(rule, "anomaly")]
    unavailable = counts[(rule, "unavailable")]

    evaluated = normal + anomaly

    print("\nПравило:", rule)
    print("Норма:", normal)
    print("Аномалии:", anomaly)
    print("Недоступно:", unavailable)

    if evaluated:

        print(
            "Доля срабатываний:",
            round(anomaly / evaluated * 100, 2),
            "%",
        )


print("\nВСЕ ОБНАРУЖЕННЫЕ АНОМАЛИИ")

for result in anomalies:

    print(
        result.day,
        result.rule,
        "Факт:", round(result.actual, 2),
        "Медиана:", round(result.median, 2),
        "Отклонение, %:",
        round(result.change_pct, 2)
        if result.change_pct is not None
        else None,
    )
