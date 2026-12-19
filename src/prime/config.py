"""Подключение к учебной базе ПРАЙМ.

Строка подключения живёт в файле .env, а не в коде. Причина простая:
ноутбук вы покажете преподавателю, выложите на GitHub, отправите
однокурснику — и пароль поедет вместе с ним. Файл .env закрыт
в .gitignore и не уедет никуда.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from dotenv import find_dotenv, load_dotenv

if TYPE_CHECKING:
    from sqlalchemy import Engine


def load_environment() -> None:
    """Прочитать настройки из ближайшего .env."""
    load_dotenv(find_dotenv(usecwd=True))


def get_engine() -> Engine:
    """Вернуть движок SQLAlchemy к базе ПРАЙМ.

    Файл .env ищется вверх по дереву от текущей папки, поэтому функция
    работает и из корня проекта, и из notebooks/.
    """
    load_environment()

    dsn = os.environ.get("PRIME_DSN")
    if not dsn or "ЛОГИН:ПАРОЛЬ" in dsn:
        raise RuntimeError(
            "Не найдена переменная PRIME_DSN. "
            "Скопируйте .env.example в .env и впишите строку, "
            "которую выдал бот курса по команде /db."
        )

    from sqlalchemy import create_engine

    return create_engine(dsn, hide_parameters=True, connect_args={"connect_timeout": 12})
