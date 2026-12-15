"""Проверки определения канала массовых отмен подписок."""

from datetime import date, timedelta

import pandas as pd

from prime.anomalies import (
    AnomalyConfig,
    cancellation_channel_details,
    detect_anomalies,
)


TARGET = date(2026, 8, 22)

CONFIG = AnomalyConfig(
    history_days=3,
    min_history_days=3,
)


def make_data(channel="partner_telecom"):
    """Создаёт историю и день резкого роста отмен."""

    days = [
        TARGET - timedelta(days=i)
        for i in range(3, -1, -1)
    ]

    daily = pd.DataFrame({
        "day": days,
        "cancellations": [12, 12, 12, 90],
        "revenue": [10000.0] * 4,
        "average_payment": [325.0] * 4,
        "payment_quality_ok": [True] * 4,
    })

    events = []

    for day in days:

        events.append({
            "day": day,
            "channel": "organic",
            "cancellations": 10,
        })

        events.append({
            "day": day,
            "channel": channel,
            "cancellations": 80 if day == TARGET else 2,
        })

    return daily, events


def test_main_cancellation_channel():
    """Определяет канал с наибольшим приростом отмен."""

    daily, events = make_data()

    result = cancellation_channel_details(
        daily, events, TARGET, CONFIG
    )

    assert "partner_telecom" in result
    assert "Количество отмен: 80." in result
    assert "Историческая медиана: 2.0." in result
    assert "Прирост отмен: +78.0." in result
    assert "88.9%" in result


def test_missing_channel():
    """Не исключает подписки без канала привлечения."""

    daily, events = make_data(channel=None)

    result = cancellation_channel_details(
        daily, events, TARGET, CONFIG
    )

    assert "без канала" in result
    assert "88.9%" in result


def test_channel_totals_mismatch():
    """Не публикует детализацию при расхождении итогов."""

    daily, events = make_data()

    events[-1]["cancellations"] = 70

    result = cancellation_channel_details(
        daily, events, TARGET, CONFIG
    )

    assert result == ""


def test_channel_in_anomaly_recommendation():
    """Добавляет найденный канал в бизнес-предупреждение."""

    daily, events = make_data()

    results = detect_anomalies(
        daily,
        TARGET + timedelta(days=1),
        CONFIG,
        subscription_events=events,
    )

    result = next(
        item for item in results
        if item.rule == "cancellations_spike"
    )

    assert result.status == "anomaly"
    assert "partner_telecom" in result.recommendation
