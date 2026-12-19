"""Мастер настройки использует только чат с введённым кодом."""

import json
import unittest
from contextlib import chdir, redirect_stdout
from http.client import IncompleteRead
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from dotenv import dotenv_values

from scripts import configure


def response(result):
    return BytesIO(json.dumps({"ok": True, "result": result}).encode())


def message(chat_id, text="/start f00d", kind="private"):
    return {"message": {"text": text, "chat": {"id": chat_id, "type": kind}}}


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path(".env.example").write_text("PRIME_DSN=ЛОГИН:ПАРОЛЬ\nPRIME_SCHEMA=test\n")
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.pause = self.enterContext(patch.object(configure, "sleep"))
        self.bot = response({"username":"PrimeBot"})
        self.nonce = self.enterContext(patch("secrets.token_hex", return_value="f00d"))
        self.http = self.enterContext(patch.object(configure, "urlopen"))
        self.dsn = "postgresql+psycopg://test:placeholder@localhost/db"
        self.ask = self.enterContext(patch.object(configure, "getpass",
                                                  side_effect=[self.dsn, "12:example"]))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_selects_correct_chat_and_preserves_settings(self):
        self.http.side_effect = [
            self.bot, response([]), response([message(1, "/start")]),
            response([message(2, kind="group"), message(3, " /start@PrimeBot   f00d ")]),
        ]
        configure.main("primebot")
        configure.main()
        self.assertEqual(self.http.call_count, 4)
        self.pause.assert_called_once_with(2)
        values = dotenv_values(".env")
        self.assertEqual(values["TELEGRAM_CHAT_ID"], "3")
        self.assertEqual(values["PRIME_SCHEMA"], "test")
        self.assertEqual(values["PRIME_DSN"], self.dsn)
        self.assertEqual(Path(".env").stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.dsn, self.output.getvalue())
        self.assertNotIn("12:example", self.output.getvalue())

    def test_unknown_chat_does_not_store_token(self):
        self.http.side_effect = [self.bot, response([message(1, "/start abc")])]
        with patch.object(configure, "monotonic", side_effect=[0, 1, 91]):
            with self.assertRaisesRegex(SystemExit, "90 секунд"):
                configure.main()
        self.assertFalse(dotenv_values(".env").get("TELEGRAM_BOT_TOKEN"))
        self.assertEqual(dotenv_values(".env")["PRIME_DSN"], self.dsn)

    def test_existing_database_needs_only_token(self):
        Path(".env").write_text(f"PRIME_DSN={self.dsn}\n")
        self.ask.side_effect = ["12:example"]
        self.http.side_effect = [self.bot, response([message(17)])]
        configure.main("@PrimeBot")
        self.ask.assert_called_once()
        self.assertEqual(dotenv_values(".env")["PRIME_DSN"], self.dsn)
        self.assertEqual(dotenv_values(".env")["TELEGRAM_CHAT_ID"], "17")

    def test_wrong_bot(self):
        self.http.side_effect = [self.bot]
        with self.assertRaisesRegex(SystemExit, "@PrimeBot"):
            configure.main("OtherBot")
        self.http.assert_called_once()
        self.assertFalse(dotenv_values(".env").get("TELEGRAM_CHAT_ID"))

    def test_ambiguous_chat(self):
        self.http.side_effect = [self.bot, response([message(12), message(13)])]
        with self.assertRaisesRegex(SystemExit, "нескольких"):
            configure.main()
        self.assertFalse(dotenv_values(".env").get("TELEGRAM_CHAT_ID"))

    def test_temporary_read_errors_keep_the_same_code(self):
        self.http.side_effect = [
            self.bot, TimeoutError("12:example"), IncompleteRead(b"12:example"),
            HTTPError("12:example", 503, "12:example", {}, None),
            BytesIO(b"bad json: 12:example"), response([message(17)]),
        ]
        configure.main()
        self.nonce.assert_called_once_with(4)
        self.assertEqual(self.pause.call_count, 4)
        self.assertEqual(dotenv_values(".env")["TELEGRAM_CHAT_ID"], "17")
        self.assertNotIn("12:example", self.output.getvalue())

    def test_deadline_reports_safe_cause_without_saving_token(self):
        self.http.side_effect = [self.bot, URLError(TimeoutError("12:example"))]
        with patch.object(configure, "monotonic", side_effect=[0, 80, 90]):
            with self.assertRaisesRegex(SystemExit, "getUpdates.*время") as err:
                configure.main()
        self.assertNotIn("12:example", str(err.exception) + self.output.getvalue())
        self.assertFalse(dotenv_values(".env").get("TELEGRAM_BOT_TOKEN"))
        self.assertEqual(dotenv_values(".env")["PRIME_DSN"], self.dsn)
        self.assertLessEqual(self.http.call_args.kwargs["timeout"], 10)

    def test_fatal_http_errors_stop_immediately(self):
        for code, hint in ((401, "BotFather"), (409, "webhook"), (429, "Подождите")):
            with self.subTest(code=code):
                self.http.side_effect = [
                    response({"username":"PrimeBot"}),
                    HTTPError("12:example", code, "12:example", {}, None),
                ]
                with self.assertRaisesRegex(SystemExit, f"getUpdates.*{hint}") as err:
                    configure.find_chat("12:example")
                self.assertNotIn("12:example", str(err.exception))
        self.pause.assert_not_called()

    def test_queue_limit(self):
        self.http.side_effect = [self.bot, response([message(1,"/start")] * 100)]
        with self.assertRaisesRegex(SystemExit, "Очередь"):
            configure.main()

    def test_skip_telegram(self):
        self.ask.side_effect = ["PRIME_DSN=" + self.dsn, ""]
        configure.main()
        self.http.assert_not_called()
        self.assertEqual(dotenv_values(".env")["PRIME_DSN"], self.dsn)
