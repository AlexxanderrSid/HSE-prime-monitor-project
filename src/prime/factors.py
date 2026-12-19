
"""Факторный анализ изменения выручки ПРАЙМ."""

from datetime import date, timedelta
from math import isclose

import pandas as pd

from prime.metrics import weekly_metrics


def decompose_revenue(previous: dict, current: dict) -> dict:
    """Разложить изменение выручки методом цепных подстановок."""

    fields = ("revenue", "successful_payments")

    for period in (previous, current):
        if not period.get("payment_quality_ok", False):
            return {
                "status": "unavailable",
                "reason": "Недостоверные данные платежей",
            }

        if any(pd.isna(period.get(field)) for field in fields):
            return {
                "status": "unavailable",
                "reason": "Отсутствуют необходимые метрики",
            }

    r0 = previous["revenue"]
    r1 = current["revenue"]

    n0 = previous["successful_payments"]
    n1 = current["successful_payments"]

    if n0 <= 0 or n1 <= 0:
        return {
            "status": "unavailable",
            "reason": "Невозможно рассчитать средний платёж",
        }

    # Средний платёж без предварительного округления
    p0 = r0 / n0
    p1 = r1 / n1

    # Первая подстановка: количество платежей
    quantity_effect = (n1 - n0) * p0

    # Вторая подстановка: средний платёж
    price_effect = n1 * (p1 - p0)

    total_change = r1 - r0

    # Проверка балансового равенства
    if not isclose(
        quantity_effect + price_effect,
        total_change,
        rel_tol=0,
        abs_tol=0.01,
    ):
        raise ValueError("Не сходится факторное разложение")

    return {
        "status": "ok",
        "previous_revenue": r0,
        "current_revenue": r1,
        "previous_payments": n0,
        "current_payments": n1,
        "previous_average_payment": p0,
        "current_average_payment": p1,
        "quantity_effect": quantity_effect,
        "price_effect": price_effect,
        "total_change": total_change,
    }


def weekly_factor_analysis(
    daily: pd.DataFrame,
    report_date: date,
) -> dict:
    """Сравнить две последовательные недели."""

    previous_start = report_date - timedelta(days=14)
    previous_end = report_date - timedelta(days=8)

    current_start = report_date - timedelta(days=7)
    current_end = report_date - timedelta(days=1)

    previous = weekly_metrics(
        daily, previous_start, previous_end
    )

    current = weekly_metrics(
        daily, current_start, current_end
    )

    result = decompose_revenue(previous, current)

    return {
        "report_date": report_date,
        "previous_start": previous_start,
        "previous_end": previous_end,
        "current_start": current_start,
        "current_end": current_end,
        **result,
    }


def plot_waterfall(result: dict):
    """Построить каскадную диаграмму изменения выручки."""

    if result["status"] != "ok":
        raise ValueError(
            "Факторный анализ недоступен: " + result["reason"]
        )

    r0 = result["previous_revenue"]
    r1 = result["current_revenue"]

    quantity = result["quantity_effect"]
    price = result["price_effect"]

    intermediate = r0 + quantity

    labels = [
        "Предыдущая\nнеделя",
        "Количество\nплатежей",
        "Средний\nплатёж",
        "Последняя\nнеделя",
    ]

    values = [r0, quantity, price, r1]

    bottoms = [
        0,
        min(r0, intermediate),
        min(intermediate, r1),
        0,
    ]

    heights = [
        r0,
        abs(quantity),
        abs(price),
        r1,
    ]

    colors = [
        "#64748b",
        "#2e8b57" if quantity >= 0 else "#c0504d",
        "#2e8b57" if price >= 0 else "#c0504d",
        "#64748b",
    ]

    # При обычном запуске на сервере каскад рисуется в HTML.
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 5))

    ax.bar(
        range(4),
        heights,
        bottom=bottoms,
        color=colors,
        width=0.6,
    )

    levels = [r0, intermediate, r1]

    for i, level in enumerate(levels):
        ax.plot(
            [i + 0.3, i + 0.7],
            [level, level],
            color="gray",
            linestyle="--",
        )

    for i, value in enumerate(values):
        label = (
            f"{value:+,.0f}" if i in (1, 2)
            else f"{value:,.0f}"
        )

        ax.annotate(
            label.replace(",", " "),
            (i, bottoms[i] + heights[i]),
            xytext=(0, 5),
            textcoords="offset points",
            ha="center",
        )

    ax.set_xticks(range(4), labels)
    ax.set_ylabel("Выручка, руб.")
    ax.set_title("Факторный анализ изменения выручки")
    ax.set_ylim(bottom=0)
    ax.margins(y=0.15)
    ax.ticklabel_format(style="plain", axis="y")
    ax.grid(axis="y", alpha=0.2)

    fig.tight_layout()

    return fig
