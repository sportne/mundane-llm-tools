"""Check the fixed terminal layout and its plain-output fallback.

Simulate screen sizes, stream capabilities and interruptions. Inspect
what the user would see, including context usage, escaped output and the
approval prompt, without changing the test runner's console.
"""

import io
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mundane.__main__ import parse_args
from mundane.agent import tool_activity, tool_summary
from mundane.config import Model
from mundane.terminal import (banner, context_percent, fixed_layout, read_approval, read_question,
                              show_answer, tool_started, track_context, waiting)
from mundane.tokens import estimate


class TerminalTests(unittest.TestCase):
    def test_layout_selection(self):
        for command in (["chat"], ["review", "base", "head"]):
            with self.subTest(command=command):
                self.assertTrue(parse_args(command).fixed)
                self.assertTrue(parse_args([*command, "--fixed"]).fixed)
                self.assertFalse(parse_args([*command, "--no-fixed"]).fixed)
        self.assertFalse(getattr(parse_args(["doctor"]), "fixed", False))

    def test_answer_spacing_only_in_terminal(self):
        with redirect_stdout(io.StringIO()) as output:
            show_answer("piped")
            output.isatty = lambda: True
            show_answer("interactive")
        self.assertEqual(output.getvalue(), "piped\n\ninteractive\n\n")

    def test_redirected_wait_is_one_plain_line(self):
        with redirect_stderr(io.StringIO()) as output, waiting("Busy", keep=True):
            pass
        self.assertEqual(output.getvalue(), "Busy...\n")

    def test_answer_cannot_erase_terminal_history(self):
        with redirect_stdout(io.StringIO()) as out:
            out.isatty = lambda: True
            show_answer("first\r\n\x1b[2Jsecond")
        self.assertEqual(out.getvalue(), "\nfirst\n\\x1b[2Jsecond\n\n")

    def test_interactive_question_with_redirected_answers(self):
        stdin = io.StringIO("question\n")
        stdin.isatty = lambda: True
        with patch("sys.stdin", stdin), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(read_question(Path(".")), "question")
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "> ")

    def test_animated_wait_clears_on_interrupt_and_fits_narrow_screen(self):
        frame = threading.Event()

        class Screen(io.StringIO):
            def write(self, text):
                if "/" in text:
                    frame.set()
                return super().write(text)

        screen = Screen()
        screen.isatty = lambda: True
        screen.fileno = lambda: 2
        with redirect_stderr(screen), patch("os.get_terminal_size", return_value=os.terminal_size((8, 24))):
            with self.assertRaises(KeyboardInterrupt), waiting("Waiting for model"):
                self.assertTrue(frame.wait(2))
                raise KeyboardInterrupt
        self.assertIn("| Waiti\r/ Waiti", screen.getvalue())
        self.assertTrue(screen.getvalue().endswith("\r       \r"))
        self.assertNotIn("\n", screen.getvalue())

    def test_tool_summaries_report_page_counts_without_contents(self):
        args = SimpleNamespace(path=".", query="private")
        self.assertEqual(tool_summary("search_text", args, "working tree\nfoo:1: private\nfoo:3: private", []),
                         "Found 2 matches in workspace")
        args.context = 1
        self.assertEqual(tool_summary("search_text", args, "working tree\nfoo\n> 1: private\n  2: other", []),
                         "Found 1 match in workspace")
        self.assertEqual(tool_summary("find_files", args, "secret\n[More available: repeat with start=2]", []),
                         "Listed 1+ entries in workspace")
        args.path = "src/secret"
        self.assertEqual(tool_summary("read_file", args, "working tree:src/secret\n2: private\n3: other", ["secret"]),
                         "Read 'src/[redacted]' (lines 2-3)")

    def test_activity_only_displays_escaped_redacted_path(self):
        args = SimpleNamespace(path="src/secret\n\x1b[2J", content="private")
        self.assertEqual(tool_activity("edit_file", args, ["secret"]),
                         r"Running edit_file 'src/[redacted]\n\x1b[2J'")
        self.assertEqual(tool_activity("search_text", SimpleNamespace(path=".", query="private"), []),
                         "Running search_text...")


