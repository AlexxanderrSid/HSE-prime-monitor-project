"""Проверки данных, выполняемые до публикации локальных агрегатов."""

from dataclasses import dataclass
from datetime import date
from typing import Any

EXPECTED_FLOWS = ("payments", "transactions", "service_usage")


@dataclass(frozen=True)
class CheckResult:
    day: date
    source: str
    check: str
    status: str
    observed: int | None


def run_checks(
    days: list[date], data: dict[str, list[dict[str, Any]]], min_last_hour: int
) -> list[CheckResult]:
    """Вернуть результаты для каждого календарного дня, включая дни без строк."""
    indexed = {
        source: {row["day"]: row for row in data[source]} for source in EXPECTED_FLOWS
    }
    results = []
    for day in days:
        for source, rows in indexed.items():
            row = rows.get(day)
            count = row["row_count"] if row else 0
            hour = row["last_hour"] if row else None
            results.append(CheckResult(day, source, "missing_day",
                                       "pass" if count else "fail", count))
            coverage = "not_evaluated" if hour is None else (
                "pass" if hour >= min_last_hour else "fail"
            )
            results.append(CheckResult(day, source, "early_end", coverage, hour))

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
