"""Steer a live CLI assignment while its model request is in flight."""

import io
import threading
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import Handler, running_provider
from mundane.__main__ import main
from mundane.live_input import LiveInput
from scratch import scratch_workspace
from test_client import call


class AgentSteeringTests(unittest.TestCase):
    def test_steer_disconnects_active_child_and_pairs_results_before_direction(self):
        # Providers can reuse an ID. Both results must stay in assignment order.
        calls = [call("spawn_agent", {"name": name, "task": "Check", "profile": "opinion"}, id="same")
                 for name in ("First", "Second")]
        steps = [{"message": {"role": "assistant", "content": None, "tool_calls": calls}},
                 {"text": "Discard"}, {"text": "Revised"}]
        root = self.enterContext(scratch_workspace())
        provider = self.enterContext(running_provider(steps))
        config = provider.write_config(root)
        out = self.enterContext(redirect_stdout(io.StringIO()))
        err = self.enterContext(redirect_stderr(io.StringIO()))
        disconnected = threading.Event()
        active = []
        hints = []
        reply = Handler.reply

        @contextmanager
        def wait(editor, label):
            self.assertFalse(active, "A child started a second keyboard reader")
            active.append(editor)
            try:
                yield
            finally:
                active.pop()

        def steer(handler, *args):
            if len(provider.requests) == 2:
                # Hold the child's response until cancellation closes its socket.
                hints.append(active[0].hint())
                active[0].poll(iter("/steer Change direction\r"))
                handler.connection.settimeout(3)
                try:
                    if not handler.connection.recv(1):
                        disconnected.set()
                except ConnectionError:
                    disconnected.set()
                except TimeoutError:
                    pass
            reply(handler, *args)

        self.enterContext(patch.multiple("mundane.terminal", _fixed="chat", _tool=None, _context=None))
        self.enterContext(patch("mundane.__main__.read_question", side_effect=["Assess", "/agents", "/exit"]))
        self.enterContext(patch.object(LiveInput, "wait", wait))
        self.enterContext(patch.object(Handler, "reply", steer))
        code = main(["chat", "--agents", "--no-fixed", "--config", str(config), "--workspace", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertTrue(disconnected.wait(1), err.getvalue())
        self.assertIn("interrupts agent", hints[0])
        self.assertNotIn("after tools", hints[0])
        self.assertIn("No agents in this chat", err.getvalue())
        self.assertEqual(out.getvalue().strip(), "Revised")
        _, child, lead = provider.requests
        self.assertIn("First", child["messages"][0]["content"])
        _, _, first, second, direction = lead["messages"][1:]
        for message, name, status in ((first, "First", "interrupted"), (second, "Second", "skipped")):
            self.assertEqual((message["role"], message["tool_call_id"]), ("tool", "same"))
            self.assertIn(name, message["content"])
            self.assertIn(status, message["content"])
        self.assertEqual(direction, {"role": "user", "content": "Change direction"})
