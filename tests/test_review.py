"""Exercise commit reviews and check the schemas exposed to models.

Script replies against a repository with conflicting uncommitted changes.
Inspect the evidence sent to the model and how an incomplete review ends.
The same fixture enables Git tools when checking registrations across
chat, review and the optional services.
"""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import patch

from mundane.__main__ import main
from mundane.chat import prepare_chat
from mundane.diagnostics import Diagnostics
from mundane.history import History
from mundane.tools import tool_map
from mundane.tools.review import ReadFile, review_tools
from mundane.workspace import prepare
from test_client import call, response
from test_git import GitFixture
from test_services import SETTINGS, TOKENS


class ReviewTests(GitFixture):
    def test_schema_for_every_registered_tool(self):
        access = replace(self.access, writable=(self.root,), write_approval="never")
        diagnostics = Diagnostics()
        with patch.dict(os.environ, TOKENS):
            chat = prepare_chat(prepare(access), diagnostics, SETTINGS, History(diagnostics.secrets))
        self.assertIn("edit_file", chat)
        self.assertIn("git_status", chat)
        self.assertIn("search_jira", chat)
        self.assertIn("search_history", chat)
        review = review_tools()
        with self.assertRaisesRegex(ValueError, "Duplicate tool name: git_diff"):
            tool_map([chat["git_diff"], review["git_diff"]])
        for tools in (chat, review):
            for name, tool in tools.items():
                with self.subTest(tool=name):
                    self.assertRegex(name, r"^[a-z][a-z0-9_]*\Z")
                    schema = tool.schema()["function"]
                    self.assertEqual(schema["name"], name)
                    self.assertFalse(schema["parameters"]["additionalProperties"])

    def review(self, responses, root=".", head=None, rounds=10, window=32768):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="http://localhost/v1"\n'
                          f'[access]\nreadable_dirs=["{root}"]\nwritable_dirs=["."]')
        argv = ["review", self.base, head or self.head, "--workspace", str(self.root),
                "--config", str(config), "--max-rounds", str(rounds), "--context-window", str(window)]
        out, err = io.StringIO(), io.StringIO()
        with patch("urllib.request.OpenerDirector.open", side_effect=responses) as send:
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
        self.requests = [json.loads(c.args[0].data) for c in send.call_args_list]
        self.log = err.getvalue()
        self.output = out.getvalue()
        return code

    @patch("mundane.client.time.sleep")
    def test_report(self, sleep):
        report = "head:src/file.txt:1 now returns new, breaking the caller's assertion."
        replies = [
            response(calls=[call("git_diff", {"path": "src/file.txt"})]),
            ConnectionResetError(),
            response(calls=[call("git_read_file", {"revision": "head", "path": "src/caller.py"})]),
            response(calls=[call("write_file", {"path": "src/file.txt", "content": "bad"})]),
            response(report),
        ]
        self.assertEqual(self.review(replies), 0, self.log)
        self.assertEqual(self.output, report + "\n")
        self.assertEqual(self.requests[1], self.requests[2])
        self.assertEqual(self.log.count("Running git_diff"), 1)
        self.assertIn("Retrying", self.log)
        self.assertIn("Review complete", self.log)
        self.assertIn("base guidance", str(self.requests[0]))
        self.assertNotIn("head guidance", str(self.requests[0]))
        self.assertNotIn("uncommitted", str(self.requests))
        for req in self.requests:
            self.assertEqual(req["tools"], self.requests[0]["tools"])
        history = self.requests[-1]["messages"]
        self.assertIn("+new", history[3]["content"])
        self.assertIn("assert read_text", history[5]["content"])
        self.assertIn("unavailable", history[7]["content"])
        self.assertEqual((self.root / "src/file.txt").read_text(), "uncommitted\n")

    def test_empty_review_without_credentials(self):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="https://model.invalid"\n'
                          'api_key_env="TEST_UNUSED_MODEL_KEY"\n[access]\nreadable_dirs=["src"]\n')
        out = io.StringIO()
        with (patch.dict(os.environ, TEST_UNUSED_MODEL_KEY=""), redirect_stdout(out),
              redirect_stderr(io.StringIO()), patch("mundane.__main__.Client") as client):
            code = main(["review", self.base, self.base, "--workspace", str(self.root), "--config", str(config)])
        client.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("restricted to src", out.getvalue())
        self.assertIn("No changes", out.getvalue())

    def test_empty_and_restricted(self):
        self.assertEqual(self.review([], root="src", head=self.base), 0)
        self.assertFalse(self.requests)
        self.assertIn("restricted to src", self.output)
        self.assertIn("No changes", self.output)
        self.assertEqual(self.review([response("Done")], root="src"), 0)
        self.assertNotIn("base guidance", str(self.requests))
        self.assertNotIn("outside.txt", str(self.requests))
        self.assertIn("restricted to src", self.output)

    def test_unusable_guidance_does_not_block_review_of_other_files(self):
        access = replace(self.access, readable=(self.root,))
        for contents, reason in ((b"\0binary", "Binary"), (b"a" * 4_000_001, "exceeds")):
            with self.subTest(reason=reason):
                (self.root / "AGENTS.md").write_bytes(contents)
                self.git("add", "AGENTS.md")
                self.git("commit", "-qm", "invalid guidance")
                workspace = prepare(access, "HEAD", self.base)
                self.assertIn("src/file.txt", workspace.changed)
                self.assertEqual(workspace.guidance, "")
                with self.assertRaisesRegex(ValueError, reason):
                    workspace.context.read("base", "AGENTS.md")

    def test_incomplete(self):
        def diff():
            return response(calls=[call("git_diff", {})])
        self.assertEqual(self.review([diff()], rounds=1), 1)
        self.assertIn("round limit", self.log)
        self.assertEqual(self.output, "")
        self.assertEqual(self.review([diff(), diff(), diff()]), 1)
        self.assertIn("without progress", self.log)
        self.assertIn("Repeated result", self.requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.review([response("partial", finish="length")]), 1)
        self.assertEqual(self.output, "")

    def test_compact_one_review(self):
        replies = [
            response(calls=[call("git_diff", {"path": "src/file.txt"})]),
            response(calls=[call("git_read_file", {"revision": "head", "path": "src/file.txt"}, "two")]),
            response("Notes"), response("Final report"),
        ]
        self.assertEqual(self.review(replies, window=8700), 0, self.log)
        self.assertEqual(self.log.count("Running git_diff"), 1)
        self.assertEqual(self.log.count("Running git_read_file"), 1)
        self.assertNotIn("tools", self.requests[2])
        messages = self.requests[-1]["messages"]
        self.assertIn(self.base, messages[2]["content"])
        self.assertIn(self.head, messages[2]["content"])
        self.assertEqual(messages[-2]["tool_calls"][0]["id"], "two")
        self.assertEqual(messages[-1]["tool_call_id"], "two")


class SchemaTests(unittest.TestCase):
    def test_schema(self):
        reader = ReadFile()
        params = reader.schema()["function"]["parameters"]
        self.assertEqual(params["required"], ["revision", "path"])
        valid = {"revision": "head", "path": "src/file.txt"}
        self.assertEqual(reader.validate(valid).start, 1)
        for invalid in ({}, dict(valid, typo=3), dict(valid, start=True), dict(valid, path=3)):
            with self.assertRaises(ValueError):
                reader.validate(invalid)
