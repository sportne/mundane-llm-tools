"""Exercise working-tree chat with scripted model calls.

Use a Git fixture for ignored paths, tool restrictions and follow-up
questions, and a plain directory for discovery without Git. Inspect
subprocess calls and files to check what the tools actually did.
"""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import main
from mundane.access import Access
from mundane.tools.filesystem import chat_tools
from scratch import scratch_workspace
from test_client import call, response
from test_git import GitFixture


class ChatTests(GitFixture):
    def test_model_cannot_add_options_or_select_programs(self):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="http://localhost/v1"\n'
                          '[access]\nreadable_dirs=["."]\nwritable_dirs=["."]\nwrite_approval="disabled"')
        calls = [call("git_status", {"options": ["--other"]}),
                 call("git_diff", {"staged": "--other"}, "two"),
                 call("git_diff", {"executable": "other"}, "three"),
                 call("run", {"command": "other"}, "four"),
                 call("write_file", {"path": "new", "content": "test"}, "five")]
        replies = [response(calls=calls), response("Rejected")]
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send, \
                patch("sys.stdin", io.StringIO("check\n/exit\n")), patch("subprocess.run") as launch, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(["chat", "--workspace", str(self.root), "--config", str(config),
                         "--trace", "trace.jsonl"])
        self.assertEqual(code, 0)
        launch.assert_not_called()
        results = json.loads(send.call_args.args[0].data)["messages"][-len(calls):]
        for result in results:
            self.assertTrue(result["content"].startswith("Tool error:"))
        self.assertFalse((self.root / "new").exists())
        self.assertTrue((self.root / "trace.jsonl").is_file())

    def test_follow_up(self):
        (self.root / "AGENTS.md").write_text("Use the working copy")
        (self.root / ".gitignore").write_text("ignored*\n")
        (self.root / "ignored.txt").write_text("uncommitted secret")
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="http://localhost/v1"\n'
                          '[access]\nreadable_dirs=["."]')
        replies = [response(calls=[call("search_text", {"query": "uncommitted"})]),
                   response("Found the match"), response("Line 1")]
        out = io.StringIO()
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            with patch("builtins.input", side_effect=["find", "what line?", "/exit"]):
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = main(["chat", "--workspace", str(self.root), "--config", str(config)])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "Found the match\nLine 1\n")
        messages = json.loads(send.call_args.args[0].data)["messages"]
        self.assertIn("Use the working copy", messages[0]["content"])
        self.assertIn("src/file.txt:1: uncommitted", messages[3]["content"])
        self.assertNotIn("ignored.txt", str(messages))
        search = chat_tools(self.access)["search_text"]
        result = search.execute(self.access, search.validate({"query": "uncommitted", "context": 1}))
        self.assertNotIn("ignored.txt", result)
        self.assertIn("src/file.txt\n> 1: uncommitted", result)
        self.assertEqual(messages[-2]["content"], "Found the match")

    def test_tools(self):
        access = self.access
        tools = chat_tools(access)

        def run(name, **args):
            tool = tools[name]
            return tool.execute(access, tool.validate(args))

        self.assertIn("caller.py", run("list_directory", path="src"))
        (self.root / "src/empty").mkdir()
        (self.root / "src/.gitignore").write_text("generated/\n")
        (self.root / "src/generated").mkdir()
        listing = run("list_directory", path="src")
        self.assertIn("empty/", listing)
        self.assertNotIn("generated", listing)
        self.assertNotIn("AGENTS", run("find_files", pattern="*"))
        self.assertIn("bytes", run("get_file_info", path="src/file.txt"))
        self.assertIn("src/file.txt", run("git_status"))
        self.assertIn("repeat with start=", run("git_diff"))
        self.assertIn("+uncommitted", run("git_diff", start=1500))
        self.assertNotIn("+uncommitted", run("git_diff", staged=True))
        with self.assertRaises(PermissionError):
            run("read_file", path="AGENTS.md")
        (self.root / "src/file.txt").write_text("a\n" * 6000)
        self.assertIn("repeat with start=", run("read_file", path="src/file.txt"))
        self.assertIn("6000: a", run("read_file", path="src/file.txt", start=6000))
        self.assertEqual(run("read_file", path="src/file.txt", start=2, end=2).splitlines()[-1], "2: a")


class DiscoveryTests(unittest.TestCase):
    def test_overlapping_grants_visit_each_file_once(self):
        with scratch_workspace() as root:
            folder = root / "src/lib"
            folder.mkdir(parents=True)
            (folder / "item.txt").write_text("visible")
            access = Access(root, (folder, root / "src", folder), (), root / "config")
            find = chat_tools(access)["find_files"]
            self.assertEqual(find.execute(access, find.validate({"pattern": "*.txt"})), "src/lib/item.txt")

    def test_nested_grant_when_parent_cannot_be_listed(self):
        with scratch_workspace() as root:
            folder = root / "src/lib"
            folder.mkdir(parents=True)
            (folder / "item.txt").write_text("visible")
            (root / "other.txt").write_text("outside src")
            scandir = os.scandir

            def restricted(path):
                if Path(path) == folder.parent:
                    raise PermissionError("Cannot list parent")
                return scandir(path)

            with patch("os.scandir", restricted):
                for parent in (root, folder.parent):
                    access = Access(root, (parent, folder), (), root / "config")
                    find = chat_tools(access)["find_files"]
                    for path in (".", "src"):
                        with self.subTest(parent=parent, path=path):
                            args = find.validate({"pattern": "*.txt", "path": path})
                            expected = ["src/lib/item.txt"]
                            if parent == root and path == ".":
                                expected.append("other.txt")
                            self.assertCountEqual(find.execute(access, args).splitlines(), expected)

    def test_non_git_discovery(self):
        with scratch_workspace() as root:
            (root / "read").mkdir()
            (root / "read/allowed.txt").write_text("visible")
            (root / "outside.txt").write_text("forbidden")
            access = Access(root, (root / "read",), (), root / "config")
            tools = chat_tools(access)
            self.assertNotIn("git_diff", tools)
            self.assertNotIn("write_file", tools)
            find = tools["find_files"]
            self.assertEqual(find.execute(access, find.validate({"pattern": "*.txt"})),
                             "read/allowed.txt")
