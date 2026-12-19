"""Подборка русских анекдотов. Сеть и содержимое архива имитируются."""

import hashlib
import json
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from prime import joke_api


JOKES = ["— Это релиз?\n— Пока репетиция.", "День начался с проверки графика.",
         "Аналитик первым делом выбрал кофе."]
RAW = json.dumps([
    JOKES[0].replace("\n", "<br>"), "Текст вне одобренной подборки.", JOKES[1],
    JOKES[0], "Реклама на https://example.org", JOKES[2],
], ensure_ascii=False).encode()


def response(raw=RAW, status=200):
    reply = Mock(status=status)
    reply.read.side_effect = BytesIO(raw).read
    return reply


class JokeSourceTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(joke_api, "DIGEST", hashlib.sha256(RAW).hexdigest()))
        self.enterContext(patch.object(joke_api, "APPROVED", (0, 2, 3, 4, 5)))
        self.https = self.enterContext(patch.object(joke_api, "HTTPSConnection"))
        self.conn = self.https.return_value

    def test_only_approved_cleaned_unique_text(self):
        self.assertCountEqual(joke_api.parse_jokes(RAW), JOKES)
        with self.assertRaises(ValueError):
            joke_api.parse_jokes(RAW + b" ")
        for raw in (b"{}", b"[]", b"[null,null,null,null,null,null]"):
            with patch.object(joke_api, "DIGEST", hashlib.sha256(raw).hexdigest()), self.assertRaises(ValueError):
                joke_api.parse_jokes(raw)

    def test_public_blob_request(self):
        self.conn.getresponse.return_value = response()
        self.assertCountEqual(joke_api.fetch_jokes(), JOKES)
        self.assertEqual(self.https.call_args.args[0], "api.github.com")
        self.assertGreater(self.https.call_args.kwargs["timeout"], 0)
        method, path = self.conn.request.call_args.args[:2]
        self.assertEqual(method, "GET")
        self.assertRegex(path, r"^/repos/cupertank/anekdot-of-the-day/git/blobs/[a-f0-9]{40}$")
        headers = self.conn.request.call_args.kwargs["headers"]
        self.assertEqual(headers["Accept"], "application/vnd.github.raw+json")
        self.assertNotIn("Authorization", headers)
        self.conn.close.assert_called_once()

    def test_timeout_redirect_and_modified_data_try_fixed_mirror(self):
        for first in (TimeoutError(), response(status=302), response(RAW + b" ")):
            with self.subTest(first=first):
                self.conn.getresponse.side_effect = [first, response()]
                self.assertCountEqual(joke_api.fetch_jokes(), JOKES)
                self.assertEqual(self.https.call_args.args[0], "raw.githubusercontent.com")
                self.assertEqual(self.conn.request.call_args.args[:2],
                                 ("GET", "/cupertank/anekdot-of-the-day/main/jokes.json"))

    def test_neither_source_can_bypass_validation(self):
        big = RAW.ljust(65537)
        for status, raw, expected in [(503, RAW, RAW), (200, RAW + b" ", RAW), (200, big, big)]:
            with self.subTest(status=status, size=len(raw)):
                self.conn.getresponse.side_effect = [response(raw, status), response(raw, status)]
                # Для большого файла верна даже сумма. Должен сработать отдельный лимит.
                digest = hashlib.sha256(expected).hexdigest()
                with patch.object(joke_api, "DIGEST", digest), self.assertRaises((OSError, ValueError)):
                    joke_api.fetch_jokes()


@patch.object(joke_api, "fetch_jokes")
class JokeDeckTest(unittest.TestCase):
    @patch.object(joke_api.random, "shuffle")
    def test_each_chat_cycles_independently_on_one_download(self, shuffle, fetch):
        fetch.return_value = JOKES.copy()
        deck = joke_api.JokeDeck()
        fetch.assert_not_called()
        # Одинаковая перестановка должна дать каждому один и тот же первый текст.
        first = deck.pick(10)
        self.assertEqual(deck.pick(20), first)
        for chat in (10, 20):
            batch = [first, deck.pick(chat), deck.pick(chat)]
            self.assertCountEqual(batch, JOKES)
            # Разворот провоцирует повтор на границе двух циклов.
            shuffle.side_effect = list.reverse
            self.assertNotEqual(batch[-1], deck.pick(chat))
        fetch.assert_called_once()

    @patch.object(joke_api.time, "monotonic", return_value=100)
    def test_failure_cooldown_shared_across_chats(self, clock, fetch):
        fetch.side_effect = [TimeoutError(), JOKES.copy()]
        deck = joke_api.JokeDeck()
        self.assertIsNone(deck.pick(10))
        clock.return_value = 399
        self.assertIsNone(deck.pick(20))
        fetch.assert_called_once()
        clock.return_value = 401
        self.assertIn(deck.pick(20), JOKES)
        self.assertEqual(fetch.call_count, 2)
