"""Проверки данных, выполняемые до публикации локальных агрегатов."""

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median_low
from typing import Any

EXPECTED_FLOWS = ("payments", "transactions", "service_usage")
HISTORY_DAYS = 28
MIN_HISTORY_SAMPLES = 3
MIN_VOLUME_PERCENT = 70


@dataclass(frozen=True)
class CheckResult:
    day: date
    source: str
    check: str
    status: str
    observed: int | None


def _check_flow(
    day: date, source: str, rows: dict[date, dict[str, Any]], min_last_hour: int,
    peer_missing: bool,
) -> list[CheckResult]:
    row = rows.get(day)
    count = row["row_count"] if row else 0
    hour = row["last_hour"] if row else None
    historical_counts = []
    for offset in range(7, HISTORY_DAYS + 1, 7):
        sample = rows.get(day - timedelta(days=offset))
        if sample and sample["row_count"] > 0 and sample["last_hour"] >= min_last_hour:
            historical_counts.append(sample["row_count"])
    baseline = (
        median_low(historical_counts) if len(historical_counts) >= MIN_HISTORY_SAMPLES else None
    )
    early = hour is not None and hour < min_last_hour
    low = bool(count and baseline is not None and count * 100 < baseline * MIN_VOLUME_PERCENT)
    if not count or sum((early, low, peer_missing)) >= 2:
        completeness = "fail"
    elif baseline is None or early or low:
        completeness = "not_evaluated"
    else:
        completeness = "pass"

    return [
        CheckResult(day, source, "missing_day", "pass" if count else "fail", count),
        CheckResult(day, source, "early_end",
                    "not_evaluated" if hour is None else ("fail" if early else "pass"), hour),
        CheckResult(day, source, "historical_volume",
                    "not_evaluated" if not count or baseline is None else ("fail" if low else "pass"),
                    baseline if count else None),
        CheckResult(day, source, "completeness", completeness, count),
    ]


def run_checks(
    days: list[date], data: dict[str, list[dict[str, Any]]], min_last_hour: int
) -> list[CheckResult]:
    """Вернуть результаты для каждого календарного дня, включая дни без строк."""
    indexed = {
        source: {row["day"]: row for row in data[source]} for source in EXPECTED_FLOWS
    }
    subscription_counts: dict[date, int] = {}
    for row in data.get("subscription_events", []):
        day = row["day"]
        event_count = row["new_subscriptions"] + row["cancellations"]
        subscription_counts[day] = subscription_counts.get(day, 0) + event_count
    snapshot_days = {row["day"] for row in data.get("active_subscriptions", [])}

    results = []
    for day in days:
        present = {
            source for source, rows in indexed.items()
            if day in rows and rows[day]["row_count"] > 0
        }
        coverage = []
        for source, rows in indexed.items():
            peer_missing = any(peer not in present for peer in EXPECTED_FLOWS if peer != source)
            flow_checks = _check_flow(day, source, rows, min_last_hour, peer_missing)
            results.extend(flow_checks)
            coverage.extend(check.status for check in flow_checks if check.check == "completeness")

        # Снимок остатка формируется по календарю, поэтому одного снимка
        # недостаточно для подтверждения нуля событий подписок.
        event_count = subscription_counts.get(day, 0)
        known = event_count > 0 or (
            day in snapshot_days and all(status == "pass" for status in coverage)
        )
        results.append(CheckResult(day, "subscription_events", "event_availability",
                                   "pass" if known else "not_evaluated",
                                   event_count if known else None))

        for source, field in (
            ("payments", "invalid_amounts"),
            ("payments", "invalid_statuses"),
            ("payments", "orphan_payments"),
            ("service_usage", "invalid_intervals"),
        ):
            row = indexed[source].get(day)
            value = row[field] if row else None
            status = "not_evaluated" if value is None else ("fail" if value else "pass")
            results.append(CheckResult(day, source, field, status, value))
    return results
