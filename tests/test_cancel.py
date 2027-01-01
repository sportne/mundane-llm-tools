"""Interrupt real chat operations at reproducible points.

Delay loopback replies or interrupt local operations to exercise Ctrl+C.
Inspect the next request and the files on disk separately because dropping
a cancelled turn must preserve edits that finished before the interruption.
"""

import _thread
import base64
import io
import json
import signal
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import DEMO, EDIT, STOCK, Handler, example_steps, running_provider
from mundane.__main__ import main
from mundane.session_store import CONTEXTS, metadata
from mundane.snapshots import read_snapshot
from scratch import scratch_workspace
from test_client import call
from test_image_inputs import PNG


DELEGATED_EDIT = [{"text": "REQUEST: edit_file " + json.dumps(EDIT["args"])}, EDIT,
                  {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
EDITED = STOCK.replace("available > requested", "available >= requested")


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.stock = self.root / "stock.py"
        self.stock.write_text(STOCK, encoding="utf-8")
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def chat(self, questions, steps, cancel_at=(), *, delegated=False, interactive=True, approval="never"):
        provider = self.enterContext(running_provider(steps))
        config = provider.write_config(self.root, delegated=delegated,
                                       access=f'writable_dirs=["."]\nwrite_approval="{approval}"\n')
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
        stream = io.StringIO(questions)
        stream.isatty = lambda: interactive
        with patch("sys.stdin", stream):
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0 if interactive else 130, self.err.getvalue())
        for number, disconnected in disconnects.items():
            self.assertTrue(disconnected.wait(1), f"Request {number} did not disconnect")
        return provider.requests

    def test_scripted_approval_walkthrough(self):
        self.err.isatty = lambda: True
        inputs = ["Why does exact stock fail?", "Fix it", "no", "Try again", "yes", "Show it", "/exit", "discard"]
        with patch("mundane.terminal.discard_pending_input"), patch("builtins.input", side_effect=inputs):
            requests = self.chat("", DEMO, approval="always")
        self.assertEqual(requests[3]["messages"][-1]["content"], "User declined. File unchanged.")
        self.assertIn("User declined. File unchanged.\n", self.err.getvalue())
        self.assertIn("Saved stock.py", requests[5]["messages"][-1]["content"])
        self.assertIn("return available >= requested", self.out.getvalue())
        self.assertEqual(self.stock.read_text(encoding="utf-8"), EDITED)

    def test_cancelled_image_turn_requires_reattachment(self):
        (self.root / "photo.png").write_bytes(base64.b64decode(PNG.split(",")[1]))
        sent, later = self.chat("/attach photo.png\nInspect\nNext\n", [{"text": "Old"}, {"text": "New"}], {1})
        self.assertIn(PNG, str(sent))
        self.assertIn("Reattach", self.err.getvalue())
        self.assertNotIn(PNG, str(later) + self.err.getvalue())
        self.assertEqual(later["messages"][-1]["content"], "Next")

    def test_cancelled_edit_never_runs_and_follow_up_keeps_prior_turn(self):
        steps = example_steps("cancellation")
        # The handler above holds the reply until cancellation instead of sleeping.
        steps[1].pop("delay")
        requests = self.chat("Remember PINE-47\nFix stock.py\nWhat code?\n/exit\n", steps, {2})
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        self.assertEqual(self.out.getvalue(), "I remember PINE-47.\nPINE-47 is still here.\n")
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual(len(requests), 3)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["Remember PINE-47", "I remember PINE-47.", "What code?"])

    def test_delegated_edit_runs_without_cancellation(self):
        self.chat("Change it\n/exit\n", DELEGATED_EDIT, delegated=True)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), EDITED)

    def test_delegated_batch_prompts_for_each_edit(self):
        self.err.isatty = lambda: True
        calls = [call("edit_file", EDIT["args"], "first"),
                 call("write_file", {"path": "note.txt", "content": "ok"}, "second")]
        steps = [{"text": "Fix stock.py and write ok to note.txt."},
                 {"message": {"role": "assistant", "tool_calls": calls}},
                 {"text": "Only the note was saved."}, {"text": "ANSWER"}]
        with patch("mundane.terminal.discard_pending_input"), \
                patch("builtins.input", side_effect=["Edit", "no", "yes", "/exit", "discard"]):
            requests = self.chat("", steps, delegated=True, approval="always")
        self.assertEqual(self.err.getvalue().count("Type yes to apply, Enter to decline"), 2)
        self.assertEqual(self.stock.read_text(), STOCK)
        self.assertEqual((self.root / "note.txt").read_text(), "ok")
        self.assertIn("User declined", requests[2]["messages"][-2]["content"])
        self.assertIn("Saved note.txt", requests[2]["messages"][-1]["content"])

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

    def test_interrupt_approval_stops_remaining_calls_in_batch(self):
        batch = {"role": "assistant", "content": None, "tool_calls": [
            call("edit_file", EDIT["args"], "first"),
            call("write_file", {"path": "second.txt", "content": "second"}, "second"),
            call("write_file", {"path": "third.txt", "content": "third"}, "third"),
        ]}
        self.err.isatty = lambda: True
        with patch("mundane.terminal.discard_pending_input"), \
                patch("builtins.input", side_effect=["Edit", "yes", KeyboardInterrupt, "Next", "/exit", "discard"]):
            requests = self.chat("", [{"message": batch}, {"text": "Done"}], approval="always")
        self.assertEqual(self.stock.read_text(), EDITED)
        self.assertFalse((self.root / "second.txt").exists())
        self.assertFalse((self.root / "third.txt").exists())
        self.assertEqual(self.err.getvalue().count("Type yes to apply, Enter to decline"), 2)
        self.assertNotIn("third.txt", self.err.getvalue())
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual(len(requests), 2)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Next"])

    def test_queued_yes_cannot_approve_an_edit(self):
        self.err.isatty = lambda: True
        queued = iter(["yes\n", "discard\n"])

        def flush():
            self.assertIn("+    return available >= requested", self.err.getvalue())
            self.assertEqual(sys.stdin.readline(), next(queued))

        with patch("mundane.terminal.discard_pending_input", side_effect=flush) as discard:
            requests = self.chat("Edit\nyes\n\n/exit\ndiscard\ndiscard\n", [EDIT, {"text": "Done"}], approval="always")
        self.assertEqual(discard.call_count, 2)
        self.assertIn("User declined", requests[1]["messages"][-1]["content"])
        self.assertEqual(self.stock.read_text(), STOCK)

    def test_close_failure_warns_about_partial_changes_without_cancellation(self):
        original_open = Path.open

        def fail_close(path, mode="r", *args, **kwargs):
            if path == self.stock and mode == "w":
                return BrokenStream()
            return original_open(path, mode, *args, **kwargs)

        class BrokenStream(io.StringIO):
            def close(self):
                super().close()
                raise OSError("simulated flush failure")

        with patch.object(Path, "open", fail_close):
            requests = self.chat("Edit\n/exit\n", [EDIT, {"text": "Failed"}])
        self.assertIn("stock.py", self.err.getvalue())
        self.assertIn("partial changes", self.err.getvalue())
        self.assertNotIn("Saved", self.err.getvalue())
        self.assertIn("partial changes", requests[1]["messages"][-1]["content"])

    def test_interrupt_and_write_failure_stop_the_turn(self):
        original_open = Path.open
        previous = signal.getsignal(signal.SIGINT)

        def fail_open(path, mode="r", *args, **kwargs):
            if path == self.stock and mode == "w":
                _thread.interrupt_main()
                raise OSError("simulated write failure")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", fail_open):
            requests = self.chat("Edit\nNext\n/exit\n", [EDIT, {"text": "Done"}])
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        self.assertIn("Write failed for 'stock.py'", self.err.getvalue())
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertNotIn("Saved 'stock.py'", self.err.getvalue())
        self.assertEqual(len(requests), 2)
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]], ["Next"])

    def test_interrupt_after_compaction_keeps_original_history(self):
        steps = [{"text": s} for s in ("First answer", "summary", "Done")]
        with patch("mundane.commands.progress", side_effect=KeyboardInterrupt):
            requests = self.chat("First\n/compact\nNext\n/exit\n", steps)
        self.assertIn("Cancelled. Back to chat.", self.err.getvalue())
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "First answer", "Next"])

    def test_interrupt_during_cleanup_keeps_published_compaction(self):
        unlink = Path.unlink
        published = []

        def interrupt(path, *args, **kwargs):
            if path.name in CONTEXTS and not published:
                current = metadata(path.parent).context
                published.extend(read_snapshot(path.parent / current))
                raise KeyboardInterrupt
            return unlink(path, *args, **kwargs)

        steps = [{"text": s} for s in ("Long answer. " * 100, "notes", "Brief recap", "Done")]
        with patch.object(Path, "unlink", interrupt):
            requests = self.chat("First\n/save\n/compact\nNext\n/exit\n", steps)
        summary, = published
        self.assertIn("Brief recap", summary["content"])
        self.assertEqual(requests[-1]["messages"][1:], [summary, {"role": "user", "content": "Next"}])

    def test_cancelled_save_and_compaction_leave_history_intact(self):
        steps = [{"text": s} for s in ("First answer", "late-name", "late summary", "Done")]
        requests = self.chat("First\n/save\n/compact\nNext\n/exit\n", steps, {2, 3})
        self.assertEqual(self.err.getvalue().count("Cancelled. Back to chat."), 2)
        self.assertFalse(list((self.root / ".mundane-llm-tools").rglob("metadata.json")))
        self.assertEqual([m["content"] for m in requests[-1]["messages"][1:]],
                         ["First", "First answer", "Next"])

    def test_noninteractive_interrupt_exits_without_reading_next_turn(self):
        requests = self.chat("First\nNext\n", [EDIT], {1}, interactive=False)
        self.assertEqual(self.stock.read_text(encoding="utf-8"), STOCK)
        self.assertEqual(len(requests), 1)
        self.assertIn("Cancelled.", self.err.getvalue())
