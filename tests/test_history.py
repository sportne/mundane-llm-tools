"""Verify automatic chat logs and what a model can recover from them.

Run real chat turns on loopback and inspect subsequent requests. A canned
answer alone cannot show that compaction dropped the original evidence,
that search restored it, or that a new session is isolated.
"""

import io
import json
import os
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
from mundane.sessions import Session
from mundane.session_store import metadata
from mundane.snapshots import encode_snapshot
from mundane.tools.history import Search, SearchHistory
from scratch import scratch_workspace
from test_client import call


LOOKUP = {"call": "search_history", "args": {"query": "ticket", "role": "tool"}}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.access = Access(self.root, (self.root,), (), self.root / "config.toml", history_days=30)
        self.logs = self.access.session_dir / "sessions"
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        (self.root / "stock.py").write_text("ticket = 'SPRUCE-67204'\n", encoding="utf-8")

    def chat(self, questions, steps, *, enabled=True, interactive=True, delegated=False, resume=False, **options):
        with running_provider(steps, **options) as provider:
            config = provider.write_config(self.root, delegated=delegated)
            if enabled:
                with config.open("a") as file:
                    file.write("[history]\nenabled=true\n")
            stream = io.StringIO(questions + "/exit\n")
            stream.isatty = lambda: interactive
            with patch("sys.stdin", stream):
                args = ["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)]
                code = main(args + (["--resume"] if resume else []))
            self.assertEqual(code, 0, self.err.getvalue())
            self.assertFalse(provider.steps, self.err.getvalue())
            return provider.requests

    def commit(self, history, answer):
        self.logs.mkdir(parents=True)
        path = self.logs / "history.jsonl"
        history.finish(answer)
        boundary, count = history.append(path)
        history.attach(path, boundary, count)

    def records(self):
        path, = self.logs.rglob("*.jsonl")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_damaged_entry_types_are_rejected_before_search(self):
        history = History([])
        history.begin("Hello", 1)
        self.commit(history, "Hi")
        entry = self.records()[0]
        for fields in (dict(id=True), dict(turn=True), dict(calls={})):
            data = (json.dumps(entry | fields) + "\n").encode()
            history.path.write_bytes(data)
            history.attach(history.path, len(data), 1)
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "Invalid session history"):
                list(history.searchable())

    def test_unsupported_parts_rejected_before_tools_or_history(self):
        text = {"type": "text", "text": "Hello"}
        steps = [dict(READ, text=[text, {"type": "image_url"}]),
                 {"text": [text, {"type": "text", "text": "!"}]}]
        self.chat("Read stock.py\nGreet me\n", steps)
        self.assertIn("Unsupported message content", self.err.getvalue())
        self.assertNotIn("Running read_file", self.err.getvalue())
        self.assertEqual([entry["content"] for entry in self.records()], ["Greet me", "Hello!"])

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

    def test_resume_compacted_session_and_continue_its_history(self):
        self.chat("Read stock.py\n/compact\n/save\n/save\n",
                  [READ, {"text": "Read."}, {"text": "Notes"}, {"text": "Stock review"}])
        path, = self.logs.glob("*/metadata.json")
        info = metadata(path.parent)
        self.assertTrue(info.kept)
        self.assertTrue(info.name.startswith("stock-review-"))
        self.assertEqual(info.turns, 1)
        requests = self.chat("What ticket?\n", [LOOKUP, {"text": "Found."}], resume=True)
        self.assertEqual(len(requests), 2)
        self.assertIn("Earlier conversation summary", str(requests[0]))
        self.assertNotIn("SPRUCE", str(requests[0]))
        self.assertIn("SPRUCE-67204", requests[1]["messages"][-1]["content"])
        self.assertEqual([m["id"] for m in self.records()], list(range(1, 8)))
        self.assertEqual(metadata(path.parent).turns, 2)
        self.assertEqual(metadata(path.parent).id, info.id)
        requests = self.chat(f"/load {info.name}\nContinue\n/clearctx\nFind\n",
                             [{"text": "OK"}, LOOKUP, {"text": "Nothing."}])
        self.assertEqual(requests[0]["messages"][-2]["content"], "Found.")
        self.assertIn("(no lines)", requests[-1]["messages"][-1]["content"])
        self.assertEqual(metadata(path.parent).turns, 3)
        self.assertEqual(len(list(self.logs.glob("*/metadata.json"))), 2)

    def test_recording_off_preserves_log_and_requires_explicit_save(self):
        self.chat("Read stock.py\n", [READ, {"text": "Read."}])
        path, = self.logs.glob("*/metadata.json")
        original = metadata(path.parent)
        log = path.parent / "history.jsonl"
        before = log.read_bytes()
        requests = self.chat("Unsaved\n", [{"text": "Transient"}], interactive=False, resume=True)
        self.assertNotIn("search_history", str(requests))
        self.assertEqual(metadata(path.parent), original)
        requests = self.chat("Keep me\n/save\n", [{"text": "Manual"}, {"text": "Stock"}],
                             enabled=False, resume=True)
        self.assertNotIn("Transient", str(requests))
        self.assertEqual(log.read_bytes(), before)
        requests = self.chat("Find ticket\n", [LOOKUP, {"text": "OK"}], resume=True)
        self.assertIn("Manual", str(requests[0]))
        self.assertIn("SPRUCE", requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.records()[-1]["turn"], 3)
        self.assertTrue(metadata(path.parent).kept)

    def test_import_legacy_on_first_write_without_replaying_it(self):
        self.access.session_dir.mkdir()
        snapshot = self.access.session_dir / "legacy-20260101-000000.json"
        original = encode_snapshot([{"role": "user", "content": "old"},
                                    {"role": "assistant", "content": "prior answer"}])
        snapshot.write_bytes(original)
        self.chat(f"/load {snapshot.stem}\n/where\n", [], enabled=False)
        self.assertIn(f"Local snapshot\n{snapshot}", self.err.getvalue())
        self.assertFalse(self.logs.exists())
        self.chat(f"/load {snapshot.stem}\nNext\n/where\n", [{"text": "New answer"}])
        self.assertEqual(snapshot.read_bytes(), original)
        self.assertEqual([row["turn"] for row in self.records()], [2, 2])
        session = Session(self.access, [], automatic=False)
        self.assertEqual(len(session.choices()), 1)
        self.assertTrue(session.available()[0].kept)
        self.assertEqual(session.available()[0].name, snapshot.stem)
        self.assertIn(f"Local session folder\n{self.logs / session.available()[0].id}", self.err.getvalue())
        requests = self.chat("Again\n", [{"text": "Done"}], resume=True)
        self.assertIn("prior answer", str(requests[0]))
        self.assertIn("New answer", str(requests[0]))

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
        self.assertFalse(list(self.logs.rglob("*.jsonl")))

    def test_search_context_survives_resume_without_rereading_files(self):
        stock = self.root / "stock.py"
        stock.write_text("def order():\n    return dispatch()\n")
        args = {"query": "dispatch(", "context": 1}
        self.chat("Find callers\n", [{"call": "search_text", "args": args}, {"text": "Found."}])
        stock.unlink()
        requests = self.chat("/tools off search_text\nContinue\n", [{"text": "OK"}], resume=True)
        request = requests[0]
        self.assertNotIn("search_text", [tool["function"]["name"] for tool in request["tools"]])
        result = next(m for m in request["messages"] if m["role"] == "tool")
        self.assertIn("  1: def order():\n> 2:     return dispatch()", result["content"])
        self.assertEqual(json.loads(self.records()[1]["calls"][0]["arguments"]), args)

    def test_header_examples_survive_session_and_history_redaction(self):
        query = "Authorization: Bearer example-key"
        diagnostics = Diagnostics()
        diagnostics.secrets.append("example-key")
        search = {"call": "search_text", "args": {"query": query, "path": "stock.py"}}
        with patch("mundane.__main__.Diagnostics", return_value=diagnostics):
            self.chat(query + "\n", [search, {"text": "Done"}])
            requests = self.chat("Continue\n", [{"text": "OK"}], resume=True)
        messages = requests[0]["messages"]
        records = self.records()
        self.assertEqual(messages[1]["content"], "Authorization: Bearer [redacted]")
        self.assertEqual(records[0]["content"], messages[1]["content"])
        for raw in (messages[2]["tool_calls"][0]["function"]["arguments"],
                    records[1]["calls"][0]["arguments"]):
            self.assertEqual(json.loads(raw), {"query": messages[1]["content"], "path": "stock.py"})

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
        self.assertEqual(len(list(self.logs.rglob("*.jsonl"))), 5)
        self.assertTrue(snapshot.exists())

    def test_failed_load_preserves_history_and_cancelled_turn_is_discarded(self):
        with patch("mundane.__main__.show_answer", side_effect=[None, KeyboardInterrupt, None]):
            requests = self.chat("Read\nCancelled\n/load missing\nFind\n",
                                 [READ, {"text": "OK"}, {"text": "Discard"}, LOOKUP, {"text": "Found."}])
        self.assertIn("SPRUCE", requests[-1]["messages"][-1]["content"])
        self.assertNotIn("Cancelled", str(self.records()))
        self.assertNotIn("Discard", str(self.records()))

    def test_write_failure_keeps_the_answer_and_leaves_no_partial_turn(self):
        append = History.append

        def fail_second_turn(history, path):
            result = append(history, path)
            if history.turn == 2:
                raise OSError("Disk full")
            return result

        with patch.object(History, "append", fail_second_turn):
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
            Session(self.access, [], automatic=True)
        self.assertEqual(list(target.iterdir()), [])

    def test_bounded_literal_search_and_redaction(self):
        history = History(["key-123"])
        history.begin("key-123\n" + "x" * 1500 + "ABC.*\n" + "abc.*\n" * 250, 1)
        self.commit(history, "Authorization: key-123\nabc.*")
        tool = SearchHistory(history)
        data = str(self.records())
        self.assertNotIn("key-123", data)
        self.assertIn("Authorization: [redacted]", data)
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
        history = History([])
        history.begin("Compare", 1)
        for path, value in [("one.py", "OLD"), ("two.py", "NEW")]:
            content = f"working tree:{path}\n1: first\n2: second\n3: " + "ß" * 500 + f"\u2028x\r KEY={value}"
            history.record("tool", content, name="read_file")
        long_path = "sub/" * 60 + "file.py"
        history.record("tool", f"working tree:{long_path}\n1: KEY=FIRST", name="read_file")
        self.commit(history, "Done")
        result = SearchHistory(history).execute(self.access, Search("key="))
        for path, value in [("one.py", "OLD"), ("two.py", "NEW")]:
            self.assertIn(f"working tree:{path}", result)
            self.assertIn(f"KEY={value}", result)
        self.assertEqual(result.count("3: "), 2)
        self.assertIn(f"working tree:{long_path}\n1: KEY=FIRST", result)

    def test_locked_expired_log_does_not_block_a_new_chat(self):
        self.logs.mkdir(parents=True)
        old = self.logs / ("chat-" + "a" * 32 + ".jsonl")
        old.touch()
        os.utime(old, (1, 1))
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            self.chat("New chat\n", [{"text": "Ready"}])
        self.assertIn("locked", self.err.getvalue())
        self.assertEqual(len(list(self.logs.rglob("*.jsonl"))), 2)

    def test_retention_removes_only_expired_log_files(self):
        self.logs.mkdir(parents=True)
        expired = self.logs / ("chat-" + "a" * 32 + ".jsonl")
        keep = self.logs / "personal.jsonl"
        current = self.logs / ("chat-" + "b" * 32 + ".jsonl")
        current.touch()
        for path in (expired, keep):
            path.touch()
            os.utime(path, (1, 1))
        Session(self.access, [], automatic=True)
        self.assertFalse(expired.exists())
        self.assertTrue(current.exists())
        self.assertTrue(keep.exists())
