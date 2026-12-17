"""Отдельный синтетический пример для проверки без паролей и сети."""

from datetime import date
from math import sin
from pathlib import Path

from prime.prepare import check_batch
from prime.reports import DAY, calendar
from prime.storage import save_batch


def prepare_demo(path: Path) -> tuple[date, date]:
    first = date(2026, 6, 1)
    last = first + 29 * DAY
    days = calendar(first - 29 * DAY, last - DAY)
    data = {s: [] for s in ("payments", "transactions", "service_usage", "support",
                            "active_subscriptions", "subscription_events", "cbr_usd")}
    active = 195_000
    for day in calendar(days[0] - 28 * DAY, days[-1]):
        i = (day - first).days + 1
        count = 6000 + round(150 * sin(i)) + 6 * i
        price = 320 if i >= 25 else 295
        new = 330 + round(28 * sin(i))
        cancelled = 240 + i % 9 + (1200 if i in (21, 22) else 0)
        active += new - cancelled
        data["active_subscriptions"].append(dict(day=day, active_subscriptions=active))
        if i == 6:
            continue
        row = dict(day=day, row_count=count + 130, last_hour=23)
        data["payments"].append(dict(
            **row, successful_payments=count, revenue_kopecks=count * price * 100,
            failed_payments=130, invalid_amounts=0, invalid_statuses=0, orphan_payments=0))
        data["transactions"].append(row)
        data["service_usage"].append(dict(row, invalid_intervals=0))
        data["subscription_events"].append(dict(day=day, channel="demo_partner",
                                                new_subscriptions=new, cancellations=cancelled))
        data["cbr_usd"].append(dict(day=day, status="ok", rub_per_usd="80.25",
                                    effective_date=day.isoformat()))
    data, checks = check_batch(days, data, 22)
    save_batch(path, days, data, checks)
    return first, last
