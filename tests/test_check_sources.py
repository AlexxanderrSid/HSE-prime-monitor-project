"""Диагностика публичных источников на имитации HTTPS-соединений."""

import socket
import ssl
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from scripts import check_sources as checks

USD = b'<ValCurs Date="09.04.2026"><Valute><CharCode>USD</CharCode><Nominal>1</Nominal>' \
      b'<Value>78,3043</Value></Valute></ValCurs>'
JOKE = b'{"content":"private_text"}'


def connection(body):
    conn = Mock(sock=None)
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = body
    return conn


class SourceChecks(unittest.TestCase):
    def setUp(self):
        self.rate = connection(USD)
        self.joke = connection(JOKE)

    def run_checks(self):
        with patch.object(checks, "HTTPSConnection", side_effect=[self.rate, self.joke]) as https:
            with redirect_stdout(StringIO()) as output:
                checks.main()
            text = output.getvalue()
            self.assertEqual(len(text.splitlines()), 2)
            self.assertNotIn("private_text", text)
            self.assertNotIn("host.ru", text)
            self.assertNotIn("https:", text)
            self.assertNotIn("127.0.0.1", text)
            self.assertEqual(https.call_count, 2)
            for args in https.call_args_list:
                self.assertEqual(args.kwargs["timeout"], 7)
            self.rate.close.assert_called_once()
            self.joke.close.assert_called_once()
            return text

    def test_success_and_fixed_paths(self):
        text = self.run_checks()
        self.assertEqual(text.count("HTTP 200 — OK"), 2)
        self.assertEqual(self.rate.request.call_args.args,
                         ("GET", "/scripts/XML_daily.asp?date_req=09%2F04%2F2026"))
        self.assertEqual(self.joke.request.call_args.args, ("GET", "/api/randjson?CType=1"))

    def test_dns_and_http_errors_are_independent(self):
        self.rate.connect.side_effect = socket.gaierror("https://host.ru 127.0.0.1")
        self.joke.getresponse.return_value.status = 503
        text = self.run_checks()
        self.assertIn("ЦБ · DNS", text)
        self.assertIn("Анекдоты · HTTP 503", text)
        self.joke.getresponse.return_value.read.assert_not_called()

    def test_tcp_and_tls_timeouts(self):
        self.rate.connect.side_effect = TimeoutError("private_text")
        self.joke.sock = Mock()
        self.joke.connect.side_effect = TimeoutError("private_text")
        text = self.run_checks()
        self.assertIn("TCP", text)
        self.assertIn("TLS", text)

    def test_certificate_error_and_http_timeout(self):
        self.rate.connect.side_effect = ssl.SSLCertVerificationError("private_text")
        self.joke.getresponse.side_effect = TimeoutError("private_text")
        text = self.run_checks()
        self.assertIn("сертификат", text)
        self.assertIn("ожидание HTTP", text)

    def test_format_failures(self):
        self.rate = connection(USD.replace(b"09.04.", b"10.04."))
        self.joke = connection(b"{}")
        text = self.run_checks()
        self.assertIn("дата курса", text)
        self.assertIn("нет текста", text)
        self.assertIn("USD", checks.check_rate(USD.replace(b"USD", b"EUR")))
        self.assertIn("номинал", checks.check_rate(USD.replace(b">1<", b">0<")))

    def test_html_and_limit(self):
        self.rate = connection(b"not xml, private_text")
        self.joke = connection(b" " * 16385)
        text = self.run_checks()
        self.assertIn("формат", text)
        self.assertIn("размер", text)
