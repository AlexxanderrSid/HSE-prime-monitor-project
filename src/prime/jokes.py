"""Необязательная команда /joke. Отдельный процесс, без импорта аналитики и доступа к SQL."""

import argparse
import html
import json
import os
import random
import re
import socket
import time
import unicodedata
from http.client import HTTPSConnection, HTTPException
from pathlib import Path

from dotenv import dotenv_values

SOURCE = "https://rzhunemogu.ru"
MORE = {"text": "🎲 Ещё один", "callback_data": "prime:joke"}
LOCAL = (
    "— Почему на графике ровная линия?\n— У нас стабильность.\n— А если нажать «Обновить»?\n— Давайте не будем портить квартал.",
    "— Сколько времени займёт отчёт?\n— Две минуты.\n— А почему вчера делал до ночи?\n— Вчера я делал так, чтобы сегодня он занял две минуты.",
    "— Что делает аналитик, когда не может уснуть?\n— Считает овец.\n— А почему всё равно не спит?\n— Вчера их было на одну больше.",
    "На защите спросили, можно ли воспроизвести результат. Я закрыл ноутбук, открыл заново и снова получил ту же ошибку.",
    "— Выручка за ночь удвоилась!\n— А что мы запустили?\n— Ещё один JOIN.",
    "— Я нашёл причину, почему бот шлёт отчёт дважды.\n— Я нашёл причину, почему бот шлёт отчёт дважды.",
    "— Сколько у нас активных пользователей?\n— А тебя считать?\n— Нет.\n— Тогда пока ни одного.",
    "— Дедлайн в пятницу, успеваем?\n— Конечно. Осталось только выбрать пятницу.",
    "— У нас пропали все аномалии!\n— Починили систему?\n— Нет, расширили доверительный интервал.",
    "— Как прошёл отпуск?\n— Отлично. Первый раз за год открыл Excel только для того, чтобы закрыть.",
)
# Грубый отсев для личного чата. Для показа аудитории есть режим --local.
REJECT = re.compile(
    r"@|[<>]|://|www\.|\w\.[a-zа-я]{2,}\b|\+?\d[\d ()-]{8,}\d|"
    r"х[уy][йеияю]|п[ие]зд|бля|(?:^|\W|[ъз])(?:е|ё)б|сука|мудак|хер\b|хрен|"
    r"говн|жоп|секс|порн|член\b|насил|уби[тйв]|смерт|оружи|расист|негр|"
    r"евре|хох[ло]|чукч|чурк|путин|политик|войн|террор", re.I,
)


