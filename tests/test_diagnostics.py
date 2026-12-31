"""Verify the difference between user output and opt-in diagnostics.

Run chat and review with synthetic credentials. Check timing events, trace
contents and file permissions so enabling debugging preserves clean report
output and does not expose the active trace to workspace tools.
"""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from mundane.__main__ import main
from test_client import call, response
from test_git import GitFixture


class DiagnosticTests(GitFixture):
    def invoke(self, args, responses):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="demo"\nbase_url="https://model.invalid/v1"\n'
                          'api_key_env="DEMO_KEY"\n[access]\nreadable_dirs=["."]\n'
                          'writable_dirs=["src"]')
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"DEMO_KEY": "dummy-test-token"}):
            with patch("urllib.request.OpenerDirector.open", side_effect=responses):
                with redirect_stderr(err), redirect_stdout(out):
                    code = main([*args, "--workspace", str(self.root), "--config", str(config)])
        self.out = out.getvalue()
        self.err = err.getvalue()
        return code

    def test_chat_trace(self):
        target = self.root / "src/session.jsonl"
        payload = json.loads(response("OK").read())
        payload["usage"] = {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 75}}
        read = call("read_file", {"path": "src/file.txt"})
        read["extra_content"] = {"reasoning": "private data"}
        read["function"]["metadata"] = "private data"
        replies = [response(calls=[read,
                                   call("read_file", {"path": "src/session.jsonl"}, "two")]),
                   io.BytesIO(json.dumps(payload).encode())]
        with patch("builtins.input", side_effect=["dummy-test-token\nAuthorization: Bearer test-2", "/exit"]):
            self.assertEqual(self.invoke(["chat", "--verbose", "--trace", str(target)], replies), 0)
        self.assertIn("response demo", self.err)
        self.assertRegex(self.err, r"action chat \(\d+\.\d+s\)")
        self.assertIn("cached 75/100 input tokens (75.0%)", self.err)
        self.assertIn("tool read_file", self.err)
        self.assertIn("source code", self.err)
        text = target.read_text(encoding="utf-8")
        self.assertNotIn("dummy-test-token", text + self.err)
        self.assertNotIn("test-2", text + self.err)
        self.assertNotIn("private data", text)
        rows = [json.loads(line) for line in text.splitlines()]
        self.assertEqual([row["event"] for row in rows],
                         ["request", "response", "tool", "tool", "request", "response"])
        self.assertIn("uncommitted", rows[2]["result"])
        self.assertIn("Directory access denied", rows[3]["result"])
        self.assertNotIn("trace", rows[3]["result"].lower())
        self.assertIn("seconds", rows[1])
        self.assertIsNone(rows[1]["cache"])
        self.assertEqual(rows[-1]["cache"]["uncached_tokens"], 25)
        self.assertEqual(self.out, "OK\n")

    def test_review_trace(self):
        target = self.root / "src/session.jsonl"
        command = ["review", self.base, self.head]
        self.assertEqual(self.invoke(command, [response("Report")]), 0)
        self.assertFalse(target.exists())
        self.assertNotIn("response demo", self.err)
        self.assertNotIn("action review", self.err)
        traced = command + ["--verbose", "--trace", "src/session.jsonl"]
        self.assertEqual(self.invoke(traced, [response("Report")]), 0)
        self.assertEqual(self.out, "Report\n")
        self.assertRegex(self.err, r"action review \(\d+\.\d+s\)")
        before = target.read_bytes()
        self.assertEqual(self.invoke(traced, []), 1)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.invoke(command + ["--trace", "denied"], []), 1)
        self.assertFalse((self.root / "denied").exists())
