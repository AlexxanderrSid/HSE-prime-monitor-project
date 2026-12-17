"""Тесты факторного анализа."""

from datetime import date, timedelta
from math import isclose

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd

from prime.factors import (
    decompose_revenue,
    weekly_factor_analysis,
    plot_waterfall,
)


def make_period(revenue, payments, quality=True):
    return {
        "revenue": revenue,
        "successful_payments": payments,
        "payment_quality_ok": quality,
    }


def test_decomposition():
    previous = make_period(30000, 100)
    current = make_period(38400, 120)

    result = decompose_revenue(previous, current)

    assert result["status"] == "ok"
    assert result["quantity_effect"] == 6000
    assert result["price_effect"] == 2400
    assert result["total_change"] == 8400


def test_historical_values():
    previous = make_period(13810010, 42490)
    current = make_period(13993800, 43000)

    result = decompose_revenue(previous, current)

    assert isclose(
        result["quantity_effect"],
        165759.122146,
        abs_tol=0.01,
    )

    assert isclose(
        result["price_effect"],
        18030.877854,
        abs_tol=0.01,
    )

    assert result["total_change"] == 183790


def test_revenue_decrease():
    previous = make_period(30000, 100)
    current = make_period(22400, 80)

    result = decompose_revenue(previous, current)

    assert result["quantity_effect"] == -6000
    assert result["price_effect"] == -1600
    assert result["total_change"] == -7600


def test_no_change():
    previous = make_period(30000, 100)
    current = make_period(30000, 100)

    result = decompose_revenue(previous, current)

    assert result["quantity_effect"] == 0
    assert result["price_effect"] == 0
    assert result["total_change"] == 0


def test_bad_quality():
    previous = make_period(30000, 100)
    current = make_period(15000, 50, quality=False)

    result = decompose_revenue(previous, current)

    assert result["status"] == "unavailable"


def test_zero_payments():
    previous = make_period(0, 0)
    current = make_period(30000, 100)

    result = decompose_revenue(previous, current)

    assert result["status"] == "unavailable"


def test_missing_values():
    previous = make_period(None, None)
    current = make_period(30000, 100)

    result = decompose_revenue(previous, current)

    assert result["status"] == "unavailable"


def test_weekly_factor_analysis():
    report_date = date(2026, 6, 10)
    rows = []

    for i in range(15):
        day = report_date - timedelta(days=14 - i)

        payments = 100 if i < 7 else 120
        average = 300 if i < 7 else 320

        # Данные даты отчёта не должны учитываться
        if i == 14:
            payments = 99999

        rows.append({
            "day": day,
            "revenue_kopecks": payments * average * 100,
            "successful_payments": payments,
            "failed_payments": 0,
            "total_payments": payments,
            "payment_quality_ok": True,
            "new_subscriptions": 10,
            "cancellations": 5,
            "active_subscriptions": 1000,
        })

    result = weekly_factor_analysis(
        pd.DataFrame(rows), report_date
    )

    assert result["previous_payments"] == 700
    assert result["current_payments"] == 840
    assert result["quantity_effect"] == 42000
    assert result["price_effect"] == 16800
    assert result["total_change"] == 58800


def test_waterfall():
    result = decompose_revenue(
        make_period(30000, 100),
        make_period(38400, 120),
    )

    fig = plot_waterfall(result)

    assert len(fig.axes) == 1
    assert len(fig.axes[0].patches) == 4

    plt.close(fig)
