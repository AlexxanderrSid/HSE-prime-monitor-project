"""Дневные агрегаты учебной PostgreSQL. День определяется в UTC."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy import Engine

FIRST_DATA_DAY = date(2025, 1, 6)
LAST_DATA_DAY = date(2026, 8, 30)
MAX_BATCH_DAYS = 31

# Исторические строки нужны только для оценки объёма и времени последнего события.
VOLUME_SOURCES = {
    "payments": ("payments", "paid_at"),
    "transactions": ("transactions", "occurred_at"),
    "service_usage": ("service_usage", "started_at"),
}
VOLUME_QUERY = """
    SELECT ({timestamp} AT TIME ZONE 'UTC')::date AS day, count(*) AS row_count,
           extract(hour FROM max({timestamp}) AT TIME ZONE 'UTC')::int AS last_hour
    FROM {schema}.{table}
    WHERE {timestamp} >= :history_start AND {timestamp} < :start
    GROUP BY 1
"""

# Имена таблиц и полей заданы кодом. Имя схемы отдельно проверяется
# и экранируется, а границы периода передаются параметрами.
FLOW_QUERIES = {
    "payments": """
        SELECT (p.paid_at AT TIME ZONE 'UTC')::date AS day,
               count(*) AS row_count,
               extract(hour FROM max(p.paid_at) AT TIME ZONE 'UTC')::int AS last_hour,
               count(*) FILTER (WHERE p.status = 'success') AS successful_payments,
               count(*) FILTER (WHERE p.status = 'failed') AS failed_payments,
               count(*) FILTER (WHERE p.status = 'refunded') AS refunded_payments,
               (coalesce(sum(p.amount) FILTER (WHERE p.status = 'success'), 0)
                   * 100)::bigint AS revenue_kopecks,
               count(*) FILTER (WHERE p.amount IS NULL OR p.amount <= 0) AS invalid_amounts,
               count(*) FILTER (WHERE p.status IS NULL OR
                   p.status NOT IN ('success', 'failed', 'refunded')) AS invalid_statuses,
               count(*) FILTER (WHERE s.subscription_id IS NULL) AS orphan_payments
        FROM {schema}.payments AS p
        LEFT JOIN {schema}.subscriptions AS s ON s.subscription_id = p.subscription_id
        WHERE p.paid_at >= :start AND p.paid_at < :stop
        GROUP BY 1
    """,
    "transactions": """
        SELECT (occurred_at AT TIME ZONE 'UTC')::date AS day,
               count(*) AS row_count,
               extract(hour FROM max(occurred_at) AT TIME ZONE 'UTC')::int AS last_hour,
               (coalesce(sum(amount) FILTER (WHERE status = 'success'), 0)
                   * 100)::bigint AS turnover_kopecks
        FROM {schema}.transactions
        WHERE occurred_at >= :start AND occurred_at < :stop
        GROUP BY 1
    """,
    "service_usage": """
        SELECT (started_at AT TIME ZONE 'UTC')::date AS day,
               count(*) AS row_count,
               extract(hour FROM max(started_at) AT TIME ZONE 'UTC')::int AS last_hour,
               count(*) FILTER (WHERE ended_at < started_at)
                   AS invalid_intervals
        FROM {schema}.service_usage
        WHERE started_at >= :start AND started_at < :stop
        GROUP BY 1
    """,
    "support": """
        SELECT (created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS row_count
        FROM {schema}.support_tickets
        WHERE created_at >= :start AND created_at < :stop
        GROUP BY 1
    """,
    "subscription_events": """
        WITH events AS (
            SELECT owner_client_id, started_at AS event_at, true AS started
            FROM {schema}.subscriptions
            WHERE started_at >= :start AND started_at < :stop
            UNION ALL
            SELECT owner_client_id, ended_at AS event_at, false AS started
            FROM {schema}.subscriptions
            WHERE ended_at >= :start AND ended_at < :stop
        )
        SELECT (e.event_at AT TIME ZONE 'UTC')::date AS day,
               coalesce(c.acquisition_channel, 'без канала') AS channel,
               count(*) FILTER (WHERE e.started) AS new_subscriptions,
               count(*) FILTER (WHERE NOT e.started) AS cancellations
        FROM events AS e
        LEFT JOIN {schema}.clients AS c ON c.client_id = e.owner_client_id
        GROUP BY 1, 2
    """,
    "active_subscriptions": """
        WITH opening AS (
            SELECT count(*) AS total
            FROM {schema}.subscriptions
            WHERE started_at < :start AND (ended_at IS NULL OR ended_at >= :start)
        ), events AS (
            SELECT (started_at AT TIME ZONE 'UTC')::date AS day, 1 AS delta
            FROM {schema}.subscriptions
            WHERE started_at >= :start AND started_at < :stop
            UNION ALL
            SELECT (ended_at AT TIME ZONE 'UTC')::date AS day, -1 AS delta
            FROM {schema}.subscriptions
            WHERE ended_at >= :start AND ended_at < :stop
        ), calendar AS (
            SELECT (CAST(:start AS timestamptz) AT TIME ZONE 'UTC')::date + offset_days AS day
            FROM generate_series(0, CAST(:day_count AS integer) - 1) AS days(offset_days)
        ), daily AS (
            SELECT day, sum(delta) AS delta FROM events GROUP BY day
        )
        SELECT c.day, (opening.total + sum(coalesce(d.delta, 0))
            OVER (ORDER BY c.day))::bigint AS active_subscriptions
        FROM calendar AS c
        CROSS JOIN opening
        LEFT JOIN daily AS d ON d.day = c.day
    """,
}


def date_range(start: date, end: date) -> list[date]:
    """Вернуть календарь включительно, проверив границы учебной истории."""
    if not FIRST_DATA_DAY <= start <= end <= LAST_DATA_DAY:
        raise ValueError(f"Период должен быть в пределах {FIRST_DATA_DAY} — {LAST_DATA_DAY}")
    length = (end - start).days + 1
    if length > MAX_BATCH_DAYS:
        raise ValueError(f"За запуск можно загрузить не более {MAX_BATCH_DAYS} дней")
    return [start + timedelta(days=offset) for offset in range(length)]


def load_data(
    engine: Engine, schema: str, start: date, end: date, *, history_days: int = 0
) -> dict[str, list[dict[str, Any]]]:
    """Извлечь агрегаты и, по запросу, дневные объёмы до начала периода."""
    from sqlalchemy import text

    days = date_range(start, end)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", schema):
        raise ValueError("Недопустимое имя схемы PostgreSQL")
    params = {
        "start": datetime.combine(start, time.min, UTC),
        "stop": datetime.combine(end + timedelta(days=1), time.min, UTC),
        "day_count": len(days),
    }
    history_start = start - timedelta(days=min(history_days, (start - FIRST_DATA_DAY).days))
    quoted_schema = f'"{schema}"'
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            data = {
                name: [dict(row) for row in conn.execute(
                    text(query.format(schema=quoted_schema)), params
                ).mappings()]
                for name, query in FLOW_QUERIES.items()
            }
            if history_start < start:
                history_params = {
                    "history_start": datetime.combine(history_start, time.min, UTC),
                    "start": params["start"],
                }
                for source, (table, timestamp) in VOLUME_SOURCES.items():
                    query = VOLUME_QUERY.format(schema=quoted_schema, table=table, timestamp=timestamp)
                    rows = conn.execute(text(query), history_params).mappings()
                    data[source].extend(dict(row) for row in rows)
            return data