def clean_joke(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFKC", html.unescape(value))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I).strip()
    if not 10 <= len(text) <= 1500 or not re.search("[А-Яа-яЁё]", text):
        return None
    if REJECT.search(text) or any(unicodedata.category(c).startswith("C") and c not in "\r\n\t" for c in text):
        return None
    return text


def fetch_joke() -> str | None:
    # Только фиксированный публичный URL. Не отправляем запрос пользователя и не идём по редиректам.
    conn = HTTPSConnection("rzhunemogu.ru", timeout=4)
    try:
        conn.request("GET", "/api/randjson?CType=1", headers={
            "Accept": "application/json", "User-Agent": "PrimeMonitor/0.1",
        })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        raw = response.read(16385)
        if len(raw) > 16384:
            raise ValueError("size")
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            raise ValueError("content")
        return clean_joke(data["content"])
    finally:
        conn.close()


_retry_after = 0.0


def choose_joke(previous: str = "", *, local: bool = False) -> str:
    global _retry_after
    last_text = previous.rsplit("\n\n", 1)[0] if previous.endswith(SOURCE) else previous
    if not local and time.monotonic() >= _retry_after:
        try:
            joke = fetch_joke()
            if joke and joke != last_text:
                return f"{joke}\n\nИсточник · {SOURCE}"
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            print(f"JOKE API недоступен ({type(exc).__name__}). Проверяю запас.")
            if os.getenv("PRIME_SOURCE_CACHE"):
                # После тайм-аута не задерживаем каждое нажатие «Ещё один».
                _retry_after = time.monotonic() + 60
    if not local and os.getenv("PRIME_SOURCE_CACHE"):
        from prime.external import source_cache

        saved = source_cache().get("jokes")
        if isinstance(saved, list):
            pool = [s for item in saved[:10] if (s := clean_joke(item)) and s != last_text]
            if pool:
                return f"{random.choice(pool)}\n\nИз запаса API · {SOURCE}"
    return random.choice([joke for joke in LOCAL if joke != last_text])


def request_kind(update: dict, chat_id: int, username: str) -> str | None:
    callback = update.get("callback_query")
    event = callback if isinstance(callback, dict) else update.get("message")
    if not isinstance(event, dict):
        return None
    message = event.get("message") if callback is not None else event
    if not isinstance(message, dict):
        return None
    chat, sender = message.get("chat"), event.get("from")
    if not isinstance(chat, dict) or chat.get("type") != "private" or chat.get("id") != chat_id:
        return None
    if not isinstance(sender, dict) or sender.get("id") != chat_id or sender.get("is_bot") is not False:
        return None
    if callback is not None:
        if event.get("data") == MORE["callback_data"] and isinstance(event.get("id"), str) and event["id"]:
            return "button"
    else:
        text = message.get("text")
        if isinstance(text, str) and text.strip().lower() in ("/joke", "/joke@" + username.lower()):
            return "command"
    return None


class TelegramError(Exception):
    """Только код и пауза. URL, токен и ответы Telegram не попадают в журнал."""

    def __init__(self, code: int = 0, pause: int = 0):
        self.code = code
        self.pause = pause
        super().__init__(f"HTTP {code}" if code else "ошибка связи")


def telegram(token: str, method: str, **params):
    conn = HTTPSConnection("api.telegram.org", timeout=params.get("timeout", 0) + 10)
    try:
        conn.request("POST", f"/bot{token}/{method}", json.dumps(params),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read(2_000_000))
        if not isinstance(data, dict):
            raise TelegramError()
        if response.status != 200 or data.get("ok") is not True or "result" not in data:
            pause = data.get("parameters", {}).get("retry_after", 0)
            raise TelegramError(response.status, int(pause))
        return data["result"]
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, RecursionError):
        raise TelegramError() from None
    finally:
        conn.close()


def verify(token: str, expected: str, chat_id: int) -> str:
    me = telegram(token, "getMe")
    username = me.get("username") if isinstance(me, dict) else None
    if not isinstance(username, str) or not username or (expected and username.lower() != expected.lower()):
        raise SystemExit("JOKE Проверь имя бота и настройки Telegram.")
    hook = telegram(token, "getWebhookInfo")
    if not isinstance(hook, dict) or hook.get("url") != "":
        raise SystemExit("JOKE У бота уже настроен webhook или его статус неизвестен. Ничего не меняю.")
    chat = telegram(token, "getChat", chat_id=chat_id)
    if not isinstance(chat, dict) or chat.get("type") != "private" or chat.get("id") != chat_id:
        raise SystemExit("JOKE Telegram не подтвердил привязанный личный чат.")
    return username


def add_menu(token: str, chat_id: int):
    scope = {"type": "chat", "chat_id": chat_id}
    commands = telegram(token, "getMyCommands", scope=scope)
    if commands == []:
        commands = telegram(token, "getMyCommands", scope={"type": "all_private_chats"})
    if commands == []:
        commands = telegram(token, "getMyCommands")
    if not isinstance(commands, list) or not all(isinstance(c, dict) for c in commands):
        return
    if len(commands) < 100 and not any(c.get("command") == "joke" for c in commands):
        telegram(token, "setMyCommands", scope=scope,
                 commands=commands + [{"command": "joke", "description": "Случайный анекдот 🎲"}])


def notify_ready():
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"READY=1", "\0" + address[1:] if address.startswith("@") else address)
    print("BOT READY — приём команд запущен.")


