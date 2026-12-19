"""Первичная настройка .env в личном терминале. Секреты не выводятся."""

import argparse
import json
import os
import re
import secrets
import sys
from getpass import getpass
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import urlopen

from dotenv import dotenv_values, set_key

ENV = Path(".env")


class ReadError(Exception):
    """Временная ошибка чтения. Текст безопасно показать в терминале."""


def telegram(token: str, method: str, timeout: float = 12):
    """Показать понятную причину сбоя без URL с токеном и без данных чата."""
    name = method.partition("?")[0]
    try:
        with urlopen(f"https://api.telegram.org/bot{token}/{method}", timeout=timeout) as response:
            result = json.load(response)["result"]
            if name == "getUpdates" and not isinstance(result, list):
                raise ValueError
            if name == "getMe" and not isinstance(result["username"], str):
                raise ValueError
            return result
    except HTTPError as exc:
        errors = {
            401: "Telegram отклонил токен. Проверьте его у BotFather.",
            404: "Проверьте токен бота в BotFather.",
            409: "Другой процесс или webhook получает обновления. Используйте отдельного бота.",
            429: "Telegram ограничил запросы. Подождите и повторите настройку.",
        }
        if exc.code != 408 and exc.code < 500:
            hint = errors.get(exc.code, f"HTTP {exc.code}.")
            raise SystemExit(f"Telegram {name}. {hint}") from None
        reason = f"HTTP {exc.code}."
    except (OSError, HTTPException) as exc:
        cause = getattr(exc, "reason", exc)
        reason = ("Истекло время ожидания ответа." if isinstance(cause, TimeoutError)
                  else f"Ошибка соединения ({type(cause).__name__}).")
    except (ValueError, KeyError, TypeError):
        reason = "Некорректный ответ сервера."
    raise ReadError(f"Telegram {name}. {reason}") from None


def find_chat(token: str, expected_bot: str | None = None) -> str:
    """Привязать только личный чат, откуда пришла новая команда с кодом."""
    try:
        username = telegram(token, "getMe")["username"]
    except ReadError as exc:
        raise SystemExit(str(exc)) from None
    if expected_bot and username.lower() != expected_bot.lstrip("@").lower():
        raise SystemExit(f"Этот токен принадлежит @{username}. Скопируйте токен нужного бота.")
    code = secrets.token_hex(4)
    sys.stdout.write(f"Бот @{username}. Откройте https://t.me/{username}?start={code} "
                     "и нажмите «Старт».\n"
                     f"Или отправьте ему в личный чат команду целиком\n/start {code}\n"
                     "Жду до 90 секунд. Нажимать Enter в терминале не нужно.\n")
    sys.stdout.flush()
    deadline = monotonic() + 90
    last_error = None
    while (remaining := deadline - monotonic()) > 0:
        # Не меняем webhook и не подтверждаем чужие обновления через offset.
        wait = max(0, min(5, int(remaining) - 2))
        try:
            updates = telegram(token, f"getUpdates?timeout={wait}", timeout=min(12, remaining))
        except ReadError as exc:
            last_error = str(exc)
            sleep(min(2, remaining))
            continue
        last_error = None
        chats = set()
        for update in updates:
            message = update.get("message", {})
            chat = message.get("chat", {})
            parts = message.get("text", "").split()
            if (chat.get("type") == "private" and type(chat.get("id")) is int
                    and len(parts) == 2 and parts[1] == code
                    and parts[0].lower() in ("/start", f"/start@{username.lower()}")):
                chats.add(chat["id"])
        if len(chats) > 1:
            raise SystemExit("Код пришёл из нескольких чатов. Повторите с новым кодом.")
        if chats:
            return str(chats.pop())
        if len(updates) >= 100:
            raise SystemExit("Очередь обновлений заполнена. Проверьте, что это новый бот проекта.")
        # Если в очереди есть старые сообщения, Telegram отвечает мгновенно.
        if updates or not wait:
            sleep(min(2, remaining))
    if last_error:
        raise SystemExit(f"{last_error} За 90 секунд чат не определён. Повторите настройку.")
    raise SystemExit(f"За 90 секунд код не пришёл. Проверьте, что пишете именно @{username}.")


def main(expected_bot: str | None = None):
    if not sys.stdin.isatty():
        raise SystemExit("Запустите настройку в своём интерактивном терминале.")
    if not Path(".env.example").is_file() or ENV.is_symlink():
        raise SystemExit("Запустите из корня проекта. Файл .env не должен быть ссылкой.")
    if not ENV.exists():
        with ENV.open("xb") as file:
            file.write(Path(".env.example").read_bytes())
    ENV.chmod(0o600)
    values = dotenv_values(ENV, interpolate=False)

    dsn = values.get("PRIME_DSN")
    if not dsn or "ЛОГИН:ПАРОЛЬ" in dsn:
        dsn = getpass("Строка подключения из /db (ввод скрыт) ").strip()
        dsn = dsn.removeprefix("PRIME_DSN=").strip().strip("\"'")
        if not dsn.startswith("postgresql+psycopg://") or "ЛОГИН:ПАРОЛЬ" in dsn:
            raise SystemExit("Нужна строка, которая начинается с postgresql+psycopg://")
        set_key(ENV, "PRIME_DSN", dsn)

    token = values.get("TELEGRAM_BOT_TOKEN")
    if not token:
        token = getpass("Токен нового бота (Enter — пока без Telegram) ").strip()
        if not token:
            sys.stdout.write("База настроена. Для проверки используйте report с --no-telegram.\n")
            return
        if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", token):
            raise SystemExit("Проверьте формат токена BotFather.")
    if not values.get("TELEGRAM_CHAT_ID") or not values.get("TELEGRAM_BOT_TOKEN"):
        chat_id = find_chat(token, expected_bot)
        if not values.get("TELEGRAM_BOT_TOKEN"):
            set_key(ENV, "TELEGRAM_BOT_TOKEN", token)
        set_key(ENV, "TELEGRAM_CHAT_ID", chat_id)
    ENV.chmod(0o600)
    sys.stdout.write("Настройки сохранены в .env. Отчёт ещё не отправлялся.\n")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot", help="Проверить имя бота перед новой привязкой")
    main(parser.parse_args().bot)
