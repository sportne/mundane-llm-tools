"""Exercise HTTP transfers over real loopback sockets.

Local handlers stall, disconnect, redirect or send incomplete responses.
These tests observe socket behavior that a mocked opener cannot show,
including whether cancellation reaches the peer and a retry sends data.
"""

import _thread
import gc
import io
import sys
import threading
import unittest
import weakref
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import BaseRequestHandler
from unittest.mock import Mock, patch
from urllib.request import Request

from mundane.client import Client, send
from mundane.config import Model
from mundane.interaction import Superseded
from mundane.network import Transfer
from test_client import response


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.requests.append(self.rfile.read(int(self.headers["Content-Length"])))
        action = self.server.actions.pop(0)
        if action == "drop":
            return
        if action == "slow headers":
            self.server.wait.wait(0.3)
        if isinstance(action, int):
            self.send_response(action)
            if action == 429:
                self.send_header("Retry-After", "7")
            if action in (302, 307):
                self.send_header("Location", self.server.redirect)
            self.end_headers()
            return

        data = b"invalid JSON" if action == "malformed" else response("ok").read()
        self.send_response(200)
        length = len(data) + 1 if action == "wrong length" else len(data)
        if action == "oversized":
            length = 32 * 1024 * 1024 + 1
        self.send_header("Content-Length", str(length))
        try:
            self.end_headers()
            self.wfile.write(data[:5])
            if action == "cancel body":
                _thread.interrupt_main()
                self.connection.settimeout(3)
                try:
                    if not self.connection.recv(1):
                        self.server.wait.set()
                except ConnectionError:
                    self.server.wait.set()
                return
            if action == "truncated":
                return
            if action == "slow body":
                self.server.wait.wait(0.3)
            self.wfile.write(data[5:])
        except ConnectionError:
            pass  # The client can time out while waiting for headers or body.


class StalledSetup(BaseRequestHandler):
    """Read the TLS ClientHello or proxy CONNECT and wait for shutdown."""

    def handle(self):
        self.request.settimeout(3)
        self.server.requests.append(self.request.recv(4096))
        _thread.interrupt_main()
        try:
            while self.request.recv(4096):
                pass
        except ConnectionError:
            pass
        self.server.wait.set()


@unittest.skipUnless(sys.implementation.name == "cpython", "Requires reference counting")
class TransferTests(unittest.TestCase):
    def setUp(self):
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        self.request = Request("http://localhost", data=b"payload")
        self.reference = weakref.ref(self.request)

    def test_failed_transfer_releases_request_without_cyclic_collection(self):
        def fail(request):
            raise OSError("disconnected")

        # assertRaises clears traceback frames, which would mask a cycle.
        try:
            Transfer().run(fail, self.request)
        except OSError:
            pass
        else:
            self.fail("Expected transfer failure")
        del self.request
        self.assertIsNone(self.reference())

    def test_worker_failure_after_cancellation_releases_request(self):
        unhandled = self.enterContext(patch("threading.excepthook"))
        resume = threading.Event()
        worker = None

        def fail(request):
            nonlocal worker
            worker = threading.current_thread()
            resume.wait(3)
            raise OSError("disconnected")

        def cancel():
            if worker is not None:
                raise Superseded

        with self.assertRaises(Superseded):
            Transfer().run(fail, self.request, poll=cancel)
        del self.request
        resume.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        unhandled.assert_not_called()
        self.assertIsNone(self.reference())


