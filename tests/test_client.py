"""Exercise endpoint selection, authentication, probes and retry decisions.

Script HTTP responses and failures at the opener so error cases and
delays are deterministic. The response and call helpers also give other
tests a consistent way to construct model replies.
"""

import io
import json
import os
import socket
import ssl
import tomllib
import unittest
from contextlib import nullcontext, redirect_stderr
from dataclasses import replace
from http.client import IncompleteRead
from unittest.mock import patch
from urllib.error import URLError
from urllib.error import HTTPError

from mundane.__main__ import parse_args
from mundane.agent import finish_turn, run_turn
from mundane.client import Client, ContextTooLarge, Probe, doctor, responses_body, responses_message, retry_delay
from mundane.config import Model, load, load_model
from mundane.context import history_budget, next_message
from mundane.diagnostics import Diagnostics
from mundane.message_times import TimedMessage
from mundane.models import select_model, show_models
from mundane.network import HTTPSConnection
from mundane.prompts import CHAT, FINAL_ANSWER
from mundane.snapshots import encode_snapshot
from mundane.tokens import estimate, request_tokens
from mundane.tools.filesystem import ReadFile, chat_definitions
from scratch import scratch_workspace


def response(content=None, calls=None, finish="stop"):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return io.BytesIO(json.dumps({"choices": [{"message": message,
                                               "finish_reason": finish}]}).encode())


