"""Проверки расчёта бизнес-метрик."""

from datetime import date, timedelta

import pandas as pd

from prime.checks import run_checks
from prime.metrics import (
    payment_metrics,
    daily_metrics,
    weekly_metrics,
    compare_metrics,
    compare_periods,
)


def test_daily_metrics():
    """Проверить обычный день и дни с нарушениями качества."""

    day1 = date(2026, 3, 1)
    day2 = date(2026, 3, 2)
    day3 = date(2026, 3, 3)

    days = [day1, day2, day3]

    data = {
        "payments": [
            {
                "day": day1,
                "row_count": 105,
                "successful_payments": 100,
                "failed_payments": 5,
                "revenue_kopecks": 3000000,
                "last_hour": 23,
                "invalid_amounts": 0,
                "invalid_statuses": 0,
                "orphan_payments": 0,
            },
            {
                "day": day3,
                "row_count": 50,
                "successful_payments": 50,
                "failed_payments": 0,
                "revenue_kopecks": 1500000,
                "last_hour": 12,
                "invalid_amounts": 0,
                "invalid_statuses": 0,
                "orphan_payments": 0,
            },
        ],
        "subscription_events": [
            {
                "day": day1,
                "channel": "organic",
                "new_subscriptions": 120,
                "cancellations": 30,
            },
            {
                "day": day1,
                "channel": "без канала",
                "new_subscriptions": 10,
                "cancellations": 5,
            },
        ],
        "active_subscriptions": [
            {"day": day1, "active_subscriptions": 15000},
            {"day": day2, "active_subscriptions": 15000},
            {"day": day3, "active_subscriptions": 15000},
        ],
        "transactions": [],
        "service_usage": [],
    }

    checks = run_checks(days, data, min_last_hour=22)

    result = daily_metrics(days, data, checks)
    result = result.set_index("day")

    # Обычный день
    assert result.loc[day1, "revenue"] == 30000
    assert result.loc[day1, "successful_payments"] == 100
    assert result.loc[day1, "average_payment"] == 300

    assert abs(
        result.loc[day1, "failed_payment_rate"] - 5 / 105 * 100
    ) < 0.000001

    # Проверка хранения выручки в целых копейках
    assert result.loc[day1, "revenue_kopecks"] == 3000000
    assert str(result["revenue_kopecks"].dtype) == "Int64"

    # Метрики подписок
    assert result.loc[day1, "new_subscriptions"] == 130
    assert result.loc[day1, "cancellations"] == 35
    assert result.loc[day1, "active_subscriptions"] == 15000

    # День без платежей
    assert pd.isna(result.loc[day2, "revenue"])
    assert pd.isna(result.loc[day2, "revenue_kopecks"])
    assert not result.loc[day2, "payment_quality_ok"]

    # День с неполными данными платежей
    assert pd.isna(result.loc[day3, "revenue"])
    assert pd.isna(result.loc[day3, "revenue_kopecks"])
    assert not result.loc[day3, "payment_quality_ok"]

    print(result.to_string())
    print("\nOK: все проверки пройдены")


