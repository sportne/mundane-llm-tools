"""Isolate a worker's conversation, route, permissions and progress."""

import io
import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from mundane import interaction
from mundane.access import Access
from mundane.agent_runner import Job, environment, make_route, readers, run_one
from mundane.client import Client
from mundane.config import Model
from mundane.diagnostics import Diagnostics
from mundane.remote_worker import WorkspaceTool
from mundane.tools.filesystem import ReadFile
from mundane.workspace import WorkspaceError, prepare
from scratch import scratch_workspace
from test_client import call, response, responses_reply


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.file = self.root / "example.txt"
        self.file.write_text("evidence")
        access = Access(self.root, (self.root,), (self.root,), self.root / "config.toml",
                        write_approval="never", approve=Mock())
        self.workspace = prepare(access)
        self.workspace.guidance = "workspace-specific guidance"
        self.model = Model("http://localhost/v1", "primary", stream=True, tokens_per_minute=100_000)
        self.client = Client(self.model, Diagnostics(trace=io.StringIO()))
        self.client.diagnostics.add_secret("private-value")
        self.job = self.new_job()
        self.stop = threading.Event()
        self.events = []

    def new_job(self, profile="explorer", client=None):
        client = client or self.client
        return Job("#x", "Sol", profile, "Check claims", "Examine", [],
                   client, self.workspace, self.workspace.tools, make_route(client, self.workspace, profile))

    def execute(self, job, *replies):
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            outcome = run_one(job, self.stop, self.events.append)
        self.requests = [json.loads(request.args[0].data) for request in send.call_args_list]
        return outcome

    def test_stop_on_error_close_preserves_retry_deadline_for_lead(self):
        class StopOnClose(HTTPError):
            def __exit__(error, *args):
                self.stop.set()
                return super().__exit__(*args)

        for code in (429, 503):
            self.stop.clear()
            error = StopOnClose(self.client.url, code, "busy", {"Retry-After": "32"}, None)
            with (self.subTest(code=code), patch("mundane.client.time") as clock,
                  patch("mundane.client.pause") as pause):
                clock.monotonic.return_value = 100
                with self.assertRaises(interaction.Cancelled):
                    self.execute(self.job, error)
                clock.monotonic.return_value = 105
                with patch.object(self.client.opener, "open", return_value=response("Done")):
                    self.client.complete([], [])
                pause.assert_called_once_with(27)

    def test_original_readers_only_and_local_git_rebound(self):
        (self.root / ".git").mkdir()
        workspace = prepare(self.workspace.access)
        enabled = dict(workspace.tools, read_file=ReadFile())
        enabled.pop("get_file_info")
        allowed = readers(workspace, enabled)
        self.assertEqual(set(allowed), {"list_directory", "find_files", "search_text", "git_status", "git_diff"})
        _, tools, access = environment(replace(self.job, workspace=workspace, readers=allowed))
        self.assertEqual(tools.keys(), allowed.keys())
        self.assertIs(tools["git_diff"].git.access, access)
        self.assertEqual(access.writable, ())
        self.assertIsNone(access.approve)
        self.assertEqual(access.git_exclusions, (self.root,))
        self.assertEqual(workspace.access.writable, (self.root,))

    def test_opinion_excludes_workspace_and_translator_and_uses_active_primary(self):
        self.client.model = replace(self.model, name="active", translator=self.model)
        self.client.translator = Client(self.model)
        result = self.execute(self.new_job("opinion"), response("advice"))
        self.assertEqual(result.status, "completed")
        request, = self.requests
        self.assertEqual(request["model"], "active")
        self.assertNotIn("tools", request)
        self.assertNotIn("stop", request)
        self.assertFalse(request["stream"])
        system, user = request["messages"]
        self.assertIn("Check claims", system["content"])
        self.assertNotIn("workspace-specific", system["content"])
        self.assertNotIn(str(self.root), system["content"])
        self.assertEqual(user, {"role": "user", "content": "Examine"})
        self.assertIsNotNone(self.client.translator)

    def test_agent_masks_configured_credentials_in_assignment_and_reused_text(self):
        job = replace(self.new_job("opinion"), instructions="Check private-value", task="Find private-value")
        first = self.execute(job, response("The answer was private-value"))
        self.assertNotIn("private-value", str(self.requests))
        self.execute(replace(job, history=first.history, task="Continue"), response("Done"))
        self.assertNotIn("private-value", str(self.requests))
        self.assertEqual(self.requests[0]["messages"][-2]["content"], "The answer was [redacted]")
        self.assertEqual(first.history[-1]["content"], "The answer was private-value")

    def test_newly_configured_value_masked_in_copy_of_earlier_read(self):
        self.file.write_text("A late-value marker")
        search = call("search_text", {"query": "late-value"})
        search["extra_content"] = {"provider": {"signature": "required"}}
        first = self.execute(self.job, response(calls=[search]), response("Verified"))
        self.client.diagnostics.add_secret("late-value")
        result = self.execute(replace(self.job, task="Again", history=first.history), response("Yes"))
        self.assertEqual(result.status, "completed")
        self.assertIn("late-value", first.history[1]["tool_calls"][0]["function"]["arguments"])
        self.assertIn("late-value", first.history[2]["content"])
        self.assertNotIn("late-value", str(self.requests))
        decision, output = self.requests[0]["messages"][2:4]
        copied = decision["tool_calls"][0]
        self.assertEqual(copied["extra_content"], search["extra_content"])
        self.assertEqual(json.loads(copied["function"]["arguments"]), {"query": "[redacted]"})
        self.assertIn("A [redacted] marker", output["content"])

    def test_frozen_reader_scope_and_private_history(self):
        job = replace(self.job, readers={"read_file": self.workspace.tools["read_file"]})
        read = call("read_file", {"path": "example.txt"})
        first = self.execute(job, response(calls=[read]), response("found it"))
        self.assertIn("workspace-specific guidance", self.requests[0]["messages"][0]["content"])
        self.assertEqual([m["role"] for m in first.history], ["user", "assistant", "tool", "assistant"])
        self.assertIn("evidence", first.history[-2]["content"])
        self.assertEqual([t["function"]["name"] for t in self.requests[0]["tools"]], ["read_file"])
        self.assertIn("Running read_file 'example.txt'", self.events)
        self.assertEqual(job.history, [])
        forbidden = [call(name, {}) for name in ("write_file", "spawn_agent", "search_history", "list_directory")]
        self.workspace.guidance = "revised guidance"
        later = replace(job, task="Follow up", history=first.history)
        result = self.execute(later, response(calls=forbidden), response("rejected private-value"))
        self.assertIn("revised guidance", self.requests[0]["messages"][0]["content"])
        self.assertNotIn("workspace-specific guidance", str(self.requests))
        self.assertEqual(first.history[-1]["content"], "found it")
        self.assertEqual(result.history[:len(first.history)], first.history)
        self.assertEqual(result.history[len(first.history)]["content"], "Follow up")
        self.assertTrue(all("unavailable" in m["content"] for m in result.history[-5:-1]))
        self.assertEqual(result.answer, "rejected [redacted]")
        events = [json.loads(line) for line in self.client.diagnostics.trace.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events], ["agent", "agent"])
        self.assertEqual([e["requests"] for e in events], [2, 2])
        for private in ("evidence", "private-value", "example.txt", "Follow up"):
            self.assertNotIn(private, str(events))
        self.assertEqual(self.client.diagnostics.round, 0)
        self.assertEqual(len(self.client.budget.charges), 4)

    def test_translated_explorer_retains_translated_history_and_shared_budget(self):
        model = replace(self.model, translator=replace(self.model, name="router"))
        parent = Client(model)
        read = call("read_file", {"path": "example.txt"})
        result = self.execute(self.new_job(client=parent), response("REQUEST: read_file"),
                              response(calls=[read]), response("ANSWER: verified"), response("ANSWER"))
        self.assertEqual(result.answer, "verified")
        self.assertEqual(result.history[-2]["name"], "tool_result")
        self.assertIn("evidence", result.history[-2]["content"])
        self.assertEqual([r["model"] for r in self.requests], ["primary", "router"] * 2)
        self.assertEqual(len(parent.budget.charges), 4)
        self.assertEqual(parent.translator.diagnostics.turn, 0)

    def test_responses_worker_keeps_its_own_replay(self):
        client = Client(replace(self.model, api="responses"))
        action = dict(type="function_call", call_id="one", name="read_file",
                      arguments=json.dumps({"path": "example.txt"}))
        reasoning = dict(type="reasoning", encrypted_content="private-replay")
        result = self.execute(self.new_job(client=client), responses_reply(reasoning, action),
                              responses_reply(dict(type="output_text", text="verified")))
        self.assertIn(reasoning, self.requests[1]["input"])
        self.assertEqual(result.answer, "verified")
        self.assertNotIn("private-replay", str(self.events))

    def test_responses_masks_ordered_replay_and_preserves_reasoning_and_reused_ids(self):
        client = Client(replace(self.model, api="responses"), self.client.diagnostics)
        self.file.write_text("Found private-value")
        search = dict(type="function_call", call_id="same", name="search_text",
                      arguments='{"query":"private-\\u0076alue"}')
        read = dict(type="function_call", call_id="same", name="read_file",
                    arguments='{"path":"example.txt"}')
        reasoning = dict(type="reasoning", encrypted_content="opaque")
        comment = dict(type="message", phase="commentary",
                       content=[dict(type="output_text", text="Searching private-value")])
        job = self.new_job(client=client)
        result = self.execute(job, responses_reply(reasoning, search, comment, read),
                              responses_reply(dict(type="output_text", text="OK")))
        live = self.requests[-1]
        self.execute(replace(job, history=result.history), responses_reply(dict(type="output_text", text="Yes")))
        for request in (live, self.requests[0]):
            self.assertNotIn("private-value", str(request))
            replay, first, text, second, hit, contents = request["input"][1:7]
            self.assertEqual(replay, reasoning)
            self.assertEqual(json.loads(first["arguments"]), {"query": "[redacted]"})
            self.assertEqual(text["phase"], "commentary")
            self.assertEqual(text["content"], "Searching [redacted]")
            self.assertEqual(second, read)
            for output in (hit, contents):
                self.assertEqual(output["call_id"], "same")
                self.assertIn("Found [redacted]", output["output"])

    def test_native_answer_can_discuss_protocol_and_http_examples(self):
        result = self.execute(self.new_job("opinion"), response("REQUEST: read_file"))
        self.assertEqual(result.status, "failed")
        request = 'REQUEST: read_file {"path":"example.txt"}'
        for example in (f'"{request}"', 'Examples:\n' + request, '> ' + request,
                        "Request: GET /health", "Request: GET {base}/health"):
            with self.subTest(example=example):
                result = self.execute(self.job, response(example))
                self.assertEqual(result.status, "completed")
                self.assertEqual(result.answer, example)
        for text in (request, "REQUEST:\nread_file {}", "REQUEST: missing {bad}", "REQUEST: read_file"):
            with self.subTest(text=text):
                result = self.execute(self.job, response(text))
                self.assertEqual(result.status, "failed")
                self.assertFalse(result.history)

    def test_ssh_requires_correct_worker_and_never_verifies_uncertain_writes(self):
        remote = Mock(uncertain=None)
        proxy = WorkspaceTool(ReadFile(), remote)
        workspace = replace(self.workspace, tools={"read_file": proxy}, remote=remote)
        job = replace(self.job, workspace=workspace, readers=workspace.tools)
        self.assertEqual(readers(replace(workspace, remote=Mock()), workspace.tools), {})
        remote.uncertain = "example.txt"
        result = self.execute(job)
        self.assertEqual(result.status, "failed")
        remote.execute.assert_not_called()
        remote.uncertain = None
        remote.execute.side_effect = WorkspaceError("workspace changed")
        with self.assertRaisesRegex(WorkspaceError, "workspace changed"):
            self.execute(job, response(calls=[call("read_file", {"path": "example.txt"})]))
        remote.execute.assert_called_once_with(proxy, {"path": "example.txt", "start": 1, "end": 0})

    def test_new_context_is_one_shot_but_evidence_warning_is_standing(self):
        first = self.execute(replace(self.job, background='[{"user":"prior question"}]'), response("First"))
        second = self.execute(replace(self.job, history=first.history, task="Again"), response("Next"))
        self.assertEqual(second.history[-2]["content"], "Again")
        self.assertIn("prior question", second.history[0]["content"])
        self.assertIn("background evidence", self.requests[0]["messages"][0]["content"])

    def test_reports_preserve_discussion_of_headers_and_mask_values(self):
        result = self.execute(self.job, response(
            "Check Authorization header parsing at reader.py:42.\n"
            "Example Authorization: Header synthetic-token\n"
            "Example X-API-Key: header another-token\n"
            "X-API-Key: header-test-synthetic-123\n"
            "Authorization: Bearer arbitrary-value\n"
            "Example X-API-Key: header-other-secret"))
        self.assertIn("reader.py:42", result.answer)
        self.assertNotIn("synthetic-token", result.answer)
        self.assertNotIn("another-token", result.answer)
        self.assertNotIn("header-test", result.answer)
        self.assertNotIn("arbitrary-value", result.answer)
        self.assertNotIn("other-secret", result.answer)

    def test_expected_failures_mask_secrets_and_never_publish_partial_history(self):
        result = self.execute(self.job, RuntimeError("private-value"))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.answer, "[redacted]")
        self.assertEqual(result.history, [])
        self.stop.set()
        with self.assertRaises(interaction.Cancelled):
            self.execute(self.job)

    def test_empty_reader_grant_and_unknown_profile_fail_before_request(self):
        for job in [replace(self.job, profile="other"), replace(self.job, readers={})]:
            self.assertEqual(self.execute(job).status, "failed")
            self.assertEqual(self.requests, [])

    def test_reader_limit_rejects_whole_batch_without_losing_history_or_budget(self):
        read = call("read_file", {"path": "example.txt"})
        eight = [call("read_file", {"path": "example.txt", "start": i}) for i in range(1, 9)]
        with patch.object(ReadFile, "execute", return_value="evidence") as execute:
            result = self.execute(self.job, response(calls=[read] * 9), response(calls=eight),
                                  response(calls=[read]), response("Based on eight reads."))
        self.assertEqual(result.status, "completed")
        self.assertEqual(execute.call_count, 8)
        replies = [m["content"] for m in result.history if m["role"] == "tool"]
        self.assertEqual(len(replies), 18)
        self.assertTrue(all("Remaining calls: 8" in text for text in replies[:9]))
        self.assertEqual(replies[9:17], ["evidence"] * 8)
        self.assertIn("Remaining calls: 0", replies[-1])
        self.assertIn("at most 8", self.requests[0]["messages"][0]["content"])

    def test_repeated_over_limit_batches_warn_then_stop_without_reads(self):
        first = call("read_file", {"path": "example.txt", "start": 1})
        second = call("read_file", {"start": 1, "path": "example.txt"}, id="other")
        with patch.object(ReadFile, "execute") as execute:
            result = self.execute(self.job, *(response(calls=[read] * 9) for read in (first, second, first)))
        execute.assert_not_called()
        self.assertEqual(result.status, "failed")
        self.assertIn("three identical", result.answer)
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn("Repeated result", str(self.requests[1]))
        self.assertEqual(str(self.requests[2]).count("Repeated result"), 1)
        self.assertTrue(all(m["tool_call_id"] == "other" for m in self.requests[2]["messages"][-9:]))

    def test_duplicate_reads_within_a_batch_are_not_separate_rounds(self):
        read = call("read_file", {"path": "example.txt"})
        replies = [response(calls=[read] * 3), response(calls=[read] * 3), response("Done")]
        result = self.execute(self.job, *replies)
        self.assertEqual(result.status, "completed")
        self.assertNotIn("Repeated result", str(self.requests[1]))
        self.assertEqual(str(self.requests[2]).count("Repeated result"), 1)

    def test_cancellation_prevents_execution(self):
        def cancel(*args, **kwargs):
            self.stop.set()
            read = call("read_file", {"path": "example.txt"})
            return {"role": "assistant", "content": None, "tool_calls": [read]}

        with patch.object(ReadFile, "execute") as execute:
            with patch.object(Client, "complete", side_effect=cancel), self.assertRaises(interaction.Cancelled):
                run_one(self.job, self.stop, self.events.append)
            execute.assert_not_called()

    def test_workspace_failure_is_not_traced_as_a_user_interruption(self):
        with patch("mundane.agent_runner.environment", side_effect=WorkspaceError("Offline")):
            with self.assertRaises(WorkspaceError):
                run_one(self.job, self.stop, self.events.append)
        self.assertEqual(json.loads(self.client.diagnostics.trace.getvalue())["status"], "failed")

    def test_opinion_can_finish_in_one_round(self):
        job = self.new_job("opinion", Client(replace(self.model, max_rounds=1)))
        self.assertEqual(self.execute(job, response("Ready")).status, "completed")

    def test_reserved_round_marks_limits(self):
        job = self.new_job(client=Client(replace(self.model, max_rounds=2)))
        read = call("read_file", {"path": "example.txt"})
        result = self.execute(job, response(calls=[read]), response("partly checked"))
        self.assertEqual(result.status, "limited")
        self.assertNotIn("tools", self.requests[-1])
