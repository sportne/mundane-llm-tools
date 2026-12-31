"""Test file changes against real temporary targets and simulated approvals.

Compare previews and final contents for accepted, refused and ambiguous
changes. Modify targets during approval to check that the original preview
cannot authorize writing a different file or overwriting newer content.
"""

import io
import os
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch

from mundane.access import Access
from mundane.tools.edits import EditFile, Edit, WriteFile, Write
from mundane.tools.filesystem import chat_tools
from mundane.tools.review import review_tools
from scratch import scratch_workspace


class EditTests(unittest.TestCase):
    def setUp(self):
        root = self.root = self.enterContext(scratch_workspace())
        self.src = root / "src"
        self.src.mkdir()
        self.out = root / "out"
        self.out.mkdir()
        (root / "config").touch()
        self.access = Access(root, (self.src,), (self.src, self.out), root / "config")
        self.path = self.src / "a.txt"
        self.path.write_bytes(b"one\r\ntwo\r\n")
        self.diff = io.StringIO()
        self.enterContext(redirect_stderr(self.diff))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.enterContext(patch("sys.stderr.isatty", return_value=True))
        self.discard = self.enterContext(patch("mundane.terminal.discard_pending_input"))

    def test_disabled_or_noninteractive_denies_even_direct_calls(self):
        for mode, stdin, stderr in (("disabled", True, True), ("always", False, True),
                                    ("always", True, False)):
            access = replace(self.access, write_approval=mode)
            with self.subTest(mode=mode, stdin=stdin, stderr=stderr), \
                    patch("sys.stdin.isatty", return_value=stdin), \
                    patch("sys.stderr.isatty", return_value=stderr), \
                    patch("builtins.input", return_value="yes") as ask:
                self.assertNotIn("edit_file", chat_tools(access))
                self.assertNotIn("write_file", chat_tools(access))
                with self.assertRaises(PermissionError):
                    EditFile().execute(access, Edit("src/a.txt", "one", "changed"))
                with self.assertRaises(PermissionError):
                    WriteFile().execute(access, Write("out/new", "changed"))
                ask.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"one\r\ntwo\r\n")
        self.assertFalse((self.out / "new").exists())

    def test_never_skips_prompt_only(self):
        access = replace(self.access, write_approval="never")
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input") as ask:
            self.assertIn("edit_file", chat_tools(access))
            EditFile().execute(access, Edit("src/a.txt", "one", "changed"))
            WriteFile().execute(access, Write("out/new", "new"))
            for denied in (Write("other", "denied"), Write("out/new", "denied"),
                           Write("out/new", "denied", True),
                           Write("src/../other", "denied"), Write("src/.git/config", "denied")):
                with self.assertRaises(PermissionError):
                    WriteFile().execute(access, denied)
            with self.assertRaises(ValueError):
                WriteFile().execute(access, Write("src/a.txt", "changed"))
            ask.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"changed\r\ntwo\r\n")
        self.assertEqual((self.out / "new").read_text(), "new")
        self.assertFalse((self.root / "other").exists())

    def test_approve_and_refuse(self):
        self.assertIn("edit_file", chat_tools(self.access))
        self.assertNotIn("edit_file", review_tools())
        with patch("builtins.input", side_effect=["  YeS  ", "no", "yes"]):
            EditFile().execute(self.access, Edit("src/a.txt", "one\ntwo", "one\nthree"))
            self.assertEqual(self.path.read_bytes(), b"one\r\nthree\r\n")
            self.assertIn("-two", self.diff.getvalue())
            self.assertIn("+three", self.diff.getvalue())
            self.assertNotIn(r"\r", self.diff.getvalue())
            self.assertEqual(self.diff.getvalue().count("(CRLF)"), 1)
            proposal = Write("src/a.txt", "full", overwrite=True)
            self.assertIn("declined", WriteFile().execute(self.access, proposal))
            self.assertEqual(self.path.read_bytes(), b"one\r\nthree\r\n")
            WriteFile().execute(self.access, proposal)
            self.assertEqual(self.path.read_bytes(), b"full")

    def test_pending_input_failure_skips_approval_and_write(self):
        self.discard.side_effect = OSError("Cannot discard pending input")
        with patch("builtins.input", return_value="yes") as ask, self.assertRaises(OSError):
            EditFile().execute(self.access, Edit("src/a.txt", "one", "changed"))
        ask.assert_not_called()
        self.assertIn("+changed", self.diff.getvalue())
        self.assertEqual(self.path.read_bytes(), b"one\r\ntwo\r\n")

    def test_preview_keeps_mixed_endings_and_control_characters_visible(self):
        for content in ("one\ntwo\n", "one\r\ntwo\n", "one\r\ntwo\x1b", "one\r\ntwo\rthree\r\n"):
            with self.subTest(content=content), patch("builtins.input", return_value="no"):
                self.diff.seek(0)
                self.diff.truncate()
                WriteFile().execute(self.access, Write("src/a.txt", content, True))
                preview = self.diff.getvalue()
                self.assertNotIn("\x1b", preview)
                if "\x1b" in content:
                    self.assertIn(r"\x1b", preview)
                    self.assertIn("No newline at end of file", preview)
                else:
                    self.assertNotIn("(CRLF)", preview)
                    self.assertIn(r"\r", preview)
                self.assertEqual(self.path.read_bytes(), b"one\r\ntwo\r\n")

    def test_preview_distinguishes_literal_escapes_from_control_characters(self):
        for literal, control in [(r"\r", "\r"), (r"\x01", "\x01"), (r"\t", "\t")]:
            with self.subTest(literal=literal), patch("builtins.input", return_value="no"):
                self.diff.seek(0)
                self.diff.truncate()
                self.path.write_bytes(("a" + literal + "\n").encode())
                WriteFile().execute(self.access, Write("src/a.txt", "a" + control + "\n", True))
                self.assertIn("-a\\" + literal + "\n+a" + literal + "\n", self.diff.getvalue())
                self.assertNotIn(control, self.diff.getvalue())

    def test_failed_edits_explain_how_to_retry_before_approval(self):
        for source, target, hint in (
            ("abc", "", "empty.*nonempty.*anchor"),
            ("", "", "file is empty.*full-file write.*report"),
            ("  abc\n", " abc \n", "No exact match.*unchanged.*Read.*without line numbers"),
            ("aaa", "aa", "line 1 at columns 1 and 2"),
            ("head\r\n🙂\u2028é + é\r\n", "é", "line 2 at columns 3 and 7"),
            ("x\ry\nx\n\nx", "x", "lines 1 and 2.*may be more.*unique"),
        ):
            with self.subTest(source=source, target=target), patch("builtins.input") as ask:
                self.path.write_bytes(source.encode())
                with self.assertRaisesRegex(ValueError, hint):
                    EditFile().execute(self.access, Edit("src/a.txt", target, "changed"))
                ask.assert_not_called()
                self.assertEqual(self.diff.getvalue(), "")
                self.assertEqual(self.path.read_bytes(), source.encode())

    def test_unique_retry_edits_only_the_second_method_and_preserves_crlf(self):
        body = "    n = 1\n    return n\n"
        first = "def first():\n" + body
        second = "def second():\n" + body
        original = (first + second).replace("\n", "\r\n").encode()
        self.path.write_bytes(original)
        with patch("builtins.input", return_value="yes") as ask:
            with self.assertRaisesRegex(ValueError, "lines 2 and 5"):
                EditFile().execute(self.access, Edit("src/a.txt", body, "    return 2\n"))
            ask.assert_not_called()
            self.assertEqual(self.path.read_bytes(), original)
            updated = "def second():\n    return 2\n"
            EditFile().execute(self.access, Edit("src/a.txt", second, updated))
            ask.assert_called_once()
        self.assertEqual(self.path.read_bytes(), (first + updated).replace("\n", "\r\n").encode())

    def test_forbidden_edits_do_not_expose_matches(self):
        hidden = self.out / "private"
        hidden.write_bytes(b"secret marker\nsecret marker\n")
        with patch("builtins.input") as ask:
            with self.assertRaises(PermissionError) as denied:
                EditFile().execute(self.access, Edit("out/private", "marker", "x"))
            self.assertNotIn("secret", str(denied.exception))
            self.assertNotIn("lines", str(denied.exception))
            self.assertEqual(self.diff.getvalue(), "")
            self.assertEqual(hidden.read_bytes(), b"secret marker\nsecret marker\n")
            with self.assertRaises(PermissionError):
                WriteFile().execute(self.access, Write("elsewhere", "x"))
            ask.assert_not_called()

    def test_stale(self):
        def race():
            self.path.write_text("newer")
            return "yes"

        with patch("builtins.input", side_effect=race):
            with self.assertRaisesRegex(ValueError, "Stale.*new preview"):
                EditFile().execute(self.access, Edit("src/a.txt", "one", "new"))
        self.assertEqual(self.path.read_text(), "newer")

    def test_write_only(self):
        target = self.out / "new"
        with patch("builtins.input", return_value="yes") as ask:
            WriteFile().execute(self.access, Write("out/new", "hello"))
            with self.assertRaises(PermissionError):
                WriteFile().execute(self.access, Write("out/new", "oops", True))
            ask.assert_called_once()
        self.assertEqual(target.read_text(), "hello")

    def test_link_swapped_during_approval(self):
        outside = self.root / "other"
        outside.mkdir()

        def swap():
            self.out.rmdir()
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside), str(self.out))
            else:
                self.out.symlink_to(outside, target_is_directory=True)
            return "yes"

        with patch("builtins.input", side_effect=swap):
            with self.assertRaises(PermissionError):
                WriteFile().execute(self.access, Write("out/new", "hello"))
        self.assertFalse((outside / "new").exists())
