
"""Тесты формирования и хранения предупреждений."""

from datetime import date, timedelta

import sqlite3
import pytest

from prime.alerts import (
    AlertObservation,
    process_alerts,
    pending_notifications,
    mark_notification_sent,
    quality_observations,
    business_observations,
)

from prime.checks import CheckResult
from prime.anomalies import AnomalyResult


DAY = date(2026, 4, 14)
KEY = "quality:payments"


def observation(day, status, key=KEY):
    return AlertObservation(
        day=day,
        key=key,
        category="data_quality",
        status=status,
        message="Проверка качества платежей",
    )


def history(path):
    with sqlite3.connect(path) as conn:
        return conn.execute("""
            SELECT day, event_status
            FROM alert_history
            ORDER BY day
        """).fetchall()


def test_open_incident(tmp_path):
    path = tmp_path / "test.sqlite3"

    opened = process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    assert opened == [KEY]

    notifications = pending_notifications(
        path, DAY
    )

    assert len(notifications) == 1

    assert history(path) == [
        (DAY.isoformat(), "opened")
    ]


def test_normal_day(tmp_path):
    path = tmp_path / "test.sqlite3"

    opened = process_alerts(
        path, [observation(DAY, "normal")]
    )

    assert opened == []

    assert pending_notifications(path, DAY) == []


def test_same_day_repeated(tmp_path):
    path = tmp_path / "test.sqlite3"

    observations = [
        observation(DAY, "anomaly")
    ]

    process_alerts(path, observations)
    process_alerts(path, observations)

    assert len(
        pending_notifications(path, DAY)
    ) == 1

    assert len(history(path)) == 1


def test_ongoing_incident(tmp_path):
    path = tmp_path / "test.sqlite3"

    next_day = DAY + timedelta(days=1)

    process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    opened = process_alerts(
        path, [observation(next_day, "anomaly")]
    )

    assert opened == []

    assert len(
        pending_notifications(path, next_day)
    ) == 1

    assert history(path)[-1][1] == "ongoing"


def test_resolve_and_reopen(tmp_path):
    path = tmp_path / "test.sqlite3"

    statuses = [
        "anomaly",
        "normal",
        "anomaly",
    ]

    for i, status in enumerate(statuses):

        day = DAY + timedelta(days=i)

        process_alerts(
            path, [observation(day, status)]
        )

    assert [
        item[1] for item in history(path)
    ] == [
        "opened",
        "resolved",
        "opened",
    ]

    assert len(
        pending_notifications(path, day)
    ) == 2


def test_unavailable_does_not_close(tmp_path):
    path = tmp_path / "test.sqlite3"

    statuses = [
        "anomaly",
        "unavailable",
        "anomaly",
    ]

    for i, status in enumerate(statuses):

        day = DAY + timedelta(days=i)

        process_alerts(
            path, [observation(day, status)]
        )

    assert [
        item[1] for item in history(path)
    ] == [
        "opened",
        "unavailable",
        "ongoing",
    ]

    assert len(
        pending_notifications(path, day)
    ) == 1


def test_sent_notification(tmp_path):
    path = tmp_path / "test.sqlite3"

    process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    notification = pending_notifications(
        path, DAY
    )[0]

    mark_notification_sent(
        path, notification.id
    )

    assert pending_notifications(path, DAY) == []

    process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    assert pending_notifications(path, DAY) == []


def test_backfill_no_notifications(tmp_path):
    path = tmp_path / "test.sqlite3"

    process_alerts(
        path,
        [observation(DAY, "anomaly")],
        enqueue=False,
    )

    assert history(path)[0][1] == "opened"

    assert pending_notifications(path, DAY) == []


def test_out_of_order(tmp_path):
    path = tmp_path / "test.sqlite3"

    process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    earlier = DAY - timedelta(days=1)

    with pytest.raises(ValueError):

        process_alerts(
            path,
            [observation(earlier, "normal")],
        )


def test_quality_missing_day():
    checks = [
        CheckResult(
            DAY, "payments",
            "missing_day", "fail", 0
        ),
        CheckResult(
            DAY, "payments",
            "early_end", "not_evaluated", None
        ),
    ]

    results = quality_observations(
        checks, DAY + timedelta(days=1)
    )

    result = next(
        item for item in results
        if item.key == KEY
    )

    assert result.status == "anomaly"

    assert (
        "Ошибка качества данных"
        in result.message
    )


