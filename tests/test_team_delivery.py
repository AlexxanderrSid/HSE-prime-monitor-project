"""Командный replay с настоящими SQLite, синтетическими агрегатами и имитацией Telegram."""

import logging
import os
import sqlite3
import unittest
from contextlib import chdir, closing, redirect_stderr, redirect_stdout
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from prime.analytics_data import load_analytics_data
from prime.cli import main
from prime.demo import prepare_demo
from prime.members import Members
from prime.reports import timeline
from prime.telegram import format_report, recipient_tag


OWNER, FIRST, SECOND = 830000001, 830000002, 830000003


def confirmed():
    return BytesIO(b'{"ok":true,"result":{"message_id":1}}')


class TeamDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path(".env").touch()
        self.enterContext(patch.dict(os.environ, clear=True, PRIME_DATA_PATH="monitor.sqlite3",
                                     PRIME_REPLAY_START="2026-06-22", PRIME_REPLAY_END="2026-06-23",
                                     TELEGRAM_BOT_TOKEN="test-secret", TELEGRAM_CHAT_ID=str(OWNER),
                                     PRIME_TEAM_DB="members.sqlite3"))
        self.addCleanup(setattr, logging.Formatter, "converter", logging.Formatter.converter)
        self.logs = self.enterContext(self.assertLogs(level="INFO"))
        self.team = Members(Path("members.sqlite3"), OWNER)
        self.code = self.team.issue_code()
        self.team.join(FIRST, self.code)
        self.team.join(SECOND, self.code)
        prepare_demo(Path("source.sqlite3"))
        self.db = self.enterContext(closing(sqlite3.connect("monitor.sqlite3")))
        self.load = self.enterContext(patch(
            "prime.reports.collect_batch",
            side_effect=lambda days, hour: load_analytics_data("source.sqlite3", days[0], days[-1])))
        self.rates = self.enterContext(patch("prime.reports.load_exchange_rates", return_value=[]))
        self.http = self.enterContext(patch("prime.telegram.urlopen", side_effect=lambda *_a, **_kw: confirmed()))

    def command(self, cmd="replay", expected=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = main(cmd.split())
        self.assertEqual(result, expected, output.getvalue())

    def recipients(self):
        return [int(parse_qs(c.kwargs["data"].decode())["chat_id"][0]) for c in self.http.call_args_list]

    def cursor(self):
        return self.db.execute("SELECT last_success FROM replay_state").fetchone()

    def test_owner_history_and_distinct_incidents(self):
        self.command("report --date 2026-06-22")
        self.assertEqual(self.recipients(), [OWNER, OWNER])
        self.http.reset_mock()
        self.command()
        self.assertEqual(self.recipients(), [FIRST, FIRST, SECOND, SECOND])
        self.http.reset_mock()
        self.command()
        # Продолжение того же инцидента. Каждому уходит только сводка.
        self.assertEqual(self.recipients(), [OWNER, FIRST, SECOND])
        labels = str(self.db.execute("SELECT kind FROM deliveries").fetchall())
        self.assertIn(f"member:{recipient_tag(FIRST)}:summary", labels)
        for secret in (str(OWNER), str(FIRST), str(SECOND), self.code, "test-secret"):
            self.assertNotIn(secret, labels + str(self.logs.output))

    def test_new_participant_receives_current_incident_once(self):
        self.team.subscribe(OWNER, False)
        self.team.revoke(SECOND)
        self.command("replay --no-telegram")
        self.command("replay --offline")
        self.http.assert_not_called()
        self.assertIsNone(self.cursor())
        self.command()
        self.assertEqual(self.recipients(), [FIRST, FIRST])
        self.team.join(SECOND, self.code)
        self.http.reset_mock()
        self.command()
        self.assertEqual(self.recipients(), [FIRST, SECOND, SECOND])

    def test_blocked_subscriber_does_not_stop_replay(self):
        self.http.side_effect = [confirmed(), confirmed(),
                                 HTTPError("test-secret", 403, "test-secret", {}, None),
                                 confirmed(), confirmed()]
        self.command()
        self.assertEqual(self.recipients(), [OWNER, OWNER, FIRST, SECOND, SECOND])
        self.assertFalse(self.team.status(FIRST))
        self.assertEqual(self.cursor(), ("2026-06-22",))
        self.assertNotIn("test-secret", str(self.logs.output))

    def test_explicit_rejection_retries_only_missing_deliveries(self):
        self.http.side_effect = [confirmed(), confirmed(), confirmed(),
                                 BytesIO(b'{"ok":false,"error_code":429}'), confirmed(), confirmed(),
                                 confirmed()]
        self.command(expected=1)
        self.assertIsNone(self.cursor())
        self.assertEqual(self.recipients(), [OWNER, OWNER, FIRST, FIRST, SECOND, SECOND, OWNER])
        notice = parse_qs(self.http.call_args.kwargs["data"].decode())["text"][0]
        self.assertIn("сбой replay за 2026-06-22", notice)
        for secret in (str(FIRST), recipient_tag(FIRST), str(SECOND), self.code, "test-secret"):
            self.assertNotIn(secret, notice)
        self.http.reset_mock()
        self.http.side_effect = [confirmed()]
        self.command()
        self.assertEqual(self.recipients(), [FIRST])
        self.assertEqual(self.cursor(), ("2026-06-22",))

    def test_uncertain_result_requires_explicit_resolution(self):
        self.http.side_effect = [confirmed(), confirmed(), TimeoutError("test-secret"),
                                 confirmed(), confirmed(), confirmed()]
        self.command(expected=1)
        self.assertEqual(self.recipients(), [OWNER, OWNER, FIRST, SECOND, SECOND, OWNER])
        self.http.reset_mock()
        self.command(expected=1)
        self.http.assert_not_called()
        self.assertIsNone(self.cursor())
        self.command(f"resolve --date 2026-06-22 --key member:{recipient_tag(FIRST)}:summary --action sent")
        self.http.side_effect = [confirmed()]
        self.command()
        self.assertEqual(self.recipients(), [FIRST])
        self.assertEqual(self.cursor(), ("2026-06-22",))

    def test_owner_failure_skips_service_message(self):
        self.http.side_effect = [confirmed(), TimeoutError("test-secret"),
                                 BytesIO(b'{"ok":false,"error_code":429}'), confirmed(), confirmed()]
        self.command(expected=1)
        self.assertEqual(self.recipients(), [OWNER, OWNER, FIRST, SECOND, SECOND])
        self.http.reset_mock()
        self.http.side_effect = [confirmed(), confirmed()]
        self.command(expected=1)
        self.assertEqual(self.recipients(), [FIRST, FIRST])
        self.assertIsNone(self.cursor())

    def test_calculation_failure_notifies_owner_only(self):
        self.load.side_effect = OSError("test-secret")
        self.command(expected=1)
        self.command(expected=1)
        self.assertEqual(self.recipients(), [OWNER])
        self.assertIsNone(self.cursor())

    def test_missing_database_does_not_reset_members(self):
        os.environ["PRIME_TEAM_DB"] = "missing.sqlite3"
        self.command(expected=1)
        self.http.assert_not_called()
        self.assertFalse(Path("missing.sqlite3").exists())
        self.assertIsNone(self.cursor())

    def test_cached_rate_is_labeled(self):
        self.rates.return_value = [{"day": date(2026, 6, 21), "effective_date": "2026-06-20",
                                    "status": "ok", "rub_per_usd": "80.20", "origin": "cache"}]
        self.command()
        report = timeline(self.db)[0]
        label = "Курс ЦБ на 21.06 · 80,20 ₽ за доллар (из архива ЦБ)"
        self.assertIn(label, format_report(report))
        self.assertIn(label, parse_qs(self.http.call_args_list[0].kwargs["data"].decode())["text"][0])
        report["rate"].pop("origin")
        self.assertNotIn("из архива ЦБ", format_report(report))

    def test_unsubscribe_before_alert_and_empty_list(self):
        self.team.subscribe(FIRST, False)
        self.team.subscribe(SECOND, False)

        def unsubscribe(*args, **kwargs):
            self.team.subscribe(OWNER, False)
            return confirmed()

        self.http.side_effect = unsubscribe
        self.command()
        self.command()
        self.assertEqual(self.recipients(), [OWNER])
        self.assertEqual(self.cursor(), ("2026-06-23",))