def test_weekly_metrics():
    """Проверить недельные метрики и неполную неделю."""

    start = date(2026, 3, 1)
    end = date(2026, 3, 7)

    rows = []

    for i in range(7):
        successful = 200 if i == 1 else 100
        revenue = 80000 if i == 1 else 30000
        failed = 10 if i == 1 else 5

        rows.append({
            "day": start + timedelta(days=i),
            "revenue": revenue,
            "revenue_kopecks": revenue * 100,
            "successful_payments": successful,
            "average_payment": revenue / successful,
            "failed_payments": failed,
            "total_payments": successful + failed,
            "new_subscriptions": 120,
            "cancellations": 20,
            "active_subscriptions": 15000 + i * 100,
            "payment_quality_ok": True,
        })

    daily = pd.DataFrame(rows)
    daily["revenue_kopecks"] = daily["revenue_kopecks"].astype("Int64")

    # Полная неделя
    result = weekly_metrics(daily, start, end)

    assert result["revenue"] == 260000
    assert result["successful_payments"] == 800
    assert result["average_payment"] == 325

    assert abs(
        result["failed_payment_rate"] - 40 / 840 * 100
    ) < 0.000001

    assert result["new_subscriptions"] == 840
    assert result["cancellations"] == 140
    assert result["active_subscriptions"] == 15600
    assert result["payment_quality_ok"]

    print("\nМетрики полной недели:")
    print(result)

    # Неделя с нарушением качества платежей
    incomplete = daily.copy()
    incomplete.loc[3, "payment_quality_ok"] = False
    incomplete.loc[3, "revenue"] = float("nan")
    incomplete.loc[3, "revenue_kopecks"] = pd.NA

    result = weekly_metrics(incomplete, start, end)

    assert result["revenue"] is None
    assert result["successful_payments"] is None
    assert result["average_payment"] is None
    assert result["failed_payment_rate"] is None
    assert not result["payment_quality_ok"]

    # Метрики подписок не зависят от загрузки платежей
    assert result["new_subscriptions"] == 840
    assert result["cancellations"] == 140
    assert result["active_subscriptions"] == 15600

    print("\nМетрики недели с нарушением качества:")
    print(result)

    print("\nOK: недельные проверки пройдены")


def test_compare_periods():
    """Проверить сравнение дней и недель без будущих данных."""

    start = date(2026, 3, 1)
    report_date = date(2026, 3, 15)

    rows = []

    for i in range(15):
        if i < 7:
            revenue = 30000
        elif i < 14:
            revenue = 35000
        else:
            revenue = 999999

        rows.append({
            "day": start + timedelta(days=i),
            "revenue": revenue,
            "revenue_kopecks": revenue * 100,
            "successful_payments": 100,
            "average_payment": revenue / 100,
            "failed_payment_rate": 5 / 105 * 100,
            "failed_payments": 5,
            "total_payments": 105,
            "new_subscriptions": 120,
            "cancellations": 20,
            "active_subscriptions": 15000 + i * 100,
            "payment_quality_ok": True,
        })

    daily = pd.DataFrame(rows)
    daily["revenue_kopecks"] = daily["revenue_kopecks"].astype("Int64")

    result = compare_periods(daily, report_date)

    weekly = result["weekly_comparison"].set_index("metric")
    daily_comparison = result["daily_comparison"].set_index("metric")

    # Сравнение двух недель
    assert weekly.loc["revenue", "previous"] == 210000
    assert weekly.loc["revenue", "current"] == 245000
    assert weekly.loc["revenue", "absolute_change"] == 35000

    assert abs(
        weekly.loc["revenue", "relative_change_pct"]
        - 35000 / 210000 * 100
    ) < 0.000001

    # Сравнение двух предыдущих дней
    assert daily_comparison.loc["revenue", "previous"] == 35000
    assert daily_comparison.loc["revenue", "current"] == 35000
    assert daily_comparison.loc["revenue", "absolute_change"] == 0

    # Нулевая база сравнения
    zero = compare_metrics(
        {"revenue": 0},
        {"revenue": 100},
    ).set_index("metric")

    assert zero.loc["revenue", "absolute_change"] == 100
    assert pd.isna(
        zero.loc["revenue", "relative_change_pct"]
    )

    # Отсутствующие данные
    missing = compare_metrics(
        {"revenue": None},
        {"revenue": 100},
    ).set_index("metric")

    assert pd.isna(
        missing.loc["revenue", "absolute_change"]
    )
    assert pd.isna(
        missing.loc["revenue", "relative_change_pct"]
    )

    print("\nСравнение недель:")
    print(weekly.to_string())

    print("\nСравнение дней:")
    print(daily_comparison.to_string())

    print("\nOK: проверки сравнения периодов пройдены")



