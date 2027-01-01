"""Fixed chat input during model waits and at approval boundaries."""

import io
import os
import threading
import unittest
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from fake_provider import EDIT, READ, STOCK, running_provider
from mundane.__main__ import main
from mundane.keyboard import unix_keys, windows_keys
from mundane.live_input import LiveInput
from mundane.sessions import Session
from mundane.workspace import prepare
from scratch import scratch_workspace


class FixedChatTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.stock = self.root / "stock.py"
        self.stock.write_text(STOCK, encoding="utf-8")
        self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.err.isatty = lambda: True
        stream = io.StringIO("\n")  # A single fresh decline at an approval.
        stream.isatty = lambda: True
        self.enterContext(patch("sys.stdin", stream))
        self.enterContext(patch.multiple("mundane.terminal", _fixed="chat", _tool=None, _context=None))
        for mod in ("menu", "terminal", "live_input"):
            self.enterContext(patch(f"mundane.{mod}.terminal_size", return_value=os.terminal_size((80, 24))))

    def chat(self, steps, busy, idle=("/exit",), *, approval="never"):
        provider = self.enterContext(running_provider(steps))
        config = provider.write_config(self.root, access=f'writable_dirs=["."]\nwrite_approval="{approval}"\n'
                                        '[history]\nenabled=true\n')
        prompts = [nullcontext(iter(s + "\r")) for s in ("Edit", *idle)]
        self.enterContext(patch("mundane.menu.keyboard", side_effect=prompts))
        scripts = iter(busy)

        @contextmanager
        def scripted_wait(editor, label):
            # Simulate the last input poll as an HTTP request completes.
            try:
                yield
            finally:
                editor.poll(iter(next(scripts, "")))

        with patch.object(LiveInput, "wait", scripted_wait):
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0, self.err.getvalue())
        return [r["messages"][1:] for r in provider.requests]

    def test_steer_skips_write_then_queue_is_literal_and_partial_line_survives(self):
        steps = [EDIT, {"text": "No changes"}, {"text": "Next"}]
        initial, revised, follow = self.chat(steps, ["/steer Inspect only\r", "//exit\rpartial"],
                                             idle=("\x15/exit",))
        self.assertEqual(initial[0]["content"], "Edit")
        self.assertEqual(revised, [initial[0], {"role": "user", "content": "Inspect only"}])
        self.assertEqual(follow[:2], revised)
        self.assertEqual([m["content"] for m in follow[2:]], ["No changes", "/exit"])
        self.assertEqual(self.stock.read_text(), STOCK)
        self.assertIn("> partial", self.err.getvalue())

    def test_local_read_accepts_direction_for_next_round(self):
        initial, follow = self.chat([READ, {"text": "Line 2"}], ["", "/steer Check line 2\r"])
        self.assertEqual(follow[0], initial[0])
        self.assertEqual([m["role"] for m in follow], ["user", "assistant", "tool", "user"])
        self.assertEqual(follow[-1]["content"], "Check line 2")
        self.assertEqual(self.stock.read_text(), STOCK)

    def test_pretyped_yes_is_a_question_and_never_an_approval(self):
        with patch("mundane.terminal.discard_pending_input") as flush:
            _, declined, follow = self.chat([EDIT, {"text": "Declined"}, {"text": "Next"}],
                                            ["yes\r"], approval="always")
        flush.assert_called_once()
        self.assertEqual(declined[-1]["content"], "User declined. File unchanged.")
        self.assertEqual(follow[-1]["content"], "yes")
        self.assertEqual(self.stock.read_text(), STOCK)

    def test_failure_holds_question_until_explicit_send(self):
        _, follow = self.chat([{"status": 400}, {"text": "Next"}], ["Later\r"],
                              idle=("/clearctx", "/send", "/exit"))
        self.assertIn("Held for review", self.err.getvalue())
        self.assertEqual([m["content"] for m in follow], ["Later"])

    def test_held_question_keeps_blocked_literal_slash_draft_editable(self):
        requests = self.chat([{"status": 400}], ["Later\r"],
                             idle=("//path", " here", "\x15/unqueue", "/exit"))
        self.assertEqual(len(requests), 1)
        self.assertIn("> //path here", self.err.getvalue())

    def test_save_failure_holds_queue(self):
        with patch.object(Session, "save", side_effect=[OSError("disk full"), "Session", "Session"]):
            _, follow = self.chat([{"text": "Answer"}, {"text": "Next"}], ["Later\r"],
                                  idle=("/send", "/save", "/send", "/exit"))
        self.assertEqual(follow[-1]["content"], "Later")
        self.assertIn("Use /save before sending", self.err.getvalue())

    def test_uncertain_ssh_blocks_auto_and_manual_release(self):
        def remote(*args):
            workspace = prepare(*args)
            workspace.remote = SimpleNamespace(uncertain="stock.py")
            return workspace

        with patch("mundane.__main__.prepare", remote):
            requests = self.chat([{"text": "Answer"}], ["Later\r"],
                                 idle=("\x03", "/send", "/unqueue", "/exit"))
        self.assertEqual(len(requests), 1)
        self.assertIn("/unqueue then verify the worker write with read_file", self.err.getvalue())
        self.assertIn("Removed.", self.err.getvalue())

    def test_failed_direction_recovery(self):
        requests = self.chat([{"status": 400}], ["/steer Inspect only\r"],
                             idle=("/send", "/unqueue", "/exit"))
        self.assertEqual(len(requests), 1)
        self.assertIn("Direction not applied. Held for review: Inspect only", self.err.getvalue())
        self.assertIn("/unqueue then retry", self.err.getvalue())

    def test_applied_direction_still_visible_if_next_round_fails(self):
        self.chat([EDIT, {"status": 400}], ["/steer Inspect only\r"])
        self.assertIn("Added direction: Inspect only", self.err.getvalue())


