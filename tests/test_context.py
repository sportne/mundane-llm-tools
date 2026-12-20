"""Check what survives when a conversation must be shortened.

Constrain the local budget or simulate a provider rejecting the request.
Inspect the summary inputs, preserved task and retry count to catch lost
review evidence and avoid replacing history with an unusable summary.
"""

import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from mundane.client import Client, ContextTooLarge
from mundane.config import Model
from mundane.context import compact, next_message
from mundane.tokens import estimate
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
    def test_review_notes_carry_findings_and_open_questions_across_batches(self):
        client = Client(Model("http://localhost", "m", context_window=1400))
        messages = history()
        notes = "Confirmed head:a.py:7 fails on empty input. Open question: does b.py call it?"
        with patch.object(client, "complete", return_value={"content": notes}) as send:
            compact(client, messages, [], 1000, review=True)
        self.assertGreater(send.call_count, 1)
        for request in send.call_args_list[1:]:
            batch, tools = request.args
            self.assertFalse(tools)
            self.assertIn("verified regression", batch[0]["content"])
            self.assertIn("open questions", batch[0]["content"])
            self.assertIn(notes, batch[1]["content"])
        self.assertIn(notes, messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "Current question")

    def test_final_summary_budget_includes_label_and_tools(self):
        client = Client(Model("http://localhost", "m", context_window=1200))
        messages = history()
        messages[-1]["content"] *= 95
        tools = [{"name": "demo", "description": "test" * 30}]
        label = {"role": "assistant", "content": "Earlier conversation summary:\n"}
        budget = estimate([messages[0], label, messages[-1]], tools) + 150
        with patch.object(client, "complete", return_value={"content": "short notes"}) as send:
            compact(client, messages, tools, budget)
        self.assertGreater(send.call_count, 1)
        self.assertGreater(send.call_args_list[0].kwargs["max_tokens"], 150)
        self.assertEqual(send.call_args.kwargs["max_tokens"], 150)
        self.assertLessEqual(estimate(messages, tools), budget)

    def test_unexpectedly_large_summary_preserves_history(self):
        client = Client(Model("http://localhost", "m"))
        messages = history()
        messages[2]["content"] = "brief"
        original = list(messages)
        with patch.object(client, "complete", return_value={"content": "x" * 3000}):
            with self.assertRaisesRegex(ContextTooLarge, "Summary and task"):
                compact(client, messages, [], 800)
        self.assertEqual(messages, original)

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
