"""Локальная публикация агрегатов и проверок в одной транзакции SQLite."""

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from prime.checks import CheckResult


def save_batch(
    path: Path, days: list[date], data: dict[str, list[dict[str, Any]]],
    checks: list[CheckResult],
) -> None:
    """Заменить все данные периода, включая исчезнувшие строки источников."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_data (
                day TEXT NOT NULL, source TEXT NOT NULL, dimension TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY (day, source, dimension)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS quality_results (
                day TEXT NOT NULL, source TEXT NOT NULL, check_name TEXT NOT NULL,
                status TEXT NOT NULL, observed INTEGER, PRIMARY KEY (day, source, check_name)
            )
        """)
        bounds = (days[0].isoformat(), days[-1].isoformat())
        conn.execute("DELETE FROM daily_data WHERE day BETWEEN ? AND ?", bounds)
        conn.execute("DELETE FROM quality_results WHERE day BETWEEN ? AND ?", bounds)
        conn.executemany(
            "INSERT INTO daily_data VALUES (?, ?, ?, ?)",
            (
                (row["day"].isoformat(), source, row.get("channel", ""),
                 json.dumps({key: value for key, value in row.items()
                             if key not in {"day", "channel"}}, ensure_ascii=False))
                for source, rows in data.items() for row in rows
            ),
        )
        conn.executemany(
            "INSERT INTO quality_results VALUES (?, ?, ?, ?, ?)",
            ((item.day.isoformat(), item.source, item.check, item.status, item.observed)
             for item in checks),
        )
