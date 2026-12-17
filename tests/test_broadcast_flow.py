"""Рассылка и бот читают общие настройки и файлы. Все ответы Telegram имитируются."""

import logging
import os
import time
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs

from prime import bot, cli
from prime.analytics_data import load_analytics_data
from prime.demo import prepare_demo


class BroadcastFlowTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, clear=True, PRIME_TEAM_DB="data/team/members.sqlite3",
                                     PRIME_REPLAY_START="2026-06-21", PRIME_REPLAY_END="2026-06-23"))
        Path(".env").write_text("TELEGRAM_BOT_TOKEN=123:test\nTELEGRAM_CHAT_ID=10\n", encoding="utf-8")
        self.addCleanup(setattr, logging.Formatter, "converter", logging.Formatter.converter)
        self.enterContext(self.assertLogs(level="INFO"))
        prepare_demo(Path("source.sqlite3"))
        self.enterContext(patch("prime.reports.collect_batch", side_effect=lambda days, hour:
                                load_analytics_data("source.sqlite3", days[0], days[-1])))
        self.enterContext(patch("prime.reports.load_exchange_rates", return_value=[]))
        self.api = self.enterContext(patch("prime.bot.telegram", return_value=[]))
        self.sent = []
        self.reject = None
        self.enterContext(patch("prime.telegram.urlopen", side_effect=self.deliver))
        with (patch("sys.argv", ["prime.bot", "--local"]), patch("prime.bot.verify", return_value="demo_bot"),
              patch("prime.bot.poll") as poll):
            bot.main()
        self.handle = poll.call_args.args[-1]

    def deliver(self, url, *, data, **kwargs):
        params = parse_qs(data.decode())
        chat = int(params["chat_id"][0])
        self.sent.append((chat, params["text"][0]))
        if chat == self.reject:
            return BytesIO(b'{"ok":false,"error_code":429}')
        return BytesIO(b'{"ok":true,"result":{"message_id":1}}')

    def request(self, chat, text):
        self.api.reset_mock()
        self.handle({"message": {"chat": {"id": chat, "type": "private"}, "date": int(time.time()),
                                 "text": text, "from": {"id": chat, "is_bot": False}}})
        replies = [c.kwargs for c in self.api.call_args_list if c.args[1] == "sendMessage"]
        self.assertEqual([r["chat_id"] for r in replies], [chat])
        return replies[0]["text"]

    def replay(self, expected=0):
        self.sent.clear()
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(cli.main(["replay"]), expected, out.getvalue())
        return [chat for chat, text in self.sent]

    def test_commands_follow_only_committed_replay_dates(self):
        code = self.request(10, "/invite").split("\n\n")[-2]
        self.request(11, code)
        self.request(12, "/start " + code)
        self.assertEqual(self.replay(), [10, 11, 12])
        previous = self.sent[1][1]
        self.assertEqual(self.request(11, "/report"), previous)
        self.request(11, "/unsubscribe")
        self.reject = 12
        self.assertEqual(self.replay(expected=1), [10, 10, 12, 10])
        current, alert = self.sent[0][1], self.sent[1][1]
        self.assertIn("сбой replay за 2026-06-22", self.sent[-1][1])
        self.assertNotEqual(current, previous)
        self.assertEqual(self.request(11, "/report"), previous)
        self.assertNotIn(alert, self.request(12, "/alerts"))
        self.assertEqual(self.replay(expected=1), [12])
        self.reject = None
        self.assertEqual(self.replay(), [12, 12])
        self.assertEqual(self.request(11, "/report"), current)
        self.assertIn(alert, self.request(12, "/alerts"))
        self.request(11, "/subscribe")
        self.assertEqual(self.replay(), [10, 11, 11, 12])
        self.assertEqual(self.replay(), [])
