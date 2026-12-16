"""Два открытых API, резервные данные и отказ сети без реальных запросов."""

import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from prime import external, jokes
from scripts import warm_sources as warm


class SourceTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "sources.json"
        self.enterContext(patch.dict(os.environ, PRIME_SOURCE_CACHE=str(self.path)))
        self.enterContext(patch.object(jokes, "_retry_after", 0))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.http = self.enterContext(patch.object(external, "urlopen", side_effect=TimeoutError()))
        self.dynamic = self.enterContext(patch.object(warm, "urlopen"))
        self.joke = self.enterContext(patch.object(jokes, "fetch_joke", side_effect=TimeoutError()))
        self.enterContext(patch.object(warm.time, "sleep"))
        self.enterContext(patch.object(external, "sleep"))

    def write(self, **data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_exact_date_only_with_saturday_carry(self):
        valid = {"effective_date": "2026-04-11", "rub_per_usd": "76.9724"}
        days = [date(2026, 4, d) for d in range(10, 15)]
        self.write(rates={day.isoformat(): valid for day in days})
        with self.assertLogs("prime.external", level="WARNING"):
            rows = external.load_exchange_rates(days)
        self.assertEqual(self.http.call_count, external.ATTEMPTS * external.MAX_CONSECUTIVE_FAILURES)
        self.assertEqual([r["status"] for r in rows], ["unavailable", "ok", "ok", "ok", "unavailable"])
        for row in rows[1:4]:
            self.assertEqual(row, {**valid, "day": row["day"], "origin": "cache", "status": "ok"})
        self.assertIsNone(external.cached_rate(date(2026, 4, 18)))

    def test_no_corrupt_or_dangerous_numbers(self):
        day = date(2026, 4, 10)
        for value in (None, {}, "-4", "0", "0.0", "NaN", "1e9", "Infinity", "0,78"):
            self.write(rates={day.isoformat(): {"effective_date": day.isoformat(), "rub_per_usd": value}})
            self.assertIsNone(external.cached_rate(day))
        for data in (b'{', b'[]', b'"broken"', b'{' + b' ' * external.MAX_RESPONSE_BYTES + b'}'):
            self.path.write_bytes(data)
            self.assertIsNone(external.cached_rate(day))
            self.assertIn(jokes.choose_joke(), jokes.LOCAL)

    def test_live_quote_wins_unless_stale(self):
        day = date(2026, 4, 9)
        self.write(rates={day.isoformat(): {"effective_date": day.isoformat(), "rub_per_usd": "78.3043"}})
        self.http.side_effect = [
            BytesIO(f'<ValCurs Date="{d}.04.2026"><Valute><CharCode>USD</CharCode>'
                    '<Nominal>1</Nominal><Value>78,555</Value></Valute></ValCurs>'.encode())
            for d in ["09", "08"]
        ]
        self.assertEqual(external.load_exchange_rates([day])[0]["rub_per_usd"], "78.555")
        with self.assertLogs("prime.external", level="WARNING"):
            actual = external.load_exchange_rates([day])[0]
        self.assertEqual(actual["rub_per_usd"], "78.3043")
        self.assertEqual(actual["origin"], "cache")

    def test_temporary_error_retries_before_using_archive(self):
        day = date(2026, 4, 9)
        self.write(rates={day.isoformat(): {"effective_date": day.isoformat(), "rub_per_usd": "78.3043"}})
        self.http.side_effect = [
            TimeoutError(),
            BytesIO(b'<ValCurs Date="09.04.2026"><Valute><CharCode>USD</CharCode>'
                    b'<Nominal>1</Nominal><Value>78,555</Value></Valute></ValCurs>'),
        ]
        with self.assertLogs("prime.external", level="WARNING"):
            row, = external.load_exchange_rates([day])
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(row["rub_per_usd"], "78.555")
        self.assertNotIn("origin", row)

    def test_dynamic_weekends_and_no_missing_midweek_backfill(self):
        self.dynamic.return_value = BytesIO(b'<ValCurs ID="R01235">'
            b'<Record Date="11.04.2026" Id="R01235"><Nominal>10</Nominal><Value>769,7240</Value></Record>'
            b'<Record Date="15.04.2026" Id="R01235"><Nominal>1</Nominal><Value>75,8532</Value></Record>'
            b'</ValCurs>')
        with self.assertLogs("prime.external", level="WARNING"):
            result = warm.load_rates()
        query = parse_qs(urlsplit(self.dynamic.call_args.args[0]).query)
        self.assertEqual(query, {"date_req1": ["06/04/2026"], "date_req2": ["29/04/2026"],
                                 "VAL_NM_RQ": ["R01235"]})
        self.assertEqual(result["2026-04-13"], {"effective_date": "2026-04-11", "rub_per_usd": "76.9724"})
        self.assertNotIn("2026-04-14", result)
        self.assertEqual(result["2026-04-15"]["rub_per_usd"], "75.8532")
        self.assertEqual(self.http.call_count, 2)

    def test_dynamic_reject_wrong_currency_and_date(self):
        for currency, day in (("R00000", "09"), ("R01235", "30")):
            self.dynamic.return_value = BytesIO(
                f'<ValCurs ID="{currency}"><Record Date="{day}.04.2026"><Nominal>1</Nominal>'
                '<Value>76,111</Value></Record></ValCurs>'.encode())
            with self.assertRaises(ValueError):
                warm.dynamic_rates()

    def test_falls_back_to_daily_and_only_writes_public_data(self):
        self.dynamic.side_effect = TimeoutError("hidden details")
        self.http.side_effect = [BytesIO(b'<ValCurs Date="09.04.2026"><Valute><CharCode>USD</CharCode>'
                                        b'<Nominal>1</Nominal><Value>78,3043</Value></Valute></ValCurs>'),
                                 TimeoutError(), TimeoutError()]
        text = "Очень смешная тестовая шутка."
        self.joke.side_effect = [text, text, None, TimeoutError("hidden details"), TimeoutError()]
        with patch("sys.argv", ["warm_sources.py", str(self.path)]), self.assertLogs("prime.external"):
            warm.main()
        self.assertNotIn("hidden details", self.output.getvalue())
        self.assertNotIn(text, self.output.getvalue())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {
            "rates": {"2026-04-09": {"effective_date": "2026-04-09", "rub_per_usd": "78.3043"}},
            "jokes": [text],
        })

    def test_joke_cooldown_filter_source_and_no_repeats(self):
        first, second = "Анекдот из тестового набора.", "Вторая шутка, тоже из набора."
        self.write(jokes=[first, second, "Ссылка на example.org", None])
        self.joke.side_effect = [first, TimeoutError(), first]
        with patch.object(jokes.time, "monotonic", return_value=200) as clock:
            live = jokes.choose_joke()
            from_cache = jokes.choose_joke(live)
            self.assertEqual(from_cache, second + "\n\nИз запаса API · https://rzhunemogu.ru")
            again = jokes.choose_joke(from_cache)
            self.assertIn(first, again)
            self.assertIn("Из запаса", again)
            self.assertEqual(self.joke.call_count, 2)
            clock.return_value += 61
            self.assertEqual(jokes.choose_joke(again), from_cache)
            self.assertEqual(self.joke.call_count, 3)
        self.assertIn(jokes.choose_joke(local=True), jokes.LOCAL)

    def test_total_outage_still_writes_empty_file(self):
        self.dynamic.side_effect = TimeoutError()
        with patch("sys.argv", ["warm_sources.py", str(self.path)]), self.assertLogs("prime.external"):
            warm.main()
        self.assertEqual(json.loads(self.path.read_text()), {"rates": {}, "jokes": []})
        self.assertEqual(self.joke.call_count, 2)
        self.assertEqual(self.http.call_count, 2)
