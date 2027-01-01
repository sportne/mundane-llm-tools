"""Exercise the published configs from a checkout and from other directories.

Give the CLI a temporary home and project. Redirect the sample endpoints
to loopback and inspect the evidence and permissions behind each reply.
"""

import io
import os
import subprocess
import sys
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import STOCK, example_steps, running_provider
from mundane.__main__ import main
from scratch import scratch_workspace
from test_git import GitFixture
from test_ssh import LOCAL


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def launch(cwd, home, *args, questions=""):
    env = dict(os.environ, PYTHONPATH=str(ROOT), HOME=str(home), USERPROFILE=str(home))
    return subprocess.run([sys.executable, "-B", "-m", "mundane", *args], cwd=cwd,
                          env=env, input=questions, text=True, encoding="utf-8",
                          capture_output=True, timeout=20)


def sample(name, destination, provider):
    text = (EXAMPLES / name / "config.toml").read_text(encoding="utf-8")
    text = text.replace("http://127.0.0.1:11434/v1", provider.url)
    settings = tomllib.loads(text)
    for section in ("model", "translator"):
        if section in settings and settings[section]["base_url"] != provider.url:
            raise ValueError("Example tests require loopback endpoints.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    return settings


class ChatExamples(unittest.TestCase):
    def setUp(self):
        base = self.enterContext(scratch_workspace())
        self.home = base / "home"
        self.project = base / "my-app"
        self.config = self.project / ".mundane/config.toml"
        (self.project / "src").mkdir(parents=True)
        (self.project / "src/stock.py").write_text(STOCK, encoding="utf-8")
        (self.project / "notes.txt").write_text("private notes", encoding="utf-8")

    def test_interactive_chat_and_resume_from_project(self):
        steps = [{"call": "get_file_info", "args": {"path": "src/stock.py"}},
                 {"text": "Stock source"}, {"text": "Stock"}, {"text": "We checked its size."}]
        with running_provider(steps) as provider:
            settings = sample("interactive-chat", self.config, provider)
            self.assertEqual(settings["access"]["writable_dirs"], ["src"])
            self.assertEqual(settings["access"]["write_approval"], "always")
            first = launch(self.project, self.home, "chat", questions="Inspect stock\n/save\n/exit\n")
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("bytes", provider.requests[1]["messages"][-1]["content"])
            second = launch(self.project, self.home, "chat", "--config", ".mundane/config.toml", "--resume",
                            questions="What did we check?\n")
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("Stock source", [m["content"] for m in provider.requests[-1]["messages"]])

    def test_standalone_chat_from_checkout(self):
        steps = [{"call": "read_file", "args": {"path": "src/stock.py"}}, {"echo": True}]
        with running_provider(steps) as provider:
            config = self.project / "chat.toml"
            sample("interactive-chat", config, provider)
            result = launch(ROOT, self.home, "chat", "--config", config, "--workspace", self.project,
                            questions="Read stock\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("return available > requested", result.stdout)

    def test_delegated_read_only_chat(self):
        steps = [{"text": "Read src/stock.py."}, {"call": "read_file", "args": {"path": "src/stock.py"}},
                 {"text": "Read notes.txt."}, {"call": "read_file", "args": {"path": "notes.txt"}},
                 {"text": "ANSWER: Equality fails."}, {"text": "ANSWER"}]
        with running_provider(steps) as provider:
            settings = sample("delegated-chat", self.config, provider)
            self.assertEqual(settings["access"]["readable_dirs"], ["src"])
            self.assertEqual(settings["access"]["writable_dirs"], [])
            result = launch(self.project, self.home, "chat", "--config", ".mundane/config.toml",
                            questions="Why does exact stock fail?\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["model"] for r in provider.requests],
                             [settings["model"]["name"], settings["translator"]["name"]] * 3)
            tools = {t["function"]["name"] for t in provider.requests[1]["tools"]}
            self.assertTrue(tools.isdisjoint({"write_file", "edit_file"}))
            self.assertEqual(provider.requests[1]["messages"][1:],
                             [{"role": "user", "content": "Read src/stock.py."}])
            self.assertIn("return available > requested", provider.requests[2]["messages"][-1]["content"])
            self.assertIn("Directory access denied", provider.requests[4]["messages"][-1]["content"])
            self.assertNotIn("private notes", str(provider.requests))
            self.assertEqual(result.stdout.strip(), "Equality fails.")

    def test_three_distinct_directories(self):
        cwd = self.project.parent / "launch"
        steps = [{"call": "read_file", "args": {"path": path}} for path in ("src/stock.py", "notes.txt")]
        with running_provider([*steps, {"echo": True}]) as provider:
            home = self.home / ".mundane"
            home.mkdir(parents=True)
            # Without the override, the home grant must allow edits even with piped input.
            provider.write_config(home, access='writable_dirs=["../my-app/src"]\nwrite_approval="never"\n')
            sample("project-overrides", cwd / ".mundane/config.toml", provider)
            self.config.parent.mkdir()
            self.config.write_text("invalid TOML", encoding="utf-8")
            result = launch(cwd, self.home, "chat", "--workspace", "../my-app",
                            questions="Read src/stock.py and notes.txt\n")
            self.assertEqual(result.returncode, 0, result.stderr)
            tools = {t["function"]["name"] for t in provider.requests[0]["tools"]}
            self.assertTrue(tools.isdisjoint({"write_file", "edit_file"}))
            self.assertIn("return available > requested", provider.requests[1]["messages"][-1]["content"])
            self.assertIn("Directory access denied", result.stdout)
            self.assertNotIn("private notes", str(provider.requests))


class PortExample(unittest.TestCase):
    def test_plan_then_resume(self):
        root = self.enterContext(scratch_workspace())
        (root / "legacy").mkdir()
        (root / "replacement").mkdir()
        source = root / "legacy/stock.py"
        source.write_text(STOCK, encoding="utf-8")
        target = root / "replacement/Stock.java"
        config = root / "port.toml"
        with running_provider(example_steps("port")) as provider:
            config.write_bytes((EXAMPLES / "port/config.toml").read_bytes())
            args = ("port", "--config", str(config), "--workspace", str(root), "--base-url", provider.url)
            plan = launch(ROOT, root, *args, "--source", "legacy", "--target", "replacement",
                          "--name", "stock", "--dry-run", questions="Port stock to Java\nnone\nsave\n")
            self.assertEqual(plan.returncode, 0, plan.stderr)
            self.assertIn("legacy/stock.py -> replacement/Stock.java", plan.stdout)
            self.assertFalse(target.exists())
            replies = io.StringIO("approve\nguided\nfile\nyes\nyes\n")
            with (patch("sys.stdin", replies), patch("mundane.terminal.discard_pending_input"),
                  redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as log):
                self.assertEqual(main([*args, "--resume", "stock"]), 0, log.getvalue())
            self.assertIn("Apply ", log.getvalue())
            self.assertIn("1/1 components complete. Integration review: complete.", output.getvalue())
            self.assertIn("return available > requested;", target.read_text())
            self.assertEqual(source.read_text(), STOCK)


class ReviewExample(GitFixture):
    def test_ssh_workspace_chat_and_review(self):
        steps = [{"call": "git_status"}, {"text": "Checked"},
                 {"call": "git_diff", "args": {"path": "src/file.txt"}}, {"echo": True}]
        with (running_provider(steps) as provider, redirect_stdout(io.StringIO()) as output,
              redirect_stderr(io.StringIO()), patch("mundane.remote_worker.ssh_command", return_value=LOCAL)):
            config = self.root / "remote.toml"
            settings = sample("ssh-workspace", config, provider)
            self.assertEqual(settings["access"]["writable_dirs"], [])
            flags = ["--worker", "--config", str(config), "--workspace", str(self.root)]
            with patch("sys.stdin", io.StringIO("What changed?\n/exit\n")):
                self.assertEqual(main(["chat", *flags]), 0)
            self.assertIn("src/file.txt", provider.requests[1]["messages"][-1]["content"])
            self.assertEqual(main(["review", self.base, "HEAD", *flags]), 0)
            self.assertIn("+new", output.getvalue())
            self.assertNotIn("uncommitted", output.getvalue())

    def test_review_from_project_and_checkout(self):
        with running_provider(example_steps("review") * 2) as provider:
            config = self.root / ".mundane/config.toml"
            sample("code-review", config, provider)
            sample("code-review", self.root / "review.toml", provider)
            for cwd, flags in [(self.root, ["--config", ".mundane/config.toml"]),
                               (ROOT, ["--workspace", self.root, "--config", self.root / "review.toml"])]:
                with self.subTest(cwd=cwd):
                    result = launch(cwd, self.root / "home", "review", self.base, "HEAD", *flags)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("+new", result.stdout)
                    self.assertNotIn("uncommitted", result.stdout)
                    self.assertIn("Review complete.", result.stderr)
                    names = {t["function"]["name"] for t in provider.requests[-2]["tools"]}
                    self.assertEqual(names, {"git_changed_files", "git_diff", "git_history",
                                             "git_read_file", "git_search"})
