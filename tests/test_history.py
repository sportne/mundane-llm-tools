"""Verify automatic chat logs and what a model can recover from them.

Run real chat turns on loopback and inspect subsequent requests. A canned
answer alone cannot show that compaction dropped the original evidence,
that search restored it, or that a new session is isolated.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import READ, running_provider
from mundane.__main__ import main
from mundane.access import Access
from mundane.config import history_days
from mundane.diagnostics import Diagnostics
from mundane.history import History
from mundane.sessions import encode_snapshot
from mundane.tools.history import Search, SearchHistory
from test_client import call


LOOKUP = {"call": "search_history", "args": {"query": "ticket", "role": "tool"}}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.access = Access(self.root, (self.root,), (), self.root / "config.toml", history_days=30)
        self.logs = self.access.session_dir / "sessions"
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        (self.root / "stock.py").write_text("ticket = 'SPRUCE-67204'\n", encoding="utf-8")

    def chat(self, questions, steps, *, enabled=True, interactive=True, delegated=False, **options):
        with running_provider(steps, **options) as provider:
            config = provider.write_config(self.root, delegated=delegated)
            if enabled:
                with config.open("a") as file:
                    file.write("[history]\nenabled=true\n")
            stream = io.StringIO(questions + "/exit\n")
            stream.isatty = lambda: interactive
            with patch("sys.stdin", stream):
                code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
            self.assertEqual(code, 0, self.err.getvalue())
            self.assertFalse(provider.steps, self.err.getvalue())
            return provider.requests

    def records(self):
        path, = self.logs.glob("*.jsonl")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_opt_in_and_terminal_required(self):
        for enabled, interactive in [(False, True), (True, False)]:
            requests = self.chat("Hello\n", [{"text": "Hi"}], enabled=enabled, interactive=interactive)
            self.assertNotIn("search_history", str(requests))
            self.assertFalse(self.access.session_dir.exists())
        self.assertEqual(history_days({}), 0)
        self.assertEqual(history_days({"enabled": True}), 30)
        self.assertEqual(history_days({"enabled": True, "retention_days": 7}), 7)
        for settings in ({"enabled": 1}, {"retention_days": False}, {"retention_days": 0},
                         {"retention_days": -2}, {"directory": "elsewhere"}):
            with self.assertRaises(ValueError):
                history_days(settings)

    def test_recall_after_manual_compaction(self):
        requests = self.chat("Read stock.py\n/compact\nFind that reference\n",
                             [READ, {"text": "Read."}, {"text": "Notes"}, LOOKUP, {"text": "Found."}])
        self.assertIn("plaintext", self.err.getvalue())
        self.assertIn("Earlier conversation summary", str(requests[-2]))
        self.assertNotIn("SPRUCE", str(requests[-2]))
        result = requests[-1]["messages"][-1]["content"]
        self.assertIn("Turn 1, message 3 (tool) read_file", result)
        self.assertIn("SPRUCE-67204", result)
        records = self.records()
        self.assertEqual([m["id"] for m in records], list(range(1, 8)))
        self.assertEqual([m["turn"] for m in records], [1] * 4 + [2] * 3)
        self.assertEqual([m["name"] for m in records if m["role"] == "tool"], ["read_file"])
        self.assertNotIn("Notes", str(records))
        self.assertNotIn("Historical evidence", str(records))
        self.assertEqual(records[1]["calls"][0]["name"], "read_file")
        self.assertIn("SPRUCE", records[2]["content"])

    def test_delegated_lookup_after_compaction(self):
        steps = [{"text": "Read stock.py"}, READ, {"text": "ANSWER: Read."}, {"text": "ANSWER"},
                 {"text": "Notes"}, {"text": "Look up the ticket"}, LOOKUP,
                 {"text": "ANSWER: Found."}, {"text": "ANSWER"}]
        requests = self.chat("Read it\n/compact\nFind it\n", steps, delegated=True)
        self.assertIn("search_history", str(requests[1]["tools"]))
        self.assertNotIn("SPRUCE", str(requests[-3]))
        self.assertIn("SPRUCE", requests[-2]["messages"][-1]["content"])
        self.assertEqual(self.records()[2]["name"], "read_file")

    def test_recording_does_not_change_execution_before_a_malformed_call(self):
        batch = {"role": "assistant", "content": None,
                 "tool_calls": [call("read_file", {"path": "stock.py"}), {}]}
        for enabled in (False, True):
            with self.subTest(enabled=enabled), patch("mundane.agent.execute_tool",
                                                       return_value=("first", "OK")) as run:
                self.chat("Inspect\n", [{"message": batch}], enabled=enabled)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0].name, "read_file")
        self.assertFalse(list(self.logs.glob("*.jsonl")))

    def test_escaped_credentials_do_not_survive_in_tool_arguments(self):
        secret = 'private"key\\part'
        diagnostics = Diagnostics()
        diagnostics.secrets.append(secret)
        args = {"query": secret}
        with patch("mundane.__main__.Diagnostics", return_value=diagnostics):
            self.chat("Check\n", [{"text": "REQUEST: search_history " + json.dumps(args)},
                                  {"call": "search_history", "args": args},
                                  {"text": "ANSWER: Done."}, {"text": "ANSWER"}], delegated=True)
        record = self.records()[1]
        self.assertEqual(json.loads(record["calls"][0]["arguments"]), {"query": "[redacted]"})
        self.assertIn("[redacted]", record["content"])

    def test_history_search_cannot_turn_a_previous_guess_into_evidence(self):
        lookup = {"call": "search_history", "args": {"query": "GUESS-492"}}
        steps = [{"text": "Look for GUESS-492"}, lookup, {"text": "ANSWER: Missing."}, {"text": "ANSWER"},
                 {"text": "Check again"}, lookup, {"text": "ANSWER: Missing."}, {"text": "ANSWER"}]
        requests = self.chat("Look\nRetry\n", steps, delegated=True)
        self.assertIn("(no lines)", requests[-2]["messages"][-1]["content"])
        self.assertEqual(self.records()[1]["calls"][0]["name"], "search_history")

    def test_same_turn_compaction_preserves_original_results(self):
        # Reject the two-round input, compact the earlier read, then search for it.
        steps = [READ, {"call": "list_directory", "args": {}}, {"text": "Notes"},
                 LOOKUP, {"text": "More notes"}, {"text": "Done."}]
        requests = self.chat("Inspect\n", steps, context_limit=5)
        retry = next(r for r in requests if "Earlier conversation summary" in str(r))
        self.assertNotIn("SPRUCE", str(retry))
        self.assertIn("SPRUCE", requests[-1]["messages"][-1]["content"])
        self.assertIn("SPRUCE", self.records()[2]["content"])

    def test_clear_load_and_new_chat_break_search_continuity(self):
        self.access.session_dir.mkdir()
        snapshot = self.access.session_dir / "prior-20260101-000000.json"
        snapshot.write_bytes(encode_snapshot([{"role": "user", "content": "ticket = OLD"},
                                              {"role": "assistant", "content": "OK"}]))
        for command in ("/clearctx", "/load " + snapshot.stem):
            requests = self.chat(f"Read\n{command}\nLook again\n",
                                 [READ, {"text": "OK"}, LOOKUP, {"text": "Nothing."}])
            self.assertIn("(no lines)", requests[-1]["messages"][-1]["content"])
        requests = self.chat("Look again\n", [LOOKUP, {"text": "Nothing."}])
        self.assertIn("(no lines)", requests[-1]["messages"][-1]["content"])
        self.assertEqual(len(list(self.logs.glob("*.jsonl"))), 5)
        self.assertTrue(snapshot.exists())

    def test_failed_load_preserves_history_and_cancelled_turn_is_discarded(self):
        with patch("mundane.__main__.show_answer", side_effect=[None, KeyboardInterrupt, None]):
            requests = self.chat("Read\nCancelled\n/load missing\nFind\n",
                                 [READ, {"text": "OK"}, {"text": "Discard"}, LOOKUP, {"text": "Found."}])
        self.assertIn("SPRUCE", requests[-1]["messages"][-1]["content"])
        self.assertNotIn("Cancelled", str(self.records()))
        self.assertNotIn("Discard", str(self.records()))

    def test_write_failure_keeps_the_answer_and_leaves_no_partial_turn(self):
        commit = History.commit

        def fail_second_turn(history, answer):
            if answer == "Second":
                with patch.object(history.file, "write", side_effect=OSError("Disk full")):
                    commit(history, answer)
            else:
                commit(history, answer)

        with patch.object(History, "commit", fail_second_turn):
            requests = self.chat("One\nTwo\nThree\n", [{"text": x} for x in ("First", "Second", "Third")])
        self.assertIn("Disk full", self.err.getvalue())
        self.assertEqual(requests[-1]["messages"][-2]["content"], "Second")
        self.assertEqual([m["content"] for m in self.records()], ["One", "First", "Three", "Third"])

    def test_cancelled_reset_does_not_detach_log(self):
        with patch("mundane.commands.progress", side_effect=KeyboardInterrupt):
            requests = self.chat("Read\n/clearctx\nLook again\n",
                                 [READ, {"text": "OK"}, LOOKUP, {"text": "Found."}])
        self.assertIn("SPRUCE", requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.records()[-1]["turn"], 2)

    def test_log_directory_cannot_redirect_writes_or_cleanup(self):
        target = self.root / "elsewhere"
        target.mkdir()
        self.access.session_dir.mkdir()
        try:
            self.logs.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest("Directory symlinks unavailable")
        with self.assertRaises(ValueError):
            History(self.access, [])
        self.assertEqual(list(target.iterdir()), [])

    def test_bounded_literal_search_and_redaction(self):
        history = History(self.access, ["key-123"])
        self.addCleanup(history.reset)
        history.begin("key-123\n" + "x" * 1500 + "ABC.*\n" + "abc.*\n" * 250)
        history.commit("Authorization: private\nabc.*")
        tool = SearchHistory(history)
        data = str(self.records())
        self.assertNotIn("key-123", data)
        self.assertNotIn("private", data)
        result = tool.execute(self.access, Search("abc.*", role="user"))
        self.assertLess(len(result), 3100)
        self.assertIn("ABC.*", result)
        self.assertIn("repeat with start=", result)
        self.assertNotIn("(assistant)", result)
        last = tool.execute(self.access, Search("abc.*", start=252))
        self.assertIn("(assistant)", last)
        for args in (Search(" "), Search("x", role="system"), Search("x", start=0)):
            with self.assertRaises(ValueError):
                tool.execute(self.access, args)
        with self.assertRaises(ValueError):
            tool.validate({"query": "abc", "path": "other.jsonl"})

    def test_search_keeps_file_and_line_on_long_unicode_matches(self):
        history = History(self.access, [])
        self.addCleanup(history.reset)
        history.begin("Compare")
        for path, value in [("one.py", "OLD"), ("two.py", "NEW")]:
            content = f"working tree:{path}\n1: first\n2: second\n3: " + "ß" * 500 + f" KEY={value}"
            history.record("tool", content, name="read_file")
        history.commit("Done")
        result = SearchHistory(history).execute(self.access, Search("key="))
        for path, value in [("one.py", "OLD"), ("two.py", "NEW")]:
            self.assertIn(f"working tree:{path}", result)
            self.assertIn(f"KEY={value}", result)
        self.assertEqual(result.count("3: "), 2)

    def test_locked_expired_log_does_not_block_a_new_chat(self):
        self.logs.mkdir(parents=True)
        old = self.logs / ("chat-" + "a" * 32 + ".jsonl")
        old.touch()
        os.utime(old, (1, 1))
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            self.chat("New chat\n", [{"text": "Ready"}])
        self.assertIn("locked", self.err.getvalue())
        self.assertEqual(len(list(self.logs.glob("*.jsonl"))), 2)

    def test_retention_removes_only_expired_log_files(self):
        self.logs.mkdir(parents=True)
        expired = self.logs / ("chat-" + "a" * 32 + ".jsonl")
        keep = self.logs / "personal.jsonl"
        current = self.logs / ("chat-" + "b" * 32 + ".jsonl")
        current.touch()
        for path in (expired, keep):
            path.touch()
            os.utime(path, (1, 1))
        History(self.access, [])
        self.assertFalse(expired.exists())
        self.assertTrue(current.exists())
        self.assertTrue(keep.exists())
