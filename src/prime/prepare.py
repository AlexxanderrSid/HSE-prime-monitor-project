"""Загрузить данные и записать результаты проверок для заданного периода."""

import argparse
import logging
import os
from datetime import date, timedelta
from pathlib import Path

from prime.checks import HISTORY_DAYS, run_checks
from prime.config import get_engine, load_environment
from prime.data import FIRST_DATA_DAY, date_range, load_data
from prime.external import load_exchange_rates
from prime.storage import save_batch

log = logging.getLogger(__name__)


def collect_batch(days: list[date], min_last_hour: int) -> tuple[dict, list]:
    """Получить агрегаты с историей для проверок и выделить нужный интервал."""
    start, end = days[0], days[-1]
    engine = get_engine()
    try:
        data = load_data(
            engine, os.getenv("PRIME_SCHEMA", "prime"), start, end, history_days=HISTORY_DAYS
        )
    finally:
        engine.dispose()
    return check_batch(days, data, min_last_hour)


def check_batch(days: list[date], data: dict, min_last_hour: int) -> tuple[dict, list]:
    """Сначала проверяем полноту, затем убираем вспомогательные дни."""
    start = days[0]
    checks = run_checks(days, data, min_last_hour)
    data = {
        source: [row for row in rows if row["day"] >= start] for source, rows in data.items()
    }
    log.info("Дневных строк периода по источникам: %s",
             {source: len(rows) for source, rows in data.items()})
    for item in checks:
        if item.check == "event_availability":
            if item.observed == 0:
                data["subscription_events"].append({
                    "day": item.day, "new_subscriptions": 0, "cancellations": 0,
                })
            elif item.observed is None:
                log.warning("%s: наличие данных о событиях подписок не подтверждено", item.day)
        if item.status == "fail":
            log.warning("%s %s %s: наблюдаемое значение %s",
                        item.day, item.source, item.check, item.observed)
    return data, checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--date", type=date.fromisoformat, help="Дата отчёта D в UTC")
    mode.add_argument("--start", type=date.fromisoformat, help="Первый день данных в UTC")
    parser.add_argument("--end", type=date.fromisoformat, help="Последний день данных включительно")
    args = parser.parse_args()
    if (args.date and args.end) or (args.start and not args.end):
        parser.error("Укажите --date или пару --start и --end")
    try:
        if args.date:
            end = args.date - timedelta(days=1)
            start = max(FIRST_DATA_DAY, end - timedelta(days=13))
        else:
            start, end = args.start, args.end
        days = date_range(start, end)
    except (ValueError, OverflowError) as exc:
        parser.error(str(exc))

    load_environment()
    try:
        min_last_hour = int(os.getenv("PRIME_MIN_LAST_HOUR", "22"))
        if not 0 <= min_last_hour <= 23:
            raise ValueError
    except ValueError:
        parser.error("PRIME_MIN_LAST_HOUR должен быть целым числом от 0 до 23")
    storage_path = Path(os.getenv("PRIME_DATA_PATH", "data/prime.sqlite3"))
    log_file = Path("logs/prepare.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log_file, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    stage = "загрузка PostgreSQL и проверки качества"
    try:
        log.info("Начало подготовки данных за %s — %s UTC", start, end)
        data, checks = collect_batch(days, min_last_hour)
        stage = "внешний источник ЦБ"
        rates = load_exchange_rates(days)
        data["cbr_usd"] = rates
        unavailable = sum(row["status"] == "unavailable" for row in rates)
        log.info("ЦБ USD/RUB: получено %d из %d дней", len(rates) - unavailable, len(rates))
        if unavailable:
            log.warning("Внешние данные ЦБ недоступны для %d дней", unavailable)
        stage = "сохранение SQLite"
        save_batch(storage_path, days, data, checks)
    except Exception as exc:
        # Сообщения драйверов могут содержать детали подключения.
        log.error("Ошибка на этапе «%s»: %s", stage, type(exc).__name__)
        parser.exit(1, f"Ошибка на этапе «{stage}». Подробности в {log_file}.\n")
    log.info("Данные сохранены. Результатов проверок: %d, нарушений: %d",
             len(checks), sum(item.status == "fail" for item in checks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
