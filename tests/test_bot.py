"""Личный чат Telegram с тестовыми сообщениями и настоящими локальными БД."""

import json
import sqlite3
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prime.bot import Bot
from prime.jokes import LOCAL
from prime.members import Members


def snapshot(day: date, label: str) -> dict:
    metrics = ("revenue", "average_payment", "new_subscriptions", "cancellations", "active_subscriptions")
    target = (day - timedelta(days=1)).isoformat()
    key = "business:cancellations_spike"
    return {
        "report_date": day.isoformat(), "day": target, "demo": False,
        "daily": [{"metric": name, "current": 42, "relative_change_pct": None} for name in metrics],
        "weekly": [{"metric": "revenue", "current": 294, "relative_change_pct": None}],
        "checks": [], "factors": {"status": "unavailable", "reason": f"Фактор {label}"},
        "rate": {"status": "ok", "rub_per_usd": "75.00"},
        "statuses": {key: "anomaly"},
        "alerts": [{"message": f"Сигнал {label}", "key": key, "status": "anomaly",
                    "day": target, "category": "business"}],
    }


class BotTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.members = Members(Path(tmp.name) / "members.sqlite3", owner=42)
        self.code = self.members.issue_code()
        self.db = Path(tmp.name) / "prime.sqlite3"
        # Более поздний backfill не должен раскрывать будущие даты симуляции.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                CREATE TABLE reports (report_date TEXT PRIMARY KEY, payload TEXT);
                CREATE TABLE replay_state (id INTEGER PRIMARY KEY, last_success TEXT);
                CREATE TABLE deliveries (report_date TEXT, kind TEXT, sent_at TEXT);
                INSERT INTO replay_state VALUES (1, '2026-04-10');
                INSERT INTO deliveries VALUES ('2026-04-10', 'summary', CURRENT_TIMESTAMP);
            """)
            for day, label in ((10, "ALPHA"), (25, "OMEGA")):
                data = snapshot(date(2026, 4, day), label)
                db.execute("INSERT INTO reports VALUES (?, ?)", (data["report_date"], json.dumps(data)))

        def api(token, method, **params):
            if method == "getMyCommands":
                return []
            if method == "sendMessage":
                return {"message_id": 101}
            return True

        self.api = self.enterContext(patch("prime.bot.telegram", side_effect=api))
        self.enterContext(patch("prime.jokes.fetch_joke", side_effect=AssertionError("Внешний запрос")))
        self.bot = Bot("test", "prime_bot", self.members, self.db, local=True)

    def send(self, text, chat=7, *, sender=None, kind="private", is_bot=False, button=False):
        self.api.reset_mock()
        user = {"id": chat if sender is None else sender, "is_bot": is_bot}
        message = {"chat": {"id": chat, "type": kind}, "date": int(time.time()), "message_id": 15}
        if button:
            update = {"callback_query": {"message": message, "from": user, "id": "q", "data": text}}
        else:
            update = {"message": {**message, "from": user, "text": text}}
        self.bot.handle(update)
        replies = [c.kwargs for c in self.api.call_args_list if c.args[1] == "sendMessage"]
        for reply in replies:
            self.assertEqual(int(reply["chat_id"]), chat)
            self.assertNotIn(self.code, reply["text"])
        return "\n".join(reply["text"] for reply in replies)

    def test_registration_in_two_steps_and_by_start_link(self):
        self.assertTrue(self.send("/start"))
        self.assertIsNone(self.members.status(7))
        self.send("/start incorrect")
        self.assertIsNone(self.members.status(7))
        self.send("/start")
        self.assertTrue(self.send(self.code))
        self.assertTrue(self.send(f"/start {self.code}", chat=8))
        self.assertEqual(self.members.recipients(), [42, 7, 8])
        help_text = self.send("/help")
        for name in ("report", "alerts", "subscribe", "unsubscribe", "joke", "help", "start"):
            self.assertIn("/" + name, help_text)
        self.assertNotIn("/invite", help_text)
        self.assertEqual(self.members.recipients(), [42, 7, 8])

    def test_owner_issues_and_rotates_code_without_echoing_or_logging_it(self):
        members = Members(self.db.parent / "fresh.sqlite3", owner=42)
        self.bot = Bot("test", "prime_bot", members, self.db, local=True)
        first, second = "aB" * 12, "Cd" * 12
        log = StringIO()
        with (
            patch("prime.members.secrets.token_urlsafe", side_effect=[first, second]) as issue,
            redirect_stdout(log), redirect_stderr(log), self.assertNoLogs("prime", level="DEBUG"),
        ):
            self.send("/invite", chat=7)
            self.assertFalse(members.has_code())
            self.assertIn(first, self.send("/invite", chat=42))
            self.assertNotIn(first, self.send("/invite", chat=42))
            self.assertNotIn(first, self.send("/help", chat=42))
            self.assertNotIn(first, self.send("/start " + first, chat=7))
            self.assertIs(members.status(7), True)
            self.assertNotIn(first, self.send("/help", chat=7))
            self.assertNotIn(second, self.send("/invite new", chat=7))
            self.assertEqual(issue.call_count, 1)
            self.assertIn(second, self.send("/invite new", chat=42))
            self.assertNotIn(second, self.send("/help", chat=42))
            self.assertNotIn(first, self.send("/start " + first, chat=8))
            self.assertIsNone(members.status(8))
            self.assertNotIn(second, self.send("/start " + second, chat=8))
            self.assertEqual(members.recipients(), [42, 7, 8])
        self.assertNotIn(first, log.getvalue())
        self.assertNotIn(second, log.getvalue())

    def test_commands_require_membership(self):
        for command in ("/report", "/alerts", "/subscribe", "/joke", "prime:joke"):
            with self.subTest(command=command):
                reply = self.send(command, button=command == "prime:joke")
                self.assertNotIn("ALPHA", reply)
                self.assertNotIn("OMEGA", reply)
                self.assertFalse(any(joke in reply for joke in LOCAL))
                self.assertIsNone(self.members.status(7))

    def test_private_chat_and_matching_sender_are_required(self):
        for arguments in ({"sender": 99}, {"kind": "group"}, {"kind": "supergroup"}, {"is_bot": True}):
            with self.subTest(**arguments):
                self.send(f"/start {self.code}", **arguments)
                self.assertIsNone(self.members.status(7))
                self.assertFalse(self.send("/report", chat=42, **arguments))
                self.assertFalse(self.send("prime:joke", chat=42, button=True, **arguments))

    def test_unsubscribed_member_can_still_request_saved_data(self):
        self.members.join(7, self.code)
        self.assertTrue(self.send("/unsubscribe"))
        self.assertEqual(self.members.recipients(), [42])
        self.send("/start")
        self.assertIs(self.members.status(7), False)
        before = self.db.read_bytes()
        for command, marker in (("/report", "Фактор ALPHA"), ("/alerts", "Сигнал ALPHA")):
            reply = self.send(command)
            self.assertIn(marker, reply)
            self.assertNotIn("OMEGA", reply)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertIs(self.members.status(7), False)
        self.assertTrue(self.send("/subscribe"))
        self.assertEqual(self.members.recipients(), [42, 7])

    @patch("prime.joke_api.fetch_jokes")
    def test_remote_jokes_reuse_one_download_and_require_membership(self, fetch):
        self.bot.local = False
        fetch.return_value = ["Первая шутка из сборника", "Вторая шутка из сборника"]
        self.send("/joke")
        fetch.assert_not_called()
        self.members.join(7, self.code)
        first = self.send("/joke")
        second = self.send("prime:joke", button=True)
        self.assertIn("Анекдот дня", first)
        self.assertNotEqual(first, second)
        self.assertEqual({s.split("\n\n")[0] for s in (first, second)}, set(fetch.return_value))
        self.members.revoke(7)
        self.assertNotIn("Анекдот дня", self.send("prime:joke", button=True))
        fetch.assert_called_once_with()

    @patch("prime.joke_api.fetch_jokes", side_effect=ValueError("нет источника"))
    def test_source_error_keeps_other_commands_and_local_jokes(self, fetch):
        self.bot.local = False
        self.members.join(7, self.code)
        self.assertIn(self.send("/joke"), LOCAL)
        self.assertIn("ALPHA", self.send("/report"))
        self.assertIn(self.send("prime:joke", button=True), LOCAL)
        fetch.assert_called_once_with()

    def test_joke_and_repeat_button_recheck_access(self):
        self.members.join(7, self.code)
        joke = self.send("/joke")
        self.assertTrue(any(item in joke for item in LOCAL))
        self.assertIn("prime:joke", repr(self.api.call_args_list))
        second = self.send("prime:joke", button=True)
        self.assertTrue(any(item in second for item in LOCAL))
        self.assertNotEqual(joke, second)
        self.assertTrue(any(c.args[1] == "answerCallbackQuery" for c in self.api.call_args_list))
        self.members.revoke(7)
        reply = self.send("prime:joke", button=True)
        self.assertFalse(any(item in reply for item in LOCAL))
        self.assertNotIn("ALPHA", self.send("/report"))

    def test_alerts_list_an_incident_once_from_its_first_day(self):
        earlier = snapshot(date(2026, 4, 9), "FIRST")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO reports VALUES (?, ?)", (earlier["report_date"], json.dumps(earlier)))
            db.execute("INSERT INTO deliveries VALUES ('2026-04-09', 'summary', CURRENT_TIMESTAMP)")
        reply = self.send("/alerts", chat=42)
        self.assertEqual(reply.count("Сигнал FIRST"), 1)
        self.assertNotIn("ALPHA", reply)
        self.assertNotIn("OMEGA", reply)

    def test_missing_database_does_not_create_empty_file(self):
        self.db.unlink()
        for command in ("/report", "/alerts"):
            self.assertTrue(self.send(command, chat=42))
            self.assertFalse(self.db.exists())
