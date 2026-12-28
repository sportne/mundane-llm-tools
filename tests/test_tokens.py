"""Exercise the rolling token budget without waiting for real minutes.

Advance a simulated clock across attempts, endpoints and chat commands.
Check estimated and reported usage so retries remain charged, a history
reset cannot erase usage and a wait ends when enough capacity returns.
"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.utils import formatdate
from unittest.mock import patch
from urllib.error import HTTPError

from mundane.__main__ import main, parse_args
from mundane.client import Client, doctor
from mundane.config import Model, load
from mundane.context import next_message
from mundane.diagnostics import Diagnostics
from mundane.models import show_models
from mundane.snapshots import encode_snapshot
from mundane.tokens import cache_stats, estimate
from scratch import scratch_workspace
from test_client import call, response
from test_context import history


def answer(total, content="ok"):
    payload = json.loads(response(content).read())
    payload["usage"] = {"total_tokens": total}
    return io.BytesIO(json.dumps(payload).encode())


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.delays = []
        self.log = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("time.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("time.sleep", side_effect=self.sleep))

    def sleep(self, delay):
        self.delays.append(delay)
        self.now += delay

    def test_cache_stats(self):
        invalid = {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 51}}
        unknown = [None, {"prompt_tokens": 100}, invalid]
        self.assertIsNone(cache_stats(unknown))
        cold = {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 0}}
        warm = {"input_tokens": 300, "input_tokens_details": {"cached_tokens": 200}}
        self.assertEqual(cache_stats([cold])["hit_rate_pct"], 0)
        self.assertEqual(cache_stats([cold, warm, *unknown]),
                         dict(requests=2, input_tokens=400, cached_tokens=200,
                              uncached_tokens=200, hit_rate_pct=50))

    def test_config(self):
        tmp = self.enterContext(scratch_workspace())
        config = tmp / "test.toml"
        base = '[model]\nbase_url="http://localhost/v1"\nname="test"\n'
        args = ["doctor", "--config", str(config)]
        config.write_text(base + "tokens_per_minute = 40000")
        self.assertEqual(load(parse_args(args))[0].tokens_per_minute, 40000)
        for value in (0, 60000):
            parsed = parse_args(args + ["--tokens-per-minute", str(value)])
            self.assertEqual(load(parsed)[0].tokens_per_minute, value)
        for value in ("true", "-1", "1.5", '"1000"'):
            config.write_text(base + "tokens_per_minute = " + value)
            with self.assertRaises(ValueError):
                load(parse_args(args))
        config.write_text(base + "\n[translator]\nname='b'\nbase_url='http://localhost'\n"
                          "tokens_per_minute = 2000")
        with self.assertRaises(ValueError):
            load(parse_args(args))

    def test_delegated_probe_shares_one_window_across_hosts(self):
        translator = Model("https://second.invalid/v1", "second")
        model = Model("http://localhost/v1", "first", translator=translator, tokens_per_minute=1000)
        trace = io.StringIO()
        client = Client(model, Diagnostics(trace=trace))
        replies = [answer(980, "Please call probe with 42"),
                   response(calls=[call("probe", {"number": 42})])]
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            self.assertIn("passed", doctor(client))
        self.assertEqual([c.args[0].host for c in send.call_args_list], ["localhost", "second.invalid"])
        self.assertEqual(self.delays, [60])
        self.assertIn("Shared token limit", self.log.getvalue())
        events = [json.loads(row) for row in trace.getvalue().splitlines()]
        wait, = [e for e in events if e["event"] == "rate_limit_wait"]
        self.assertEqual(wait["role"], "translator")

    def test_probe_all_shares_budget_and_preserves_selected_model(self):
        client = Client(Model("http://localhost/v1", "original", tokens_per_minute=1000))
        success = json.loads(response(calls=[call("probe", {"number": 42})]).read())
        success["usage"] = {"total_tokens": 980}
        replies = [io.BytesIO(b'{"data":[{"id":"a"},{"id":"b"}]}'),
                   io.BytesIO(json.dumps(success).encode()), io.BytesIO(json.dumps(success).encode())]
        rows = []
        with patch.object(client.opener, "open", side_effect=replies):
            show_models(client, probe_all=True, output=rows.append)
        self.assertEqual(self.delays, [60])
        self.assertEqual(client.model.name, "original")
        self.assertEqual(sum(row.endswith("PASS") for row in rows), 2)

    def test_wait_only_until_enough_usage_expires(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=1000))
        with patch.object(client.opener, "open", side_effect=[answer(400), answer(450), answer(1)]):
            client.complete([], [])
            self.now += 10
            client.complete([], [])
            self.now += 30
            client.complete([], [])
        self.assertEqual(self.delays, [20])
        self.assertEqual(list(client.budget.charges), [(1010, 450), (1060, 1)])

    def test_history_commands_keep_the_rolling_budget(self):
        root = self.enterContext(scratch_workspace())
        config = root / "config.toml"
        config.write_text('[model]\nbase_url="http://localhost/v1"\nname="test"\ntokens_per_minute=10000\n')
        saved = root / ".mundane-llm-tools" / "old-20260401-120000.json"
        saved.parent.mkdir()
        history = [{"role": "user", "content": "Earlier"}, {"role": "assistant", "content": "Saved"}]
        saved.write_bytes(encode_snapshot(history))
        for command, expected in [("/clearctx", []), ("/load " + saved.stem, history)]:
            self.delays.clear()
            with self.subTest(command=command), redirect_stdout(io.StringIO()), \
                    patch("sys.stdin", io.StringIO(f"First\n{command}\nNext\n")), \
                    patch("urllib.request.OpenerDirector.open", side_effect=[answer(9900), answer(10)]) as send:
                code = main(["chat", "--config", str(config), "--workspace", str(root)])
                self.assertEqual(code, 0, self.log.getvalue())
                self.assertEqual(self.delays, [60])
                self.assertEqual(send.call_count, 2)
                self.assertEqual(json.loads(send.call_args.args[0].data)["messages"][1:-1], expected)

    def test_interrupting_a_rate_limit_wait_keeps_outstanding_charges(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=1000))
        with patch.object(client.opener, "open", side_effect=[answer(950), answer(1)]) as send:
            client.complete([], [])
            with patch("time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                client.complete([], [])
            self.assertEqual(send.call_count, 1)
            self.now += 5
            client.complete([], [])
        self.assertEqual(self.delays, [55])

    def test_usage_fallback_and_oversized_prompt(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=200))
        messages = [{"role": "user", "content": "abc"}]
        tools = [{"type": "function", "function": {"name": "test"}}]
        payload = json.loads(response("abc").read())
        split = dict(payload, usage={"prompt_tokens": 10, "completion_tokens": 3})
        with patch.object(client.opener, "open", side_effect=[
            response("abc"), io.BytesIO(json.dumps(split).encode())
        ]) as send:
            client.complete(messages, tools)
            tokens = estimate(messages, tools)
            self.assertEqual(client.budget.charges[-1][1], tokens + estimate(payload["choices"], []))
            self.assertEqual(json.loads(send.call_args.args[0].data)["max_tokens"], 200 - tokens)
            client.complete([], [], max_tokens=8)
            self.assertEqual(client.budget.charges[-1][1], 13)
            self.assertEqual(json.loads(send.call_args.args[0].data)["max_tokens"], 8)
            with self.assertRaisesRegex(ValueError, "tokens per minute"):
                client.complete(messages, [{"schema": "x" * 800}])
            self.assertEqual(send.call_count, 2)
        self.assertEqual(self.delays, [])

    def test_retry_counted_and_wait_uses_elapsed_backoff(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=300))
        messages = [{"role": "user", "content": "x" * 500}]
        with patch.object(client.opener, "open", side_effect=[ConnectionResetError(), answer(220)]):
            client.complete(messages, [])
        self.assertTrue(1 <= self.delays[0] <= 1.25)
        self.assertEqual(len(self.delays), 2)
        self.assertAlmostEqual(sum(self.delays), 60)

    def test_summary_and_next_request_share_budget(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=1850))
        with patch.object(client.opener, "open", side_effect=[
            answer(1800, "summary"), answer(1800, "summary"), answer(100, "final")
        ]) as send:
            result = next_message(client, history(), [])
        self.assertEqual(result["content"], "final")
        self.assertEqual(send.call_count, 3)
        self.assertEqual(self.delays, [60, 60])

    def test_delegated_stop_strings_can_trigger_compaction(self):
        translator = Model("http://localhost", "translator")
        client = Client(Model("http://localhost", "one", translator=translator,
                              tokens_per_minute=1000, compaction_buffer_percent=1))
        messages = history()
        messages[2]["content"] = ""
        messages[2]["content"] = "x" * (3 * (990 - estimate(messages, [])))
        self.assertEqual(estimate(messages, []), 990)
        with patch.object(client.opener, "open", side_effect=lambda *a, **kw: answer(20)) as send:
            next_message(client, messages, [])
        self.assertGreater(send.call_count, 1)
        self.assertIn("stop", json.loads(send.call_args.args[0].data))

    def test_429_retry_after_and_fallback(self):
        for header, expected in [("90", 90), (formatdate(1120, usegmt=True), 120), ("", 60)]:
            client = Client(Model("http://localhost", "one", tokens_per_minute=200))
            error = HTTPError(client.url, 429, "busy", {"Retry-After": header}, None)
            with patch("time.time", return_value=1000), patch.object(
                client.opener, "open", side_effect=[error, answer(20)]
            ):
                client.complete([], [])
            self.assertEqual(self.delays[-1], expected)

    def test_disabled(self):
        client = Client(Model("http://localhost", "one"))
        with patch.object(client.opener, "open", side_effect=[answer(200000), answer(5)]) as send:
            client.complete([], [])
            client.complete([], [])
        self.assertNotIn("max_tokens", json.loads(send.call_args.args[0].data))
        self.assertFalse(self.delays)

    def test_oversized_task_reports_which_setting_to_change(self):
        client = Client(Model("http://localhost", "one", tokens_per_minute=100))
        with patch.object(client.opener, "open") as send:
            with self.assertRaisesRegex(RuntimeError, "tokens_per_minute"):
                next_message(client, [{"role": "system", "content": "rules"},
                                      {"role": "user", "content": "x" * 500}], [])
            send.assert_not_called()
        self.assertEqual(self.delays, [])
