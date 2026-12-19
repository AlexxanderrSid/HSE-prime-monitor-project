"""Проверка пяти сценариев из приложения к заданию. Telegram не используется."""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from prime import cli
from prime.config import load_environment
from prime.reports import timeline


def results(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return timeline(conn)


def verify(rows):
    reports = {r["report_date"]: r for r in rows}

    def metric(day, name):
        return next(x["current"] for x in reports[day]["daily"] if x["metric"] == name)

    def alerts(day):
        return {a["key"]: a["event"] for a in reports[day]["alerts"]}

    def bad_data(day, event):
        sources = ("payments", "transactions", "service_usage")
        return (alerts(day) == {"quality:" + key: event for key in sources}
                and metric(day, "revenue") is None
                and reports[day]["factors"]["status"] == "unavailable")

    # Числа для независимого сравнения взяты из docs/factors.md и docs/anomalies.md.
    march = reports["2026-03-02"]["factors"]
    yield ("02.03 · рост выручки за неделю на 315 877 ₽ в основном за счёт цены",
           march["status"] == "ok" and abs(march["total_change"] - 315877) < 0.01
           and march["price_effect"] > abs(march["quantity_effect"])
           and "business:average_payment_shift" in alerts("2026-03-02"))

    yield ("15–17.04 · пропуск, продолжение и восстановление без ложного падения выручки",
           bad_data("2026-04-15", "opened") and bad_data("2026-04-16", "ongoing")
           and not alerts("2026-04-17") and metric("2026-04-17", "revenue") is not None)

    june = reports["2026-06-10"]["factors"]
    yield ("10.06 · без тревог, выручка за неделю 13 993 800 ₽",
           not alerts("2026-06-10") and june["status"] == "ok"
           and abs(june["current_revenue"] - 13993800) < 0.01)

    # На второй день возможно отдельное падение выручки.
    key = "business:cancellations_spike"
    yield ("23–24.08 · 13 967 завершений в первый день, один инцидент partner_telecom",
           metric("2026-08-23", "cancellations") == 13967
           and alerts("2026-08-23").get(key) == "opened"
           and alerts("2026-08-24").get(key) == "ongoing"
           and any(a["key"] == key and "partner_telecom" in a["message"]
                   for a in reports["2026-08-23"]["alerts"]))

    yield ("31.08 · три проблемы качества, нет вывода о падении выручки",
           bad_data("2026-08-31", "opened"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Пересчитать из локального кэша")
    args = parser.parse_args()
    load_environment()
    path = Path(os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3"))
    for start, end in [("03-02", "03-02"), ("04-15", "04-17"), ("06-10", "06-10"),
                       ("08-23", "08-24"), ("08-31", "08-31")]:
        command = ["backfill", "--start", "2026-" + start, "--end", "2026-" + end]
        if cli.main(command + (["--offline"] if args.offline else [])):
            return 1

    before = results(path)
    if cli.main(["report", "--date", "2026-08-23", "--no-telegram", "--offline"]):
        return 1
    after = results(path)
    checks = list(verify(after))
    checks.append(("Повтор 23.08 · история отчётов и инцидентов не изменилась", before == after))
    for title, ok in checks:
        sys.stdout.write(f"{'ОК' if ok else 'РАСХОЖДЕНИЕ'}  {title}\n")
    passed = sum(ok for _, ok in checks)
    sys.stdout.write(f"Пройдено {passed} из {len(checks)}. Подробности в {path.parent}/dashboard.html\n")
    return int(passed != len(checks))


if __name__ == "__main__":
    raise SystemExit(main())
