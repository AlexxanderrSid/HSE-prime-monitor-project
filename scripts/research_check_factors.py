
"""Проверка недельных метрик и факторного анализа на исторических данных."""

import os
from datetime import date, timedelta
from pathlib import Path
from math import isclose

from prime.config import load_environment
from prime.analytics_data import load_analytics_data
from prime.metrics import (
    daily_metrics,
    weekly_metrics,
    compare_periods,
)
from prime.factors import weekly_factor_analysis


load_environment()

path = Path(
    os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3")
)

report_dates = [
    date(2026, 6, 10),
    date(2026, 4, 17),
    date(2026, 8, 31),
]

for report_date in report_dates:

    start = report_date - timedelta(days=14)
    end = report_date - timedelta(days=1)

    days = [
        start + timedelta(days=i)
        for i in range(14)
    ]

    data, checks = load_analytics_data(
        path, start, end
    )

    daily = daily_metrics(days, data, checks)

    previous = weekly_metrics(
        daily,
        start,
        report_date - timedelta(days=8),
    )

    current = weekly_metrics(
        daily,
        report_date - timedelta(days=7),
        end,
    )

    comparison = compare_periods(
        daily, report_date
    )

    factors = weekly_factor_analysis(
        daily, report_date
    )

    print("\n" + "=" * 60)
    print("Дата отчёта:", report_date)

    print("\nПРЕДЫДУЩАЯ НЕДЕЛЯ")
    print(previous)

    print("\nТЕКУЩАЯ НЕДЕЛЯ")
    print(current)

    print("\nСРАВНЕНИЕ НЕДЕЛЬ")
    print(
        comparison["weekly_comparison"].to_string(
            index=False
        )
    )

    print("\nФАКТОРНЫЙ АНАЛИЗ")
    print(factors)

    if report_date == date(2026, 6, 10):

        assert previous["payment_quality_ok"]
        assert current["payment_quality_ok"]

        assert previous["revenue"] == 13810010
        assert current["revenue"] == 13993800

        assert factors["status"] == "ok"

        assert isclose(
            factors["quantity_effect"]
            + factors["price_effect"],
            current["revenue"] - previous["revenue"],
            rel_tol=0,
            abs_tol=0.01,
        )

    else:

        assert not current["payment_quality_ok"]
        assert current["revenue"] is None
        assert current["average_payment"] is None

        assert factors["status"] != "ok"

    if report_date == date(2026, 8, 31):

        assert current["new_subscriptions"] is None
        assert current["cancellations"] is None

    print("\nOK: проверки пройдены")

print("\nВСЕ ПРОВЕРКИ УСПЕШНО ПРОЙДЕНЫ")
