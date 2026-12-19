"""Проверки сводки и отправки без сетевых обращений."""

import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from prime.telegram import TelegramError, format_report, send_message


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.report = {
            "report_date": "2026-03-02",
            "day": "2026-03-01",
            "daily": [
                {"metric": name, "current": value, "relative_change_pct": change}
                for name, value, change in (
                    ("revenue", 130_000, 30),
                    ("average_payment", 325, 18.18),
                    ("new_subscriptions", 0, None),
                    ("cancellations", 5, -50),
                    ("active_subscriptions", 1_500, -0.003),
                )
            ],
            "weekly": [{"metric": "revenue", "current": 805_000, "relative_change_pct": 15}],
            "factors": {"status": "ok", "quantity_effect": -5_000, "price_effect": 110_000},
            "checks": [{"check": "completeness", "status": "pass"}],
            "rate": {"status": "ok", "rub_per_usd": "81.25"},
        }

    def test_summary(self):
        text = format_report(self.report)
        for value in ("02.03.2026", "01.03 UTC", "130 000 ₽ (+30,0%)", "325,00 ₽",
                      "Новые подписки · 0", "5 (-50,0%)", "23.02–01.03", "805 000 ₽",
                      "-5 000 ₽", "+110 000 ₽", "81,25 ₽", "1 600 USD"):
            self.assertIn(value, text)
        self.assertNotIn("-0,0%", text)
        self.assertLess(len(text), 600)

    def test_missing_data_is_not_a_drop(self):
        self.report["daily"][0]["current"] = self.report["weekly"][0]["current"] = None
        self.report["checks"][0]["status"] = "fail"
        self.report["factors"] = {"status": "unavailable", "reason": "Недостоверные данные"}
        text = format_report(self.report)
        self.assertIn("ошибки качества данных", text)
        self.assertEqual(text.count("Выручка · нет данных"), 2)
        self.assertIn("Недостоверные данные", text)
        self.assertNotIn("USD", text)
        self.assertNotIn("30,0%", text)

    def test_no_rate_or_confirmed_coverage(self):
        self.report["checks"][0]["status"] = "not_evaluated"
        for rate in (None, {"status": "unavailable", "rub_per_usd": None}):
            self.report["rate"] = rate
            text = format_report(self.report)
            self.assertIn("Полнота данных за день не подтверждена", text)
            self.assertIn("Курс ЦБ на 01.03 недоступен", text)
            self.assertIn("130 000 ₽", text)


@patch.dict(os.environ, TELEGRAM_BOT_TOKEN="test-token", TELEGRAM_CHAT_ID="-123")
@patch("prime.telegram.urlopen")
class SenderTest(unittest.TestCase):
    def test_post(self, request):
        request.return_value = BytesIO(b'{"ok":true,"result":{"message_id":19}}')
        send_message("ПРАЙМ +15%")
        request.assert_called_once()
        self.assertTrue(request.call_args.args[0].endswith("/sendMessage"))
        self.assertGreater(request.call_args.kwargs["timeout"], 0)
        body = parse_qs(request.call_args.kwargs["data"].decode())
        self.assertEqual(body, {"chat_id": ["-123"], "text": ["ПРАЙМ +15%"]})

    def test_missing_config(self, request):
        os.environ["TELEGRAM_CHAT_ID"] = ""
        with self.assertRaises(TelegramError) as error:
            send_message("Отчёт")
        self.assertFalse(error.exception.ambiguous)
        request.assert_not_called()

    def test_no_retry_or_secret_leak(self, request):
        for error, ambiguous in (
            (HTTPError("test-token", 403, "test-token", {}, None), False),
            (HTTPError("test-token", 502, "test-token", {}, None), True),
            (TimeoutError("test-token"), True),
        ):
            request.reset_mock()
            request.side_effect = error
            with self.assertRaises(TelegramError) as caught:
                send_message("Отчёт")
            self.assertEqual(caught.exception.ambiguous, ambiguous)
            self.assertNotIn("test-token", str(caught.exception))
            request.assert_called_once()

    def test_invalid_confirmation(self, request):
        for body, ambiguous in ((b'{"ok":false}', False), (b'{"ok":true}', True),
                                (b'{"ok":true,"result":{}}', True), (b"not-json", True)):
            request.return_value = BytesIO(body)
            with self.assertRaises(TelegramError) as caught:
                send_message("Отчёт")
            self.assertEqual(caught.exception.ambiguous, ambiguous)