def listen(token: str, chat_id: int, username: str, state: Path, local: bool):
    previous = ""

    def handle(update):
        nonlocal previous
        kind = request_kind(update, chat_id, username)
        if kind is None:
            return
        if kind == "button":
            telegram(token, "answerCallbackQuery", callback_query_id=update["callback_query"]["id"])
        answer = choose_joke(previous, local=local)
        telegram(token, "sendMessage", chat_id=chat_id, text=answer,
                 link_preview_options={"is_disabled": True},
                 reply_markup={"inline_keyboard": [[MORE]]})
        previous = answer
        print("JOKE Отправлен ответ из " + ("API." if answer.endswith(SOURCE) else "резерва."))
        time.sleep(1)

    poll(token, state, lambda: add_menu(token, chat_id), handle)


def poll(token: str, state: Path, on_ready, handle):
    """Один getUpdates для всех команд. Не журналируем сообщения и персональные данные."""
    offset = 0
    if state.exists() and time.time() - state.stat().st_mtime < 86400:
        offset = int(state.read_text())
    ready = False
    wait = 2
    while True:
        try:
            # После долгого простоя Telegram может начать нумерацию с другого числа.
            if offset and time.time() - state.stat().st_mtime > 86400:
                offset = 0
            updates = telegram(token, "getUpdates", offset=offset, timeout=20 if ready else 1,
                               allowed_updates=["message", "callback_query"], limit=10)
            if not isinstance(updates, list):
                raise TelegramError()
            if not ready:
                notify_ready()
                ready = True
                try:
                    on_ready()
                except TelegramError:
                    print("JOKE Не удалось обновить меню. Введите команду вручную.")
            wait = 2
            for update in updates:
                if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                    continue
                if update["update_id"] < offset:
                    continue
                # Сохраняем номер до отправки. При обрыве связи не шлём тот же ответ повторно.
                offset = update["update_id"] + 1
                tmp = state.with_suffix(".tmp")
                tmp.write_text(str(offset))
                tmp.replace(state)
                if "message" in update:
                    msg = update["message"]
                    sent = msg.get("date") if isinstance(msg, dict) else None
                    if type(sent) is not int or time.time() - sent > 300:
                        continue
                handle(update)
        except TelegramError as exc:
            if exc.code in (401, 404, 409):
                raise SystemExit(f"JOKE Telegram {exc}. Проверь токен и другие процессы getUpdates.") from None
            print(f"BOT Telegram — {exc}. Возобновляю приём команд.")
            time.sleep(max(exc.pause, wait))
            wait = min(wait * 2, 60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="проверка без отправок и чтения чата")
    parser.add_argument("--bot", default="", help="ожидаемое имя бота без @")
    parser.add_argument("--local", action="store_true", help="только встроенные шутки")
    args = parser.parse_args()
    settings = dotenv_values(".env", interpolate=False)
    token = settings.get("TELEGRAM_BOT_TOKEN") or ""
    chat = settings.get("TELEGRAM_CHAT_ID") or ""
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(r"[1-9][0-9]{0,15}", chat):
        raise SystemExit("JOKE Нужны настройки Telegram и личного чата в .env.")
    del settings
    for attempt in range(2):
        try:
            username = verify(token, args.bot, int(chat))
            break
        except TelegramError as exc:
            if attempt or 400 <= exc.code < 500:
                raise SystemExit(f"JOKE Telegram — {exc}. Не удалось проверить бота.") from None
            time.sleep(2)
    if args.check:
        print("JOKE Telegram OK. Подтверждены бот и личный чат, webhook отсутствует.")
        if not args.local:
            try:
                joke = fetch_joke()
                print("JOKE API OK." if joke else "JOKE API OK. Пробный текст отсеян фильтром.")
            except (OSError, HTTPException, ValueError, RecursionError) as exc:
                reason = str(exc) if type(exc) is ValueError and re.fullmatch(r"HTTP [0-9]{3}", str(exc)) else type(exc).__name__
                print(f"JOKE API недоступен ({reason}). Есть местный резерв.")
        return

    import fcntl  # Локальный запуск на macOS или Linux, на сервере один процесс systemd.
    directory = Path(os.environ.get("STATE_DIRECTORY", "data/jokes"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "poll.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("JOKE Обработчик уже запущен.") from None
        listen(token, int(chat), username, directory / ("offset-" + token.split(":")[0]), args.local)


if __name__ == "__main__":
    main()
