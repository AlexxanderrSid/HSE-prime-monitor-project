"""Личный чат ПРАЙМ. Команды читают готовые отчёты, не выполняя расчёт."""

import argparse
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from dotenv import dotenv_values

from prime.external import cached_rate
from prime.joke_api import JokeDeck
from prime.jokes import MORE, TelegramError, choose_joke, poll, telegram, verify
from prime.members import Members
from prime.telegram import format_report, recipient_tag

COMMANDS = {
    "report": "Последний отчёт",
    "alerts": "Последние аномалии",
    "joke": "Случайный анекдот 🎲",
    "subscribe": "Включить утренние отчёты",
    "unsubscribe": "Отключить рассылку",
    "start": "Вход и статус подписки",
    "help": "Список команд",
}
WELCOME = (
    "ПРАЙМ · мониторинг подписки\n\n"
    "Пришли код команды отдельным сообщением. Его выдаёт владелец бота. "
    "После входа ты будешь получать сводки и предупреждения в 09:00 МСК. "
    "Отключить рассылку можно через /unsubscribe.\n\n"
    "Пароль от базы и токен бота здесь не нужны."
)
NO_REPORT = "Пока нет завершённых отчётов. После первого запуска по расписанию здесь появится сводка."


def read_snapshot(path: Path, *, alerts: bool) -> str:
    """Не выдаём будущие данные из backfill, ручных прогонов или незавершённого replay."""
    if not path.is_file():
        return NO_REPORT
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        state = db.execute("SELECT last_success FROM replay_state WHERE id=1").fetchone()
        if not state:
            return NO_REPORT
        latest = state[0]
        if not alerts:
            row = db.execute("SELECT payload FROM reports WHERE report_date=?", (latest,)).fetchone()
            if not row:
                return NO_REPORT
            report = json.loads(row[0])
            if (report.get("rate") or {}).get("status") != "ok":
                report["rate"] = cached_rate(date.fromisoformat(report["day"]))
            return format_report(report)

        # В истории сохраняются и дни продолжения инцидента. Показываем начало
        # каждого эпизода только один раз, даже если он растянулся на несколько дней.
        previous, current, events = {}, None, []
        for (raw,) in db.execute("SELECT payload FROM reports WHERE report_date<=? ORDER BY report_date",
                                 (latest,)):
            report = json.loads(raw)
            day = date.fromisoformat(report["day"])
            if current is None or (day - current).days != 1:
                previous.clear()
            current = day
            for key, status in report.get("statuses", {}).items():
                if status in ("normal", "ok"):
                    previous.pop(key, None)
            for alert in report["alerts"]:
                key = alert.get("key", alert["message"])
                if key not in previous:
                    events.append(alert["message"])
                previous[key] = day
            if "statuses" not in report:
                previous.clear()
    as_of = date.fromisoformat(latest).strftime("%d.%m.%Y")
    if not events:
        return f"В истории по отчёту на {as_of} включительно аномалий нет."
    return f"Последние аномалии · по {as_of}\n\n" + "\n\n".join(reversed(events[-3:]))


