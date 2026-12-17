#!/bin/sh
# Выполнить на сервере с системным таймером. Не запускает replay.
set -eu
export LC_ALL=C.UTF-8 TZ=Europe/Moscow
app=/opt/prime-hse/home/prime-monitor

systemctl list-timers --all prime-hse.timer --no-pager
systemctl show prime-hse.timer -p ActiveState -p UnitFileState -p LastTriggerUSec
systemctl show prime-hse.service -p Result -p ExecMainStatus -p ExecMainStartTimestamp
systemctl show prime-team.service -p ActiveState

cd "$app"
runuser -u primehse -- .venv/bin/python -I -B - <<'PY'
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

moscow = ZoneInfo("Europe/Moscow")
since = datetime.now(moscow) - timedelta(days=8)
start = re.compile(r"Режим replay, даты отчёта (\d{4}-\d{2}-\d{2}) — \1, Telegram=True$")
end = re.compile(r"(Успех replay,|Сбой replay за) (\d{4}-\d{2}-\d{2}) ")
pending = None
print("\nНачало по Москве     Отчёт       Результат")
with open("logs/monitor.log", encoding="utf-8", errors="replace") as log:
    for line in log:
        if "replay" not in line:
            continue
        if "Режим replay," in line:
            pending = None
            match = start.search(line)
            if not match:
                continue
            try:
                instant = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            local = instant.replace(tzinfo=timezone.utc).astimezone(moscow)
            if local >= since:
                pending = local, match[1]
        elif pending and (result := end.search(line)) and result[2] == pending[1]:
            status = "успех" if result[1].startswith("Успех") else "сбой"
            print(f"{pending[0]:%d.%m.%Y %H:%M:%S}  {pending[1]}  {status}")
            pending = None
if pending:
    print(f"{pending[0]:%d.%m.%Y %H:%M:%S}  {pending[1]}  нет итога в журнале")

with closing(sqlite3.connect("file:data/prime.sqlite3?mode=ro", uri=True)) as db:
    row = db.execute("SELECT last_success FROM replay_state WHERE id=1").fetchone()
    if row:
        total = db.execute(
            "SELECT count(*) FROM deliveries WHERE report_date=? AND sent_at IS NOT NULL "
            "AND (kind='summary' OR kind LIKE 'member:%:summary')", row
        ).fetchone()[0]
        print(f"Последняя успешная дата replay — {row[0]}. Подтверждено сводок за дату — {total}.")
    else:
        print("Пока нет завершённых запусков replay с отправкой.")
print("В таблице есть и ручные запуски. Сверьте время с таймером и журналом systemd.")
PY
