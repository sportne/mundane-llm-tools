"""Drive the real roster and session boundary, replacing only provider HTTP."""

import gc
import io
import json
import unittest
import weakref
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch
from urllib.error import HTTPError

from mundane.access import Access, AgentSettings
from mundane.agents import IDLE_SECONDS, Spawn
from mundane.chat import chat_turn, prepare_chat
from mundane.client import Client, ContextTooLarge
from mundane.config import Model
from mundane.context import compact
from mundane.sessions import Session
from mundane.workspace import prepare
from scratch import scratch_workspace
from test_client import call, response


class AgentRosterTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
        self.enterContext(redirect_stderr(io.StringIO()))
        self.client = Client(Model("http://localhost/v1", "lead"))
        self.open_chat(Access(root, (root,), (), root / "config.toml"))
        self.send = self.enterContext(patch("urllib.request.OpenerDirector.open"))
        self.clock = self.enterContext(patch("mundane.agents.monotonic", return_value=1000))

    def open_chat(self, access):
        self.workspace = prepare(access)
        self.tools = prepare_chat(self.workspace, self.client.diagnostics, {}, None, agents=AgentSettings(enabled=True))
        self.session = Session(self.workspace.access, self.client.diagnostics.secrets, automatic=False)
        self.roster = self.session.roster = self.tools.agents
        self.roster.session = self.session
        self.addCleanup(self.session.reset)
        self.messages = [{"role": "system", "content": self.tools.instructions}]

    def ask(self, question, targets, *replies):
        self.send.reset_mock()
        self.send.side_effect = replies
        staged = self.roster.begin(self.client, self.tools)
        turn, answer = chat_turn(self.client, self.messages, self.tools, self.workspace.context, question,
                                 session=self.session, workers=staged, targets=targets)
        self.messages = turn
        staged.commit()
        self.session.completed(question, answer, turn)
        return [json.loads(c.args[0].data) for c in self.send.call_args_list]

    def test_exhausted_provider_retries_still_delay_the_next_agent(self):
        targets = [Spawn(name, "", profile="opinion") for name in ("Kim", "Sol")]
        for retries, code, header, expected in ((0, 429, "12", 12), (1, 429, "", 60), (1, 503, "12", 12)):
            self.client.model = replace(self.client.model, retries=retries)
            errors = [HTTPError(self.client.url, code, "busy", {"Retry-After": header}, None)
                      for _ in range(retries + 1)]
            with (self.subTest(code=code, header=header), patch("mundane.client.time") as clock,
                  patch("mundane.client.pause") as wait):
                clock.monotonic.return_value = 20
                sent = self.ask("Check", targets, *errors, response("Sol finished"))
                self.assertEqual(len(sent), retries + 2)
                self.assertIn("Sol", sent[-1]["messages"][0]["content"])
                self.assertEqual([call.args[0] for call in wait.call_args_list], [expected] * (retries + 1))
                self.assertFalse(self.client.cooldowns)

    def assert_shared(self, context, expected):
        target = Spawn("Sol", "", profile="opinion", context=context, context_turns=1 if context == "recent" else 0)
        child, = self.ask("Review", (target,), response("Done"))
        text = f"Quoted parent dialogue (JSON):\n{json.dumps(expected)}\n\nAssigned task:\nReview"
        self.assertEqual(child["messages"][1:], [dict(role="user", content=text)])

    def test_direct_assignment_masked_for_reviewer_lead_compaction_and_naming(self):
        self.roster.settings = replace(self.roster.settings, allowed_models=("reviewer",))
        self.client.diagnostics.add_secret("test-credential")
        target = Spawn("Kim test-credential", "", profile="opinion", model="reviewer")
        child, = self.ask("Review test-credential", (target,), response("Checked"))
        self.assertEqual(child["model"], "reviewer")
        self.assertNotIn("test-credential", str(child))
        self.assertEqual(child["messages"][-1]["content"], "Review [redacted]")
        masked = "[Agents Kim [redacted]]\nReview [redacted]"
        self.assertEqual(self.messages[1]["content"], masked)
        lead, = self.ask("Explain", (), response("Explanation"))
        self.assertEqual(lead["model"], "lead")
        self.assertEqual(lead["messages"][1]["content"], masked)
        self.assertNotIn("test-credential", str(lead))
        self.send.reset_mock()
        self.send.side_effect = [response("Short"), response("Review results")]
        compact(self.client, self.messages.copy(), [], 2000, manual=True)
        self.session.save(self.messages, client=self.client)
        for request in self.send.call_args_list:
            text = json.loads(request.args[0].data)["messages"][-1]["content"]
            self.assertNotIn("test-credential", text)
            self.assertIn("Review [redacted]", text)
        self.assertEqual(self.send.call_count, 2)
        self.session.reset()
        self.messages[1:] = self.session.load(self.client)
        lead, = self.ask("Again", (), response("Yes"))
        self.assertEqual(lead["messages"][1]["content"], masked)
        self.assertNotIn("test-credential", str(lead))
        key, = self.roster.entries
        reviewer, = self.ask("Continue", (key,), response("Done"))
        self.assertEqual(reviewer["model"], "reviewer")
        self.assertNotIn("test-credential", str(reviewer))
        self.assertEqual(reviewer["messages"][1]["content"], "Review [redacted]")

    def test_text_request_cannot_replace_report_or_transfer_ownership(self):
        spawn = call("spawn_agent", dict(name="Kim", task="Check"))
        self.ask("Delegate", (), response(calls=[spawn]), response("Verified"), response("OK"))
        key, = self.roster.entries
        before = self.roster.entries[key]
        for answer in ('  REQUEST: read_file {"path":"example.txt"}', 'REQUEST: git_status\nEND_REQUEST',
                       'I will inspect it.\nREQUEST: read_file {"path":"foo"}\nEND_REQUEST'):
            with self.subTest(answer=answer), self.assertRaisesRegex(RuntimeError, "tool request instead of an answer"):
                self.ask("Again", (key,), response(answer))
        self.assertEqual(self.send.call_count, 1)
        current = self.roster.entries[key]
        self.assertEqual(current.last_failure, "failed")
        self.assertEqual(current.owner, "lead")
        self.assertEqual(current.report, before.report)
        self.assertEqual(current.history, before.history)

    def test_native_reader_masks_arguments_and_results_before_and_after_reload(self):
        secret = 'test-"key\\part'
        for marker in (secret, "query", "search_text"):
            self.client.diagnostics.add_secret(marker)
        (self.workspace.access.workspace / "evidence.txt").write_text("Found " + secret)
        search = call("search_text", {"query": secret}, id="same")
        invalid = call("search_text", {"query": "ok", "unknown-" + secret: "value"}, id="same")
        _, live = self.ask("Review", ("explorer",), response(calls=[search, invalid]), response("OK"))
        key, = self.roster.entries
        follow, = self.ask("Follow up", (key,), response("Yes"))
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.messages[1:] = self.session.load(self.client)
        restored, = self.ask("Again", (key,), response("Done"))
        for request in (live, follow, restored):
            decision, output, error = request["messages"][2:5]
            self.assertIn("Found [redacted]", output["content"])
            self.assertIn("Unknown tool argument", error["content"])
            calls = decision["tool_calls"]
            for action, result, expected in zip(calls, (output, error), ("[redacted]", "ok"), strict=True):
                self.assertEqual(action["id"], result["tool_call_id"])
                self.assertEqual(action["function"]["name"], "search_text")
                self.assertEqual(json.loads(action["function"]["arguments"]), {"query": expected})

    def test_translated_reader_masks_decision_and_result_on_replay(self):
        self.client.model = replace(self.client.model, translator=replace(self.client.model, name="router"))
        for marker in ("test-credential", "search_text", "query"):
            self.client.diagnostics.add_secret(marker)
        (self.workspace.access.workspace / "evidence.txt").write_text("Found test-credential")
        search = call("search_text", {"query": "test-credential"})
        decision = 'REQUEST: search_text {"query":"test-\\u0063redential"}'
        _, router, live, _ = self.ask("Review", ("explorer",), response(decision), response(calls=[search]),
                                      response("ANSWER: OK"), response("ANSWER"))
        masked = 'REQUEST: search_text {"query": "[redacted]"}'
        self.assertEqual(router["messages"][-1]["content"], masked)
        key, = self.roster.entries
        follow, _ = self.ask("Follow up", (key,), response("ANSWER: Yes"), response("ANSWER"))
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.messages[1:] = self.session.load(self.client)
        restored, _ = self.ask("Again", (key,), response("ANSWER: Done"), response("ANSWER"))
        for request in (live, follow, restored):
            self.assertNotIn("test-credential", str(request))
            proposal, output = request["messages"][2:4]
            self.assertEqual(proposal["content"], masked)
            self.assertEqual(output["name"], "tool_result")
            self.assertTrue(output["content"].startswith("Tool result for search_text:"))
            self.assertIn("Found [redacted]", output["content"])

    def test_compacted_native_explorer_stays_native_after_reload_with_translated_lead(self):
        self.ask("Inspect", ("explorer",), response("Long answer " * 100))
        key, = self.roster.entries
        with patch("mundane.context.summarize", return_value="Key findings"):
            _, compacted = self.ask("Continue", (key,), ContextTooLarge(), response("Done"))
        history = self.roster.entries[key].history
        self.assertEqual(history[:-1], compacted["messages"][1:])
        self.assertEqual(history[0], dict(role="assistant", content="Earlier conversation summary:\nKey findings"))
        self.session.save(self.messages, name="saved")
        self.session.reset()
        router = replace(self.client.model, name="router")
        self.client = Client(replace(self.client.model, translator=router))
        self.messages[1:] = self.session.load(self.client)
        child, = self.ask("Again", (key,), response("Verified"))
        self.assertIn("tools", child)
        self.assertNotIn("stop", child)
        self.assertEqual(child["messages"][0]["role"], "system")
        self.assertEqual(child["messages"][1:-1], history)

    def test_recent_does_not_skip_an_answer_quoting_the_summary_heading(self):
        reply = "Earlier conversation summary:\nA public example"
        self.ask("Private", (), response("Private answer"))
        for reload in (False, True):
            self.ask("Example", (), response(reply))
            if reload:
                self.session.save(self.messages, name="saved")
                self.session.reset()
                self.messages[1:] = self.session.load(self.client)
            self.assert_shared("recent", [dict(user="Example", answer=reply)])

    def test_full_omits_summary_and_pinned_question_after_redaction_and_reload(self):
        self.ask("Private question", (), response("long " * 3000))
        self.messages.append(dict(role="user", content="Public question"))
        with patch("mundane.context.summarize", return_value="Private details"):
            compact(self.client, self.messages, [], 1500)
        self.messages.append(dict(role="assistant", content="Public answer"))
        self.session.completed("Public question", "Public answer", self.messages)
        self.client.diagnostics.add_secret("summary")
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.messages[1:] = self.session.load(self.client)
        self.assertEqual(self.messages[1]["content"], "Private question")
        self.assertIn("Earlier conversation [redacted]", self.messages[2]["content"])
        self.assert_shared("full", [dict(notice="Earlier dialogue was compacted and is omitted."),
                                    dict(user="Public question", answer="Public answer")])

    def test_only_clean_idle_agents_unload_and_first_message_survives(self):
        named = Spawn("Sol", "", "Remember precisely", "opinion", reasoning_effort="high")
        self.ask("First task", (named,), response("First answer"))
        key, = self.roster.entries
        self.assertFalse(self.session.root.exists())
        self.clock.return_value += IDLE_SECONDS * 2
        self.roster.evict()
        self.assertIsNotNone(self.roster.entries[key].history)
        self.session.save(self.messages, name="saved")
        self.ask("Second task", (key,), response("Second answer"))
        self.clock.return_value += IDLE_SECONDS - 1
        with patch.object(self.session, "read_agent", side_effect=AssertionError):
            self.ask("Third task", (key,), response("Third answer"))
        weak = weakref.ref(self.roster.entries[key])
        self.clock.return_value += IDLE_SECONDS + 1
        self.roster.evict()
        gc.collect()
        self.assertIsNone(weak())
        self.assertIsNone(self.roster.entries[key].history)
        with patch.object(self.session, "read_agent", wraps=self.session.read_agent) as read:
            child, = self.ask("Fourth task", (key,), response("Fourth answer"))
        read.assert_called_once_with(key)
        self.assertEqual(child["reasoning_effort"], "high")
        self.assertIn("Remember precisely", child["messages"][0]["content"])
        self.assertEqual([m["content"] for m in child["messages"][1:]],
                         ["First task", "First answer", "Second task", "Second answer",
                          "Third task", "Third answer", "Fourth task"])
        with patch.object(self.session, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            self.ask("Unsaved", (key,), response("Do not evict"))
        self.clock.return_value += IDLE_SECONDS + 1
        self.roster.evict()
        self.assertEqual(self.roster.entries[key].history[-1]["content"], "Do not evict")
        self.session.save(self.messages)
        self.assertEqual(self.session.read_agent(key)["history"][-1]["content"], "Do not evict")

    def test_followup_rechecks_saved_model_against_current_credentials(self):
        self.roster.settings = AgentSettings(enabled=True, allowed_models=("other-MARK",))
        self.ask("Advice", (Spawn("Mia", "", profile="opinion", model="other-MARK"),), response("One"))
        key, = self.roster.entries
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.client.diagnostics.add_secret("MARK")
        self.session.load(self.client, into=self.messages)
        with self.assertRaisesRegex(ValueError, "Invalid agent model ID"):
            self.ask("Follow up", (key,), response("Unexpected"))
        self.send.assert_not_called()

    def test_lazy_restore_and_changed_scope_or_route_block_private_replay(self):
        self.ask("Inspect", ("explorer", "opinion"), response("One"), response("Two"))
        key, peer = self.roster.entries
        self.session.save(self.messages, name="saved")
        self.session.reset()
        with patch.object(self.session, "read_agent", side_effect=AssertionError):
            self.messages[1:] = self.session.load(self.client)
            self.assertIn(key, self.roster.describe(self.tools, self.client))
        self.client.model = replace(self.client.model, base_url="http://localhost/other")
        with self.assertRaisesRegex(ValueError, "endpoint"):
            self.ask("Changed endpoint", (key,), response("Unexpected"))
        self.send.assert_not_called()
        self.assertIn("One", self.roster.show(key))
        self.client.model = self.client.startup_model
        self.roster.workspace = replace(self.workspace, access=replace(self.workspace.access, readable=()))
        with self.assertRaisesRegex(ValueError, "readable"):
            self.roster.show(key)
        self.roster.workspace = self.workspace
        self.assertIsNone(self.roster.entries[peer].history)
        self.session.close_agents(key[:10])
        self.assertEqual(list(self.roster.entries), [peer])
        self.session.reset()
        self.session.load(self.client)
        self.assertEqual(list(self.roster.entries), [peer])

    def test_broader_reopen_blocks_lead_and_explorer_and_preserves_original_reader(self):
        broad = self.workspace.access
        sub = broad.workspace / "sub"
        sub.mkdir()
        (broad.workspace / "other.txt").write_text("Outside evidence")
        narrow = replace(broad, readable=(sub,))

        self.open_chat(narrow)
        self.ask("First task", ("explorer",), response("First answer"))
        key, = self.roster.entries
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.open_chat(broad)
        self.messages.extend(self.session.load(self.client))
        for targets in ((), (key,), ("explorer",)):
            with self.assertRaisesRegex(ValueError, "readable directories"):
                self.ask("Read other.txt", targets, response("Unexpected"))
            self.send.assert_not_called()
        self.session.reset()
        self.open_chat(narrow)
        self.messages.extend(self.session.load(self.client))
        read = call("read_file", {"path": "other.txt"})
        first, second = self.ask("Read other.txt", (key,), response(calls=[read]), response("Cannot read"))
        self.assertIn("First answer", str(first))
        self.assertIn("denied", str(second))
        self.assertNotIn("Outside evidence", str(second))

    def test_only_saved_agent_incompatible_with_translator_pauses(self):
        self.client.model = replace(self.client.model, translator=replace(self.client.model, name="router"))
        self.ask("Try", ("opinion", "explorer"), response("A"), response("ANSWER: B"), response("ANSWER"))
        opinion, explorer = self.roster.entries
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.client.model = self.client.startup_model
        self.messages[1:] = self.session.load(self.client)
        self.ask("Still works", (opinion,), response("Yes"))
        with self.assertRaisesRegex(ValueError, "translator"):
            self.ask("Check", (explorer,), response("Should not run"))
        self.send.assert_not_called()
        self.assertIn("B", self.roster.show(explorer))

    def test_paused_explorer_identifies_original_reader_when_other_readers_are_enabled(self):
        self.tools.set_enabled("all", False, self.client.model, self.messages)
        self.tools.set_enabled(["read_file", "spawn_agent", "followup_agent"], True, self.client.model, self.messages)
        self.ask("Inspect", ("explorer",), response("Done"))
        key, = self.roster.entries
        self.session.save(self.messages, name="saved")
        self.session.reset()
        self.messages[1:] = self.session.load(self.client)
        self.tools.set_enabled("read_file", False, self.client.model, self.messages)
        self.tools.set_enabled("list_directory", True, self.client.model, self.messages)
        with self.assertRaisesRegex(ValueError, "original.*read_file"):
            self.ask("Again", (key,), response("Unexpected"))
        self.send.assert_not_called()
        self.assertIsNone(self.roster.entries[key].history)
        self.assertIn("Enable an original reader (read_file)", self.roster.show(key, self.tools, self.client))
        self.assertIn("Enable an original reader (read_file)", self.roster.describe(self.tools, self.client))

    def test_saved_lead_closure_is_rolled_back_on_failure_and_published_on_success(self):
        spawn = call("spawn_agent", dict(name="Jo", task="Read", profile="opinion"))
        self.ask("Delegate", (), response(calls=[spawn]), response("Report"), response("OK"))
        key, = self.roster.entries
        self.session.save(self.messages, name="saved")
        close = call("close_agent", dict(id=key))
        with self.assertRaises(RuntimeError):
            self.ask("Abort", (), response(calls=[close]), response(""))
        self.assertIn(key, self.roster.entries)
        self.assertIn(key, self.session.info.agents)
        self.ask("Close", (), response(calls=[close]), response("Closed"))
        self.assertFalse(self.session.info.agents)
        self.assertFalse(self.roster.entries)
        self.assertIn("Report", str(self.messages))
