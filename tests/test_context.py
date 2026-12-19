import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from mundane.client import Client, ContextTooLarge
from mundane.config import Model
from mundane.context import next_message
from test_client import response


def history():
    return [{"role": "system", "content": "Rules"},
            {"role": "user", "content": "Earlier request"},
            {"role": "assistant", "content": "Earlier answer " * 300},
            {"role": "user", "content": "Current question"}]


def rejection():
    return HTTPError("https://example.invalid", 400, "bad", {},
                     io.BytesIO(b'{"error":{"code":"context_length_exceeded"}}'))


class ContextTests(unittest.TestCase):
    def test_multiturn_bounded(self):
        messages = history()
        client = Client(Model("http://localhost", "m", context_window=1200))
        with patch.object(client.opener, "open", side_effect=[
            response("part one"), response("part two"), response("part three"),
            response("final")
        ]) as send:
            next_message(client, messages, [])
        self.assertEqual(send.call_count, 4)
        for request in send.call_args_list[:-1]:
            body = json.loads(request.args[0].data)
            self.assertNotIn("tools", body)
            self.assertLess(len(request.args[0].data), 3000)
        self.assertIn("part three", messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "Current question")

    def test_rejected_twice(self):
        client = Client(Model("http://localhost", "m"))
        with patch.object(client.opener, "open", side_effect=[
            rejection(), response("shorter"), rejection()
        ]) as send:
            with self.assertRaisesRegex(ContextTooLarge, "still rejected"):
                next_message(client, history(), [])
            self.assertEqual(send.call_count, 3)

    def test_task_alone_too_large(self):
        client = Client(Model("http://localhost", "m", context_window=100))
        messages = history()[:2]
        messages[-1]["content"] *= 100
        with patch.object(client.opener, "open") as send:
            with self.assertRaisesRegex(ContextTooLarge, "cannot fit"):
                next_message(client, messages, [])
            send.assert_not_called()
