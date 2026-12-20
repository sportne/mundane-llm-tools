"""Exercise Ctrl+C during interactive chat with the loopback provider."""

import _thread
import io
import json
import signal
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import EDIT, STOCK, Handler, Provider
from mundane.__main__ import main


DELEGATED_EDIT = [{"text": "REQUEST: edit_file " + json.dumps(EDIT["args"])}, EDIT,
                  {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
EDITED = STOCK.replace("available > requested", "available >= requested")


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.stock = self.root / "stock.py"
        self.stock.write_text(STOCK, encoding="utf-8")
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def chat(self, questions, steps, cancel_at=(), *, delegated=False, interactive=True):
        provider = self.enterContext(Provider(steps))
        config = provider.write_config(self.root, delegated=delegated,
                                       access='writable_dirs=["."]\nwrite_approval="never"\n')
        disconnects = {number: threading.Event() for number in cancel_at}
        reply = Handler.reply

        def delayed(handler, *args):
            disconnected = disconnects.get(len(provider.requests))
            if disconnected is not None:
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
        for number, disconnected in disconnects.items():
            self.assertTrue(disconnected.wait(1), f"Request {number} did not disconnect")
        return provider.requests

    def test_cancelled_edit_never_runs_and_follow_up_keeps_prior_turn(self):
        requests = self.chat("First\nCancel me\nNext\n/exit\n",
                             [{"text": "Remember this"}, EDIT, {"text": "Done"}], {2})
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        self.assertEqual(self.out.getvalue(), "Remember this\nDone\n")
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual(len(requests), 3)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "Remember this", "Next"])

    def test_delegated_edit_runs_without_cancellation(self):
        self.chat("Change it\n/exit\n", DELEGATED_EDIT, delegated=True)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), EDITED)

    def test_cancelled_translation_does_not_execute_or_retry(self):
        requests = self.chat("Change it\nNext\n/exit\n", DELEGATED_EDIT, {2}, delegated=True)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        self.assertEqual([r["model"] for r in requests], ["reason", "translator"] * 2)
        self.assertEqual(len(requests[2]["messages"]), 2)
        self.assertEqual(self.out.getvalue(), "OK\n")

    def test_interrupt_after_truncation_finishes_edit_then_returns_to_chat(self):
        original_open = Path.open
        previous = signal.getsignal(signal.SIGINT)

        def interrupt_open(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            if path == self.stock and mode == "w":
                _thread.interrupt_main()
            return stream

        with patch.object(Path, "open", interrupt_open):
            requests = self.chat("Edit\nNext\n/exit\n", [EDIT, {"text": "Done"}])
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), EDITED)
        self.assertIn("Saved 'stock.py' before cancellation.", self.err.getvalue())
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Next"])

    def test_interrupt_during_answer_output_discards_turn(self):
        with patch("mundane.__main__.show_answer", side_effect=[KeyboardInterrupt, None]):
            requests = self.chat("First\nNext\n/exit\n", [{"text": "Long"}, {"text": "Done"}])
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Next"])

    def test_interrupt_after_compaction_keeps_original_history(self):
        steps = [{"text": s} for s in ("First answer", "summary", "Done")]
        with patch("mundane.commands.progress", side_effect=KeyboardInterrupt):
            requests = self.chat("First\n/compact\nNext\n/exit\n", steps)
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "First answer", "Next"])

    def test_cancelled_save_and_compaction_leave_history_intact(self):
        steps = [{"text": s} for s in ("First answer", "late-name", "late summary", "Done")]
        requests = self.chat("First\n/save\n/compact\nNext\n/exit\n", steps, {2, 3})
        self.assertEqual(self.err.getvalue().count("Cancelled. Back to chat."), 2)
        self.assertFalse(list((self.root / ".mundane-llm-tools").glob("*.json")))
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "First answer", "Next"])

    def test_noninteractive_interrupt_exits_without_reading_next_turn(self):
        requests = self.chat("First\nNext\n", [EDIT], {1}, interactive=False)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        self.assertEqual(len(requests), 1)
        self.assertIn("Cancelled.", self.err.getvalue())