def call(name, args, id="one"):
    return {"id": id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def failure(code):
    return HTTPError("https://example.invalid", code, "secret", {"Retry-After": "4"}, None)


def responses_reply(*output, status="completed", usage=None, **extra):
    payload = dict(status=status, output=output, usage=usage, **extra)
    return io.BytesIO(json.dumps(payload).encode())


class ResponsesTests(unittest.TestCase):
    def setUp(self):
        self.client = Client(Model("http://localhost/v1/", "test", api="responses"))
        self.question = {"role": "user", "content": "Check it"}
        self.action = dict(type="function_call", name="probe", call_id="one", arguments='{"number": 42}')
        self.answer = dict(type="message", role="assistant", content=[
            dict(type="output_text", text="All "), dict(type="output_text", text="done")])

    def test_config(self):
        path = self.enterContext(scratch_workspace()) / "config.toml"
        args = parse_args(["doctor", "--config", str(path)])
        base = '[model]\nname="test"\nbase_url="http://localhost/v1"\n'
        path.write_text(base)
        self.assertEqual(load(args)[0].api, "chat")
        path.write_text(base + 'api="responses"')
        self.assertEqual(load(args)[0].api, "responses")
        for bad in ('"auto"', '""', 'false'):
            path.write_text(base + "api=" + bad)
            with self.assertRaisesRegex(ValueError, "model.api"):
                load(args)
        translator = base.replace("[model]", "[translator]")
        for config in (base + 'api="responses"\n' + translator, base + translator + 'api="responses"'):
            path.write_text(config)
            with self.assertRaisesRegex(ValueError, "translator"):
                load(args)

    def test_translation_and_gateway_fields(self):
        schema = Probe().schema()
        messages = [{"role": "system", "content": "First"}, {"role": "system", "content": "Second"},
                    self.question, {"role": "assistant", "content": "Checking",
                                    "tool_calls": [call("probe", {"number": 42})]},
                    {"role": "tool", "tool_call_id": "one", "content": "42"}]
        reply = responses_reply(self.answer, gateway={"request": 123}, choices=[])
        with patch.object(self.client.opener, "open", return_value=reply) as send:
            message = self.client.complete(messages, [schema], max_tokens=128)
        self.assertEqual(message, {"role": "assistant", "content": "All done"})
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost/v1/responses")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), dict(
            model="test", stream=False, store=False, instructions="First\n\nSecond",
            max_output_tokens=128, tools=[dict(type="function", strict=False, **schema["function"])],
            input=[dict(type="message", **self.question),
                   dict(type="message", role="assistant", content="Checking"), self.action,
                   dict(type="function_call_output", call_id="one", output="42")]))

    def test_optional_tool_arguments_and_explicit_strict_mode(self):
        read = ReadFile().schema()
        probe = Probe().schema()
        probe["function"]["strict"] = True
        with patch.object(self.client.opener, "open", return_value=responses_reply(self.answer)) as send:
            self.client.complete([self.question], [read, probe])
        optional, strict = json.loads(send.call_args.args[0].data)["tools"]
        self.assertIs(optional["strict"], False)
        self.assertEqual(optional["parameters"]["required"], ["path"])
        self.assertNotIn("strict", read["function"])
        self.assertIs(strict["strict"], True)

    def test_reasoning_replay_through_agent(self):
        class Echo(Probe):
            def execute(self, context, args):
                return str(args.number)

        trace = io.StringIO()
        client = Client(Model("http://localhost/v1", "test", api="responses", reasoning_effort="low"),
                        Diagnostics(trace=trace))
        messages = [{"role": "system", "content": "Help"}, self.question]
        first = dict(type="reasoning", id="rs1", summary=[], encrypted_content="opaque1")
        second = dict(first, id="rs2", encrypted_content="opaque2")
        other = dict(self.action, call_id="two", arguments='{"number": 43}')
        replies = [responses_reply(first, dict(self.action, id="fc1")),
                   responses_reply(second, other), responses_reply(self.answer)]
        with patch.object(client.opener, "open", side_effect=replies) as send:
            answer = run_turn(client, messages, {"probe": Echo()}, None, base_prompt="Help")
        self.assertEqual(answer, "All done")
        self.assertEqual(messages[2], dict(role="assistant", content=None,
                                           tool_calls=[call("probe", {"number": 42})]))
        self.assertNotIn(b"opaque", encode_snapshot(messages[1:]))
        self.assertNotIn("opaque", trace.getvalue())
        bodies = [json.loads(c.args[0].data) for c in send.call_args_list]
        for body in bodies:
            self.assertEqual(body["include"], ["reasoning.encrypted_content"])
            self.assertEqual(body["reasoning"], {"effort": "low"})
            self.assertNotIn("previous_response_id", body)
        row = [first, self.action, dict(type="function_call_output", call_id="one", output="42")]
        self.assertEqual(bodies[1]["input"], bodies[0]["input"] + row)
        self.assertEqual(bodies[2]["input"], bodies[1]["input"] + [
            second, other, dict(type="function_call_output", call_id="two", output="43")])

    def test_compaction_counts_reasoning_but_keeps_it_out_of_summaries(self):
        model = Model("http://localhost/v1", "test", api="responses", reasoning_effort="low",
                      tokens_per_minute=4096)
        client = Client(model)
        messages = [{"role": "system", "content": "Help"}, self.question]
        for n in range(4):
            item = dict(type="reasoning", id=f"rs{n}", summary=[], encrypted_content="a" * 3200)
            action = dict(self.action, call_id=str(n))
            messages.append(responses_message(dict(status="completed", output=[item, action])))
            messages.append(dict(role="tool", tool_call_id=str(n), content="42"))
        self.assertGreater(estimate(messages, []), history_budget(model))
        replies = [responses_reply(self.answer), responses_reply(self.answer)]
        with patch.object(client.opener, "open", side_effect=replies) as send:
            self.assertEqual(next_message(client, messages, [])["content"], "All done")
        summary, followup = [json.loads(c.args[0].data) for c in send.call_args_list]
        self.assertNotIn("encrypted_content", json.dumps(summary["input"]))
        self.assertEqual([i for i in followup["input"] if i["type"] == "reasoning"], [item])
        self.assertLess(estimate(messages, []), history_budget(model))

    def test_measured_prefix_preserves_full_cost_of_new_results(self):
        trace = io.StringIO()
        model = replace(self.client.model, context_window=2400, max_output_tokens=1000)
        client = Client(model, Diagnostics(trace=trace))
        messages = [dict(role="system", content="Rules"), dict(role="user", content="a " * 2250)]
        schemas = [Probe().schema()]
        local = estimate(messages, schemas)
        usage = dict(input_tokens=950, input_tokens_details=dict(cached_tokens=900))
        replies = [responses_reply(self.action, usage=usage), responses_reply(self.answer)]
        with patch.object(client.opener, "open", side_effect=replies) as send:
            messages.append(next_message(client, messages, schemas))
            messages.append(dict(role="tool", tool_call_id="one", content="b" * 1600))
            raw = estimate(messages, schemas)
            self.assertGreater(raw, history_budget(model))
            self.assertEqual(client.history_tokens(messages, schemas), 950 + raw - local)
            self.assertEqual(client.history_tokens(messages, []), estimate(messages, []))
            attachment = TimedMessage(self.question, None, images=(object(),))
            for extra in (attachment, dict(role="system", content="Extra rules")):
                changed = messages + [extra]
                self.assertEqual(client.history_tokens(changed, schemas), estimate(changed, schemas))
            messages[0]["content"] = "Other"
            self.assertEqual(client.history_tokens(messages, schemas), estimate(messages, schemas))
            messages[0]["content"] = "Rules"
            client.model = replace(model, name="other")
            self.assertEqual(client.history_tokens(messages, schemas), raw)
            client.model = model
            self.assertEqual(next_message(client, messages, schemas)["content"], "All done")
        first, second = [json.loads(c.args[0].data) for c in send.call_args_list]
        adjusted = request_tokens(second) - request_tokens(first) + 950
        self.assertEqual(second["max_output_tokens"], model.context_window - adjusted)
        self.assertEqual(client.history_tokens(messages, schemas), raw)  # Missing usage clears calibration.
        rows = [json.loads(line) for line in trace.getvalue().splitlines()]
        self.assertEqual(rows[1]["reported_input"], 950)
        self.assertEqual(rows[-1]["phase"], "chat")
        self.assertEqual(rows[-1]["history_tokens"], 950 + raw - local)
        self.assertEqual(rows[-1]["estimated_input"], adjusted)
        self.assertGreater(rows[-1]["parts"]["results"], 500)

    def final_round(self, reported=1100):
        model = replace(self.client.model, context_window=3000, max_output_tokens=2000)
        client = Client(model)
        messages = [dict(role="system", content="Temporary rules"), self.question,
                    dict(role="assistant", content="a" * 5800), dict(role="user", content="current")]
        schemas = [Probe().schema()]
        reply = responses_reply(self.action, usage=dict(input_tokens=reported))
        with patch.object(client.opener, "open", return_value=reply):
            messages.append(next_message(client, messages, schemas))
        messages.append(dict(role="tool", tool_call_id="one", content="b" * 2750))
        self.assertGreater(estimate(messages, []), history_budget(model))
        return client, messages, schemas

    def test_final_round_budgets_changed_instructions_and_new_evidence(self):
        client, messages, schemas = self.final_round()
        original = messages.copy()
        system = dict(role="system", content="Base prompt")
        reminder = dict(role="user", content=FINAL_ANSWER)
        additions = responses_body("test", [system, *messages[4:], reminder], [], None)
        with patch.object(client.opener, "open", return_value=responses_reply(self.answer)) as send:
            self.assertEqual(finish_turn(client, messages, schemas, "Base prompt", False), "All done")
        send.assert_called_once()
        body = json.loads(send.call_args.args[0].data)
        self.assertNotIn("tools", body)
        self.assertEqual(body["instructions"], "Base prompt")
        self.assertEqual(body["input"][-1], dict(reminder, type="message"))
        self.assertEqual(body["max_output_tokens"], 3000 - 1100 - request_tokens(additions))
        self.assertEqual(messages[:-1], original)
        self.assertIsNone(client.measured_prefix)

    def test_removed_schemas_cannot_force_compaction_of_only_exchange(self):
        model = replace(self.client.model, context_window=4096, max_output_tokens=800)
        client = Client(model)
        messages = [dict(role="system", content=CHAT), dict(role="user", content="Check stock.py.")]
        schemas = [tool.schema() for tool in chat_definitions()]
        replies = [responses_reply(self.action, usage=dict(input_tokens=1041)), responses_reply(self.answer)]
        with patch.object(client.opener, "open", side_effect=replies) as send:
            messages.append(next_message(client, messages, schemas))
            messages.append(dict(role="tool", tool_call_id="one", content="1: quantity = 123\n" * 440))
            self.assertEqual(finish_turn(client, messages, schemas, CHAT, False), "All done")
        self.assertEqual(send.call_count, 2)
        self.assertEqual(json.loads(send.call_args.args[0].data)["max_output_tokens"], 800)

    def test_final_round_compacts_on_mismatch_overflow_or_rejection(self):
        for reason in ("schema", "history", "budget", "rejected"):
            with self.subTest(reason=reason):
                client, messages, schemas = self.final_round(1850 if reason == "budget" else 1100)
                if reason == "schema":
                    schemas[0]["function"]["description"] = "Different"
                if reason == "history":
                    messages[2]["content"] += " changed"
                replies = [responses_reply(self.answer), responses_reply(self.answer)]
                if reason == "rejected":
                    replies.insert(0, failure(413))
                with patch.object(client.opener, "open", side_effect=replies) as send:
                    finish_turn(client, messages, schemas, "Base prompt", False)
                bodies = [json.loads(c.args[0].data) for c in send.call_args_list]
                self.assertEqual(len(bodies), len(replies))
                self.assertIn("Transcript:", str(bodies[-2]))
                self.assertIn("b" * 2750, str(bodies[-1]))
                self.assertNotIn("tools", bodies[-1])
                self.assertEqual(messages[0]["content"], "Temporary rules")
                if reason == "rejected":
                    self.assertLessEqual(bodies[-1]["max_output_tokens"], bodies[0]["max_output_tokens"])

    def test_measured_prefix_requires_matching_replay_and_valid_usage(self):
        messages = [self.question]
        item = dict(type="reasoning", id="rs", encrypted_content="opaque")
        messages.append(responses_message(dict(status="completed", output=[item, self.action])))
        messages.append(dict(role="tool", tool_call_id="one", content="42"))
        schemas = [Probe().schema()]
        raw = estimate(messages, schemas)
        for usage in [None, {}, {"input_tokens": True}, {"input_tokens": -1}, {"input_tokens": 0}]:
            with patch.object(self.client.opener, "open", return_value=responses_reply(self.answer, usage=usage)):
                next_message(self.client, messages, schemas)
            self.assertEqual(self.client.history_tokens(messages, schemas), raw)
        with patch.object(self.client.opener, "open", return_value=responses_reply(self.answer, usage={"input_tokens": 80})):
            next_message(self.client, messages, schemas)
        self.assertEqual(self.client.history_tokens(messages, schemas), 80)
        item["encrypted_content"] = "changed"
        self.assertEqual(self.client.history_tokens(messages, schemas), raw)

    def test_reported_usage_can_increase_estimate_but_never_changes_throttling(self):
        schemas = [Probe().schema()]
        messages = [self.question]
        for rate in (0, 8000):
            client = Client(replace(self.client.model, tokens_per_minute=rate))
            reply = responses_reply(self.answer, usage=dict(input_tokens=240))
            with patch.object(client.opener, "open", return_value=reply):
                next_message(client, messages, schemas)
            self.assertEqual(client.history_tokens(messages, schemas), estimate(messages, schemas) if rate else 240)

    def test_text_and_parallel_calls(self):
        text = dict(type="message", role="assistant", phase="commentary",
                    content=[dict(type="output_text", text="Checking")])
        other = dict(self.action, call_id="two", arguments='{"number": 43}')
        replies = [responses_reply(text, self.action, other), responses_reply(self.answer)]
        with patch.object(self.client.opener, "open", side_effect=replies) as send:
            message = self.client.complete([self.question], [Probe().schema()])
            self.assertEqual(message, dict(role="assistant", content="Checking", tool_calls=[
                call("probe", {"number": 42}), call("probe", {"number": 43}, "two")]))
            self.client.complete([self.question, message,
                                  dict(role="tool", tool_call_id="one", content="42"),
                                  dict(role="tool", tool_call_id="two", content="43")], [])
        self.assertEqual(json.loads(send.call_args.args[0].data)["input"][1:], [
            dict(text, content="Checking"), self.action, other,
            dict(type="function_call_output", call_id="one", output="42"),
            dict(type="function_call_output", call_id="two", output="43")])

    def test_reject_unfinished_or_malformed_calls(self):
        for status in ("incomplete", "failed", "in_progress", None):
            reply = responses_reply(self.action, status=status)
            with patch.object(self.client.opener, "open", return_value=reply):
                with self.assertRaisesRegex(RuntimeError, "completed"):
                    self.client.complete([], [])
        for item in (dict(self.action, call_id="two", status="incomplete"),
                     dict(self.answer, status="in_progress")):
            reply = responses_reply(dict(self.action, status="completed"), item)
            with patch.object(self.client.opener, "open", return_value=reply):
                with self.assertRaisesRegex(RuntimeError, "incomplete"):
                    self.client.complete([], [])
        reply = responses_reply(self.answer, dict(self.action, call_id=None, id="fc1"))
        with patch.object(self.client.opener, "open", return_value=reply):
            with self.assertRaisesRegex(RuntimeError, "Malformed tool call"):
                self.client.complete([], [])

    def test_probe_all_uses_chat_only_for_catalog(self):
        replies = [io.BytesIO(b'{"data":[{"id":"other","api":"responses"}]}'),
                   response(calls=[call("probe", {"number": 42})]), responses_reply(self.action)]
        with patch.object(self.client.opener, "open", side_effect=replies) as send:
            show_models(self.client, probe_all=True, output=lambda line: None)
            self.assertIn("passed", doctor(self.client))
        listing, probe, configured = [c.args[0] for c in send.call_args_list]
        self.assertEqual(listing.selector, "/v1/models")
        self.assertEqual(probe.selector, "/v1/chat/completions")
        self.assertIn("messages", json.loads(probe.data))
        self.assertEqual(configured.selector, "/v1/responses")

    def test_usage_cache_and_rate_limit(self):
        trace = io.StringIO()
        client = Client(Model("http://localhost/v1", "test", api="responses", tokens_per_minute=1000,
                              max_output_tokens=1500), Diagnostics(trace=trace))
        usage = dict(input_tokens=100, output_tokens=15, input_tokens_details={"cached_tokens": 80})
        replies = [responses_reply(self.answer, usage=usage), responses_reply(self.answer), failure(413)]
        with patch.object(client.opener, "open", side_effect=replies) as send:
            client.complete([self.question], [])
            self.assertEqual(client.budget.charges[-1][1], 115)
            body = json.loads(send.call_args.args[0].data)
            self.assertNotIn("max_tokens", body)
            prompt = estimate(body["input"], [])
            self.assertEqual(body["max_output_tokens"], 1000 - prompt)
            client.complete([self.question], [])
            self.assertEqual(client.budget.charges[-1][1], prompt + estimate([self.answer], []))
            with self.assertRaises(ContextTooLarge) as caught:
                client.complete([self.question], [])
            rejected = json.loads(send.call_args.args[0].data)
            self.assertEqual(caught.exception.max_tokens, rejected["max_output_tokens"])
        events = [json.loads(line) for line in trace.getvalue().splitlines()]
        warm, unknown = [event["cache"] for event in events if event["event"] == "response"]
        self.assertEqual(warm, dict(requests=1, input_tokens=100, cached_tokens=80,
                                    uncached_tokens=20, hit_rate_pct=80))
        self.assertIsNone(unknown)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.client = Client(Model("http://localhost/v1", "test", timeout_seconds=63))

    def test_buffered_model_limit_without_content_length(self):
        body = response("ok").read() + b" " * 100000
        # Scale down the limit. Trailing whitespace keeps the oversized JSON valid.
        with patch("mundane.streaming.MAX_BYTES", len(body)):
            with patch.object(self.client.opener, "open", return_value=io.BytesIO(body)):
                self.assertEqual(self.client.complete([], [])["content"], "ok")
            oversized = io.BytesIO(body + b"  ")
            with (patch.object(self.client.opener, "open", return_value=oversized) as opened,
                  patch.object(oversized, "read", wraps=oversized.read) as read,
                  self.assertRaisesRegex(RuntimeError, "Model response exceeds 32 MiB")):
                self.client.complete([], [])
            opened.assert_called_once()
            sizes = [call.args[0] for call in read.call_args_list]
            self.assertLess(max(sizes), len(body))
            self.assertEqual(sum(sizes), len(body) + 1)

    def test_quota_is_model_specific_but_service_outages_cover_the_endpoint(self):
        for code in (429, 503):
            with self.subTest(code=code):
                lead = Client(Model("http://localhost", "lead", retries=0))
                child = Client(Model("http://localhost", "other", retries=0), cooldowns=lead.cooldowns)
                error = HTTPError(child.url, code, "busy", {"Retry-After": "7200"}, None)
                with patch.object(child.opener, "open", side_effect=error), self.assertRaisesRegex(RuntimeError, "HTTP"):
                    child.complete([], [])
                with patch.object(lead.opener, "open", return_value=response("Done")) as send:
                    if code == 429:
                        self.assertEqual(lead.complete([], [])["content"], "Done")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "exceeds one hour"):
                            lead.complete([], [])
                        send.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, "exceeds one hour"):
                    child.complete([], [])

    def test_parallel_quota_received_during_request_preparation(self):
        def prepare(*args, **kwargs):
            self.client.cooldowns[self.client.url, self.client.model.name] = 140
            return nullcontext()

        for phase, hook in (("encoding", patch.object(self.client.diagnostics, "record", side_effect=prepare)),
                            ("progress", patch("mundane.client.waiting", side_effect=prepare))):
            self.client.cooldowns.clear()
            with (self.subTest(phase=phase), hook, patch("mundane.client.time") as clock,
                  patch("mundane.client.pause") as pause,
                  patch.object(self.client.opener, "open", return_value=response("Done"))):
                clock.monotonic.return_value = 100
                self.client.complete([], [])
                pause.assert_called_once_with(40)

    def test_recheck_deadline_extended_by_another_reader(self):
        key = (self.client.url, self.client.model.name)
        self.client.cooldowns[key] = 110

        def extend(delay):
            if delay == 10:
                self.client.cooldowns[key] = 125

        with (patch("mundane.client.time") as clock, patch("mundane.client.pause", side_effect=extend) as pause,
              patch.object(self.client.opener, "open", return_value=response("Done"))):
            clock.monotonic.return_value = 100
            self.client.complete([], [])
        self.assertEqual([c.args[0] for c in pause.call_args_list], [10, 15])
        self.assertFalse(self.client.cooldowns)

    def test_timeout_configuration(self):
        tmp = self.enterContext(scratch_workspace())
        path = tmp / "config.toml"
        path.write_text('[model]\nname="a"\nbase_url="http://localhost"\n'
                        'connect_timeout_seconds=5\ntimeout_seconds=300\n'
                        '[translator]\nname="b"\nbase_url="https://second.invalid"\n'
                        'connect_timeout_seconds=8\ntimeout_seconds=90')
        args = ["doctor", "--config", str(path)]
        model = load(parse_args(args))[0]
        self.assertEqual((model.connect_timeout_seconds, model.timeout_seconds), (5, 300))
        model = load(parse_args(args + ["--connect-timeout-seconds", "7", "--timeout-seconds", "60"]))[0]
        self.assertEqual((model.connect_timeout_seconds, model.timeout_seconds), (7, 60))
        other = model.translator
        self.assertEqual((other.connect_timeout_seconds, other.timeout_seconds), (8, 90))
        for bad in (True, 0, -1, 1.5, 86401, "10"):
            with self.assertRaises(ValueError):
                load_model({"name": "a", "base_url": "http://localhost",
                            "connect_timeout_seconds": bad}, "model")

    def test_optional_reasoning_effort(self):
        settings = {"name": "a", "base_url": "http://localhost"}
        for effort in (None, "low"):
            values = settings if effort is None else dict(settings, reasoning_effort=effort)
            client = Client(load_model(values, "model"))
            with patch.object(client.opener, "open", return_value=response("answer")) as send:
                client.complete([{"role": "user", "content": "question"}], [])
                body = json.loads(send.call_args.args[0].data)
                if effort is None:
                    self.assertNotIn("reasoning_effort", body)
                else:
                    self.assertEqual(body["reasoning_effort"], effort)
        for invalid in ("", "lots", True, 0):
            with self.assertRaisesRegex(ValueError, "reasoning_effort"):
                load_model(dict(settings, reasoning_effort=invalid), "model")

    def test_doctor(self):
        with patch.object(self.client.opener, "open", side_effect=[
            response(calls=[call("probe", {"number": 42})]),
            response(calls=[call("wrong", {"number": 42})])
        ]) as send:
            self.assertIn("passed", doctor(self.client))
            req = send.call_args.args[0]
            self.assertEqual(req.full_url, "http://localhost/v1/chat/completions")
            self.assertFalse(req.has_header("Authorization"))
            with self.assertRaisesRegex(RuntimeError, "probe"):
                doctor(self.client)

    def test_stop_strings_are_independent_of_output_limit(self):
        with patch.object(self.client.opener, "open", return_value=response("done")) as send:
            self.client.complete([], [], max_tokens=128, stop=["END_REQUEST"])
        body = json.loads(send.call_args.args[0].data)
        self.assertEqual(body["max_tokens"], 128)
        self.assertEqual(body["stop"], ["END_REQUEST"])

    def test_local_stops_only_affect_configured_models_and_complete_replies(self):
        client = Client(Model("http://localhost/v1", "new", local_stop_models=("new",)))
        with patch.object(client.opener, "open", side_effect=[
                response("partial END_REQUEST", finish="length"), response("ok"), response(None),
                response("REQUEST: read_file {}\nEND_REQUEST\nignored")]) as opened:
            with self.assertRaisesRegex(RuntimeError, "before completing"):
                client.complete([], [], stop=["END_REQUEST"])
            select_model(client, "primary", "newer", [])
            client.complete([], [], stop=["END_REQUEST"])
            self.assertEqual(json.loads(opened.call_args.args[0].data)["stop"], ["END_REQUEST"])
            select_model(client, "primary", None, [])
            self.assertIsNone(client.complete([], [], stop=["END_REQUEST"])["content"])
            result = client.complete([], [], stop="END_REQUEST")
            self.assertEqual(result["content"], "REQUEST: read_file {}\n")
            self.assertNotIn("stop", json.loads(opened.call_args.args[0].data))
        with self.assertRaisesRegex(ValueError, "local_stop_models"):
            load_model(dict(base_url="http://localhost", name="new", local_stop_models="new"), "model")

    def test_chat_limit_uses_actual_model_and_exact_overrides(self):
        settings = dict(base_url="https://api.openai.com/v1", name="gpt-6-luna",
                        chat_token_parameters={"gpt-5.1": "max_tokens", "proxy.v2": "max_completion_tokens"})
        client = Client(load_model(settings, "model"))
        for name, key in [(None, "max_completion_tokens"), ("gpt-5.1", "max_tokens"),
                          ("gpt-5.1-mini", "max_completion_tokens"), ("o3-mini", "max_completion_tokens"),
                          ("gpt-4o", "max_tokens"), ("proxy.v2", "max_completion_tokens"),
                          ("proxy.v20", "max_tokens"), ("o10", "max_tokens")]:
            with self.subTest(name=name), patch.object(client.opener, "open", return_value=response("ok")) as send:
                client.complete([], [], model_name=name, max_tokens=128)
                sent = json.loads(send.call_args.args[0].data)
                self.assertEqual({k: v for k, v in sent.items() if k.startswith("max_")}, {key: 128})
                send.assert_called_once()
        with patch.object(client.opener, "open", return_value=response("ok")) as send:
            client.complete([], [])
            self.assertFalse(any(k.startswith("max_") for k in json.loads(send.call_args.args[0].data)))

    def test_chat_limit_independent_for_compatible_server_and_translator(self):
        endpoint = "https://api.openai.com.example.org/v1"
        translator = load_model(dict(base_url=endpoint, name="gpt-6-luna",
                                     chat_token_parameter="max_completion_tokens"), "translator")
        client = Client(Model(endpoint, "gpt-6-luna", translator=translator, max_output_tokens=100))
        for target, key in [(client, "max_tokens"), (client.translator, "max_completion_tokens")]:
            with patch.object(target.opener, "open", return_value=response("ok")) as send:
                target.complete([], [], max_tokens=48)
                body = json.loads(send.call_args.args[0].data)
                self.assertEqual({k: v for k, v in body.items() if k.startswith("max_")}, {key: 48})
        for settings in [dict(chat_token_parameter="other"), dict(chat_token_parameters=["abc"]),
                         dict(chat_token_parameters={"": "auto"}), dict(chat_token_parameters={"x": "other"})]:
            with self.assertRaisesRegex(ValueError, "chat_token_parameter"):
                load_model(dict(base_url=endpoint, name="test", **settings), "model")

    def test_chat_rate_cap_trace_and_recovery_use_same_field(self):
        trace = io.StringIO()
        client = Client(Model("https://api.openai.com/v1", "gpt-6.2-sol", tokens_per_minute=1000),
                        Diagnostics(trace=trace))
        with patch.object(client.opener, "open", side_effect=failure(413)) as send:
            with self.assertRaises(ContextTooLarge) as caught:
                client.complete([], [])
            send.assert_called_once()
        body = json.loads(send.call_args.args[0].data)
        self.assertNotIn("max_tokens", body)
        self.assertEqual(body["max_completion_tokens"], 1000 - estimate([], []))
        self.assertEqual(caught.exception.max_tokens, body["max_completion_tokens"])
        request = next(e for e in map(json.loads, trace.getvalue().splitlines()) if e["event"] == "request")
        self.assertEqual(request["body"], body)

    def test_switch_chat_models_never_probes_other_spelling_on_400(self):
        settings = tomllib.loads("""
            [model]
            base_url = "http://localhost/v1"
            name = "legacy"
            max_output_tokens = 128
            chat_token_parameters = { "new.v2" = "max_completion_tokens" }
        """)
        client = Client(load_model(settings["model"], "model"))
        for name, key in [("new.v2", "max_completion_tokens"), (None, "max_tokens")]:
            select_model(client, "primary", name, [])
            with patch.object(client.opener, "open", side_effect=failure(400)) as send:
                with self.assertRaises(RuntimeError):
                    client.complete([], [])
                send.assert_called_once()
                sent = json.loads(send.call_args.args[0].data)
                self.assertEqual({k: v for k, v in sent.items() if k.startswith("max_")}, {key: 128})

    def test_task_limit_fits_window_even_without_a_model_cap(self):
        client = Client(Model("http://localhost", "small", context_window=128))
        messages = [dict(role="user", content="Name this session")]
        with patch.object(client.opener, "open", return_value=response("demo")) as send:
            client.complete(messages, [], max_tokens=512)
            body = json.loads(send.call_args.args[0].data)
            self.assertEqual(body["max_tokens"], 128 - estimate(messages, []))
            with self.assertRaises(ContextTooLarge):
                client.complete([dict(role="user", content="x" * 512)], [], max_tokens=512)
            send.assert_called_once()

    def test_incomplete_tool_batch_cannot_become_a_final_answer(self):
        for calls, finish in (({}, "stop"), ("", "stop"), ([], "tool_calls"), (None, "tool_calls")):
            reply = response("I will edit the file", calls, finish)
            with self.subTest(calls=calls), patch.object(self.client.opener, "open", return_value=reply):
                with self.assertRaisesRegex(RuntimeError, "tool calls"):
                    self.client.complete([], [])

    def test_discovery_before_selecting_a_model(self):
        tmp = self.enterContext(scratch_workspace())
        config = tmp / "test.toml"
        config.write_text('[model]\nbase_url="http://localhost/v1"\n')
        args = ["doctor", "--config", str(config)]
        for flag in ("--list", "--probe-all"):
            self.assertEqual(load(parse_args(args + [flag]))[0].name, "")
        with self.assertRaisesRegex(ValueError, "model.name"):
            load(parse_args(args))

    @patch.dict(os.environ, {"TEST_MODEL_KEY": "secret"})
    def test_discovery_auth_and_retry(self):
        client = Client(Model("https://example.invalid/api/v1/", "one", "TEST_MODEL_KEY"))
        output = []
        replies = [failure(503), io.BytesIO(b'{"data":[{"id":"secret"}]}')]
        with patch.object(client.opener, "open", side_effect=replies) as send, patch("time.sleep"):
            show_models(client, output=output.append)
        self.assertNotIn("secret", " ".join(output))
        self.assertEqual(send.call_count, 2)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/api/v1/models")
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

    def test_proxy_retries_keep_https_and_original_request(self):
        attempts = []

        def timeout(connection, request, **kwargs):
            attempts.append((connection, request.selector, request.data))
            raise TimeoutError()

        with (patch("urllib.request.getproxies", return_value={"https": "http://proxy.invalid:8080"}),
              patch("urllib.request.proxy_bypass", return_value=False),
              patch("urllib.request.AbstractHTTPHandler.do_open", side_effect=timeout),
              patch("time.sleep")):
            client = Client(Model("https://example.invalid/v1", "test"))
            with self.assertRaisesRegex(RuntimeError, "3 attempt"):
                client.complete([], [])
        self.assertTrue(attempts[0][2])
        self.assertEqual(attempts, [(HTTPSConnection, "/v1/chat/completions", attempts[0][2])] * 3)

    def test_https_proxy_rejection_is_permanent_and_hides_the_reason_phrase(self):
        with (patch("urllib.request.getproxies", return_value={"https": "http://proxy.invalid:8080"}),
              patch("urllib.request.proxy_bypass", return_value=False),
              patch("socket.create_connection") as connect, patch("mundane.client.pause") as pause,
              redirect_stderr(io.StringIO()) as log):
            sock = connect.return_value
            sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 407 private detail\r\n\r\n")
            client = Client(Model("https://example.invalid/v1", "test"))
            with self.assertRaisesRegex(RuntimeError, "HTTP 407.*proxy authentication") as error:
                client.complete([], [])
            connect.assert_called_once()
            self.assertTrue(sock.sendall.call_args.args[0].startswith(b"CONNECT example.invalid:443 "))
            pause.assert_not_called()
            self.assertNotIn("private", str(error.exception) + log.getvalue())

    def test_model_listing_waits_a_minute_on_429_without_retry_after(self):
        replies = [HTTPError("https://example.invalid", 429, "busy", {}, None),
                   io.BytesIO(b'{"data":[]}')]
        with patch.object(self.client.opener, "open", side_effect=replies), patch("time.sleep") as sleep:
            self.assertEqual(self.client.list_models(), [])
        sleep.assert_called_once_with(60)

    def test_bad_catalog_does_not_trigger_probes(self):
        for data in (None, {}, [42], [{}], [{"id": "  "}], [{"id": "one"}, {"id": "bad\x1b"}]):
            reply = io.BytesIO(json.dumps({"data": data}).encode())
            with patch.object(self.client.opener, "open", return_value=reply) as send:
                with self.assertRaisesRegex(RuntimeError, "Models response"):
                    show_models(self.client, probe_all=True)
                send.assert_called_once()

    def test_private_http(self):
        for host in ("192.168.0.12", "172.16.0.1", "10.0.1.2"):
            url = f"http://{host}:11434/v1"
            client = Client(Model(url, "test"))
            self.assertNotIn("Authorization", client.headers)
            with self.assertRaises(ValueError):
                Client(Model(url, "test", "TEST_MODEL_KEY"))
        for host in ("172.32.0.1", "192.168.0.1.example.org", "8.8.8.8"):
            with self.assertRaises(ValueError):
                Client(Model(f"http://{host}/v1", "test"))

    def test_reject_invalid_routes_and_nonprintable_names_at_startup(self):
        for url in ("https://example.invalid:abc", "http://localhost:65536",
                    "http://localhost/v1?", "http://localhost/v1#", "\x01https://example.invalid"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Client(Model(url, "demo"))
        with self.assertRaisesRegex(ValueError, "model.name"):
            load_model({"base_url": "http://localhost", "name": "demo\x1b[2J"}, "model")

    @patch.dict(os.environ, PRIMARY="example-token", SECONDARY="example-token-private")
    def test_trace_omits_hidden_reasoning_and_masks_overlapping_credentials(self):
        trace = io.StringIO()
        translator = Model("https://translator.invalid", "second", "SECONDARY")
        client = Client(Model("https://primary.invalid", "first", "PRIMARY", translator=translator),
                        Diagnostics(trace=trace))
        message = dict(role="assistant", content="example-token-private", reasoning_content="hidden notes")
        reply = io.BytesIO(json.dumps({"choices": [{"message": message}]}).encode())
        with patch.object(client.opener, "open", return_value=reply):
            self.assertEqual(client.complete([], [])["content"], "example-token-private")
        event = json.loads(trace.getvalue().splitlines()[-1])
        self.assertEqual(event["message"], dict(role="assistant", content="[redacted]"))

    def test_doctor_rejects_malformed_call(self):
        probe = call("probe", {"number": 42})
        del probe["id"]
        duplicate = call("probe", {})
        duplicate["function"]["arguments"] = '{"number":41,"number":42}'
        for bad in (probe, dict(probe, id=""), dict(probe, id=42), duplicate):
            with patch.object(self.client, "complete", return_value={"tool_calls": [bad]}):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    doctor(self.client)

    @patch.dict(os.environ, {"TEST_MODEL_KEY": "secret", "EMPTY_KEY": ""})
    def test_auth(self):
        with self.assertRaisesRegex(ValueError, "api_key_env") as raised:
            Client(Model("https://example.invalid", "one", "EMPTY_KEY"))
        self.assertNotIn("EMPTY_KEY", str(raised.exception))
        for url in ("http://localhost", "https://user:secret@example.invalid", "https://a/?key=x"):
            with self.assertRaises(ValueError):
                Client(Model(url, "one", "TEST_MODEL_KEY"))
        client = Client(Model("https://example.invalid/v1", "one", "TEST_MODEL_KEY"))
        with patch.object(client.opener, "open", side_effect=failure(401)) as send:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401.*credential") as raised:
                doctor(client)
            self.assertNotIn("secret", str(raised.exception))
            self.assertEqual(send.call_count, 1)
            request = send.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer secret")
            self.assertNotIn(b"secret", request.data)
            with self.assertRaises(HTTPError):
                client.opener.error("http", request, io.BytesIO(), 302, "redirect",
                                    {"location": "https://elsewhere.invalid"})

    @patch("mundane.client.random.uniform", return_value=0.125)
    @patch("mundane.client.time.sleep")
    def test_dropped_then_busy_then_success(self, sleep, jitter):
        outcomes = [IncompleteRead(b"x", 20), failure(503), response("ok")]
        log = io.StringIO()
        with patch.object(self.client.opener, "open", side_effect=outcomes) as send:
            with redirect_stderr(log):
                self.assertEqual(self.client.complete([], [])["content"], "ok")
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.125, 4])
            self.assertEqual({c.kwargs["timeout"] for c in send.call_args_list}, {10})
            self.assertEqual(len({c.args[0].data for c in send.call_args_list}), 1)
            self.assertNotIn("secret", log.getvalue())

    def test_backoff(self):
        with patch("mundane.client.random.uniform", side_effect=lambda low, high: high):
            self.assertEqual([retry_delay(n) for n in range(5)], [1.25, 2.5, 5, 10, 20])
            self.assertEqual(retry_delay(2, "1"), 5)
            self.assertEqual(retry_delay(2, "12"), 12)
            self.assertEqual(retry_delay(2, "invalid", rate_limited=True), 60)
        with patch.object(self.client.opener, "open", side_effect=HTTPError(
                self.client.url, 503, "busy", {"Retry-After": "3601"}, None)) as send:
            with self.assertRaisesRegex(RuntimeError, "exceeds one hour"):
                self.client.complete([], [])
            send.assert_called_once()

    @patch("mundane.client.time.sleep")
    def test_setup_failures(self, sleep):
        for error, reason, attempts in (
            (TimeoutError(), "connection timed out", 3),
            (ConnectionRefusedError(), "connection refused", 3),
            (socket.gaierror(socket.EAI_AGAIN, "secret"), "temporary DNS", 3),
            (socket.gaierror(socket.EAI_NONAME, "secret"), "DNS lookup failed", 1),
        ):
            with self.subTest(reason=reason), patch("socket.create_connection", side_effect=error) as connect:
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.client.complete([], [])
                self.assertEqual(connect.call_count, attempts)
                self.assertEqual(connect.call_args.args[1], 10)
        client = Client(Model("https://example.invalid/v1", "test"))
        with patch("http.client.HTTPSConnection.connect", side_effect=ssl.SSLCertVerificationError()) as connect:
            with self.assertRaisesRegex(RuntimeError, "certificate"):
                client.complete([], [])
            connect.assert_called_once()

    @patch("mundane.client.time.sleep")
    def test_timeout_exhaustion(self, sleep):
        with patch.object(self.client.opener, "open", side_effect=TimeoutError) as send:
            with self.assertRaisesRegex(RuntimeError, "timed out after 3"):
                self.client.complete([], [])
            self.assertEqual(send.call_count, 3)

    def test_no_retry(self):
        with patch.object(self.client.opener, "open",
                          side_effect=URLError(ssl.SSLCertVerificationError())) as send:
            with self.assertRaisesRegex(RuntimeError, "certificate"):
                self.client.complete([], [])
            self.assertEqual(send.call_count, 1)
        client = Client(Model("http://localhost/v1", "test", retries=0))
        with patch.object(client.opener, "open", side_effect=ConnectionResetError) as send:
            with self.assertRaisesRegex(RuntimeError, "after 1"):
                client.complete([], [])
            self.assertEqual(send.call_count, 1)
