"""Регистрация в личном чате и подписка на рассылку ПРАЙМ."""

import hashlib
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60
MAX_COUNTERS = 1024


def _check_chat(chat: int) -> None:
    if type(chat) is not int or not 0 < chat < 2**63:
        raise ValueError("Нужен положительный целочисленный ID личного чата")


class Members:
    def __init__(self, path: Path, owner: int):
        _check_chat(owner)
        self.owner = owner
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("Для подписок нужен обычный файл SQLite") from None
        with self._db(write=True, initialize=True) as db:
            db.execute("INSERT OR IGNORE INTO members VALUES (?, 1)", (owner,))

    @contextmanager
    def _db(self, *, write=False, initialize=False):
        # Бот и планировщик могут работать одновременно. Сериализуем изменения
        # до первого чтения, чтобы два /start не создали две регистрации.
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if initialize:
                db.execute("""CREATE TABLE IF NOT EXISTS team (
                    id INTEGER PRIMARY KEY CHECK(id=1), owner INTEGER NOT NULL, digest BLOB)""")
                db.execute("""CREATE TABLE IF NOT EXISTS members (
                    chat INTEGER PRIMARY KEY, active INTEGER NOT NULL CHECK(active IN (0, 1)))""")
                db.execute("""CREATE TABLE IF NOT EXISTS failures (
                    chat INTEGER UNIQUE NOT NULL, attempts INTEGER NOT NULL, expires INTEGER NOT NULL)""")
                db.execute("INSERT OR IGNORE INTO team(id,owner) VALUES (1,?)", (self.owner,))
            if db.execute("SELECT owner FROM team WHERE id=1").fetchone() != (self.owner,):
                raise ValueError("Эта база подписок привязана к другому владельцу")
            yield db

    def issue_code(self) -> str:
        """Вернуть новый код один раз. В SQLite остаётся только хеш 144-битного секрета."""
        code = secrets.token_urlsafe(18)
        with self._db(write=True) as db:
            db.execute("UPDATE team SET digest=? WHERE id=1", (hashlib.sha256(code.encode()).digest(),))
        return code

    def has_code(self) -> bool:
        with self._db() as db:
            return bool(db.execute("SELECT digest IS NOT NULL FROM team").fetchone()[0])

    def join(self, chat: int, code: str) -> str:
        """Первая регистрация включает рассылку. Повторный вход сохраняет выбор участника."""
        _check_chat(chat)
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM members WHERE chat=?", (chat,)).fetchone():
                return "known"
            now = int(time.time())
            db.execute("DELETE FROM failures WHERE expires<=?", (now,))
            row = db.execute("SELECT attempts FROM failures WHERE chat=?", (chat,)).fetchone()
            attempts = row[0] if row else 0
            if attempts >= MAX_ATTEMPTS:
                return "limited"
            digest = db.execute("SELECT digest FROM team").fetchone()[0]
            if digest and isinstance(code, str) and code.isascii() and secrets.compare_digest(
                digest, hashlib.sha256(code.encode()).digest()
            ):
                db.execute("INSERT INTO members VALUES (?, 1)", (chat,))
                db.execute("DELETE FROM failures WHERE chat=?", (chat,))
                return "joined"
            db.execute("""INSERT INTO failures VALUES (?,1,?)
                          ON CONFLICT(chat) DO UPDATE SET attempts=attempts+1""",
                       (chat, now + WINDOW_SECONDS))
            db.execute("""DELETE FROM failures WHERE rowid IN
                          (SELECT rowid FROM failures ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                       (MAX_COUNTERS,))
            return "limited" if attempts + 1 >= MAX_ATTEMPTS else "invalid"

    def status(self, chat: int) -> bool | None:
        _check_chat(chat)
        with self._db() as db:
            row = db.execute("SELECT active FROM members WHERE chat=?", (chat,)).fetchone()
            return bool(row[0]) if row else None

    def subscribe(self, chat: int, active: bool) -> bool:
        _check_chat(chat)
        if type(active) is not bool:
            raise ValueError("Для подписки нужен логический флаг")
        with self._db(write=True) as db:
            return bool(db.execute("UPDATE members SET active=? WHERE chat=?", (active, chat)).rowcount)

    def recipients(self) -> list[int]:
        with self._db() as db:
            rows = db.execute("SELECT chat FROM members WHERE active=1 ORDER BY chat=? DESC, chat",
                              (self.owner,))
            return [row[0] for row in rows]

    def revoke(self, chat: int) -> bool:
        """Удалить участника. Чтобы старый код нельзя было использовать снова, смените его."""
        _check_chat(chat)
        with self._db(write=True) as db:
            return bool(db.execute("DELETE FROM members WHERE chat=? AND chat<>?",
                                   (chat, self.owner)).rowcount)
