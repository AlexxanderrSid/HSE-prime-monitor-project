"""Независимая сверка платежных метрик с PostgreSQL."""

import os
import re
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from math import isclose

from sqlalchemy import text

from prime.config import get_engine, load_environment
from prime.analytics_data import load_analytics_data
from prime.metrics import daily_metrics, weekly_metrics
from prime.factors import weekly_factor_analysis


load_environment()

schema = os.getenv("PRIME_SCHEMA", "prime")
path = Path(
    os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3")
)

if not re.fullmatch(
    r"[A-Za-z_][A-Za-z_0-9]{0,62}", schema
):
    raise ValueError("Недопустимое имя схемы")

report_date = date(2026, 6, 10)
start = report_date - timedelta(days=14)
end = report_date - timedelta(days=1)

days = [
    start + timedelta(days=i)
    for i in range(14)
]

# Независимый SQL-запрос к исходным платежам.
# Без использования агрегатов data.py.

query = text(f"""
    SELECT
        (paid_at AT TIME ZONE 'UTC')::date AS day,

        SUM(
            CASE
                WHEN status = 'success' THEN amount
                ELSE 0
            END
        ) AS revenue,

        SUM(
            CASE
                WHEN status = 'success' THEN 1
                ELSE 0
            END
        ) AS successful_payments,

        SUM(
            CASE
                WHEN status = 'failed' THEN 1
                ELSE 0
            END
        ) AS failed_payments,

        COUNT(*) AS total_payments

    FROM "{schema}".payments

    WHERE paid_at >= :start
      AND paid_at < :stop

    GROUP BY 1
    ORDER BY 1
""")

params = {
    "start": datetime.combine(
        start, time.min, UTC
    ),
    "stop": datetime.combine(
        report_date, time.min, UTC
    ),
}

engine = get_engine()

try:
    with engine.connect() as conn:
        with conn.begin():

            conn.exec_driver_sql(
                "SET TRANSACTION READ ONLY"
            )

            source_rows = [
                dict(row)
                for row in conn.execute(
                    query, params
                ).mappings()
            ]
finally:
    engine.dispose()

# Результаты нашей аналитической системы.

data, checks = load_analytics_data(
    path, start, end
)

daily = daily_metrics(days, data, checks)
indexed = daily.set_index("day")

assert len(source_rows) == 14
assert [row["day"] for row in source_rows] == days

print("НЕЗАВИСИМАЯ СВЕРКА С POSTGRESQL")
print(f"Период: {start} — {end}")

print("\nДНЕВНАЯ ВЫРУЧКА")
print(
    f"{'Дата':12}"
    f"{'PostgreSQL':>16}"
    f"{'Аналитика':>16}"
    f"{'Разница':>12}"
)

for row in source_rows:

    day = row["day"]
    actual = indexed.loc[day]

    revenue = float(row["revenue"])
    successful = row["successful_payments"]
    failed = row["failed_payments"]
    total = row["total_payments"]

    average = revenue / successful
    failed_rate = failed / total * 100

    difference = actual["revenue"] - revenue

    print(
        f"{day.isoformat():12}"
        f"{revenue:16.2f}"
        f"{actual['revenue']:16.2f}"
        f"{difference:12.2f}"
    )

    assert actual["payment_quality_ok"]

    assert isclose(
        actual["revenue"], revenue,
        rel_tol=0, abs_tol=0.01,
    )

    assert actual["successful_payments"] == successful
    assert actual["failed_payments"] == failed
    assert actual["total_payments"] == total

    assert isclose(
        actual["average_payment"], average,
        rel_tol=0, abs_tol=0.000001,
    )

    assert isclose(
        actual["failed_payment_rate"], failed_rate,
        rel_tol=0, abs_tol=0.000001,
    )

print("\nOK: все дневные метрики совпадают")


# Независимые недельные расчёты.

def source_week(rows):

    revenue = float(
        sum(row["revenue"] for row in rows)
    )

    successful = sum(
        row["successful_payments"] for row in rows
    )

    failed = sum(
        row["failed_payments"] for row in rows
    )

    total = sum(
        row["total_payments"] for row in rows
    )

    return {
        "revenue": revenue,
        "successful_payments": successful,
        "average_payment": revenue / successful,
        "failed_payment_rate": failed / total * 100,
    }


source_previous = source_week(source_rows[:7])
source_current = source_week(source_rows[7:])

previous = weekly_metrics(
    daily,
    days[0],
    days[6],
)

current = weekly_metrics(
    daily,
    days[7],
    days[13],
)

print("\nНЕДЕЛЬНАЯ СВЕРКА")

for name, source, calculated in [
    ("Предыдущая неделя", source_previous, previous),
    ("Текущая неделя", source_current, current),
]:

    print(f"\n{name}")

    for metric, value in source.items():

        difference = calculated[metric] - value

        print(
            f"{metric}: "
            f"PostgreSQL={value:.6f}; "
            f"аналитика={calculated[metric]:.6f}; "
            f"разница={difference:.6f}"
        )

        assert isclose(
            calculated[metric],
            value,
            rel_tol=0,
            abs_tol=0.01 if metric == "revenue"
            else 0.000001,
        )

print("\nOK: недельные метрики совпадают")


# Независимая проверка факторного анализа.

n0 = source_previous["successful_payments"]
n1 = source_current["successful_payments"]

p0 = source_previous["average_payment"]
p1 = source_current["average_payment"]

quantity_effect = (n1 - n0) * p0
price_effect = n1 * (p1 - p0)

total_change = (
    source_current["revenue"]
    - source_previous["revenue"]
)

factors = weekly_factor_analysis(
    daily, report_date
)

assert factors["status"] == "ok"

assert isclose(
    factors["quantity_effect"],
    quantity_effect,
    rel_tol=0,
    abs_tol=0.01,
)

assert isclose(
    factors["price_effect"],
    price_effect,
    rel_tol=0,
    abs_tol=0.01,
)

assert isclose(
    quantity_effect + price_effect,
    total_change,
    rel_tol=0,
    abs_tol=0.01,
)

print("\nФАКТОРНЫЙ АНАЛИЗ")
print(f"Фактор количества: {quantity_effect:.2f}")
print(f"Фактор среднего платежа: {price_effect:.2f}")
print(f"Изменение выручки: {total_change:.2f}")

print("\nOK: факторный анализ совпадает")

print(
    "\nВСЕ РЕЗУЛЬТАТЫ СВЕРЕНЫ "
    "С ИСХОДНЫМИ ДАННЫМИ POSTGRESQL"
)
