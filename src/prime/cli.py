"""Единая точка входа для ежедневного мониторинга ПРАЙМ."""

import argparse
import logging
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from prime.anomalies import AnomalyConfig, load_anomaly_config
from prime.config import load_environment
from prime.dashboard import render_dashboard
from prime.data import FIRST_DATA_DAY, LAST_DATA_DAY
from prime.delivery import PartialDeliveryError, deliver, resolve, send_once
from prime.demo import prepare_demo
from prime.reports import DAY, ReportError, calculate, refresh, timeline
from prime.telegram import TelegramError, format_report

log = logging.getLogger(__name__)


def arguments(argv):
    parser = argparse.ArgumentParser(prog="prime", description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    report = modes.add_parser("report", help="Отчёт на дату D по данным до D−1")
    report.add_argument("--date", type=date.fromisoformat, required=True)
    replay = modes.add_parser("replay", help="Следующий день истории")
    backfill = modes.add_parser("backfill", help="Пересчёт дат отчётов без отправки")
    for flag in ("--start", "--end"):
        backfill.add_argument(flag, type=date.fromisoformat, required=True)
    report.add_argument("--no-telegram", action="store_true", help="Сохранить отчёт без отправки")
    replay.add_argument("--no-telegram", action="store_true", help="Пробный запуск без отправки и сдвига даты")
    for mode in (report, replay, backfill):
        mode.add_argument("--offline", action="store_true", help="Только локальная БД, без Telegram")
    modes.add_parser("demo", help="30 синтетических отчётов в data/demo, без сети")
    modes.add_parser("dashboard", help="Восстановить HTML из сохранённых отчётов")
    fix = modes.add_parser("resolve", help="Разобрать неподтверждённую отправку")
    fix.add_argument("--date", type=date.fromisoformat, required=True)
    fix.add_argument("--key", required=True)
    fix.add_argument("--action", choices=["sent", "retry"], required=True)
    return parser.parse_args(argv)


def initialize(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS reports (
            report_date TEXT PRIMARY KEY, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            report_date TEXT, kind TEXT, sent_at TEXT, PRIMARY KEY (report_date, kind)
        );
        CREATE TABLE IF NOT EXISTS replay_state (
            id INTEGER PRIMARY KEY CHECK(id = 1), last_success TEXT NOT NULL
        );
    """)


def next_report(conn):
    first = date.fromisoformat(os.getenv("PRIME_REPLAY_START", "2026-08-15"))
    last = date.fromisoformat(os.getenv("PRIME_REPLAY_END", "2026-08-31"))
    if not FIRST_DATA_DAY < first <= last <= LAST_DATA_DAY + DAY:
        raise ReportError("Проверьте границы PRIME_REPLAY_START и PRIME_REPLAY_END")
    row = conn.execute("SELECT last_success FROM replay_state").fetchone()
    day = date.fromisoformat(row[0]) + DAY if row else first
    return day if day <= last else None


def run(args, path: Path, conn: sqlite3.Connection) -> None:
    initialize(conn)
    output = path.parent / "dashboard.html"
    if args.mode == "resolve":
        return resolve(conn, args.date.isoformat(), args.key, args.action)
    if args.mode == "dashboard":
        reports = timeline(conn)
        if not reports:
            raise ReportError("Нет сохранённых отчётов. Сначала выполните report или backfill.")
        return render_dashboard(reports, output)

    demo = args.mode == "demo"
    if demo:
        first, last = prepare_demo(path)
    elif args.mode == "backfill":
        first, last = args.start, args.end
    elif args.mode == "replay":
        first = last = next_report(conn)
        if first is None:
            log.info("История закончилась. Следующего дня нет")
            sys.stdout.write("Обработаны все даты replay.\n")
            return
    else:
        first = last = args.date

    send = args.mode in ("report", "replay") and not args.no_telegram and not args.offline
    stage = "настройки"
    log.info("Режим %s, даты отчёта %s — %s, Telegram=%s", args.mode, first, last, send)
    try:
        config = AnomalyConfig() if demo else load_anomaly_config()
        if not demo:
            stage = "подготовка данных"
            refresh(path, conn, first, last, max(13, config.history_days), args.offline)
        stage = "расчёт и дашборд"
        with conn:
            conn.executemany("INSERT OR REPLACE INTO reports VALUES (?, ?)",
                             calculate(path, first, last, config, demo=demo))
            reports = timeline(conn)
            selected = first.isoformat() if args.mode in ("report", "replay") else ""
            render_dashboard(reports, output, selected=selected)
        log.info("Витрина обновлена. Отчётов в SQLite: %d", len(reports))
        if args.mode in ("report", "replay"):
            report = next(item for item in reports if item["report_date"] == first.isoformat())
            stage = "запись сводки"
            folder = path.parent / "reports"
            folder.mkdir(exist_ok=True)
            file = folder / f"{first}.txt"
            messages = [format_report(report)] + [a["message"] for a in report["alerts"]]
            temp = file.with_suffix(".tmp")
            temp.write_text("\n\n".join(messages) + "\n", encoding="utf-8")
            temp.replace(file)
            sys.stdout.write(f"Сводка и предупреждения сохранены в {file}\n")
            if send:
                stage = "отправка"
                deliver(conn, reports, report, replay=args.mode == "replay")
        if args.mode == "replay" and send:
            stage = "фиксация даты"
            with conn:
                conn.execute("INSERT OR REPLACE INTO replay_state VALUES (1, ?)", (first.isoformat(),))
        log.info("Успех %s, %s — %s", args.mode, first, last)
    except Exception as exc:
        log.error("Сбой %s за %s — %s, этап %s, тип %s",
                  args.mode, first, last, stage, type(exc).__name__)
        partial = isinstance(exc, PartialDeliveryError)
        if args.mode == "replay" and send and (stage != "отправка" or partial):
            reason = "Не все сообщения доставлены." if partial else f"Этап «{stage}», {type(exc).__name__}."
            try:
                send_once(conn, first.isoformat(), "failure",
                          f"ПРАЙМ · сбой replay за {first}. {reason} "
                          "Проверьте logs/monitor.log. Дата не продвинута.")
            except Exception as error:
                log.error("Уведомление о сбое недоступно: %s", type(error).__name__)
        raise


def main(argv=None) -> int:
    args = arguments(argv)
    Path("logs").mkdir(exist_ok=True)
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(filename="logs/monitor.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s UTC %(levelname)s %(name)s %(message)s")
    try:
        if args.mode == "demo":
            path = Path("data/demo/example.sqlite3")
        else:
            load_environment()
            path = Path(os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3"))
        path.parent.mkdir(parents=True, exist_ok=True)
        # Отдельная блокировка снимается ОС и при аварийном завершении процесса.
        with closing(sqlite3.connect(str(path) + ".lock", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise ReportError("Не удалось взять блокировку. Проверьте другие запуски.") from None
            with closing(sqlite3.connect(path)) as conn:
                run(args, path, conn)
        if args.mode != "resolve" and (path.parent / "dashboard.html").exists():
            sys.stdout.write(f"Витрина в {path.parent}/dashboard.html, журнал в logs/monitor.log\n")
        return 0
    except Exception as exc:
        # Сообщения драйверов и адрес Telegram могут содержать секреты.
        safe = str(exc) if isinstance(exc, (ReportError, TelegramError)) else type(exc).__name__
        log.error("Режим %s завершён с ошибкой. %s", args.mode, safe)
        sys.stderr.write(f"Ошибка. {safe}. См. logs/monitor.log\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
