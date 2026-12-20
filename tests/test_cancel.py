"""Exercise Ctrl+C while chat is waiting on the loopback provider."""

import _thread
import io
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import EDIT, STOCK, Handler, Provider
from mundane.__main__ import main


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.stock = self.root / "stock.py"
        self.stock.write_text(STOCK, encoding="utf-8")
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def chat(self, questions, steps, cancel_at, *, delegated=False, interactive=True):
        provider = self.enterContext(Provider(steps))
        config = provider.write_config(self.root, delegated=delegated,
                                       access='writable_dirs=["."]\nwrite_approval="never"\n')
        disconnected = threading.Event()
        reply = Handler.reply

        def delayed(handler, *args):
            if len(provider.requests) in cancel_at:
                # Interrupt only after the request arrives. Hold the reply until
                # the client disconnects, with a timeout for a broken client.
                _thread.interrupt_main()
                handler.connection.settimeout(3)
                try:
                    if not handler.connection.recv(1):
                        disconnected.set()
                except ConnectionError:
                    disconnected.set()
            reply(handler, *args)

        self.enterContext(patch.object(Handler, "reply", delayed))
        worker = threading.Thread(target=provider.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(provider.shutdown)
        stream = io.StringIO(questions)
        stream.isatty = lambda: interactive
        with patch("sys.stdin", stream):
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0 if interactive else 130, self.err.getvalue())
        self.assertTrue(disconnected.wait(1))
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        return provider.requests

    def test_cancelled_edit_never_runs_and_follow_up_keeps_prior_turn(self):
        requests = self.chat("First\nCancel me\nNext\n/exit\n",
                             [{"text": "Remember this"}, EDIT, {"text": "Done"}], {2})
        self.assertEqual(self.out.getvalue(), "Remember this\nDone\n")
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual(len(requests), 3)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "Remember this", "Next"])

    def test_cancelled_translation_does_not_execute_or_retry(self):
        steps = [{"text": "Edit stock.py"}, EDIT, {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
        requests = self.chat("Change it\nNext\n/exit\n", steps, {2}, delegated=True)
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"] * 2)
        self.assertEqual(len(requests[2]["messages"]), 2)
        self.assertEqual(self.out.getvalue(), "OK\n")

    def test_cancelled_save_and_compaction_leave_history_intact(self):
        steps = [{"text": s} for s in ("First answer", "late-name", "late summary", "Done")]
        requests = self.chat("First\n/save\n/compact\nNext\n/exit\n", steps, {2, 3})
        self.assertEqual(self.err.getvalue().count("Cancelled. Back to chat."), 2)
        self.assertFalse(list((self.root / ".mundane-llm-tools").glob("*.json")))
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "First answer", "Next"])

    def test_noninteractive_interrupt_exits_without_reading_next_turn(self):
        requests = self.chat("First\nNext\n", [EDIT], {1}, interactive=False)
        self.assertEqual(len(requests), 1)
        self.assertIn("Cancelled.", self.err.getvalue())
