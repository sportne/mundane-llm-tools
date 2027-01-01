"""Exercise the lead's real tool protocol, result pairing and staged agent state."""

import io
import json
import threading
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch

from mundane.access import Access, AgentSettings
from mundane.agent import run_turn, system_message
from mundane.agent_scheduler import run_batch
from mundane.agents import failed_positions
from mundane.chat import prepare_chat
from mundane.client import Client
from mundane.config import Model
from mundane.snapshots import encode_snapshot
from mundane.workspace import prepare
from scratch import scratch_workspace
from test_client import call, response, responses_reply


def spawn(name="Kim", profile="opinion"):
    return call("spawn_agent", dict(name=name, task="Investigate", profile=profile,
                                    instructions="Look for alternatives."))


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(redirect_stderr(io.StringIO()))
        access = Access(self.root, (self.root,), (self.root,), self.root / "config.toml",
                        write_approval="never")
        self.workspace = prepare(access)
        self.client = Client(Model("http://localhost/v1", "test"))
        self.tools = prepare_chat(self.workspace, self.client.diagnostics, {}, None, agents=AgentSettings(enabled=True))
        self.roster = self.tools.agents
        self.ids = self.enterContext(patch("mundane.agents.token_hex",
                                           side_effect=[f"dev{i}" for i in range(30)]))
        self.send = self.enterContext(patch("urllib.request.OpenerDirector.open"))

    def ask(self, *replies):
        self.send.reset_mock()
        self.send.side_effect = replies
        work = self.roster.begin(self.client, self.tools)
        self.messages = [system_message(self.client.model, self.tools.instructions, self.tools),
                         {"role": "user", "content": "Review privately"}]
        run_turn(self.client, self.messages, self.tools, self.workspace.context,
                 base_prompt=self.tools.instructions, workers=work)
        encode_snapshot(self.messages[1:])
        work.commit()
        return [json.loads(c.args[0].data) for c in self.send.call_args_list]

    def test_model_can_discover_allowed_models_and_effort_levels(self):
        self.roster.settings = replace(self.roster.settings, allowed_models=("other", "private-model"))
        self.client.diagnostics.add_secret("private-model")
        calls = self.ask(response(calls=[call("list_agents", {})]), response("Ready"))
        listing = calls[-1]["messages"][-1]["content"]
        self.assertIn("Alternative models: other", listing)
        self.assertNotIn("private-model", listing)
        fields = self.tools["spawn_agent"].schema()["function"]["parameters"]["properties"]
        self.assertIn("high", fields["reasoning_effort"]["enum"])

    def test_repeated_group_ignores_json_layout_and_call_id_but_requires_unchanged_results(self):
        first = call("list_agents", {"offset": 0})
        second = call("list_agents", {}, id="another")
        second["function"]["arguments"] = ' {  "offset" : 0 } '
        with self.assertRaisesRegex(RuntimeError, "three identical agent groups"):
            self.ask(*(response(calls=[item]) for item in (first, second, first)))
        self.assertEqual(self.send.call_count, 3)
        self.assertNotIn("Repeated result", self.messages[3]["content"])
        self.assertIn("Repeated result", self.messages[5]["content"])
        self.assertEqual(self.messages[5]["tool_call_id"], "another")
        with patch.object(self.roster, "listing", side_effect=["same", "same", "changed"]):
            *_, final = self.ask(*(response(calls=[first]) for _ in range(3)), response("Done"))
        self.assertEqual(final["messages"][-1]["content"], "changed")

    def test_rejected_groups_compare_all_siblings_and_key_order(self):
        first = call("spawn_agent", {"name": "Jo", "profile": "invalid", "task": "Review"})
        second = call("spawn_agent", {"task": "Review", "profile": "invalid", "name": "Jo"})
        # A changed sibling breaks the run even though the first validation error is unchanged.
        groups = ([first, spawn("Left")], [second, spawn("Right")],
                  [first, spawn("Right")], [second, spawn("Right")])
        with self.assertRaisesRegex(RuntimeError, "three identical agent groups"):
            self.ask(*(response(calls=group) for group in groups))
        self.assertEqual(self.send.call_count, 4)
        results = [m["content"] for m in self.messages if m["role"] == "tool"]
        self.assertTrue(all("No calls ran" in text for text in results))
        self.assertEqual([i for i, text in enumerate(results) if "Repeated result" in text], [5])

    def test_siblings_are_independent_and_followup_remembers_only_own_work(self):
        repeat = call("followup_agent", {"id": "#dev0", "task": "Reconsider"})
        calls = self.ask(response(calls=[spawn(), spawn("Jo")]), response("One"), response("Two"),
                         response(calls=[call("list_agents", {})]), response(calls=[repeat]),
                         response("Three"), response("Summary"))
        self.assertNotIn("Review privately", str(calls[1]))
        self.assertIn("Look for alternatives.", str(calls[1]))
        self.assertNotIn("One", str(calls[2]))
        first, second = calls[3]["messages"][-2:]
        self.assertEqual(first["tool_call_id"], second["tool_call_id"])
        self.assertIn("#dev0", first["content"])
        self.assertIn("#dev1", second["content"])
        self.assertIn("Jo", calls[4]["messages"][-1]["content"])
        self.assertEqual([m["content"] for m in calls[5]["messages"][1:]], ["Investigate", "One", "Reconsider"])
        self.assertIn("Three", self.roster.show("#dev0"))

    def test_simulated_concurrent_models_keep_distinct_histories_and_call_order(self):
        # Only tests widen the scheduler, with a private unmetered fake endpoint.
        gate = threading.Barrier(2)
        arrived = threading.Event()
        calls = [spawn("First"), spawn("Second")]

        def reply(req, **kwargs):
            messages = json.loads(req.data)["messages"]
            prompt = messages[0]["content"]
            if "You are First." in prompt:
                gate.wait(5)
                self.assertTrue(arrived.wait(5))
                return response("alpha")
            if "You are Second." in prompt:
                gate.wait(5)
                arrived.set()
                return response("beta")
            if len(messages) == 2:
                return response(calls=calls)
            self.assertIn("alpha", messages[-2]["content"])
            self.assertIn("beta", messages[-1]["content"])
            return response("Summary")

        self.send.side_effect = reply
        workers = self.roster.begin(self.client, self.tools)
        messages = [system_message(self.client.model, self.tools.instructions, self.tools),
                    {"role": "user", "content": "Two opinions"}]
        with patch("mundane.agents.run_batch", side_effect=lambda *a: run_batch(*a, width=2)):
            run_turn(self.client, messages, self.tools, self.workspace.context,
                     base_prompt=self.tools.instructions, workers=workers)
        workers.commit()
        self.assertEqual([entry.history[-1]["content"] for entry in self.roster.entries.values()],
                         ["alpha", "beta"])
        self.assertEqual(self.client.diagnostics.round, 2)

    def test_rejected_group_runs_neither_siblings_nor_writes(self):
        write = call("write_file", dict(path="oops.txt", content="x"))
        self.assertIn("write_file", self.tools)
        for calls in ([write, spawn()], [spawn(), spawn(profile="unknown")], [spawn()] * 5,
                      [spawn(), call("list_agents", {})], [spawn(), call("spawn_agent", {})]):
            with self.subTest(size=len(calls)):
                _, lead = self.ask(response(calls=calls), response("Recovered"))
                for result in lead["messages"][-len(calls):]:
                    self.assertIn("No calls ran", result["content"])
                self.assertEqual(self.roster.entries, {})
                self.assertFalse((self.root / "oops.txt").exists())

    def test_readers_cannot_expand_on_followup_and_can_be_revoked(self):
        self.tools.set_enabled("search_text", False, self.client.model, [{}])
        self.ask(response(calls=[spawn(profile="explorer")]), response("OK"), response("Done"))
        self.tools.set_enabled("search_text", True, self.client.model, [{}])
        follow = call("followup_agent", dict(id="dev0", task="Again"))
        _, child, _ = self.ask(response(calls=[follow]), response("OK"), response("Done"))
        self.assertNotIn("search_text", str(child["tools"]))
        self.tools.set_enabled("all", False, self.client.model, [{}])
        self.tools.set_enabled("followup_agent", True, self.client.model, [{}])
        _, lead = self.ask(response(calls=[follow]), response("Blocked"))
        self.assertIn("No workspace readers", lead["messages"][-1]["content"])

    def test_bounded_turn_and_roster_no_automatic_eviction(self):
        self.ask(response(calls=[spawn()] * 4), *[response("Agreed") for _ in range(4)],
                 response(calls=[spawn()] * 4), *[response("Agreed") for _ in range(4)],
                 response(calls=[call("followup_agent", dict(id="dev0", task="Again"))]),
                 response("Final"))
        self.assertIn("limit", self.messages[-2]["content"])
        self.assertEqual(len(self.roster.entries), 8)
        with self.assertRaisesRegex(ValueError, "full"):
            self.roster.validate(("opinion",), self.tools, self.client)
        self.roster.clear("dev0")
        self.roster.validate(("opinion",), self.tools, self.client)

    def test_failed_positions_preserve_order_and_accept_limited_reports(self):
        reports = [dict(name="Kim", status=s) for s in ("failed", "limited", "completed", "interrupted", "skipped")]
        self.assertEqual(failed_positions(reports), [0, 3, 4])

    def test_failed_parent_does_not_publish_or_advance_workers(self):
        self.ask(response(calls=[spawn()]), response("Good"), response("Done"))
        before = self.roster.entries.copy()
        follow = call("followup_agent", dict(id="dev0", task="Again"))
        with self.assertRaises(RuntimeError):
            self.ask(response(calls=[follow, spawn()]), response("Lost"), response("Lost"), response(""))
        self.assertEqual(self.roster.entries, before)
        _, _, lead = self.ask(response(calls=[follow]), response(""), response("Failed"))
        self.assertIn("failed", lead["messages"][-1]["content"])
        self.assertEqual(self.roster.entries, before)
        _, lead = self.ask(response(calls=[follow, follow]), response("No"))
        self.assertIn("only one task", lead["messages"][-1]["content"])

    def test_serialized_report_fits_short_context_and_masks_secrets(self):
        self.client.model = replace(self.client.model, context_window=3000)
        self.client.diagnostics.add_secret("MASKME")
        _, _, lead = self.ask(response(calls=[spawn("MASKME")]), response('"' * 10000), response("OK"))
        report = lead["messages"][-1]["content"]
        self.assertIn("truncated", report)
        self.assertNotIn("MASKME", report)
        self.assertNotIn("MASKME", self.roster.describe(self.tools))
        self.assertNotIn("MASKME", self.roster.show("dev0"))
        _, lead = self.ask(response(calls=[call("list_agents", {})]), response("No secrets"))
        self.assertNotIn("MASKME", lead["messages"][-1]["content"])

    def test_translated_lead_receives_named_result(self):
        self.client = Client(replace(self.client.model, translator=self.client.model))
        calls = self.ask(response("REQUEST: spawn_agent"), response(calls=[spawn()]), response("Independent"),
                         response("ANSWER: Final"), response("ANSWER"))
        result = calls[3]["messages"][-1]
        self.assertEqual(result["role"], "user")
        self.assertIn("Tool result for spawn_agent", result["content"])
        self.assertIn("Independent", result["content"])
        self.assertNotIn("Independent", str(calls[4]["messages"]))

    def test_native_lead_can_still_discuss_text_protocol(self):
        example = 'REQUEST: read_file {"path":"example.txt"}'
        self.ask(response(example))
        self.assertEqual(self.messages[-1]["content"], example)

    def test_translated_agent_group_warns_once_before_stopping(self):
        self.client = Client(replace(self.client.model, translator=self.client.model))
        replies = []
        for step in range(3):
            replies.extend([response("List agents"), response(calls=[call("list_agents", {}, id=str(step))])])
        with self.assertRaisesRegex(RuntimeError, "three identical agent groups"):
            self.ask(*replies)
        self.assertEqual(self.send.call_count, 6)
        last = json.loads(self.send.call_args_list[-2].args[0].data)["messages"][-1]
        self.assertEqual(last["name"], "tool_result")
        self.assertIn("Repeated result", last["content"])

    def test_responses_result_is_paired_to_host_call(self):
        self.client = Client(replace(self.client.model, api="responses"))
        action = dict(type="function_call", name="spawn_agent", call_id="abc",
                      arguments=spawn()["function"]["arguments"])
        _, _, lead = self.ask(responses_reply(action), responses_reply(dict(type="output_text", text="Child")),
                              responses_reply(dict(type="output_text", text="Lead")))
        item = lead["input"][-1]
        self.assertEqual((item["type"], item["call_id"]), ("function_call_output", "abc"))
        self.assertIn("Child", item["output"])

    def test_staged_close_rollback_ownership_and_capacity(self):
        self.roster.settings = replace(self.roster.settings, max_agents=1)
        self.ask(response(calls=[spawn()]), response("Hello"), response("Done"))
        close = call("close_agent", {"id": "#dev0"})
        with self.assertRaises(RuntimeError):
            self.ask(response(calls=[close]), response(""))
        self.assertIn("#dev0", self.roster.entries)
        for calls in ([close, spawn()], [call("close_agent", {"id": "dev"})], [spawn()]):
            _, lead = self.ask(response(calls=calls), response("No"))
            self.assertIn("No calls ran", lead["messages"][-1]["content"])
            self.assertIn("#dev0", self.roster.entries)
        self.ask(response(calls=[close]), response(calls=[spawn()]), response("Hello"), response("Done"))
        self.assertEqual(list(self.roster.entries), ["#dev1"])
        # A successful direct follow-up transfers control to the user.
        workers = self.roster.begin(self.client, self.tools)
        self.send.side_effect = [response("Adopted")]
        workers.direct(workers.prepare_direct(("dev",), "Follow up"), self.messages[:2])
        workers.commit()
        _, lead = self.ask(response(calls=[call("close_agent", {"id": "dev1"})]), response("Done"))
        self.assertIn("Only the user", lead["messages"][-1]["content"])
        self.assertEqual(self.roster.entries["#dev1"].owner, "user")

    def test_schema_makes_context_and_profile_choices_explicit(self):
        for name in ("spawn_agent", "followup_agent"):
            fields = self.tools[name].schema()["function"]["parameters"]["properties"]
            self.assertEqual(fields["context"]["enum"], ["none", "current", "recent", "full"])
            if name == "spawn_agent":
                self.assertEqual(fields["profile"]["enum"], ["opinion", "explorer"])

    def test_context_is_per_assignment_excluding_sibling_tool_requests(self):
        request = call("spawn_agent", {"name": "Sol", "task": "Check", "profile": "opinion",
                                      "context": "current"})
        calls = self.ask(response(calls=[request, spawn("PrivateName")]), response("Checked"),
                         response("Private"), response(calls=[call("followup_agent",
                                                                   {"id": "dev0", "task": "Again"})]),
                         response("Still good"), response("Summary"))
        self.assertIn("Review privately", str(calls[1]))
        self.assertNotIn("PrivateName", str(calls[1]))
        self.assertNotIn("Review privately", str(calls[2]))
        self.assertEqual(calls[4]["messages"][-1]["content"], "Again")
        self.assertNotIn("PrivateName", str(calls[4]))
        for ctx in (dict(context="unknown"), dict(context="recent"), dict(context_turns=2)):
            args = dict(id="dev0", task="Check", **ctx)
            _, lead = self.ask(response(calls=[call("followup_agent", args)]), response("No"))
            self.assertIn("No calls ran", lead["messages"][-1]["content"])

    def test_paging_and_reduced_capacity_allow_existing_agents(self):
        self.ask(response(calls=[spawn()] * 4), *[response("Done") for _ in range(4)], response("Done"))
        self.roster.settings = replace(self.roster.settings, max_agents=2)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.roster.resolve("#dev")
        self.assertEqual(self.roster.resolve("dev0"), "#dev0")
        with patch("mundane.agents.Assignments._limit", return_value=130):
            _, lead = self.ask(response(calls=[call("list_agents", {})]), response("OK"))
            self.assertIn("Next list_agents offset: 1", lead["messages"][-1]["content"])
            _, lead = self.ask(response(calls=[call("list_agents", {"offset": 1})]), response("OK"))
            self.assertIn("#dev1", lead["messages"][-1]["content"])
        _, lead = self.ask(response(calls=[call("list_agents", {"offset": -1})]), response("No"))
        self.assertIn("Invalid agent offset", lead["messages"][-1]["content"])
        self.ask(response(calls=[call("followup_agent", {"id": "dev2", "task": "Again"})]),
                 response("Updated"), response("Done"))
        self.assertIn("Updated", self.roster.show("#dev2"))

    def test_failed_followup_disclosed_and_secret_redacted_before_clipping(self):
        self.client.diagnostics.add_secret("TEST_CREDENTIAL_OVERLAP")
        data = {"name": "Jo", "task": "a" * 998 + "TEST_CREDENTIAL_OVERLAP" + "b" * 120,
                "profile": "opinion"}
        self.ask(response(calls=[call("spawn_agent", data)]), response("OK"), response("Done"))
        err = io.StringIO()
        with redirect_stderr(err):
            self.ask(response(calls=[call("followup_agent", {"id": "dev0", "task": "Again"})]),
                     response(""), response("Jo approved."))
        self.assertIn("#dev0  Jo  failed", err.getvalue())
        detail = self.roster.show("dev0")
        self.assertNotIn("TEST_", detail)
        self.assertIn("last attempt failed", detail)
        self.assertIn("Last successful", detail)
        self.assertIn("[truncated]", detail)
