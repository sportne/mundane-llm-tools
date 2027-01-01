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
from mundane.tools.edits import EditFile, Edit, WriteFile, Write, change_lines, validate_file_text, write_change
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

    def batch(self, *pairs, path="src/a.txt"):
        edits = [dict(old_text=old, new_text=new) for old, new in pairs]
        return EditFile().validate({"path": path, "edits": edits})

    def test_batch_schema_and_validation_preserve_single_replacements(self):
        tool = EditFile()
        params = tool.schema()["function"]["parameters"]
        self.assertFalse(params["additionalProperties"])
        self.assertEqual(params["required"], ["path"])
        edits = params["properties"]["edits"]
        self.assertEqual((edits["type"], edits["minItems"], edits["maxItems"]), ("array", 1, 32))
        item = edits["items"]
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(set(item["required"]), {"old_text", "new_text"})
        self.assertEqual(item["properties"], {k: {"type": "string"} for k in item["required"]})
        pair = dict(old_text="one", new_text="")
        path = "src/a.txt"
        self.assertEqual(tool.validate(dict(path=path, **pair)), Edit(path, "one", ""))
        for values in ({}, {"old_text": "one"}, {"new_text": ""}, dict(pair, edits=None),
                       dict(pair, edits=[pair]), dict(edits=[pair], old_text=None),
                       dict(edits=[pair], new_text=""), dict(edits=[pair], extra=True),
                       dict(pair, old_text=None), dict(pair, new_text=False)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                tool.validate(dict(path=path, **values))
        for invalid in (None, [], pair, "[]", [pair] * 33, [None], [pair, []], [{"new_text": ""}],
                        [{"old_text": "one"}], [dict(pair, path="other")], [dict(pair, new_text=None)],
                        [dict(pair, old_text=1)], [dict(pair, new_text=True)]):
            with self.subTest(edits=invalid), self.assertRaises(ValueError):
                tool.validate(dict(path=path, edits=invalid))
        for values in ({"edits": [pair]}, dict(path=None, edits=[pair])):
            with self.assertRaises(ValueError):
                tool.validate(values)

    def test_batch_swaps_adjacent_original_blocks_in_one_preview_and_save(self):
        original = "α\r\nβ\r\nend".encode()
        self.path.write_bytes(original)
        args = self.batch(("β\n", "α\r\n"), ("end", ""), ("α\n", "β\n"))
        with (patch("builtins.input", return_value="yes") as ask,
              patch("mundane.tools.edits.write_change", wraps=write_change) as save):
            self.assertEqual(EditFile().execute(self.access, args), "Saved src/a.txt.")
            ask.assert_called_once()
            save.assert_called_once()
        self.assertEqual(self.diff.getvalue().count("Proposed change"), 1)
        self.assertIn("-end", self.diff.getvalue())
        self.assertEqual(self.path.read_bytes(), "β\r\nα\r\n".encode())

    def test_batch_size_boundaries_and_no_op(self):
        source = "".join(f"[{n}]" for n in range(32))
        self.path.write_bytes(source.encode())
        with patch("builtins.input", return_value="yes") as ask:
            self.assertEqual(EditFile().execute(self.access, self.batch((source, source))), "No change needed.")
            ask.assert_not_called()
            args = self.batch(*[(f"[{n}]", str(n)) for n in reversed(range(32))])
            EditFile().execute(self.access, args)
            ask.assert_called_once()
        self.assertEqual(self.path.read_text(), "".join(map(str, range(32))))

    def test_batch_conflicts_use_request_indices_and_do_not_offer_partial_edits(self):
        original = b"one\r\ntwo\r\naaa\r\n"
        self.path.write_bytes(original)
        for targets, hint in (
            (("one", "introduced"), "Edit 2:.*No exact match"),
            (("one", ""), "Edit 2:.*empty"),
            (("two", "aa"), "Edit 2:.*line 3 at columns 1 and 2"),
            (("two", "two"), "Edits 1 and 2 overlap"),
            (("two", "aaa", "one\nt"), "Edits 1 and 3 overlap"),
            (("one\n", "one\r\n"), "Edits 1 and 2 overlap"),
        ):
            with self.subTest(targets=targets), patch("builtins.input") as ask:
                args = self.batch(*[(target, "introduced") for target in targets])
                with self.assertRaisesRegex(ValueError, hint):
                    EditFile().execute(self.access, args)
                ask.assert_not_called()
                self.assertEqual(self.path.read_bytes(), original)
        with patch("builtins.input", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "overlap"):
            EditFile().execute(self.access, self.batch(("one", "one"), ("ne", "x")))
        self.assertEqual(self.diff.getvalue(), "")

    def test_file_text_limit_counts_utf8_bytes_and_excludes_nul(self):
        exact = "é" * 2_000_000
        validate_file_text(exact)
        for invalid in (exact + "x", "a\0b"):
            with self.assertRaisesRegex(ValueError, "UTF-8 text up to 4 MB"):
                validate_file_text(invalid)

    def test_batch_checks_final_utf8_size_and_permissions_before_approval(self):
        hidden = self.out / "private"
        hidden.write_bytes(b"secret\n")
        with patch("builtins.input") as ask:
            for new, error in (("\0", "NUL"), ("\ud800", "UTF-8")):
                args = self.batch(("one", "changed"), ("two", new))
                with self.assertRaisesRegex(ValueError, f"Edit 2:.*{error}"):
                    EditFile().execute(self.access, args)
            # The two replacements alone fit. Retaining both CRLFs exceeds the byte limit.
            args = self.batch(("one", "a" * 2_000_000), ("two", "🙂" * 500_000))
            with self.assertRaisesRegex(ValueError, "4 MB"):
                EditFile().execute(self.access, args)
            with self.assertRaises(PermissionError):
                EditFile().execute(self.access, self.batch(("one", ""), ("two", ""), path="out/private"))
            ask.assert_not_called()
        self.assertEqual(self.diff.getvalue(), "")
        self.assertEqual(hidden.read_bytes(), b"secret\n")
        self.assertEqual(self.path.read_bytes(), b"one\r\ntwo\r\n")

    def test_batch_refusal_and_stale_approval_keep_all_changes_off_disk(self):
        args = self.batch(("one", "A"), ("two", "B"))
        with patch("builtins.input", return_value="no"):
            self.assertIn("declined", EditFile().execute(self.access, args))
        self.assertEqual(self.path.read_bytes(), b"one\r\ntwo\r\n")

        def race(name, original, proposed):
            self.assertEqual(proposed, "A\r\nB\r\n")
            self.path.write_bytes(b"newer")
            return True

        with self.assertRaisesRegex(ValueError, "Stale"):
            EditFile().execute(replace(self.access, approve=race), args)
        self.assertEqual(self.path.read_bytes(), b"newer")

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

    def test_large_preview_keeps_shifted_runs_and_incomplete_endings(self):
        for middle in ("repeat\r\n" * 6000, "".join(f"{i}\r\n" for i in range(6000))):
            original = middle + "last"
            proposed = "first\r\n" + middle + "updated"
            with patch("difflib.unified_diff", side_effect=AssertionError):
                crlf, lines = change_lines("file", original, proposed)
                preview = list(lines)
            self.assertTrue(crlf)
            self.assertLess(len(preview), 20)
            self.assertIn("@@ -1,3 +1,4 @@", preview)
            self.assertIn("@@ -5998,4 +5999,4 @@", preview)
            self.assertIn("+first", preview)
            self.assertIn("-last", preview)
            self.assertIn("+updated", preview)
            self.assertEqual(preview.count("\\ No newline at end of file"), 2)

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
