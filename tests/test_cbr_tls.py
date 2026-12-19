"""Проверка отдельной цепочки доверия ЦБ без сети и реальных сертификатов."""

import ssl
import unittest
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from prime import external


DAY = date(2026, 4, 9)
QUERY = "date_req=09%2F04%2F2026"
XML = (b'<ValCurs Date="09.04.2026"><Valute><CharCode>USD</CharCode>'
       b'<Nominal>1</Nominal><Value>78,3043</Value></Valute></ValCurs>')


class CbrTlsTest(unittest.TestCase):
    def setUp(self):
        self.chain = Path(self.enterContext(TemporaryDirectory())) / "cbr-chain.pem"
        self.chain.touch()
        self.enterContext(patch.object(external, "CBR_CHAIN", self.chain))
        self.urlopen = self.enterContext(patch.object(external, "urlopen"))
        self.https = self.enterContext(patch.object(external, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = XML
        self.context = self.enterContext(patch.object(ssl, "create_default_context"))
        self.ctx = self.context.return_value
        self.ctx.check_hostname = True
        self.ctx.verify_mode = ssl.CERT_REQUIRED
        self.ctx.verify_flags = ssl.VERIFY_X509_STRICT | ssl.VERIFY_X509_PARTIAL_CHAIN

    def test_scoped_context_preserves_strict_checks(self):
        self.assertEqual(external._fetch_usd(DAY, attempts=1), (DAY, Decimal("78.3043")))
        self.context.assert_called_once_with()
        self.ctx.load_verify_locations.assert_called_once_with(cafile=str(self.chain))
        self.assertTrue(self.ctx.check_hostname)
        self.assertEqual(self.ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(self.ctx.verify_flags, ssl.VERIFY_X509_STRICT)
        self.https.assert_called_once_with("www.cbr.ru", timeout=external.TIMEOUT_SECONDS, context=self.ctx)
        self.assertEqual(self.conn.request.call_args.args, ("GET", f"/scripts/XML_daily.asp?{QUERY}"))
        self.response.read.assert_called_once_with(external.MAX_RESPONSE_BYTES + 1)
        self.conn.close.assert_called_once()
        self.urlopen.assert_not_called()

    def test_redirect_is_never_followed(self):
        self.response.status = 302
        self.response.headers = {"Location": "https://other.invalid/private"}
        with self.assertRaises(HTTPError) as caught:
            external._daily_xml(QUERY)
        self.assertEqual(caught.exception.code, 302)
        self.response.read.assert_not_called()
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()
        self.https.assert_called_once()
        self.urlopen.assert_not_called()

    def test_bad_chain_falls_back_to_saved_rate(self):
        error = ssl.SSLCertVerificationError("private_detail")
        error.verify_code = 20
        self.conn.request.side_effect = error
        saved = {"effective_date": DAY.isoformat(), "rub_per_usd": "78.3043"}
        with patch.object(external, "source_cache", return_value={"rates": {DAY.isoformat(): saved}}), \
                patch.object(external, "sleep"), \
                self.assertLogs("prime.external", level="WARNING") as logs:
            row, = external.load_exchange_rates([DAY])
        self.assertEqual(row, {**saved, "day": DAY, "status": "ok", "origin": "cache"})
        self.assertIn("20", logs.output[0])
        self.assertNotIn("private_detail", str(logs.output))
        self.assertEqual(self.https.call_count, external.ATTEMPTS)
        self.assertEqual(self.conn.close.call_count, external.ATTEMPTS)
        self.urlopen.assert_not_called()

    def test_no_chain_preserves_default_client(self):
        self.chain.unlink()
        self.urlopen.return_value = BytesIO(XML)
        self.assertEqual(external._daily_xml(QUERY), XML)
        self.urlopen.assert_called_once_with(f"{external.CBR_DAILY_URL}?{QUERY}", timeout=external.TIMEOUT_SECONDS)
        self.context.assert_not_called()
        self.https.assert_not_called()

    def test_large_valid_xml_rejected(self):
        self.response.read.return_value = XML.ljust(external.MAX_RESPONSE_BYTES + 1)
        with self.assertLogs("prime.external", level="WARNING"):
            self.assertIsNone(external._fetch_usd(DAY, attempts=1))
        self.conn.close.assert_called_once()
        self.urlopen.assert_not_called()
