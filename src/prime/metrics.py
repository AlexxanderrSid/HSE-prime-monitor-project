"""Метрики подписки ПРАЙМ.

Пока всё на чистом Python: pandas начинается с темы 03. Функции здесь
принимают список словарей — ровно то, что отдаёт база через fetchall()
и что приходит из внешнего API.
"""

from datetime import date, timedelta
import pandas as pd

def revenue(payments: list[dict]) -> float:
    """Выручка: сумма списаний."""
    return sum(p["amount"] for p in payments)


def payment_metrics(payments: dict) -> dict:
    """Рассчитать метрики платежей за день или период."""
    revenue_rub = payments["revenue_kopecks"] / 100
    successful = payments["successful_payments"]
    failed = payments["failed_payments"]
    total = payments["row_count"]

    return {
        "revenue": revenue_rub,
        "successful_payments": successful,
        "average_payment": revenue_rub / successful if successful else None,
        "failed_payment_rate": failed / total * 100 if total else None,
    }


def subscription_metrics(
    events: list[dict],
    active_subscriptions: int | None,
) -> dict:
    """Рассчитать метрики подписок за день или период."""
    return {
        "new_subscriptions": sum(
            row["new_subscriptions"] for row in events
        ),
        "cancellations": sum(
            row["cancellations"] for row in events
        ),
        "active_subscriptions": active_subscriptions,
    }


def daily_metrics(days: list, data: dict, checks: list) -> pd.DataFrame:
    """Сформировать таблицу дневных бизнес-метрик."""

    payments = {
        row["day"]: row for row in data["payments"]
    }

    active = {
        row["day"]: row["active_subscriptions"]
        for row in data["active_subscriptions"]
    }

    required_checks = {
        "missing_day",
        "completeness",
        "invalid_amounts",
        "invalid_statuses",
        "orphan_payments",
    }

    bad_payment_days = {
        check.day for check in checks
        if check.source == "payments"
        and check.check in required_checks
        and check.status != "pass"
    }

    available_event_days = {
        check.day for check in checks
        if check.source == "subscription_events"
        and check.check == "event_availability"
        and check.status == "pass"
    }

    rows = []
    revenue_kopecks = []

    for day in days:
        events = [
            row for row in data["subscription_events"]
            if row["day"] == day
        ]

        payment_row = payments.get(day)

        passed_checks = {
            check.check for check in checks
            if check.day == day
            and check.source == "payments"
            and check.status == "pass"
        }

        payment_quality_ok = (
            payment_row is not None
            and day not in bad_payment_days
            and required_checks.issubset(passed_checks)
        )

        if payment_quality_ok:
            pay = payment_metrics(payment_row)
        else:
            pay = {
                "revenue": None,
                "successful_payments": None,
                "average_payment": None,
                "failed_payment_rate": None,
            }

        if day in available_event_days and events:
            subs = subscription_metrics(events, active.get(day))
        else:
            subs = {
                "new_subscriptions": None,
                "cancellations": None,
                "active_subscriptions": active.get(day),
            }

        revenue_kopecks.append(
            payment_row["revenue_kopecks"]
            if payment_quality_ok else None
        )

        rows.append({
            "day": day,
            **pay,
            **subs,
            "failed_payments": (
                payment_row["failed_payments"]
                if payment_quality_ok else None
            ),
            "total_payments": (
                payment_row["row_count"]
                if payment_quality_ok else None
            ),
            "payment_quality_ok": payment_quality_ok,
        })

    result = pd.DataFrame(rows)

    result["revenue_kopecks"] = pd.array(
        revenue_kopecks, dtype="Int64"
    )

    return result



def weekly_metrics(
    daily: pd.DataFrame,
    start: date,
    end: date,
) -> dict:
    """Рассчитать бизнес-метрики за семь календарных дней."""

    if (end - start).days != 6:
        raise ValueError("Период должен составлять 7 дней")

    expected_days = [
        start + timedelta(days=i) for i in range(7)
    ]

    week = daily.loc[
        daily["day"].between(start, end)
    ].sort_values("day")

    if week["day"].tolist() != expected_days:
        raise ValueError(
            "В таблице отсутствуют дни недели или есть дубликаты"
        )

    payment_columns = [
        "revenue_kopecks",
        "successful_payments",
        "failed_payments",
        "total_payments",
    ]

    payment_quality_ok = (
        week["payment_quality_ok"].eq(True).fillna(False).all()
        and week[payment_columns].notna().all().all()
    )

    if payment_quality_ok:
        payments = {
            "revenue_kopecks": int(
                week["revenue_kopecks"].sum()
            ),
            "successful_payments": int(
                week["successful_payments"].sum()
            ),
            "failed_payments": int(
                week["failed_payments"].sum()
            ),
            "row_count": int(
                week["total_payments"].sum()
            ),
        }

        pay = payment_metrics(payments)

    else:
        pay = {
            "revenue": None,
            "successful_payments": None,
            "average_payment": None,
            "failed_payment_rate": None,
        }

    new_subscriptions = week["new_subscriptions"].sum(
        min_count=7
    )

    cancellations = week["cancellations"].sum(
        min_count=7
    )

    active_subscriptions = week.iloc[-1]["active_subscriptions"]

    return {
        "start": start,
        "end": end,
        **pay,
        "new_subscriptions": (
            int(new_subscriptions)
            if pd.notna(new_subscriptions) else None
        ),
        "cancellations": (
            int(cancellations)
            if pd.notna(cancellations) else None
        ),
        "active_subscriptions": (
            int(active_subscriptions)
            if pd.notna(active_subscriptions) else None
        ),
        "payment_quality_ok": bool(payment_quality_ok),
    }


METRIC_NAMES = (
    "revenue",
    "successful_payments",
    "average_payment",
    "failed_payment_rate",
    "new_subscriptions",
    "cancellations",
    "active_subscriptions",
)


def compare_metrics(
    previous: dict,
    current: dict,
) -> pd.DataFrame:
    """Сравнить бизнес-метрики двух периодов."""

    rows = []

    for metric in METRIC_NAMES:
        old = previous.get(metric)
        new = current.get(metric)

        if pd.isna(old) or pd.isna(new):
            absolute_change = None
            relative_change = None
        else:
            absolute_change = new - old

            relative_change = (
                absolute_change / old * 100
                if old != 0 else None
            )

        rows.append({
            "metric": metric,
            "previous": old,
            "current": new,
            "absolute_change": absolute_change,
            "relative_change_pct": relative_change,
        })

    return pd.DataFrame(rows)


def compare_periods(
    daily: pd.DataFrame,
    report_date: date,
) -> dict:
    """Сравнить два дня и две недели на дату отчёта."""

    yesterday = report_date - timedelta(days=1)
    day_before = report_date - timedelta(days=2)

    current_start = report_date - timedelta(days=7)
    previous_start = report_date - timedelta(days=14)
    previous_end = report_date - timedelta(days=8)

    current_week = weekly_metrics(
        daily, current_start, yesterday
    )

    previous_week = weekly_metrics(
        daily, previous_start, previous_end
    )

    current_day = daily.loc[
        daily["day"] == yesterday
    ]

    previous_day = daily.loc[
        daily["day"] == day_before
    ]

    if len(current_day) != 1 or len(previous_day) != 1:
        raise ValueError(
            "Для сравнения необходимы данные двух дней"
        )

    return {
        "report_date": report_date,
        "daily_comparison": compare_metrics(
            previous_day.iloc[0].to_dict(),
            current_day.iloc[0].to_dict(),
        ),
        "weekly_comparison": compare_metrics(
            previous_week,
            current_week,
        ),
    }
