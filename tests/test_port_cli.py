"""Exercise local migration setup and resume across interpreter restarts."""

import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import main
from mundane.port.cli import ask
from mundane.port.questions import Prompt
from scratch import scratch_workspace


ROOT = Path(__file__).resolve().parents[1]


class PortCliTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.config = self.root / "settings.toml"
        self.config.write_text('[access]\nreadable_dirs = ["."]\n', encoding="utf-8")
        self.workspace = self.root / "projects"
        for name in ("legacy", "java", "qt"):
            folder = self.workspace / name
            folder.mkdir(parents=True)
            (folder / "keep").write_bytes(b"original")
        self.options = ["port", "--config", str(self.config), "--workspace", str(self.workspace)]

    def port(self, *options, answers="", success=True):
        result = subprocess.run([sys.executable, "-B", "-m", "mundane", *self.options, *options],
                                cwd=ROOT, input=answers, capture_output=True, text=True,
                                encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if not success:
            self.assertEqual(result.stdout, "")
        return result

    def test_instructions_depend_on_the_question_kind(self):
        with patch("sys.stderr", io.StringIO()) as output, patch("sys.stdin", io.StringIO("yes\n" * 3)):
            ask(Prompt("text", "Command build?"))
            ask(Prompt("command", "Run tests?"))
            ask(Prompt("reconcile", "Outcome unknown."))
        self.assertEqual(output.getvalue(), "Command build? Run tests? Type yes: Outcome unknown. "
                         "Type yes after confirming it is safe to continue without replay: ")

    def test_terminal_decisions_require_a_fresh_answer(self):
        for kind in ("select", "plan", "dryRun", "mode", "writes", "destination", "command", "dependency",
                     "reconcile", "recover", "failures", "correction", "continue", "reopen", "retry"):
            stream = io.StringIO("yes\n/pause\n")
            with (self.subTest(kind=kind), patch("sys.stdin", stream), patch("sys.stderr", io.StringIO()),
                  patch.object(stream, "isatty", return_value=True),
                  patch("mundane.port.cli.discard_pending_input", side_effect=stream.readline)):
                with self.assertRaises(EOFError):
                    ask(Prompt(kind, "Proceed?"))

    def test_failed_terminal_clear_pauses_without_reading_a_reply(self):
        with (patch("sys.stdin", io.StringIO("yes\n")) as stream, patch("sys.stderr", io.StringIO()),
              patch.object(stream, "isatty", return_value=True),
              patch("mundane.port.cli.discard_pending_input", side_effect=OSError)):
            with self.assertRaises(EOFError):
                ask(Prompt("command", "Run tests?"))
            self.assertEqual(stream.tell(), 0)

    def test_scripted_approvals_and_typed_text_keep_pending_input(self):
        with (patch("sys.stdin", io.StringIO("yes\nmy answer\n")) as stream, patch("sys.stderr", io.StringIO()),
              patch("mundane.port.cli.discard_pending_input") as discard):
            self.assertEqual(ask(Prompt("command", "Run tests?")), "yes")
            with patch.object(stream, "isatty", return_value=True):
                self.assertEqual(ask(Prompt("text", "Question?")), "my answer")
            discard.assert_not_called()

    def test_independent_paths_and_named_restarts(self):
        first = self.port("--name", "Java port", "--source", "legacy", answers="java\n")
        self.assertIn("Destination directory", first.stderr)
        self.assertNotIn("Source directory", first.stderr)
        second = self.port("--target", str(self.workspace / "qt"), answers="legacy\n")
        self.assertIn("Source directory", second.stderr)
        self.assertNotIn("Destination directory", second.stderr)
        for name, target in (("Java port", "java"), ("qt", "qt")):
            result = self.port("--resume", name)
            self.assertIn(f"Reopened migration {name!r}", result.stdout)
            self.assertIn(f"Readable roots: legacy, {target}", result.stdout)
            self.assertIn("Checkpoint: idle", result.stdout)
        self.port("--name", "Java port", "--source", "legacy", "--target", "qt", success=False)
        self.port("--resume", "Java port", "--target", "qt", success=False)
        self.assertIn("legacy, java", self.port("--resume", "Java port").stdout)
        for folder in self.workspace.iterdir():
            self.assertEqual(list(folder.iterdir()), [folder / "keep"])
            self.assertEqual((folder / "keep").read_bytes(), b"original")

    def test_missing_input_and_invalid_scope_leave_no_records(self):
        for answers in ("", "legacy\n", "legacy\n\n", "legacy\nlegacy\n"):
            with self.subTest(answers=answers):
                self.port(answers=answers, success=False)
        self.assertFalse((self.root / ".mundane-llm-tools").exists())

    def test_restricted_restart_cannot_expose_saved_scope(self):
        self.port("--name", "example", answers="legacy\njava\n")
        (self.workspace / "legacy/public").mkdir()
        self.config.write_text('[access]\nreadable_dirs = ["projects/legacy/public", "projects/java"]\n',
                               encoding="utf-8")
        result = self.port("--resume", "example", success=False)
        self.assertNotIn("Checkpoint:", result.stderr)

    def test_setup_bypasses_chat_review_and_model(self):
        with (patch("mundane.__main__.prepare") as prepare,
              patch("mundane.__main__.Client") as client,
              patch("mundane.port.cli.show_answer")):
            code = main([*self.options, "--source", "legacy", "--target", "qt"])
        self.assertEqual(code, 0)
        prepare.assert_not_called()
        client.assert_not_called()