def test_quality_not_evaluated():
    checks = [
        CheckResult(
            DAY, "payments",
            "early_end", "not_evaluated", None
        )
    ]

    results = quality_observations(
        checks, DAY + timedelta(days=1)
    )

    result = next(
        item for item in results
        if item.key == KEY
    )

    assert result.status == "unavailable"



def test_regular_invalid_intervals():
    checks = [
        CheckResult(
            DAY, "service_usage",
            "missing_day", "pass", 15000
        ),
        CheckResult(
            DAY, "service_usage",
            "completeness", "pass", 15000
        ),
        CheckResult(
            DAY, "service_usage",
            "early_end", "pass", 23
        ),
        CheckResult(
            DAY, "service_usage",
            "historical_volume", "pass", 15000
        ),
        CheckResult(
            DAY, "service_usage",
            "invalid_intervals", "fail", 30
        ),
    ]

    results = quality_observations(
        checks, DAY + timedelta(days=1)
    )

    result = next(
        item for item in results
        if item.key == "quality:service_usage"
    )

    assert result.status == "normal"


def test_business_message():
    result = AnomalyResult(
        day=DAY,
        rule="revenue_drop",
        metric="revenue",
        status="anomaly",
        actual=900_000,
        median=2_000_000,
        change_pct=-55.0,
        recommendation="Проверить платежи",
    )

    alerts = business_observations([result])

    assert len(alerts) == 1
    assert alerts[0].category == "business"
    assert alerts[0].status == "anomaly"
    assert "-55.00%" in alerts[0].message


def test_pending_excludes_future(tmp_path):
    path = tmp_path / "test.sqlite3"

    process_alerts(
        path, [observation(DAY, "anomaly")]
    )

    assert pending_notifications(
        path, DAY - timedelta(days=1)
    ) == []


def make_payment_checks(
    completeness="pass",
    volume="pass",
    early_end="pass",
):
    """Сформировать результаты проверок платежей."""

    return [
        CheckResult(
            DAY, "payments",
            "missing_day", "pass", 100
        ),
        CheckResult(
            DAY, "payments",
            "early_end", early_end, 23
        ),
        CheckResult(
            DAY, "payments",
            "historical_volume", volume, 200
        ),
        CheckResult(
            DAY, "payments",
            "completeness", completeness, 100
        ),
        CheckResult(
            DAY, "payments",
            "invalid_amounts", "pass", 0
        ),
        CheckResult(
            DAY, "payments",
            "invalid_statuses", "pass", 0
        ),
        CheckResult(
            DAY, "payments",
            "orphan_payments", "pass", 0
        ),
    ]


def get_quality_observation(checks, key=KEY):
    """Получить наблюдение по выбранному источнику."""

    results = quality_observations(
        checks, DAY + timedelta(days=1)
    )

    return next(
        item for item in results
        if item.key == key
    )


def test_quality_completeness_pass():
    checks = make_payment_checks()

    result = get_quality_observation(checks)

    assert result.status == "normal"


def test_quality_completeness_fail():
    checks = make_payment_checks(
        completeness="fail",
        volume="fail",
    )

    result = get_quality_observation(checks)

    assert result.status == "anomaly"
    assert "Нарушение полноты данных" in result.message


@pytest.mark.parametrize(
    "diagnostics",
    [
        {"volume": "fail"},
        {"early_end": "fail"},
    ],
)
def test_diagnostic_failure_not_anomaly(diagnostics):
    """Один диагностический признак не открывает инцидент."""

    checks = make_payment_checks(
        completeness="not_evaluated",
        **diagnostics,
    )

    result = get_quality_observation(checks)

    assert result.status == "unavailable"


def test_subscription_availability_unknown():
    checks = [
        CheckResult(
            DAY, "subscription_events",
            "event_availability",
            "not_evaluated", None
        ),
    ]

    result = get_quality_observation(
        checks, "quality:subscription_events"
    )

    assert result.status == "unavailable"


def test_subscription_availability_zero():
    checks = [
        CheckResult(
            DAY, "subscription_events",
            "event_availability", "pass", 0
        ),
    ]

    result = get_quality_observation(
        checks, "quality:subscription_events"
    )

    assert result.status == "normal"


def test_missing_subscription_availability():
    """Отсутствие проверки не означает норму."""

    result = get_quality_observation(
        [], "quality:subscription_events"
    )

    assert result.status == "unavailable"
