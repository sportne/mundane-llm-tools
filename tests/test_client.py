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
import unittest
from contextlib import redirect_stderr
from http.client import IncompleteRead
from unittest.mock import patch
from urllib.error import URLError
from urllib.error import HTTPError

from mundane.__main__ import parse_args
from mundane.client import Client, doctor, retry_delay
from mundane.config import Model, load, load_model
from mundane.models import show_models
from mundane.network import HTTPSConnection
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


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.client = Client(Model("http://localhost/v1", "test", timeout_seconds=63))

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
        with self.assertRaises(ValueError):
            Client(Model("https://example.invalid", "one", "EMPTY_KEY"))
        for url in ("http://localhost", "https://user:secret@example.invalid", "https://a/?key=x"):
            with self.assertRaises(ValueError):
                Client(Model(url, "one", "TEST_MODEL_KEY"))
        client = Client(Model("https://example.invalid/v1", "one", "TEST_MODEL_KEY"))
        with patch.object(client.opener, "open", side_effect=failure(401)) as send:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401$"):
                doctor(client)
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
