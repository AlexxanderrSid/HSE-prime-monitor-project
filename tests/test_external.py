"""Проверки исторического курса без сети и реальных настроек."""
import unittest
from datetime import date
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from prime import external


def response(day="22.08.2026"):
    xml = f"""<?xml version="1.0" encoding="windows-1251"?>
        <ValCurs Date="{day}" name="Курсы валют">
          <Valute><CharCode>USD</CharCode><Nominal>10</Nominal><Value>829,2340</Value></Valute>
        </ValCurs>"""
    return BytesIO(xml.encode("cp1251"))


@patch("prime.external.sleep")
@patch("prime.external.urlopen")
class ExternalTest(unittest.TestCase):
    def test_weekend_uses_effective_date_and_nominal(self, fetch, pause):
        fetch.return_value = response()
        day = date(2026, 8, 23)
        result = external.load_exchange_rates([day])
        self.assertEqual(result, [{"day": day, "status": "ok",
                                   "effective_date": "2026-08-22", "rub_per_usd": "82.9234"}])
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0]).query), {"date_req": ["23/08/2026"]})
        self.assertGreater(fetch.call_args.kwargs["timeout"], 0)
        pause.assert_not_called()

    def test_retries_temporary_error_and_logs_no_url(self, fetch, pause):
        fetch.side_effect = [URLError(TimeoutError("private_detail")), response()]
        with self.assertLogs("prime.external", level="WARNING") as logs:
            result = external.load_exchange_rates([date(2026, 8, 23)])
        self.assertEqual(result[0]["status"], "ok")
        self.assertEqual(fetch.call_count, 2)
        pause.assert_called_once()
        self.assertIn("TimeoutError", logs.output[0])
        self.assertNotIn("private_detail", logs.output[0])

    def test_invalid_or_future_rate_does_not_replace_missing_values(self, fetch, pause):
        fetch.side_effect = [response("24.08.2026"), BytesIO(b"<html/>")]
        with self.assertLogs("prime.external", level="WARNING"):
            row, = external.load_exchange_rates([date(2026, 8, 23)])
        self.assertEqual(row["status"], "unavailable")
        self.assertIsNone(row["rub_per_usd"])
        self.assertIsNone(row["effective_date"])

    def test_failed_api_has_bounded_requests_and_preserves_every_date(self, fetch, pause):
        fetch.side_effect = HTTPError("private_url", 503, "internal text", {}, None)
        days = [date(2026, 4, d) for d in range(5, 10)]
        with self.assertLogs("prime.external", level="WARNING") as logs:
            rows = external.load_exchange_rates(days)
        self.assertEqual([r["day"] for r in rows], days)
        self.assertTrue(all(r["status"] == "unavailable" for r in rows))
        self.assertEqual(fetch.call_count, external.ATTEMPTS * external.MAX_CONSECUTIVE_FAILURES)
        self.assertIn("HTTP 503", logs.output[0])
        self.assertNotIn("private_url", str(logs.output))
