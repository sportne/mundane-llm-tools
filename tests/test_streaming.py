"""Exercise opt-in streams and superseded transfers without a model endpoint."""

import io
import json
import threading
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from mundane import interaction
from mundane.client import Client, ContextTooLarge
from mundane.config import Model, load_model
from mundane.diagnostics import Diagnostics
from mundane.message_times import TimedMessage
from mundane.streaming import Stream
from test_client import call, response


LOCAL = "http://localhost/v1"
QUESTION = [{"role": "user", "content": "Hello"}]


def chunk(finish=None, **delta):
    return dict(choices=[dict(index=0, delta=delta, finish_reason=finish)])


def sse(*events, end=True):
    parts = [b": keepalive\r\n\r\n"]
    for event in events:
        encoded = json.dumps(event, ensure_ascii=False).encode() if isinstance(event, dict) else event
        parts.append(b"data: " + encoded + b"\r\n\r\n")
    if end:
        parts.append(b"data: [DONE]\n\n")
    body = io.BytesIO(b"".join(parts))
    body.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
    return body


def rejected(**error):
    body = io.BytesIO(json.dumps(dict(error=error)).encode())
    return HTTPError(LOCAL, 400, "secret", {}, body)


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller.claim_steer.return_value = False
        self.enterContext(interaction.model_step(SimpleNamespace(controller=self.controller)))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.trace = io.StringIO()
        self.client = Client(Model(LOCAL, "test", stream=True, tokens_per_minute=10000),
                             Diagnostics(trace=self.trace))

    def send(self, *replies, client=None, messages=QUESTION, chat=True):
        client = client or self.client
        with patch.object(client.opener, "open", side_effect=replies) as send:
            try:
                return client.complete(messages, [], chat=chat)
            finally:
                self.bodies = [json.loads(entry.args[0].data) for entry in send.call_args_list]

    def test_config(self):
        settings = dict(base_url=LOCAL, name="test")
        self.assertFalse(load_model(settings, "model").stream)
        for display in ("activity", "live", "detailed"):
            self.assertEqual(load_model(dict(settings, display=display), "model").display, display)
        for invalid in (dict(stream=1), dict(stream="true"), dict(display="reasoning")):
            with self.assertRaises(ValueError):
                load_model(dict(settings, **invalid), "model")
        with self.assertRaises(ValueError):
            load_model(dict(settings, stream=True), "translator")

    def test_scope_excludes_unrelated_calls_images_and_delegation(self):
        delegated = Client(Model(LOCAL, "test", stream=True, translator=Model(LOCAL, "translator")))
        image = TimedMessage(QUESTION[0], 42, images=["data:image/png;base64,example"])
        self.send(response("ok"), chat=False)
        self.assertFalse(self.bodies[0]["stream"])
        self.controller.claim_steer.assert_not_called()
        for client, messages in ((delegated, QUESTION), (delegated.translator, QUESTION), (self.client, [image])):
            self.send(response("ok"), client=client, messages=messages)
            self.assertFalse(self.bodies[0]["stream"])
        with interaction.model_step(None):
            self.send(response("ok"))
            self.assertFalse(self.bodies[0]["stream"])
        self.controller.show_preview.assert_not_called()

    def test_stream_rejects_ambiguous_buffered_payload(self):
        reply = io.BytesIO(b'{"choices":[],"choices":[]}')
        reply.headers = {"Content-Type": "application/json"}
        with self.assertRaisesRegex(RuntimeError, "interrupted model stream"):
            self.send(reply)
        self.assertEqual(len(self.bodies), 1)

    def test_filter_metadata_before_first_choice(self):
        reply = sse(dict(choices=[], prompt_filter_results=[]), chunk("stop", content="Answer"))
        self.assertEqual(self.send(reply)["content"], "Answer")

    def test_text_usage_and_hidden_reasoning(self):
        reply = sse(chunk(role="assistant", reasoning_content="private"), chunk(content="hé"),
                    chunk("stop", content="llo"), dict(choices=[], usage=dict(total_tokens=57)))
        self.assertEqual(self.send(reply), dict(role="assistant", content="héllo"))
        self.assertTrue(self.bodies[0]["stream_options"]["include_usage"])
        self.assertEqual(self.client.budget.charges[0][1], 57)
        self.assertNotIn("private", self.trace.getvalue())

    def test_parallel_calls_and_private_metadata(self):
        first = call("probe", {}, id="one")
        second = call("probe", {}, id="two")
        first["function"]["arguments"] = '{"a":'
        second["function"]["arguments"] = '{"b":'
        first["extra_content"] = {"private": "signature"}
        reply = sse(chunk(tool_calls=[dict(index=0, **first), dict(index=1, **second)]),
                    chunk(tool_calls=[dict(index=1, function=dict(arguments="2}"))]),
                    chunk("tool_calls", tool_calls=[dict(index=0, function=dict(arguments="1}"))]))
        result = self.send(reply)["tool_calls"]
        self.assertEqual([json.loads(c["function"]["arguments"]) for c in result], [{"a": 1}, {"b": 2}])
        self.assertEqual(result[0]["extra_content"], first["extra_content"])
        self.assertNotIn("signature", self.trace.getvalue())

    def test_responses_terminal_event_owns_replay(self):
        final = dict(status="completed", usage={"total_tokens": 61}, output=[
            dict(type="reasoning", encrypted_content="opaque"),
            dict(type="function_call", call_id="two", name="probe", arguments="{}")])
        local = Client(Model(LOCAL, "test", api="responses", stream=True, display="detailed"))
        direct = Client(Model("https://api.openai.com/v1", "test", api="responses", stream=True,
                              display="detailed", reasoning_effort="low"))
        for client in (local, direct):
            reply = sse(dict(type="response.reasoning_summary_text.delta", delta="provider-specific"),
                        dict(type="response.completed", response=final), end=False)
            result = self.send(reply, client=client)
            self.assertEqual(result["tool_calls"].replay[0], final["output"][0])
            self.assertFalse(self.bodies[0]["store"])
        self.assertEqual(self.bodies[0]["reasoning"], {"effort": "low", "summary": "auto"})
        self.send(sse(dict(type="response.completed", response=final)), client=local)
        self.assertNotIn("reasoning", self.bodies[0])

    def test_responses_validate_all_calls_and_keep_commentary_out_of_answer(self):
        client = Client(Model(LOCAL, "test", api="responses", stream=True))
        comment = dict(type="message", role="assistant", phase="commentary",
                       content=[dict(type="output_text", text="Checking")])
        answer = dict(type="message", role="assistant", phase="final_answer",
                      content=[dict(type="output_text", text="Done")])
        tool = dict(type="function_call", call_id="one", name="probe", arguments="{}")

        def complete(*output):
            final = dict(status="completed", output=output)
            return self.send(sse(dict(type="response.completed", response=final)), client=client)

        self.assertEqual(complete(comment, answer)["content"], "Done")
        self.assertEqual(complete(comment, tool)["tool_calls"].replay[0]["phase"], "commentary")
        with self.assertRaisesRegex(RuntimeError, "Malformed tool call"):
            complete(tool, dict(tool, call_id=None))
        with self.assertRaises(RuntimeError):
            complete(comment)

    def test_json_and_explicit_unsupported_fallback(self):
        data = response("buffered")
        data.headers = {"Content-Type": "application/json"}
        self.assertEqual(self.send(data)["content"], "buffered")
        self.assertEqual(len(self.bodies), 1)
        error = rejected(code="unsupported_parameter", param="stream_options")
        self.assertEqual(self.send(error, response("ok"))["content"], "ok")
        self.assertEqual([b["stream"] for b in self.bodies], [True, False])
        self.assertNotIn("stream_options", self.bodies[-1])
        self.assertEqual(len(self.client.budget.charges), 3)
        with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
            self.send(rejected(message="private details about stream"))
        with self.assertRaises(ContextTooLarge):
            self.send(rejected(code="context_length_exceeded", param="stream"))
        with self.assertRaisesRegex(RuntimeError, "1 attempt"):
            self.send(rejected(message="Streaming is not supported."), TimeoutError())

    def test_oversized_buffered_replies_never_replay(self):
        data = response("buffered")
        data.headers = {"Content-Type": "application/json"}
        with patch("mundane.streaming.MAX_BYTES", len(data.getvalue()) - 1):
            with self.assertRaises(RuntimeError):
                self.send(data)
            self.assertEqual(len(self.bodies), 1)
            with self.assertRaisesRegex(RuntimeError, "Model response exceeds 32 MiB"):
                self.send(rejected(message="Streaming is not supported."), response("buffered"))
            self.assertEqual([body["stream"] for body in self.bodies], [True, False])

    def test_no_replay_or_raw_errors_after_stream_started(self):
        call_part = dict(index=0, **call("probe", {}))
        for reply in (
                sse(chunk("stop", content="partial"), end=False), sse(chunk(content="incomplete")),
                sse(chunk("length", content="truncated")), sse(b"\xffprivate"), sse(b"{private"),
                sse({"error": "private"}), sse(chunk("tool_calls", tool_calls=[dict(call_part, index=1)])),
                sse(chunk(tool_calls=[call_part]), chunk("tool_calls", tool_calls=[dict(index=0, id="other")])),
                sse(chunk("tool_calls", tool_calls=[call_part, dict(index=1, type="function")]))):
            with self.assertRaisesRegex(RuntimeError, "stream = false"):
                self.send(reply)
            self.assertEqual(len(self.bodies), 1)
        self.assertNotIn("private", self.trace.getvalue())

    def test_read_timeout_is_not_retried(self):
        reply = sse()
        reply.readline = Mock(side_effect=TimeoutError("private"))
        with self.assertRaisesRegex(RuntimeError, "interrupted model stream"):
            self.send(reply)
        self.assertEqual(len(self.bodies), 1)
        self.assertNotIn("private", self.trace.getvalue())

    def test_unrelated_retry_waits_preserve_mandatory_backoff(self):
        with patch("mundane.client.pause") as pause:
            error = HTTPError(LOCAL, 429, "secret", {"Retry-After": "8"}, None)
            self.send(error, sse(chunk("stop", content="ok")))
            pause.assert_called_once_with(8)
        with patch("mundane.client.pause") as pause:
            self.controller.claim_steer.side_effect = [False, False, True]
            with self.assertRaises(interaction.Superseded):
                self.send(TimeoutError())
            self.assertEqual(len(self.bodies), 1)
            pause.assert_not_called()

    def test_real_owner_poll_updates_preview_then_clears_it(self):
        release = threading.Event()
        owner = threading.current_thread()
        seen = []

        def preview(text, kind):
            self.assertIs(threading.current_thread(), owner)
            seen.append((text, kind))
            release.set()

        self.controller.show_preview.side_effect = preview
        reply = sse(chunk(content="Hello "), chunk("stop", content="World"))
        read = reply.readline

        def delayed(size):
            line = read(size)
            if b"World" in line:
                release.wait(3)
            return line

        reply.readline = delayed
        self.assertEqual(self.send(reply)["content"], "Hello World")
        self.assertEqual(seen, [("Hello ", "draft"), ("", "draft")])

    def test_detailed_ignores_local_summaries_and_hidden_reasoning(self):
        chunks = [dict(type="response.output_item.added", item=dict(type="reasoning")),
                  dict(type="response.reasoning_text.delta", delta="private raw "),
                  dict(type="response.reasoning_summary_text.delta", delta="provider summary "),
                  dict(type="response.completed", response=dict(status="completed", output=[]))]
        for permit, expected in ((False, ("", "thinking")), (True, ("provider summary ", "summary"))):
            stream = Stream(True, "detailed", permit, [])
            stream.read(sse(*chunks))
            stream.publish()
            self.controller.show_preview.assert_called_with(*expected)
        self.controller.show_preview.reset_mock()
        for mode, text in (("activity", "plain draft "), ("live", "<think>private ")):
            stream = Stream(False, mode, False, [])
            stream.read(sse(chunk("stop", content=text)))
            stream.publish()
            self.controller.show_preview.assert_not_called()

    def test_owner_publishes_only_safe_public_text(self):
        seen = []
        self.controller.show_preview.side_effect = lambda text, kind: seen.append((text, kind))
        stream = Stream(False, "live", False, ["secret"])
        stream.update("visible sec")
        stream.publish()
        stream.update("ret continued\nAuthorization: Bearer hidden \x1b[31m ")
        stream.publish()
        stream.hide()
        stream.publish()
        self.assertEqual(seen[0], ("visible", "draft"))
        self.assertNotIn("secret", str(seen))
        self.assertNotIn("hidden", str(seen))
        self.assertIn("[redacted]", seen[1][0])
        self.assertEqual(seen[-1], ("", "draft"))

    def test_controls_and_reasoning_do_not_split_preview_redaction(self):
        stream = Stream(False, "live", False, ["sample-secret"])
        raw = "sample-\x1bsecret visible\nAuthoriz\x00ation: Bearer token\n"
        for char in raw:
            stream.update(char)
            stream.update("", "thinking")
            stream.publish()
        for entry in self.controller.show_preview.call_args_list:
            self.assertNotRegex(entry.args[0], "sample-|secret|Bearer|token")
        self.assertIn("visible", entry.args[0])

    def test_superseded_transfer_cancels_socket_without_late_updates(self):
        ready = threading.Event()
        release = threading.Event()
        done = threading.Event()
        sock = Mock()
        sock.shutdown.side_effect = lambda how: release.set()
        sock.close.side_effect = done.set

        def delayed(request, timeout):
            request.transfer.cancel_socket = sock
            request.transfer.may_have_sent = True
            ready.set()
            release.wait(3)
            return sse(chunk("stop", content="stale answer"))

        self.controller.claim_steer.side_effect = ready.is_set
        with patch.object(self.client.opener, "open", delayed), self.assertRaises(interaction.Superseded):
            self.client.complete(QUESTION, [], chat=True)
        self.assertTrue(done.wait(3))
        sock.shutdown.assert_called_once()
        self.assertEqual(len(self.client.budget.charges), 1)
        self.assertNotIn("stale", self.trace.getvalue() + str(self.controller.mock_calls))

    def test_unsent_supersession_releases_budget(self):
        self.controller.claim_steer.side_effect = [False, True]
        with self.assertRaises(interaction.Superseded):
            self.send()
        self.assertFalse(self.client.budget.charges)
        self.assertFalse(self.bodies)