class Bot:
    def __init__(self, token: str, username: str, members: Members, database: Path, local=False):
        self.token, self.username = token, username
        self.members, self.database = members, database
        self.local = local
        self.previous = {}
        self.jokes = JokeDeck()

    def menu(self, chat: int):
        # Меню только в личном чате участника. Сохраняем чужие команды, если они есть.
        scope = {"type": "chat", "chat_id": chat}
        try:
            active = telegram(self.token, "getMyCommands", scope=scope)
            commands = dict(COMMANDS)
            if chat == self.members.owner:
                commands["invite"] = "Создать код команды"
            items = [{"command": name, "description": desc} for name, desc in commands.items()]
            if isinstance(active, list):
                items.extend(c for c in active if isinstance(c, dict) and c.get("command") not in commands)
                if items != active:
                    telegram(self.token, "setMyCommands", scope=scope, commands=items[:100])
        except TelegramError:
            print("BOT Не удалось обновить меню. Команды доступны вручную.")

    def reply(self, chat: int, text: str, *, button=None):
        params = {"chat_id": chat, "text": text[:3900], "link_preview_options": {"is_disabled": True}}
        if button:
            params["reply_markup"] = {"inline_keyboard": [[button]]}
        telegram(self.token, "sendMessage", **params)

    def help_text(self, chat: int, active: bool) -> str:
        status = "включена · 09:00 МСК" if active else "выключена"
        lines = [f"ПРАЙМ · рассылка {status}", ""]
        lines.extend(f"/{cmd} — {description}" for cmd, description in COMMANDS.items())
        if chat == self.members.owner:
            lines.append("/invite — создать код для команды")
        else:
            lines.append(f"\nМетка получателя · {recipient_tag(chat)}")
        return "\n".join(lines)

    def handle(self, update: dict):
        callback = update.get("callback_query")
        event = callback if callback is not None else update.get("message")
        if not isinstance(event, dict):
            return
        msg = event.get("message") if callback is not None else event
        if not isinstance(msg, dict):
            return
        chat, sender = msg.get("chat"), event.get("from")
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return
        uid = chat.get("id")
        if (type(uid) is not int or not 0 < uid < 2**63 or chat.get("type") != "private"
                or sender.get("id") != uid or sender.get("is_bot") is not False):
            return
        if callback is not None:
            if (callback.get("data") != MORE["callback_data"]
                    or not isinstance(callback.get("id"), str) or not callback["id"]):
                return
            telegram(self.token, "answerCallbackQuery", callback_query_id=callback["id"])
            text = "/joke"
        else:
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip():
                return
            if type(msg.get("date")) is not int or time.time() - msg["date"] > 300:
                return
            text = text.strip()

        word, *tail = text.split(maxsplit=1)
        cmd, at, target = word.lower().partition("@")
        if at and target != self.username.lower():
            return
        active = self.members.status(uid)
        if active is None:
            if callback is not None:
                return
            if cmd == "/start" and tail:
                code = tail[0]
            elif text.startswith("/"):
                return self.reply(uid, WELCOME)
            else:
                code = text
            # Никогда не повторяем полученный текст в ответах или в журнале.
            result = self.members.join(uid, code)
            if result == "limited":
                return self.reply(uid, "Слишком много попыток. Попробуй через 15 минут.")
            if result == "invalid":
                return self.reply(uid, "Код не подошёл. Скопируй свежий код у владельца и пришли заново.")
            self.reply(uid, "Доступ открыт.\n\n" + self.help_text(uid, bool(self.members.status(uid))))
            self.menu(uid)
            return

        if cmd in ("/help", "/start"):
            self.reply(uid, self.help_text(uid, active))
            self.menu(uid)
        elif cmd == "/invite" and uid == self.members.owner:
            if self.members.has_code() and tail != ["new"]:
                return self.reply(uid, "Код уже создан. Команда /invite new заменит его. "
                                       "Те, кто уже вошёл, сохранят доступ.")
            code = self.members.issue_code()
            self.reply(uid, f"Вход в ПРАЙМ · @{self.username}\n\n"
                            "Нажми «Старт» и пришли боту только этот код отдельным сообщением.\n\n"
                            f"{code}\n\nКод общий для команды. Не публикуй его.")
        elif tail:
            self.reply(uid, self.help_text(uid, active))
        elif cmd in ("/subscribe", "/unsubscribe"):
            enable = cmd == "/subscribe"
            if self.members.subscribe(uid, enable):
                self.reply(uid, "Рассылка включена. Сводка и предупреждения придут в 09:00 МСК."
                                if enable else "Рассылка отключена. /report и /alerts остаются доступны.")
        elif cmd in ("/report", "/alerts"):
            try:
                answer = read_snapshot(self.database, alerts=cmd == "/alerts")
            except (sqlite3.Error, OSError, TypeError, KeyError, ValueError, ZeroDivisionError) as exc:
                print(f"BOT Ошибка чтения отчёта ({type(exc).__name__}).")
                answer = "Не удалось открыть сохранённый отчёт. Попробуй ещё раз через минуту."
            self.reply(uid, answer)
        elif cmd == "/joke":
            text = None if self.local else self.jokes.pick(uid)
            if text:
                answer = text + "\n\nИсточник · Анекдот дня (GitHub)"
            else:
                answer = choose_joke(self.previous.get(uid, ""), local=True)
            self.reply(uid, answer, button=MORE)
            self.previous[uid] = answer
            print("BOT Анекдот · " + ("русская подборка" if text else "встроенная подборка"))
        else:
            self.reply(uid, self.help_text(uid, active))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="проверить настройки без отправки и getUpdates")
    parser.add_argument("--bot", default="", help="проверить имя бота без @")
    parser.add_argument("--local", action="store_true", help="использовать только встроенные шутки")
    args = parser.parse_args()
    settings = dotenv_values(".env", interpolate=False)
    token = settings.get("TELEGRAM_BOT_TOKEN") or ""
    chat = settings.get("TELEGRAM_CHAT_ID") or ""
    store = os.getenv("PRIME_TEAM_DB") or settings.get("PRIME_TEAM_DB")
    database = Path(os.getenv("PRIME_DATA_PATH") or settings.get("PRIME_DATA_PATH") or "data/prime.sqlite3")
    if not os.getenv("PRIME_SOURCE_CACHE") and settings.get("PRIME_SOURCE_CACHE"):
        os.environ["PRIME_SOURCE_CACHE"] = settings["PRIME_SOURCE_CACHE"]
    del settings
    if not store or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(r"[1-9][0-9]{0,15}", chat):
        raise SystemExit("BOT Проверь PRIME_TEAM_DB, токен и личный чат в настройках.")
    owner = int(chat)
    for attempt in range(2):
        try:
            username = verify(token, args.bot, owner)
            break
        except TelegramError as exc:
            if attempt or 400 <= exc.code < 500:
                raise SystemExit(f"BOT Не удалось проверить Telegram ({exc}).") from None
            time.sleep(2)

    if Path(store).resolve() == database.resolve():
        raise SystemExit("BOT Для подписок нужен отдельный файл SQLite.")
    members = Members(Path(store), owner)
    if args.check:
        print("BOT Telegram и база подписок готовы. Отправок не было.")
        if database.exists():
            result = read_snapshot(database, alerts=False)
            print("BOT Сохранённая сводка читается." if result != NO_REPORT else "BOT Жду первый отчёт.")
        return

    import fcntl
    directory = Path(os.environ.get("STATE_DIRECTORY", "data/jokes"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "poll.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("BOT Уже запущен другой обработчик команд.") from None
        bot = Bot(token, username, members, database, args.local)
        poll(token, directory / ("offset-" + token.split(":")[0]), lambda: bot.menu(owner), bot.handle)


if __name__ == "__main__":
    main()