class LiveInputTests(unittest.TestCase):
    def setUp(self):
        self.live = LiveInput(())
        self.live.start("Original")

    def test_single_slot_and_steering_window(self):
        live = self.live
        live.poll(iter("/steer change\r"))
        self.assertIsNone(live.pending)
        live.open_round(1, True)
        live.poll(iter("\rNext\r"))
        self.assertEqual(live.line, ("Next", 4))
        self.assertEqual(live.take_steer(), "change")
        self.assertEqual(live.pending, ("steer", "change"))
        live.poll(iter("\x15/unqueue\r"))
        self.assertEqual(live.pending, ("steer", "change"))
        live.steered("New question", 100)
        live.poll(iter("\x15Other\r"))
        self.assertEqual(live.pending, ("queue", "Other"))
        self.assertIsNone(live.take_steer())

    def test_footer_sanitizes_draft_and_clears_preview(self):
        live = self.live
        live.report("Read stock.py")
        live.show_preview("\x1b[2JHello\nthere \u202e", "draft")
        rows = live.footer("Waiting for model", "|", 48, 7)
        self.assertEqual(len(rows), 6)
        self.assertIn("Read stock.py", rows)
        self.assertIn("Hello there", "".join(rows))
        self.assertNotIn("\x1b", "".join(rows))
        self.assertNotIn("\u202e", "".join(rows))
        live.show_preview("", "draft")
        self.assertNotIn("Hello", str(live.footer("Waiting", "|", 48, 7)))

    def test_steering_after_tools_blocks_removal_once_claimed(self):
        self.live.open_tools(1, True)
        self.assertIn("after tools", self.live.hint())
        self.live.poll(iter("/steer change\r"))
        self.assertTrue(self.live.claim_steer())
        self.live.poll(iter("/unqueue\r"))
        self.assertEqual(self.live.take_steer(), "change")
        self.assertEqual(self.live.line[0], "/unqueue")
        self.live.hold()
        self.live.submit()
        self.assertIsNone(self.live.pending)

    def test_amended_question_limit_in_bytes(self):
        self.live.start("é" * (128 * 1024))
        self.live.open_round(1, False)
        self.live.poll(iter("/steer X\r"))
        self.assertIsNone(self.live.pending)
        self.assertIn("too long", self.live.hint())

    def test_spinner_stops_reading_on_interrupt(self):
        ready = threading.Event()
        reader = []

        def keys():
            reader.append(threading.current_thread())
            yield from "partial"
            ready.set()
            while True:
                yield None

        @contextmanager
        def console(*, polling, partial):
            self.assertTrue(polling)
            yield keys()

        with patch("mundane.live_input.keyboard", console), redirect_stderr(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                with self.live.wait("Thinking"):
                    self.assertTrue(ready.wait(3))
                    raise KeyboardInterrupt
        self.assertEqual(self.live.line, ("partial", 7))
        self.assertFalse(reader[0].is_alive())

    def test_final_poll_uses_interrupt_cleanup(self):
        for key in ("\x03", "\x04", "\x1a"):
            with self.subTest(key=key), redirect_stderr(io.StringIO()), \
                    patch("mundane.live_input.keyboard", return_value=nullcontext(iter(key))), \
                    patch("_thread.interrupt_main"), self.assertRaises(KeyboardInterrupt):
                with self.live.wait("Saving remote file"):
                    pass

    def test_spinner_eof_cancels_even_without_signal_delivery(self):
        ready = threading.Event()
        with patch("mundane.live_input.keyboard", return_value=nullcontext(iter("\x04"))), \
                patch("_thread.interrupt_main", side_effect=ready.set), redirect_stderr(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                with self.live.wait("Saving remote file"):
                    self.assertTrue(ready.wait(3))

    def test_windows_partial_key_does_not_block(self):
        hits = iter([True, False, True, True, False, True])
        chars = iter(["\xe0", "K", "\ud83d", "\ude00"])
        console = SimpleNamespace(kbhit=lambda: next(hits), getwch=lambda: next(chars))
        with patch.dict("sys.modules", msvcrt=console):
            keys = windows_keys(polling=True, partial=self.live.partial)
            self.assertEqual([next(keys) for _ in range(3)], [None, "left", None])
            self.assertEqual(next(windows_keys(polling=True, partial=self.live.partial)), "😀")

    def test_unix_partial_key_does_not_block(self):
        with patch("sys.stdin", SimpleNamespace(fileno=lambda: 1, encoding="utf-8")), \
                patch("select.select", side_effect=[([1],), ([],), ([1],)]), \
                patch("os.read", side_effect=[b"\xc3", b"\xa9"]):
            self.assertIsNone(next(unix_keys(polling=True, partial=self.live.partial)))
            self.assertEqual(next(unix_keys(polling=True, partial=self.live.partial)), "é")
