"""Обнаружение аномалий бизнес-метрик."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
import logging
import math

import pandas as pd

import os

from prime.config import load_environment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnomalyConfig:
    """Настройки обнаружения аномалий."""

    history_days: int = 28
    min_history_days: int = 21
    mad_multiplier: float = 4.0
    revenue_drop_pct: float = 0.05
    cancellations_spike_pct: float = 0.20
    average_payment_shift_pct: float = 0.03

    def __post_init__(self):
        if not 1 <= self.min_history_days <= self.history_days:
            raise ValueError("Некорректная длина истории")

        thresholds = (
            self.mad_multiplier,
            self.revenue_drop_pct,
            self.cancellations_spike_pct,
            self.average_payment_shift_pct,
        )

        if any(
            not math.isfinite(value) or value <= 0
            for value in thresholds
        ):
            raise ValueError("Пороги должны быть положительными")


@dataclass(frozen=True)
class AnomalyRule:
    """Описание отдельного правила."""

    name: str
    metric: str
    direction: str
    min_change: float
    recommendation: str


@dataclass(frozen=True)
class AnomalyResult:
    """Результат проверки одной бизнес-метрики."""

    day: date
    rule: str
    metric: str
    status: str
    actual: float | None = None
    median: float | None = None
    mad: float | None = None
    lower_bound: float | None = None
    upper_bound: float | None = None
    change_pct: float | None = None
    history_count: int = 0
    reason: str = ""
    recommendation: str = ""


def get_rules(config: AnomalyConfig) -> list[AnomalyRule]:
    """Формирует список правил из настроек."""

    return [
        AnomalyRule(
            name="revenue_drop",
            metric="revenue",
            direction="down",
            min_change=config.revenue_drop_pct,
            recommendation=(
                "Проверить количество успешных платежей "
                "и средний платёж."
            ),
        ),
        AnomalyRule(
            name="cancellations_spike",
            metric="cancellations",
            direction="up",
            min_change=config.cancellations_spike_pct,
            recommendation=(
                "Проверить завершения подписок "
                "в разрезе каналов подключения."
            ),
        ),
        AnomalyRule(
            name="average_payment_shift",
            metric="average_payment",
            direction="both",
            min_change=config.average_payment_shift_pct,
            recommendation=(
                "Проверить изменения тарифов "
                "и структуры платежей."
            ),
        ),
    ]


def evaluate_rule(
    daily: pd.DataFrame,
    target: date,
    rule: AnomalyRule,
    config: AnomalyConfig,
) -> AnomalyResult:
    """Проверяет одну метрику за завершённый день."""

    base = {
        "day": target,
        "rule": rule.name,
        "metric": rule.metric,
        "recommendation": rule.recommendation,
    }

    current = daily[daily["day"] == target]

    if len(current) != 1:
        return AnomalyResult(
            **base,
            status="unavailable",
            reason="Нет единственного наблюдения за день",
        )

    actual = current.iloc[0][rule.metric]

    if rule.metric in ("revenue", "average_payment"):
        quality = current.iloc[0]["payment_quality_ok"]

        if pd.isna(quality) or not bool(quality):
            return AnomalyResult(
                **base,
                status="unavailable",
                reason="Не пройдены проверки качества платежей",
            )

    if pd.isna(actual) or not math.isfinite(float(actual)):
        return AnomalyResult(
            **base,
            status="unavailable",
            reason="Метрика недоступна",
        )

    actual = float(actual)

    start = target - timedelta(days=config.history_days)

    history = daily[
        (daily["day"] >= start)
        & (daily["day"] < target)
    ]

    if history["day"].duplicated().any():
        raise ValueError("В истории обнаружены повторяющиеся даты")

    if rule.metric in ("revenue", "average_payment"):
        history = history[
            history["payment_quality_ok"].fillna(False)
        ]

    values = history[rule.metric].dropna().astype(float)

    values = values[values.map(math.isfinite)]

    if len(values) < config.min_history_days:
        return AnomalyResult(
            **base,
            status="unavailable",
            actual=actual,
            history_count=len(values),
            reason="Недостаточно исторических наблюдений",
        )

    median = float(values.median())

    mad = float((values - median).abs().median())

    threshold = max(
        config.mad_multiplier * mad,
        abs(median) * rule.min_change,
    )

    lower_bound = median - threshold
    upper_bound = median + threshold

    change_pct = (
        (actual - median) / median * 100
        if median != 0
        else None
    )

    if rule.direction == "down":
        triggered = actual < lower_bound

    elif rule.direction == "up":
        triggered = actual > upper_bound

    else:
        triggered = (
            actual < lower_bound
            or actual > upper_bound
        )

    return AnomalyResult(
        **base,
        status="anomaly" if triggered else "normal",
        actual=actual,
        median=median,
        mad=mad,
        lower_bound=lower_bound,
        upper_bound=upper_bound,
        change_pct=change_pct,
        history_count=len(values),
    )



def cancellation_channel_details(
    daily: pd.DataFrame,
    subscription_events: list[dict],
    target: date,
    config: AnomalyConfig,
) -> str:
    """Определяет канал с наибольшим приростом отмен."""

    start = target - timedelta(days=config.history_days)

    valid_days = daily[
        (daily["day"] >= start)
        & (daily["day"] <= target)
        & daily["cancellations"].notna()
    ].set_index("day")["cancellations"]

    history_days = valid_days.index[
        valid_days.index < target
    ]

    if (
        target not in valid_days.index
        or len(history_days) < config.min_history_days
        or valid_days.index.has_duplicates
        or not subscription_events
    ):
        return ""

    events = pd.DataFrame(subscription_events)

    events = events[
        events["day"].isin(valid_days.index)
    ].copy()

    if events.empty:
        return ""

    # Не исключаем клиентов без канала привлечения.
    events["channel"] = (
        events["channel"]
        .fillna("без канала")
        .replace("", "без канала")
    )

    # Строки — дни, столбцы — каналы привлечения.
    by_channel = events.pivot_table(
        index="day",
        columns="channel",
        values="cancellations",
        aggfunc="sum",
        fill_value=0,
    )

    # Отсутствие событий в подтверждённый день означает 0.
    by_channel = by_channel.reindex(
        valid_days.index,
        fill_value=0,
    ).fillna(0)

    # Сверяем суммы по каналам с общей метрикой.
    if not by_channel.sum(axis=1).eq(valid_days).all():
        return ""

    current = by_channel.loc[target]

    expected = by_channel.loc[history_days].median()

    change = current - expected

    channel = change.idxmax()

    if change[channel] <= 0 or current.sum() <= 0:
        return ""

    actual = int(current[channel])
    baseline = float(expected[channel])
    increase = float(change[channel])
    share = actual / current.sum() * 100

    return (
        f"Канал с наибольшим приростом отмен: {channel}.\n"
        f"Количество отмен: {actual}.\n"
        f"Историческая медиана: {baseline:.1f}.\n"
        f"Прирост отмен: {increase:+.1f}.\n"
        f"Доля в общем числе отмен: {share:.1f}%."
    )


def detect_anomalies(
    daily: pd.DataFrame,
    report_date: date,
    config: AnomalyConfig | None = None,
    *,
    subscription_events: list[dict] | None = None,
) -> list[AnomalyResult]:
    """Проверяет бизнес-метрики за день D-1."""

    if config is None:
        config = load_anomaly_config()

    target = report_date - timedelta(days=1)

    results = [
        evaluate_rule(daily, target, rule, config)
        for rule in get_rules(config)
    ]

    for i, result in enumerate(results):

        if (
            result.rule == "cancellations_spike"
            and result.status == "anomaly"
            and subscription_events is not None
        ):

            details = cancellation_channel_details(
                daily,
                subscription_events,
                target,
                config,
            )

            if details:
                result = replace(
                    result,
                    recommendation=(
                        result.recommendation
                        + "\n"
                        + details
                    ),
                )
                results[i] = result

        logger.info(
            "Аномалии: день=%s правило=%s статус=%s "
            "значение=%s медиана=%s причина=%s",
            result.day,
            result.rule,
            result.status,
            result.actual,
            result.median,
            result.reason,
        )

    return results


def load_anomaly_config() -> AnomalyConfig:
    """Загружает параметры аномалий из окружения."""

    load_environment()

    return AnomalyConfig(
        history_days=int(
            os.getenv("ANOMALY_HISTORY_DAYS", "28")
        ),
        min_history_days=int(
            os.getenv("ANOMALY_MIN_HISTORY_DAYS", "21")
        ),
        mad_multiplier=float(
            os.getenv("ANOMALY_MAD_MULTIPLIER", "4")
        ),
        revenue_drop_pct=float(
            os.getenv("ANOMALY_REVENUE_DROP_PCT", "0.05")
        ),
        cancellations_spike_pct=float(
            os.getenv(
                "ANOMALY_CANCELLATIONS_SPIKE_PCT",
                "0.20",
            )
        ),
        average_payment_shift_pct=float(
            os.getenv(
                "ANOMALY_AVERAGE_PAYMENT_SHIFT_PCT",
                "0.03",
            )
        ),
    )