def test_zero_payments():
    """Проверить расчёты при нулевых знаменателях."""

    # Все платежи неуспешные
    result = payment_metrics({
        "revenue_kopecks": 0,
        "successful_payments": 0,
        "failed_payments": 10,
        "row_count": 10,
    })

    assert result["revenue"] == 0
    assert result["successful_payments"] == 0
    assert result["average_payment"] is None
    assert result["failed_payment_rate"] == 100

    # Платежей нет
    result = payment_metrics({
        "revenue_kopecks": 0,
        "successful_payments": 0,
        "failed_payments": 0,
        "row_count": 0,
    })

    assert result["revenue"] == 0
    assert result["average_payment"] is None
    assert result["failed_payment_rate"] is None

    print("\nOK: нулевые знаменатели обработаны корректно")


def test_weekly_edge_cases():
    """Проверить денежную точность и календарь недели."""

    start = date(2026, 3, 1)
    end = date(2026, 3, 7)

    rows = []

    for i in range(7):
        rows.append({
            "day": start + timedelta(days=i),
            "revenue": 300.01,
            "revenue_kopecks": 30001,
            "successful_payments": 1,
            "failed_payments": 0,
            "total_payments": 1,
            "new_subscriptions": 0,
            "cancellations": 0,
            "active_subscriptions": 15000,
            "payment_quality_ok": True,
        })

    daily = pd.DataFrame(rows)
    daily["revenue_kopecks"] = (
        daily["revenue_kopecks"].astype("Int64")
    )

    # Точность денежных расчётов
    result = weekly_metrics(daily, start, end)

    assert result["revenue"] == 2100.07
    assert result["successful_payments"] == 7
    assert abs(result["average_payment"] - 300.01) < 0.000001

    # Пропущенный календарный день
    missing_day = daily.drop(index=3)

    try:
        weekly_metrics(missing_day, start, end)
    except ValueError:
        pass
    else:
        raise AssertionError(
            "Пропущенный день не был обнаружен"
        )

    # Дублирование календарного дня
    duplicate_day = pd.concat(
        [daily, daily.iloc[[0]]],
        ignore_index=True,
    )

    try:
        weekly_metrics(duplicate_day, start, end)
    except ValueError:
        pass
    else:
        raise AssertionError(
            "Дублирование дня не было обнаружено"
        )

    print("\nOK: точность денежных расчётов проверена")
    print("OK: пропуски и дубликаты дней обнаруживаются")


def test_missing_quality_check():
    """Проверить отсутствие обязательной проверки качества."""

    day = date(2026, 3, 1)

    data = {
        "payments": [
            {
                "day": day,
                "row_count": 100,
                "successful_payments": 100,
                "failed_payments": 0,
                "revenue_kopecks": 3000001,
                "last_hour": 23,
                "invalid_amounts": 0,
                "invalid_statuses": 0,
                "orphan_payments": 0,
            },
        ],
        "subscription_events": [],
        "active_subscriptions": [
            {
                "day": day,
                "active_subscriptions": 15000,
            },
        ],
        "transactions": [],
        "service_usage": [],
    }

    checks = run_checks([day], data, min_last_hour=22)

    # Сначала проверяем полный набор проверок
    result = daily_metrics([day], data, checks)

    assert result.loc[0, "payment_quality_ok"]
    assert result.loc[0, "revenue_kopecks"] == 3000001
    assert result.loc[0, "revenue"] == 30000.01

    # Искусственно удаляем одну обязательную проверку
    incomplete_checks = [
        check for check in checks
        if not (
            check.source == "payments"
            and check.check == "orphan_payments"
        )
    ]

    result = daily_metrics(
        [day], data, incomplete_checks
    )

    assert not result.loc[0, "payment_quality_ok"]
    assert pd.isna(result.loc[0, "revenue"])
    assert pd.isna(result.loc[0, "revenue_kopecks"])

    print("\nOK: отсутствие проверки качества обнаружено")


if __name__ == "__main__":
    test_daily_metrics()
    test_weekly_metrics()
    test_compare_periods()
    test_zero_payments()
    test_weekly_edge_cases()
    test_missing_quality_check()

    print("\nOK: все тесты бизнес-метрик пройдены")
