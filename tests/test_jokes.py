"""Команда, кнопка и резервные ответы без обращений к Telegram и сайту."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, call

from prime import jokes

from prime.jokes import choose_joke, clean_joke, request_kind


class JokeRequestTest(unittest.TestCase):
    def setUp(self):
        self.chat = {"type": "private", "id": 42}
        self.sender = {"id": 42, "is_bot": False}
        self.message = {"chat": self.chat, "from": self.sender, "text": "/joke"}
        self.button = {
            "id": "abc", "data": "prime:joke", "from": self.sender,
            "message": {"chat": self.chat, "from": {"id": 99, "is_bot": True}},
        }

    def test_command_and_button(self):
        for text in ("/joke", "  /joke@Prime_Bot  "):
            update = {"message": {**self.message, "text": text}}
            self.assertEqual(request_kind(update, 42, "prime_bot"), "command")
        self.assertEqual(request_kind({"callback_query": self.button}, 42, "prime_bot"), "button")

    def test_only_linked_person_and_private_chat(self):
        for chat, sender in (
            ({"id": 42, "type": "group"}, self.sender),
            ({"id": 57, "type": "private"}, self.sender),
            (self.chat, {"id": 57, "is_bot": False}),
            (self.chat, {"id": 42, "is_bot": True}),
        ):
            with self.subTest(chat=chat, sender=sender):
                message = {**self.message, "chat": chat, "from": sender}
                button = {**self.button, "message": {"chat": chat}, "from": sender}
                self.assertIsNone(request_kind({"message": message}, 42, "prime_bot"))
                self.assertIsNone(request_kind({"callback_query": button}, 42, "prime_bot"))

    def test_ignore_unrelated_or_incomplete_updates(self):
        for text in ("/joke@other_bot", "/jokes", "/joke 123", "/start abc", "Привет"):
            message = {**self.message, "text": text}
            self.assertIsNone(request_kind({"message": message}, 42, "prime_bot"))
        for changes in ({"id": ""}, {"data": "other"}, {"message": {}}):
            button = {**self.button, **changes}
            self.assertIsNone(request_kind({"callback_query": button}, 42, "prime_bot"))
        for update in ({}, {"message": {}}, {"edited_message": self.message}):
            self.assertIsNone(request_kind(update, 42, "prime_bot"))


class JokeTextTest(unittest.TestCase):
    joke = "— Кто испортил отчёт?\n— Тот, кто нажал «Обновить»."

    def test_clean_text(self):
        self.assertEqual(clean_joke("  " + self.joke + "\n"), self.joke)
        self.assertEqual(clean_joke(self.joke.replace("\n", "<br />")), self.joke)
        for value in (None, {}, "  ", "я" * 1501, "Service temporarily unavailable",
                      "Подробности на https://example.org", "Напиши @example_bot",
                      "<script>Шутка</script>", "Ну и хуйня получилась!"):
            with self.subTest(value=str(value)[:50]):
                self.assertIsNone(clean_joke(value))

    @patch("prime.jokes.fetch_joke")
    def test_local_mode_never_uses_remote_service(self, fetch):
        first = choose_joke(local=True)
        self.assertTrue(first.strip())
        self.assertNotEqual(first, choose_joke(first, local=True))
        fetch.assert_not_called()

    @patch("prime.jokes.fetch_joke")
    def test_source_and_fallback_without_immediate_repeats(self, fetch):
        fetch.side_effect = [self.joke, self.joke, None, TimeoutError(), ValueError()]
        previous = choose_joke()
        self.assertIn(self.joke, previous)
        self.assertIn("https://rzhunemogu.ru", previous)
        for _ in range(4):
            answer = choose_joke(previous)
            self.assertTrue(answer.strip())
            self.assertNotEqual(answer, previous)
            self.assertNotIn("https://", answer)
            previous = answer


class JokeNetworkTest(unittest.TestCase):
    @patch("prime.jokes.HTTPSConnection")
    def test_api_receives_only_category(self, https):
        conn = https.return_value
        reply = conn.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({"content": JokeTextTest.joke}).encode()
        self.assertEqual(jokes.fetch_joke(), JokeTextTest.joke)
        https.assert_called_once_with("rzhunemogu.ru", timeout=4)
        conn.request.assert_called_once_with("GET", "/api/randjson?CType=1",
                                             headers={"Accept": "application/json", "User-Agent": "PrimeMonitor/0.1"})
        conn.close.assert_called_once()
        for status, body in [(302, b""), (200, b"{}"), (200, b"<html>"), (200, b"x" * 16385)]:
            reply.status, reply.read.return_value = status, body
            self.assertIn(choose_joke(), jokes.LOCAL)

    @patch("prime.jokes.HTTPSConnection")
    def test_keep_secrets_out_of_errors(self, https):
        response = https.return_value.getresponse.return_value
        response.status = 429
        response.read.return_value = b'{"ok":false,"parameters":{"retry_after":8},"description":"secret"}'
        with self.assertRaises(jokes.TelegramError) as error:
            jokes.telegram("secret", "getUpdates", offset=1, timeout=20)
        self.assertEqual(error.exception.pause, 8)
        self.assertNotIn("secret", str(error.exception))
        self.assertGreater(https.call_args.kwargs["timeout"], 20)
        https.return_value.request.side_effect = TimeoutError("secret")
        with self.assertRaises(jokes.TelegramError) as error:
            jokes.telegram("secret", "getMe")
        self.assertNotIn("secret", str(error.exception))

    @patch("prime.jokes.telegram")
    def test_refuse_other_bot_webhook_or_group(self, api):
        me = {"username": "abc_bot"}
        for results in ([{"username": "other"}], [me, {"url": "https://example.org"}],
                        [me, {"url": ""}, {"id": 42, "type": "group"}]):
            api.side_effect = results
            with self.assertRaises(SystemExit):
                jokes.verify("secret", "abc_bot", 42)
        self.assertTrue(all(c.args[1] in ("getMe", "getWebhookInfo", "getChat") for c in api.call_args_list))

    @patch("prime.jokes.telegram")
    def test_menu_only_in_linked_chat(self, api):
        existing = {"command": "help", "description": "Справка"}
        api.side_effect = [[], [], [existing], True]
        jokes.add_menu("secret", 42)
        self.assertEqual(api.call_args.args[1], "setMyCommands")
        self.assertEqual(api.call_args.kwargs["scope"], {"type": "chat", "chat_id": 42})
        commands = api.call_args.kwargs["commands"]
        self.assertEqual(commands[0], existing)
        self.assertEqual(commands[1]["command"], "joke")
        api.reset_mock()
        api.side_effect = [commands]
        jokes.add_menu("secret", 42)
        api.assert_called_once()


@patch("prime.jokes.time.sleep")
@patch("prime.jokes.notify_ready")
@patch("prime.jokes.add_menu")
@patch("prime.jokes.telegram")
class PollingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "offset"
        self.chat = {"type": "private", "id": 42}
        self.sender = {"id": 42, "is_bot": False}
        self.command = {"chat": self.chat, "from": self.sender, "date": int(time.time()), "text": "/joke"}
        self.callback = {"id": "q", "data": "prime:joke", "message": {"chat": self.chat}, "from": self.sender}

    def run_until_stopped(self):
        with self.assertRaises(StopIteration):
            jokes.listen("secret", 42, "abc_bot", self.state, local=True)

    def test_command_then_click_and_stale_updates(self, api, menu, ready, sleep):
        updates = [
            {"update_id": 70, "message": {**self.command, "text": "/start abc"}},
            {"update_id": 71, "message": {**self.command, "date": 1}},
            {"update_id": 72, "message": self.command},
            {"update_id": 73, "callback_query": self.callback},
        ]
        api.side_effect = [updates, {"message_id": 1}, True, {"message_id": 2}]
        self.run_until_stopped()
        ready.assert_called_once()
        menu.assert_called_once()
        calls = api.call_args_list
        self.assertEqual([c.args[1] for c in calls],
                         ["getUpdates", "sendMessage", "answerCallbackQuery", "sendMessage", "getUpdates"])
        self.assertEqual(calls[2], call("secret", "answerCallbackQuery", callback_query_id="q"))
        self.assertEqual(calls[-1].kwargs["offset"], 74)
        for c in (calls[1], calls[3]):
            self.assertEqual(c.kwargs["chat_id"], 42)
            self.assertTrue(c.kwargs["link_preview_options"]["is_disabled"])
            self.assertEqual(c.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "prime:joke")
        self.assertNotEqual(calls[1].kwargs["text"], calls[3].kwargs["text"])

    def test_recover_poll_but_do_not_resend_after_timeout(self, api, menu, ready, sleep):
        batch = [{"update_id": 74, "message": self.command}]
        api.side_effect = [jokes.TelegramError(429, 7), batch, jokes.TelegramError()]
        self.run_until_stopped()
        sleep.assert_any_call(7)
        self.assertEqual(self.state.read_text(), "75")
        api.side_effect = [batch]
        self.run_until_stopped()
        self.assertEqual(sum(c.args[1] == "sendMessage" for c in api.call_args_list), 1)
        self.assertEqual(api.call_args.kwargs["offset"], 75)
