"""Чтение подготовленных данных для аналитического блока."""

import json
import sqlite3

from datetime import date
from pathlib import Path

from prime.checks import CheckResult


def load_analytics_data(
    path: str | Path,
    start: date,
    end: date,
) -> tuple[dict, list[CheckResult]]:
    """Прочитать агрегаты и проверки качества за заданный период."""

    if start > end:
        raise ValueError(
            "Дата начала периода позже даты окончания"
        )

    path = Path(path).resolve()

    if not path.is_file():
        raise FileNotFoundError(
            f"Локальная база не найдена: {path}"
        )

    data = {
        "payments": [],
        "transactions": [],
        "service_usage": [],
        "support": [],
        "subscription_events": [],
        "active_subscriptions": [],
    }

    checks = []

    # Открываем SQLite только для чтения
    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
    )

    try:
        # Читаем обе таблицы в рамках одной транзакции
        connection.execute("BEGIN")

        rows = connection.execute(
            """
            SELECT day, source, dimension, payload
            FROM daily_data
            WHERE day BETWEEN ? AND ?
            ORDER BY day, source, dimension
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()

        for day, source, dimension, payload in rows:

            row = json.loads(payload)
            row["day"] = date.fromisoformat(day)

            if source == "subscription_events":
                row["channel"] = dimension

            data.setdefault(source, []).append(row)

        # Читаем результаты проверок качества
        quality_rows = connection.execute(
            """
            SELECT day, source, check_name, status, observed
            FROM quality_results
            WHERE day BETWEEN ? AND ?
            ORDER BY day, source, check_name
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()

        for day, source, check_name, status, observed in quality_rows:

            checks.append(
                CheckResult(
                    day=date.fromisoformat(day),
                    source=source,
                    check=check_name,
                    status=status,
                    observed=observed,
                )
            )

    finally:
        connection.close()

    return data, checks
