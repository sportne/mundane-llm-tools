"""Protect unsaved CLI chats when switching conversations or leaving."""

import base64
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from mundane.session_store import metadata
from mundane.sessions import Session
from scratch import scratch_workspace
from test_cli import session
from test_image_inputs import PNG


class ChatGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.sessions = self.root / ".mundane-llm-tools" / "sessions"

    def interactive(self, lines, replies, *, access=""):
        provider = self.enterContext(running_provider([{"text": text} for text in replies]))
        config = provider.write_config(self.root, access=access)
        stream = io.StringIO("\n".join(lines) + "\n")
        stream.isatty = lambda: True
        with (patch("sys.stdin", stream), redirect_stdout(io.StringIO()) as out,
              redirect_stderr(io.StringIO()) as err, patch("mundane.terminal.discard_pending_input")):
            out.isatty = err.isatty = lambda: True
            code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertFalse(provider.steps, err.getvalue())
        return err.getvalue(), provider.requests

    def test_piped_clear_load_and_quit_never_consume_a_confirmation(self):
        steps = [{"text": text} for text in ("Original", "Notes", "Transient", "Unrelated", "Reply", "Unsaved")]
        questions = ("Start\n/save\n/rename kept\n/clearctx\nTemporary\n/clearctx\n"
                     "Fresh\n/load kept\nContinue\n/clearctx\nLast\n/quit\nIgnored\n")
        result, requests = session(self.root, steps, questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(requests), 6)
        self.assertEqual([m["content"] for m in requests[3]["messages"][1:]], ["Fresh"])
        self.assertEqual([m["content"] for m in requests[4]["messages"][1:]], ["Start", "Original", "Continue"])
        self.assertEqual(requests[-1]["messages"][-1]["content"], "Last")

    def test_cancel_by_default_then_save_on_quit(self):
        lines = ["Start", "/exit", "", "/clearctx", "yes", "Next", "/quit", "save", "Ignored"]
        log, requests = self.interactive(lines, ["Original", "Continued", "Notes"])
        self.assertIn("New chat", log)
        self.assertIn("Unsaved", log)
        self.assertIn("/save", log)
        self.assertEqual([m["content"] for m in requests[1]["messages"][1:]], ["Start", "Original", "Next"])
        self.assertEqual(len(requests), 3)
        saved, = self.sessions.glob("*/metadata.json")
        info = metadata(saved.parent)
        self.assertTrue(info.kept)
        self.assertEqual(info.turns, 2)

    def test_failed_save_cancels_clear_then_explicit_discard_starts_fresh(self):
        lines = ["Start", "/clearctx", "save", "Next", "/clearctx", "discard", "Fresh", "/exit", "discard"]
        with patch("mundane.sessions.Session.save", side_effect=OSError("Disk full")):
            log, requests = self.interactive(lines, ["First", "Second", "Third"])
        self.assertIn("Disk full", log)
        self.assertEqual([m["content"] for m in requests[1]["messages"][1:]], ["Start", "First", "Next"])
        self.assertEqual([m["content"] for m in requests[2]["messages"][1:]], ["Fresh"])
        self.assertFalse(self.sessions.exists())

    def test_failed_autosave_still_guards_the_unsaved_reply(self):
        save = Session.save

        def fail_reply(chat, messages, **kwargs):
            if chat.turns == 2 and not kwargs.get("client"):
                raise OSError("Disk full")
            return save(chat, messages, **kwargs)

        with patch.object(Session, "save", fail_reply):
            log, requests = self.interactive(["Start", "/save", "Next", "/exit", "save"], ["First", "Notes", "New"])
        self.assertIn("Could not record this turn", log)
        self.assertIn("Unsaved", log.partition("Disk full")[2])
        self.assertEqual(len(requests), 3)
        saved, = self.sessions.glob("*/metadata.json")
        info = metadata(saved.parent)
        self.assertEqual(info.turns, 2)
        self.assertFalse(info.pending)

    def test_history_records_without_an_extra_exit_prompt(self):
        log, requests = self.interactive(["Start", "/exit", "Ignored"], ["First"], access="[history]\nenabled=true\n")
        self.assertIn("History  /save to keep", log)
        self.assertNotIn("Before /exit", log)
        self.assertEqual(len(requests), 1)
        saved, = self.sessions.glob("*/metadata.json")
        self.assertFalse(metadata(saved.parent).kept)

    def test_interrupt_and_eof_cancel_without_losing_context(self):
        inputs = ["Start", KeyboardInterrupt, "", "/quit", EOFError, "Next", EOFError, "discard"]
        with patch("builtins.input", side_effect=inputs):
            log, requests = self.interactive([], ["First", "Second"])
        self.assertEqual(log.count("Cancelled. Back to chat."), 2)
        self.assertEqual([m["content"] for m in requests[1]["messages"][1:]], ["Start", "First", "Next"])
        self.assertFalse(self.sessions.exists())

    def test_resume_reports_current_write_policy(self):
        saved, _ = session(self.root, [{"text": "First"}, {"text": "Notes"}], questions="Start\n/save\n")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        for policy, text in (("never", "Chat can write to permitted directories without prompting."),
                             ("disabled", "Writes disabled.")):
            access = f'writable_dirs=["."]\nwrite_approval="{policy}"\n'
            resumed, requests = session(self.root, [], flags=("--resume",), access=access)
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertIn(text, resumed.stderr.partition("Loaded ")[2])
            self.assertFalse(requests)

    def test_named_load_can_be_cancelled_and_reports_current_access_after_discard(self):
        lines = ["Start", "/save", "/rename kept", "/clearctx", "Temporary", "/load", "/load kept", "",
                 "Continue", "/tools off all", "/load kept", "discard", "Next", "/exit"]
        log, requests = self.interactive(lines, ["First", "Notes", "Second", "Third", "Last"])
        self.assertEqual([m["content"] for m in requests[3]["messages"][1:]], ["Temporary", "Second", "Continue"])
        self.assertEqual([m["content"] for m in requests[4]["messages"][1:]], ["Start", "First", "Next"])
        self.assertNotIn("tools", requests[4])
        self.assertEqual(log.count("Loaded kept."), 1)
        restored = log.partition("Loaded kept.")[2]
        self.assertIn("Autosave", restored)
        self.assertRegex(restored, r"Chat tools: 0 of \d+ enabled\. Writes disabled\.")

    def test_image_alone_is_guarded_even_with_an_empty_chat(self):
        (self.root / "sample.png").write_bytes(base64.b64decode(PNG.split(",")[1]))
        lines = ["/attach sample.png", "/exit", "", "Inspect", "/clearctx", "discard",
                 "/attach sample.png", "/clearctx", "discard", "Plain", "/quit", "discard"]
        log, requests = self.interactive(lines, ["Seen", "Reply"])
        first, later = requests
        self.assertIn(PNG, str(first))
        self.assertNotIn(PNG, str(later) + log)
        self.assertEqual([m["content"] for m in later["messages"][1:]], ["Plain"])
        self.assertFalse(self.sessions.exists())

    def test_unsent_agent_setup_survives_cancelled_leaves(self):
        inputs = ["/agents on", "/agents new", "Kim", "", "Check edge cases", "", "", "", "no",
                  "/clearctx", "", "/load missing", "", "/quit", "", KeyboardInterrupt, "", EOFError, "",
                  "Assess", "/exit", "discard"]
        with patch("builtins.input", side_effect=inputs):
            log, requests = self.interactive([], ["Opinion"])
        self.assertEqual(log.count("Leaving clears unsent agent selections"), 5)
        self.assertIn("Saving cannot keep them.", log)
        child, = requests
        self.assertIn("Check edge cases", child["messages"][0]["content"])
        self.assertEqual(child["messages"][-1]["content"], "Assess")

    def test_piped_agent_draft_never_consumes_a_confirmation(self):
        questions = "/agents on\n/agents new\nKim\n\nCheck edge cases\n\n\n\nno\n/clearctx\nNew question\n"
        result, requests = session(self.root, [{"text": "OK"}], questions=questions)
        self.assertEqual(result.returncode, 0, result.stderr)
        lead, = requests
        self.assertNotIn("Check edge cases", str(lead))
        self.assertEqual(lead["messages"][-1]["content"], "New question")
