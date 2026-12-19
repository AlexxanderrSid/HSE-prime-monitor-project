"""Подготовка календаря, расчёт витрины и восстановление истории инцидентов."""

import json
import logging
import os
import sqlite3
from collections import Counter
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path

from prime.alerts import business_observations, incident_event, quality_observations
from prime.analytics_data import load_analytics_data
from prime.anomalies import AnomalyConfig, detect_anomalies
from prime.data import FIRST_DATA_DAY, LAST_DATA_DAY, MAX_BATCH_DAYS
from prime.external import load_exchange_rates
from prime.factors import weekly_factor_analysis
from prime.metrics import compare_periods, daily_metrics
from prime.prepare import collect_batch
from prime.storage import save_batch

log = logging.getLogger(__name__)
DAY = timedelta(days=1)


class ReportError(Exception):
    """Сообщение без параметров подключения, его можно показать в CLI."""


def calendar(start: date, end: date) -> list[date]:
    return [start + i * DAY for i in range((end - start).days + 1)]


def refresh(path: Path, conn: sqlite3.Connection, first: date, last: date,
            history: int, offline: bool) -> None:
    """Догрузить пробелы в истории, сами запрошенные дни обновить из БД."""
    if not FIRST_DATA_DAY < first <= last <= LAST_DATA_DAY + DAY:
        raise ReportError("Даты отчётов должны идти по порядку с 07.01.2025 по 31.08.2026")
    start = max(FIRST_DATA_DAY, first - DAY * (history + 1))
    days = calendar(start, last - DAY)
    cached = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='quality_results'").fetchone():
        # Отсутствие событий в источнике допустимо. Маркер подготовки — результат проверки.
        cached = {date.fromisoformat(row[0]) for row in conn.execute("""
            SELECT day FROM quality_results WHERE check_name='event_availability'
            AND day BETWEEN ? AND ?
        """, (start.isoformat(), days[-1].isoformat()))}
    if offline:
        missing = [d for d in days if d not in cached]
        if missing:
            raise ReportError(f"В локальной базе нет подготовки за {missing[0]}. "
                              "Один раз запустите расчёт с сетью и --no-telegram.")
        return

    hour = int(os.getenv("PRIME_MIN_LAST_HOUR", "22"))
    if not 0 <= hour <= 23:
        raise ReportError("PRIME_MIN_LAST_HOUR должен быть в диапазоне 0–23")
    # Группируем смежные дни. Лимит загрузчика относится к одному запросу.
    batches = []
    for day in days:
        if day in cached and day < first - DAY:
            continue
        if not batches or day != batches[-1][-1] + DAY or len(batches[-1]) == MAX_BATCH_DAYS:
            batches.append([])
        batches[-1].append(day)

    for batch in batches:
        log.info("PostgreSQL: %s — %s UTC", batch[0], batch[-1])
        data, checks = collect_batch(batch, hour)
        # Для вспомогательной истории аномалий курс не нужен.
        data["cbr_usd"] = load_exchange_rates([d for d in batch if d >= first - DAY])
        log.info("ЦБ: %s. Качество: %s", dict(Counter(r["status"] for r in data["cbr_usd"])),
                 dict(Counter(c.status for c in checks)))
        save_batch(path, batch, data, checks)


def calculate(path: Path, first: date, last: date, config: AnomalyConfig, *, demo=False):
    """Все расчёты отдельного отчёта ограничены датой D−1, в том числе в backfill."""
    start = first - DAY * (max(config.history_days, 13) + 1)
    data, checks = load_analytics_data(path, start, last - DAY)
    daily = daily_metrics(calendar(start, last - DAY), data, checks)
    rates = {row["day"]: row for row in data.get("cbr_usd", [])}
    for report_date in calendar(first, last):
        day = report_date - DAY
        current = [item for item in checks if item.day == day]
        comparisons = compare_periods(daily, report_date)
        results = detect_anomalies(daily, report_date, config,
                                   subscription_events=data["subscription_events"])
        observations = business_observations(results) + quality_observations(current, report_date)
        # Строгий JSON: отсутствие значения на графике и в Telegram отличается от нуля.
        snapshot = {
            "demo": demo, "report_date": report_date, "day": day,
            "daily": json.loads(comparisons["daily_comparison"].to_json(orient="records")),
            "weekly": json.loads(comparisons["weekly_comparison"].to_json(orient="records")),
            "factors": weekly_factor_analysis(daily, report_date),
            "checks": [asdict(c) for c in current], "rate": rates.get(day),
            "statuses": {item.key: item.status for item in observations},
            "alerts": [asdict(item) for item in observations if item.status == "anomaly"],
        }
        log.info("Отчёт %s. Данные %s. Проверки: %s. Аномалий: %d", report_date, day,
                 {f"{c.source}.{c.check}": c.status for c in current}, len(snapshot["alerts"]))
        yield report_date.isoformat(), json.dumps(snapshot, default=date.isoformat,
                                                 ensure_ascii=False, allow_nan=False)


def timeline(conn: sqlite3.Connection) -> list[dict]:
    """Ручные отчёты приходят в любом порядке. Восстанавливаем события по календарю."""
    reports = []
    active = {}
    previous = None
    for (payload,) in conn.execute("SELECT payload FROM reports ORDER BY report_date"):
        report = json.loads(payload)
        day = date.fromisoformat(report["day"])
        if previous is not None and previous + DAY != day:
            active.clear()  # Между двумя отчётами могла быть нормализация.
        previous = day
        by_key = {alert["key"]: alert for alert in report["alerts"]}
        for key, status in report.pop("statuses").items():
            event, active[key] = incident_event(status, report["day"], active.get(key))
            if key in by_key:
                by_key[key].update(event=event, incident_start=active[key])
        reports.append(report)
    return reports
