"""Подписки и регистрация на временной SQLite без Telegram."""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prime.members import Members


class MembersTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "members.sqlite3"
        self.team = Members(self.path, 42)

    def test_owner_and_preferences_survive_restart(self):
        self.assertEqual(self.team.recipients(), [42])
        self.assertFalse(self.team.has_code())
        self.assertIsNone(self.team.status(7))
        self.assertFalse(self.team.subscribe(7, True))
        self.assertEqual(self.team.join(7, ""), "invalid")
        code = self.team.issue_code()
        self.assertEqual(self.team.join(7, code), "joined")
        self.assertEqual(self.team.recipients(), [42, 7])
        for chat in (42, 7):
            self.assertTrue(self.team.subscribe(chat, False))
        other = Members(self.path, 42)
        self.assertTrue(other.has_code())
        self.assertEqual(other.join(7, code), "known")
        self.assertIs(other.status(7), False)
        self.assertEqual(other.recipients(), [])
        self.assertTrue(other.subscribe(7, True))
        self.assertTrue(other.subscribe(7, True))
        self.assertIs(self.team.status(7), True)
        self.assertEqual(self.team.recipients(), [7])
        self.assertFalse(other.revoke(42))
        self.assertIs(other.status(42), False)

    def test_code_rotation_and_revocation(self):
        code = self.team.issue_code()
        self.assertRegex(code, r"^[A-Za-z0-9_-]{24}$")
        self.assertEqual(self.team.join(3, code), "joined")
        new = self.team.issue_code()
        self.assertNotEqual(new, code)
        self.assertEqual(self.team.recipients(), [42, 3])
        self.assertTrue(self.team.revoke(3))
        self.assertFalse(self.team.revoke(3))
        self.assertIsNone(self.team.status(3))
        self.assertEqual(self.team.join(3, code), "invalid")
        self.assertEqual(Members(self.path, 42).join(4, new), "joined")
        self.assertEqual(self.team.recipients(), [42, 4])
        for secret in (code, new):
            self.assertNotIn(secret.encode(), self.path.read_bytes())

    @patch("prime.members.time.time")
    def test_failures_persist_but_expire_and_do_not_block_others(self, clock):
        clock.return_value = 100
        code = self.team.issue_code()
        for _ in range(4):
            self.assertEqual(self.team.join(11, "неверно"), "invalid")
        self.assertEqual(self.team.join(11, "ошибка"), "limited")
        team = Members(self.path, 42)
        self.assertEqual(team.join(11, code), "limited")
        self.assertEqual(team.join(12, code), "joined")
        clock.return_value += 900
        self.assertEqual(team.join(11, code), "joined")

    @patch("prime.members.MAX_COUNTERS", 2)
    def test_bounded_counters_and_cleanup_after_registration(self):
        code = self.team.issue_code()
        for chat in (7, 8, 9):
            self.assertEqual(self.team.join(chat, "wrong"), "invalid")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM failures").fetchone()[0], 2)
            self.assertEqual(self.team.join(9, code), "joined")
            self.assertEqual(db.execute("SELECT chat FROM failures").fetchall(), [(8,)])

    def test_only_positive_integer_chats_and_original_owner(self):
        with self.assertRaises(ValueError):
            Members(self.path, 43)
        code = self.team.issue_code()
        for chat in (0, -42, 2**63, 1.5, True, "42", None):
            with self.subTest(chat=chat):
                with self.assertRaises(ValueError):
                    Members(self.path, chat)
                with self.assertRaises(ValueError):
                    self.team.join(chat, code)
        self.assertEqual(self.team.recipients(), [42])

    def test_concurrent_registrations(self):
        code = self.team.issue_code()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda i: Members(self.path, 42).join(i, code), [7, 7, 7, 8]))
        self.assertCountEqual(results, ["joined", "joined", "known", "known"])
        self.assertEqual(self.team.recipients(), [42, 7, 8])
