"""Русские анекдоты. Только публичный JSON, без передачи данных чата."""

import hashlib
import json
import random
import time
from http.client import HTTPSConnection, HTTPException

from prime.jokes import clean_joke

SOURCE = "https://github.com/cupertank/anekdot-of-the-day"
BLOB = "21028d236bcd2d44355ba98bf824a9336197feaf"
DIGEST = "92b6c8321926f044d3f4c20a1be32761c673802a4e00155b186e233f6bb5c366"
# Номера проверенных текстов, считая с нуля. Действуют только для указанной версии.
APPROVED = (
    0, 2, 3, 5, 6, 8, 9, 10, 16, 23, 26, 30, 31, 34, 35, 40,
    41, 44, 45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 59, 62, 66,
    68, 74, 75, 76, 78, 79, 86, 88, 89, 90, 91, 96, 99, 100, 106, 108,
    111, 113, 114, 118, 119, 122, 123, 135, 143, 147, 148, 150, 152, 155, 161, 163,
)
LIMIT = 65536
SOURCES = (
    ("api.github.com", f"/repos/cupertank/anekdot-of-the-day/git/blobs/{BLOB}",
     "application/vnd.github.raw+json"),
    ("raw.githubusercontent.com", "/cupertank/anekdot-of-the-day/main/jokes.json", "*/*"),
)


def parse_jokes(raw: bytes) -> list[str]:
    if len(raw) > LIMIT or hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("неизвестная версия подборки")
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) <= max(APPROVED):
        raise ValueError("неполная подборка")
    result = []
    for index in APPROVED:
        text = clean_joke(rows[index])
        if text and text not in result:
            result.append(text)
    if len(result) < 2:
        raise ValueError("недостаточно проверенных текстов")
    return result


def fetch_jokes() -> list[str]:
    """Запрашиваем только известный файл. При отказе API проверяем ту же копию."""
    for host, path, accept in SOURCES:
        conn = HTTPSConnection(host, timeout=3)
        try:
            conn.request("GET", path, headers={"User-Agent": "PrimeMonitor/0.1", "Accept": accept})
            response = conn.getresponse()
            if response.status != 200:
                print(f"RU {host} · HTTP {response.status}")
                continue
            items = parse_jokes(response.read(LIMIT + 1))
            print(f"RU {host} · проверено анекдотов — {len(items)}")
            return items
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            print(f"RU {host} · {type(exc).__name__}")
        finally:
            conn.close()
    raise ValueError("нет проверенной копии анекдотов")


class JokeDeck:
    """Каждый участник проходит свой случайный цикл. В памяти только до перезапуска."""

    def __init__(self):
        self.items = []
        self.remaining = {}
        self.last = {}
        self.retry_after = 0.0

    def pick(self, chat: int) -> str | None:
        if not self.items:
            if time.monotonic() < self.retry_after:
                return None
            try:
                self.items = fetch_jokes()
            except (OSError, HTTPException, ValueError):
                self.retry_after = time.monotonic() + 300
                return None
        queue = self.remaining.setdefault(chat, [])
        if not queue:
            queue.extend(self.items)
            random.shuffle(queue)
            if queue[-1] == self.last.get(chat):
                queue[0], queue[-1] = queue[-1], queue[0]
        self.last[chat] = queue.pop()
        return self.last[chat]


if __name__ == "__main__":
    try:
        fetch_jokes()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
