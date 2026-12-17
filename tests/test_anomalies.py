"""Тесты обнаружения бизнес-аномалий."""

from datetime import date, timedelta

import pandas as pd
import pytest

from prime.anomalies import (
    AnomalyConfig,
    detect_anomalies,
)


REPORT_DATE = date(2026, 6, 10)
TARGET = REPORT_DATE - timedelta(days=1)


def make_daily():
    """Создаёт 28 исторических дней и один текущий."""

    return pd.DataFrame([
        {
            "day": TARGET - timedelta(days=28 - i),
            "revenue": 2_000_000.0,
            "cancellations": 250,
            "average_payment": 325.0,
            "payment_quality_ok": True,
        }
        for i in range(29)
    ])


def results_by_rule(daily, config=None):
    """Возвращает результаты по названиям правил."""

    return {
        result.rule: result
        for result in detect_anomalies(
            daily, REPORT_DATE, config
        )
    }


def test_normal_day():
    daily = make_daily()

    results = results_by_rule(daily)

    assert len(results) == 3

    assert all(
        result.status == "normal"
        for result in results.values()
    )


def test_revenue_drop():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 1_800_000.0

    result = results_by_rule(daily)["revenue_drop"]

    assert result.status == "anomaly"
    assert result.change_pct == pytest.approx(-10)
    assert result.lower_bound == pytest.approx(1_900_000)


def test_revenue_growth_is_normal():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 2_400_000.0

    result = results_by_rule(daily)["revenue_drop"]

    assert result.status == "normal"


def test_cancellations_spike():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "cancellations"
    ] = 13_967

    result = results_by_rule(daily)["cancellations_spike"]

    assert result.status == "anomaly"
    assert result.upper_bound == pytest.approx(300)
    assert result.change_pct == pytest.approx(5486.8)


@pytest.mark.parametrize("actual", [275.0, 375.0])
def test_average_payment_shift(actual):
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "average_payment"
    ] = actual

    result = results_by_rule(daily)["average_payment_shift"]

    assert result.status == "anomaly"


def test_bad_payment_quality():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "payment_quality_ok"
    ] = False

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 0.0

    results = results_by_rule(daily)

    assert results["revenue_drop"].status == "unavailable"

    assert (
        results["average_payment_shift"].status
        == "unavailable"
    )

    assert (
        results["cancellations_spike"].status
        == "normal"
    )


def test_missing_metric():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = float("nan")

    result = results_by_rule(daily)["revenue_drop"]

    assert result.status == "unavailable"


def test_insufficient_history():
    daily = make_daily().tail(10)

    results = results_by_rule(daily)

    assert all(
        result.status == "unavailable"
        for result in results.values()
    )


def test_bad_history_excluded():
    daily = make_daily()

    daily.loc[0:7, "payment_quality_ok"] = False

    result = results_by_rule(daily)["revenue_drop"]

    assert result.history_count == 20
    assert result.status == "unavailable"


def test_missing_target_day():
    daily = make_daily()

    daily = daily[daily["day"] != TARGET]

    results = results_by_rule(daily)

    assert all(
        result.status == "unavailable"
        for result in results.values()
    )


def test_no_future_information():
    daily = make_daily()

    original = results_by_rule(daily)

    future = pd.DataFrame([{
        "day": REPORT_DATE,
        "revenue": 100_000_000.0,
        "cancellations": 100_000,
        "average_payment": 1000.0,
        "payment_quality_ok": True,
    }])

    extended = pd.concat(
        [daily, future], ignore_index=True
    )

    assert results_by_rule(extended) == original


def test_threshold_boundary():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 1_900_000.0

    result = results_by_rule(daily)["revenue_drop"]

    assert result.status == "normal"


def test_custom_threshold():
    daily = make_daily()

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 1_800_000.0

    config = AnomalyConfig(
        revenue_drop_pct=0.15
    )

    result = results_by_rule(
        daily, config
    )["revenue_drop"]

    assert result.status == "normal"


def test_mad_threshold():
    daily = make_daily()

    daily.loc[0:13, "revenue"] = 1_900_000.0
    daily.loc[14:27, "revenue"] = 2_100_000.0

    daily.loc[
        daily["day"] == TARGET, "revenue"
    ] = 1_700_000.0

    result = results_by_rule(daily)["revenue_drop"]

    assert result.median == pytest.approx(2_000_000)
    assert result.mad == pytest.approx(100_000)
    assert result.lower_bound == pytest.approx(1_600_000)
    assert result.status == "normal"


def test_invalid_config():
    with pytest.raises(ValueError):
        AnomalyConfig(
            history_days=14,
            min_history_days=21,
        )

    with pytest.raises(ValueError):
        AnomalyConfig(mad_multiplier=-1)


def test_duplicate_history():
    daily = make_daily()

    daily = pd.concat(
        [daily, daily.iloc[[0]]],
        ignore_index=True,
    )

    with pytest.raises(ValueError):
        detect_anomalies(daily, REPORT_DATE)


def test_load_config_from_environment(monkeypatch):
    from prime.anomalies import load_anomaly_config

    monkeypatch.setenv("ANOMALY_HISTORY_DAYS", "35")
    monkeypatch.setenv("ANOMALY_MIN_HISTORY_DAYS", "28")
    monkeypatch.setenv("ANOMALY_MAD_MULTIPLIER", "5")
    monkeypatch.setenv("ANOMALY_REVENUE_DROP_PCT", "0.10")
    monkeypatch.setenv(
        "ANOMALY_CANCELLATIONS_SPIKE_PCT", "0.30"
    )
    monkeypatch.setenv(
        "ANOMALY_AVERAGE_PAYMENT_SHIFT_PCT", "0.05"
    )

    config = load_anomaly_config()

    assert config.history_days == 35
    assert config.min_history_days == 28
    assert config.mad_multiplier == 5
    assert config.revenue_drop_pct == pytest.approx(0.10)
    assert config.cancellations_spike_pct == pytest.approx(0.30)
    assert config.average_payment_shift_pct == pytest.approx(0.05)


def test_invalid_environment_config(monkeypatch):
    from prime.anomalies import load_anomaly_config

    monkeypatch.setenv("ANOMALY_MAD_MULTIPLIER", "-1")

    with pytest.raises(ValueError):
        load_anomaly_config()