class NetworkTests(unittest.TestCase):
    def start_server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.actions = []
        server.requests = []
        server.wait = threading.Event()
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.wait.set)
        return server

    def setUp(self):
        self.server = self.start_server(Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.log = self.enterContext(redirect_stderr(io.StringIO()))
        self.sleep = self.enterContext(patch("mundane.client.time.sleep"))

    def test_redirect_never_contacts_second_origin(self):
        class Destination(BaseRequestHandler):
            def handle(self):
                # Detect any forwarded request, even a POST rewritten to GET.
                self.server.requests.append(self.request.recv(4096))

        destination = self.start_server(Destination)
        self.server.redirect = f"http://127.0.0.1:{destination.server_port}/other"
        client = Client(Model(self.url, "test"))
        self.server.actions = [302, 307]
        for status in (302, 307):
            with self.subTest(status=status):
                request = Request(self.url, data=b"private content", headers={"Authorization": "Bearer dummy"})
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                    send(client.opener, request, 2, 1, client.diagnostics, "test", "service")
                self.assertEqual(destination.requests, [])
        self.assertEqual(self.server.requests, [b"private content"] * 2)
        self.sleep.assert_not_called()

    def test_slow_responses_can_outlast_connection_timeout(self):
        client = Client(Model(self.url, "test", connect_timeout_seconds=0.1, timeout_seconds=2))
        self.server.actions = ["slow headers", "slow body"]
        for _ in range(2):
            self.assertEqual(client.complete([], [])["content"], "ok")
        self.sleep.assert_not_called()

    def test_cancel_during_connect_never_sends_a_request(self):
        client = Client(Model(self.url, "test", tokens_per_minute=250))
        self.server.actions = ["ok", "ok"]
        client.complete([], [])
        earlier = list(client.budget.charges)
        messages = [{"role": "user", "content": "x" * 360}]
        self.sleep.side_effect = AssertionError("Unexpected budget or retry wait")
        connected = threading.Event()
        closed = threading.Event()
        sock = Mock()
        sock.close.side_effect = closed.set

        def delayed_connect(*args, **kwargs):
            _thread.interrupt_main()
            connected.wait(3)
            return sock

        with patch("socket.create_connection", side_effect=delayed_connect):
            with self.assertRaises(KeyboardInterrupt):
                client.complete(messages, [])
            connected.set()
            self.assertTrue(closed.wait(1))
        sock.sendall.assert_not_called()
        self.assertEqual(list(client.budget.charges), earlier)
        self.assertEqual(client.complete(messages, [])["content"], "ok")
        self.sleep.assert_not_called()

    def test_cancel_during_tls_handshake_disconnects_without_charge(self):
        self.server.RequestHandlerClass = StalledSetup
        client = Client(Model(self.url.replace("http:", "https:"), "test", tokens_per_minute=250))
        with self.assertRaises(KeyboardInterrupt):
            client.complete([], [])
        self.assertTrue(self.server.wait.wait(1))
        self.assertTrue(self.server.requests[0].startswith(b"\x16"))
        self.assertFalse(client.budget.charges)
        self.sleep.assert_not_called()

    def test_cancel_during_proxy_connect_disconnects(self):
        self.server.RequestHandlerClass = StalledSetup
        client = Client(Model(self.url, "test"))
        request = Request("https://example.invalid/")
        request.set_proxy(f"127.0.0.1:{self.server.server_port}", "http")
        with self.assertRaises(KeyboardInterrupt):
            send(client.opener, request, 10, 1, client.diagnostics, "test", "service")
        self.assertTrue(self.server.wait.wait(1))
        self.assertTrue(self.server.requests[0].startswith(b"CONNECT "))
        self.sleep.assert_not_called()

    def test_cancel_during_body_disconnects_without_retry(self):
        client = Client(Model(self.url, "test", tokens_per_minute=250))
        self.server.actions = ["cancel body", "ok"]
        with self.assertRaises(KeyboardInterrupt):
            client.complete([], [])
        self.assertTrue(self.server.wait.wait(1))
        self.assertEqual(self.server.actions, ["ok"])
        self.assertEqual(len(client.budget.charges), 1)
        self.sleep.assert_not_called()
        self.assertEqual(client.complete([], [])["content"], "ok")

    def test_header_and_body_timeouts_retry(self):
        client = Client(Model(self.url, "test", timeout_seconds=0.1))
        self.server.actions = ["slow headers", "slow body", "ok"]
        self.assertEqual(client.complete([], [])["content"], "ok")
        self.assertEqual(self.log.getvalue().count("response timed out"), 2)
        self.assertEqual(len(self.server.requests), 3)
        self.assertEqual(len(set(self.server.requests)), 1)

    def test_oversized_model_response_stops_before_retrying_a_short_body(self):
        client = Client(Model(self.url, "test", retries=1))
        self.server.actions = ["oversized", "ok"]
        with self.assertRaisesRegex(RuntimeError, "Model response exceeds 32 MiB"):
            client.complete([], [])
        self.assertEqual(self.server.actions, ["ok"])
        self.sleep.assert_not_called()

    def test_interrupted_or_invalid_responses_retry(self):
        client = Client(Model(self.url, "test", retries=1))
        for action in ("drop", "truncated", "wrong length", "malformed"):
            with self.subTest(action=action):
                self.server.actions = [action, "ok"]
                self.assertEqual(client.complete([], [])["content"], "ok")
                self.assertEqual(self.server.actions, [])
        self.assertEqual(self.sleep.call_count, 4)
        self.assertIn("invalid JSON", self.log.getvalue())
        self.assertIn("incomplete response", self.log.getvalue())

    def test_service_rejects_partial_download(self):
        client = Client(Model(self.url, "test"))
        self.server.actions = ["truncated", "ok"]
        result = send(client.opener, Request(self.url, data=b""), 10, 1, client.diagnostics,
                      "test", "service", raw=True)
        self.assertEqual(result, response("ok").read())
        self.sleep.assert_called_once()

    def test_outage_and_rate_limit(self):
        client = Client(Model(self.url, "test"))
        self.server.actions = [503, 429, "ok", 401]
        self.assertEqual(client.complete([], [])["content"], "ok")
        self.assertEqual(self.sleep.call_count, 2)
        self.sleep.assert_called_with(7)
        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            client.complete([], [])
        self.assertEqual(len(self.server.requests), 4)