class FixedLayoutTests(unittest.TestCase):
    def setUp(self):
        self.screen = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.enterContext(patch("sys.stdout.isatty", return_value=True))
        self.size = self.enterContext(patch("mundane.terminal.terminal_size", return_value=os.terminal_size((80, 24))))
        # Simulate an ANSI terminal without changing the test runner's console.
        system = SimpleNamespace(name="posix", environ={"TERM": "xterm"})
        self.enterContext(patch("mundane.terminal.os", system))

    def test_meter_tracks_primary_history_and_full_window(self):
        messages = [{"role": "system", "content": "Rules"}]
        schema = {"description": "tool " * 120}
        tools = {"fake": SimpleNamespace(schema=lambda: schema)}
        with fixed_layout("chat"):
            model = Model("http://localhost", "primary", context_window=2000, tokens_per_minute=500)
            track_context(model, messages, tools)
            self.assertEqual(context_percent(), estimate(messages, [schema]) // 20)
            messages.append({"role": "assistant", "content": "result " * 100})
            self.assertEqual(context_percent(), estimate(messages, [schema]) // 20)
            delegated = Model("http://localhost", "reason", context_window=2000, translator=model)
            track_context(delegated, messages, tools)
            self.assertEqual(context_percent(), estimate(messages, []) // 20)
            messages[:] = [{"role": "assistant", "content": "summary"}]
            self.assertEqual(context_percent(), estimate(messages, []) // 20)
        self.assertEqual(context_percent(), 0)

    def test_narrow_banner_reserves_space_for_context(self):
        with fixed_layout("review"):
            tool_started("git_read_file", "Reading")
            banner(size=(40, 8))
            track_context(Model("http://localhost", "m", context_window=10),
                          [{"role": "user", "content": "question"}], {})
            banner(size=(40, 8))
        titles = [part.split("\x1b[0m")[0] for part in self.screen.getvalue().split("\x1b[7m")[1:]]
        self.assertEqual([len(title) for title in titles], [39, 39])
        self.assertTrue(titles[0].endswith("CTX 00%  "))
        self.assertTrue(titles[1].endswith("CTX 100%  "))

    def test_input_and_approval(self):
        with (fixed_layout("chat"), patch("builtins.input", return_value="yes") as approval,
              patch("mundane.menu.read_line", side_effect=["hello", "next"]) as editor):
            self.assertEqual(read_question(Path("."), first=True), "hello")
            tool_started("read_file", "Reading stock.py")
            self.assertEqual(read_question(Path(".")), "next")
            with patch("mundane.terminal.discard_pending_input") as discard:
                tool_started("edit_file", "Editing stock.py")
                self.assertEqual(read_approval("stock.py"), "yes")
                discard.assert_called_once()
                approval.assert_called_once()
                self.assertEqual(editor.call_count, 2)
        self.assertIn("Mundane LLM Tools  |  Chat  |  Latest tool  read_file", self.screen.getvalue())
        self.assertIn("Latest tool  edit_file", self.screen.getvalue())
        self.assertIn("Type yes to apply, Enter to decline\nApply 'stock.py'? ", self.screen.getvalue())

    def test_wait_clears_both_rows_and_restores_layout_on_interrupt(self):
        with self.assertRaises(KeyboardInterrupt), fixed_layout("chat"), waiting("Working"):
            raise KeyboardInterrupt
        self.assertIn("Working\n[Input paused]  Ctrl+C to cancel", self.screen.getvalue())
        self.assertIn("\r\x1b[2K\x1b[A\x1b[2K", self.screen.getvalue())
        self.assertTrue(self.screen.getvalue().endswith("\x1b[H\x1b[M\x1b[22;1H"))
        with waiting("Back"):
            pass
        self.assertEqual(self.screen.getvalue().count("[Input paused]"), 1)

    def test_review_and_resize(self):
        with fixed_layout("review"), waiting("Working"):
            self.size.return_value = os.terminal_size((32, 10))
        self.assertIn("Review   Read only", self.screen.getvalue())
        self.assertNotIn("\x1b[2K", self.screen.getvalue())

    def test_small_terminal_uses_normal_prompt(self):
        self.size.return_value = os.terminal_size((32, 10))
        self.screen.isatty = lambda: True
        with fixed_layout("chat"), patch("builtins.input", return_value="hello"):
            self.assertEqual(read_question(Path("."), first=True), "hello")
            self.assertEqual(read_question(Path(".")), "hello")
        self.assertEqual(self.screen.getvalue(), "Chat ready. Use /help for commands or /exit to finish.\n")

    def test_fallback_still_discards_queued_approval(self):
        with patch("sys.stdout.isatty", return_value=False), fixed_layout("chat"):
            with patch("mundane.terminal.discard_pending_input") as discard, patch("builtins.input", return_value=""):
                self.assertEqual(read_approval("stock.py"), "")
                discard.assert_called_once()
        self.assertNotIn("\x1b", self.screen.getvalue())
        self.assertIn("Type yes to apply, Enter to decline\nApply 'stock.py'? ", self.screen.getvalue())

    def test_line_approval_uses_short_prompt_for_long_paths(self):
        with patch("mundane.terminal.discard_pending_input"), patch("builtins.input", return_value=""):
            read_approval("a" * 80)
        self.assertEqual(self.screen.getvalue(), "Type yes to apply, Enter to decline\nApply this change? ")
