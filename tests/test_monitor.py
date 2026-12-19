"""Проверки CLI с настоящими расчётами и SQLite, без доступа к сети."""

import logging
import os
import sqlite3
import unittest
from contextlib import chdir, closing, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs

from prime.analytics_data import load_analytics_data
from prime.cli import main
from prime.demo import prepare_demo
from prime.reports import timeline


def confirmed(*args, **kwargs):
    return BytesIO(b'{"ok":true,"result":{"message_id":1}}')


def demo_batch(days, hour):
    return load_analytics_data("source.sqlite3", days[0], days[-1])


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path(".env").touch()
        self.enterContext(patch.dict(os.environ, clear=True, PRIME_DATA_PATH="monitor.sqlite3",
                                     PRIME_REPLAY_START="2026-06-22", PRIME_REPLAY_END="2026-06-23",
                                     TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="1"))
        self.addCleanup(setattr, logging.Formatter, "converter", logging.Formatter.converter)
        self.logs = self.enterContext(self.assertLogs(level="INFO"))
        prepare_demo(Path("source.sqlite3"))
        self.db = self.enterContext(closing(sqlite3.connect("monitor.sqlite3")))
        self.load = self.enterContext(patch("prime.reports.collect_batch", side_effect=demo_batch))
        self.rates = self.enterContext(patch("prime.reports.load_exchange_rates", return_value=[]))
        self.http = self.enterContext(patch("prime.telegram.urlopen", side_effect=confirmed))

    def command(self, command, expected=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = main(command.split())
        self.assertEqual(code, expected, output.getvalue())

    def messages(self):
        return [parse_qs(call.kwargs["data"].decode())["text"][0] for call in self.http.call_args_list]

    def cursor(self):
        return self.db.execute("SELECT last_success FROM replay_state").fetchone()

    def test_quality_and_offline_output(self):
        self.command("report --date 2026-06-07 --offline", expected=1)
        self.load.assert_not_called()
        self.command("backfill --start 2026-06-06 --end 2026-06-08")
        self.load.reset_mock()
        self.rates.reset_mock()
        self.command("report --date 2026-06-07 --offline")
        report = timeline(self.db)[1]
        self.assertEqual(report["day"], "2026-06-06")
        self.assertEqual({a["key"] for a in report["alerts"]},
                         {"quality:payments", "quality:transactions", "quality:service_usage"})
        text = Path("reports/2026-06-07.txt").read_text(encoding="utf-8")
        self.assertIn("Выручка · нет данных", text)
        self.assertIn("недоступен", text)
        Path("dashboard.html").unlink()
        self.command("dashboard")
        self.assertIn("2026-06-07", Path("dashboard.html").read_text(encoding="utf-8"))
        self.load.assert_not_called()
        self.rates.assert_not_called()
        self.http.assert_not_called()
        self.assertIsNone(self.cursor())

    def test_backfill_does_not_consume_notifications(self):
        self.command("backfill --start 2026-06-22 --end 2026-06-23")
        self.http.assert_not_called()
        for day in (22, 22, 23):
            self.command(f"report --date 2026-06-{day}")
        self.assertEqual(len(self.messages()), 3)
        self.assertIn("demo_partner", self.messages()[1])
        self.assertEqual([r["alerts"][0]["event"] for r in timeline(self.db)], ["opened", "ongoing"])

    def test_reverse_order_does_not_repeat_an_incident(self):
        for day in (23, 22, 23):
            self.command(f"report --date 2026-06-{day}")
        self.assertEqual(len(timeline(self.db)), 2)
        self.assertEqual(sum("demo_partner" in text for text in self.messages()), 1)
        self.assertIsNone(self.cursor())

    def test_history_and_weekly_factors(self):
        self.command("backfill --start 2026-06-25 --end 2026-06-30")
        self.assertEqual([len(c.args[0]) for c in self.load.call_args_list], [31, 3])
        reports = timeline(self.db)
        self.assertFalse(reports[0]["alerts"])
        self.assertEqual(reports[1]["alerts"][0]["key"], "business:average_payment_shift")
        factors = reports[-1]["factors"]
        self.assertGreater(factors["price_effect"], 0)
        self.assertAlmostEqual(factors["quantity_effect"] + factors["price_effect"],
                               factors["total_change"], places=2)

    def test_transaction_rolls_back_partial_backfill(self):
        self.command("report --date 2026-06-20 --no-telegram")
        before = Path("dashboard.html").read_bytes()
        self.db.execute("""
            CREATE TRIGGER interrupt BEFORE INSERT ON reports WHEN NEW.report_date='2026-06-22'
            BEGIN SELECT RAISE(ABORT, 'interrupted'); END
        """)
        command = "backfill --start 2026-06-21 --end 2026-06-23"
        self.command(command, expected=1)
        self.assertEqual([r["report_date"] for r in timeline(self.db)], ["2026-06-20"])
        self.assertEqual(Path("dashboard.html").read_bytes(), before)
        self.db.execute("DROP TRIGGER interrupt")
        self.command(command)
        self.assertEqual(len(timeline(self.db)), 4)
        self.http.assert_not_called()

    def test_replay_resumes_from_first_unprocessed_day(self):
        self.load.side_effect = OSError("private_detail")
        for _ in range(2):
            self.command("replay", expected=1)
        self.assertIsNone(self.cursor())
        self.assertEqual(len(self.messages()), 1)
        self.assertNotIn("private_detail", str(self.messages()) + str(self.logs.output))
        self.load.side_effect = demo_batch
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-22",))
        self.command("report --date 2026-06-28 --no-telegram")
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-23",))
        self.load.reset_mock()
        self.command("replay")
        self.load.assert_not_called()
        self.assertEqual(len(self.messages()), 4)

    def test_parallel_replay_is_blocked_before_download(self):
        with closing(sqlite3.connect("monitor.sqlite3.lock")) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.command("replay", expected=1)
            self.load.assert_not_called()
            self.http.assert_not_called()
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-22",))

    def test_explicit_rejection_allows_replay_without_manual_confirmation(self):
        self.http.side_effect = [BytesIO(b'{"ok":false}'), confirmed(), confirmed()]
        self.command("replay", expected=1)
        self.assertIsNone(self.cursor())
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-22",))
        self.assertEqual(self.messages()[0], self.messages()[1])

    def test_timeout_after_summary_retry_only_alert(self):
        self.http.side_effect = [confirmed(), TimeoutError()]
        self.command("replay", expected=1)
        self.assertIsNone(self.cursor())
        self.http.side_effect = confirmed
        self.command("replay", expected=1)
        self.assertEqual(len(self.messages()), 2)
        self.command("resolve --date 2026-06-22 --key business:cancellations_spike --action retry")
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-22",))
        summary, original, retry = self.messages()
        self.assertNotEqual(summary, retry)
        self.assertEqual(original, retry)

    def test_confirm_delivery_manually(self):
        self.http.side_effect = TimeoutError()
        self.command("report --date 2026-06-01", expected=1)
        self.command("resolve --date 2026-06-01 --key summary --action sent")
        self.command("report --date 2026-06-01")
        self.http.assert_called_once()

    def test_preview_keeps_live_cursor_unchanged(self):
        self.command("replay --no-telegram")
        self.command("replay --offline")
        self.assertIsNone(self.cursor())
        self.http.assert_not_called()
        self.command("replay")
        self.assertEqual(self.cursor(), ("2026-06-22",))
        self.assertEqual(len(self.messages()), 2)

    def test_earlier_report_opens_on_selected_day(self):
        self.command("backfill --start 2026-06-22 --end 2026-06-28")
        self.command("report --date 2026-06-22 --offline")
        html = Path("dashboard.html").read_text(encoding="utf-8")
        self.assertIn("('2026-06-22'||input.max)", html)
        self.assertIn("ПРАЙМ · отчёт на 22.06.2026", html)
        self.assertNotIn("__REPORTS__", html)
        self.assertNotIn("__SELECTED__", html)
        self.assertNotIn("2026-06-28", Path("reports/2026-06-22.txt").read_text(encoding="utf-8"))
