"""Exercise the shell tool through a real packaged worker and the terminal."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from mundane.agent import run_turn, system_message
from mundane.agent_runner import readers
from mundane.client import Client
from mundane.config import Model, WorkerSettings
from mundane.remote_worker import Worker
from mundane.tools.execution import RunCommand
from mundane.worker_transport import LAUNCHER
from mundane.workspace import WorkspaceError
from scratch import scratch_workspace


# Execute the fixed Python launcher on this machine without a container runtime.
LAUNCH = (sys.executable, "-I", "-u", "-c", "import sys; exec(sys.argv[-1])")


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.error = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))

    def worker(self, approval="never"):
        settings = WorkerSettings("command:test", "python", str(self.root),
                                  {"readable_dirs": ["."], "write_approval": "disabled"},
                                  self.root.parent / "config.toml", 0, command=LAUNCH, host_workspace=self.root,
                                  execution=dict(approval=approval, timeout_seconds=1, output_limit=60))
        worker = Worker(settings, Model("http://localhost", "test"), None, None, chat=True)
        self.addCleanup(worker.close)
        return worker.start()

    def test_ssh_execution_requires_chat_and_explicit_permission(self):
        with patch("mundane.remote_worker.ssh_command", return_value=[sys.executable, "-I", "-u", "-c", LAUNCHER]):
            enabled = dict(approval="never", timeout_seconds=5, output_limit=100)
            for chat, policy in [(True, {}), (False, enabled), (True, enabled)]:
                settings = WorkerSettings("example-host", "python", str(self.root), {},
                                          self.root.parent / "config.toml", 0, execution=policy)
                worker = Worker(settings, Model("http://localhost"), None, None, chat=chat)
                self.addCleanup(worker.close)
                tools = worker.start().tools
                if chat and policy:
                    tool = tools["run_command"]
                    response = tool.execute(None, tool.validate({"command": "echo ready"}))
                    self.assertEqual(json.loads(response)["output"].strip(), "ready")
                else:
                    self.assertNotIn("run_command", tools)
                worker.close()

    def test_command_runs_outside_file_grants_but_is_never_an_agent_reader(self):
        workspace = self.worker()
        self.assertNotIn("write_file", workspace.tools)
        self.assertNotIn("run_command", readers(workspace, workspace.tools))
        tool = workspace.tools["run_command"]
        folder = self.root / "space here"
        folder.mkdir()
        command = 'echo testing > "with spaces.txt" && echo done'
        args = tool.validate(dict(directory=folder.name, command=command))
        reply = json.loads(tool.execute(None, args))
        self.assertEqual(reply["returncode"], 0, reply)
        self.assertEqual(reply["output"].strip(), "done")
        self.assertEqual((folder / "with spaces.txt").read_text().strip(), "testing")
        failure = "echo " + "x" * 100 + (" && exit /b 7" if os.name == "nt" else " && exit 7")
        reply = json.loads(tool.execute(None, tool.validate(dict(command=failure))))
        self.assertEqual(reply["returncode"], 7)
        self.assertTrue(reply["truncated"])
        self.assertIn("[output omitted]", reply["output"])
        self.assertLessEqual(len(reply["output"]), 60)

    def test_timeout_disconnects_and_does_not_retry(self):
        workspace = self.worker()
        tool = workspace.tools["run_command"]
        command = f'echo once >> receipt && "{sys.executable}" -I -c "import time; time.sleep(8)"'
        with self.assertRaisesRegex(WorkspaceError, "timed out"):
            tool.execute(None, tool.validate(dict(command=command)))
        self.assertIsNone(workspace.remote.channel)
        self.assertEqual((self.root / "receipt").read_text().strip(), "once")

    def test_directory_uses_worker_platform(self):
        args = dict(command="pwd", directory="lib/aux")
        self.assertEqual(RunCommand(windows=False).validate(args).directory, "lib/aux")
        with self.assertRaises(PermissionError):
            RunCommand(windows=True).validate(args)

    def test_redirection_and_invalid_arguments(self):
        with patch("sys.stdin", io.StringIO()):
            self.assertNotIn("run_command", self.worker("always").tools)
        for bad in ({"command": " "}, {"command": "echo\x1b[2J"}, {"command": "x", "directory": ".."},
                    {"command": "x", "timeout_seconds": 1}):
            with self.subTest(bad=bad), self.assertRaises((ValueError, PermissionError)):
                RunCommand().validate(bad)

    def ask(self, provider, tool, delegated=False):
        translator = Model(provider.url, "translator") if delegated else None
        client = Client(Model(provider.url, "test", translator=translator))
        client.diagnostics.add_secret("known-value")
        tools = {tool.name: tool}
        messages = [system_message(client.model, "Test", tools), {"role": "user", "content": "Check"}]
        run_turn(client, messages, tools, None, base_prompt="Test")

    def test_command_output_masked_before_native_and_delegated_feedback(self):
        tool = self.worker().tools["run_command"]
        (self.root / "sample.log").write_text("known-value\nAuthorization: Bearer example\ndone\n")
        command = "type sample.log" if os.name == "nt" else "cat sample.log"
        call = dict(call="run_command", args=dict(command=command))
        for delegated in (False, True):
            steps = ([{"text": "Read log"}, call, {"text": "ANSWER: Done"}, {"text": "ANSWER"}]
                     if delegated else [call, {"text": "Done"}])
            with self.subTest(delegated=delegated), running_provider(steps) as provider:
                self.ask(provider, tool, delegated)
                feedback = provider.requests[2 if delegated else 1]["messages"][-1]["content"]
                outcome = json.loads(feedback.removeprefix("Tool result for run_command:\n"))
                self.assertEqual(outcome["output"].splitlines(), ["[redacted]", "[redacted]", "done"])
                self.assertIn("seconds", outcome)
        self.assertNotIn("sample.log", self.error.getvalue())
        self.assertIn("Requested run_command", self.error.getvalue())

    def test_command_errors_masked_in_feedback_and_receipt(self):
        tool = RunCommand()
        call = dict(call="run_command", args=dict(command="echo example"))
        error = ValueError("known-value\nX-Api-Key: dummy")
        with running_provider([call, {"text": "Done"}]) as provider, patch.object(tool, "execute", side_effect=error):
            self.ask(provider, tool)
            feedback = provider.requests[-1]["messages"][-1]["content"]
            self.assertEqual(feedback, "Tool error: [redacted]\n[redacted]")
        self.assertIn("Command failed. [redacted]\n[redacted]", self.error.getvalue())

    def test_repeats_ignore_timing_but_compare_output_and_exit_code(self):
        tool = RunCommand()
        call = dict(call="run_command", args=dict(command="check"))
        results = [json.dumps(dict(status="failed", returncode=code, truncated=False, output=text, seconds=i))
                   for i, (text, code) in enumerate([("a", 1), ("b", 1), ("b", 2), ("b", 2), ("b", 2)])]
        with running_provider([call] * 5) as provider, patch.object(tool, "execute", side_effect=results):
            with self.assertRaisesRegex(RuntimeError, "three identical tool calls"):
                self.ask(provider, tool)
            replies = [m["content"] for m in provider.requests[-1]["messages"] if m["role"] == "tool"]
            self.assertEqual([json.loads(r.splitlines()[0])["seconds"] for r in replies], [0, 1, 2, 3])
            self.assertEqual([i for i, r in enumerate(replies) if "Repeated result" in r], [3])

    def test_terminal_confirmation_native_and_delegated(self):
        call = dict(call="run_command", args=dict(command="echo approved > decision"))
        settings = f"""[worker]
type="command"
command={json.dumps(LAUNCH)}
workspace={json.dumps(str(self.root))}
[worker.execution]
approval="always"
"""
        self.error.isatty = lambda: True
        for delegated, answer in ((False, "no"), (True, "yes")):
            steps = ([{"text": "Run the command"}, call, {"text": "ANSWER: Done"}, {"text": "ANSWER"}]
                     if delegated else [call, {"text": "Done"}])
            with running_provider(steps) as provider:
                config = provider.write_config(self.root.parent, delegated=delegated, access=settings)
                stream = io.StringIO(f"Test\n{answer}\n/exit\ndiscard\n")
                stream.isatty = lambda: True
                with patch("sys.stdin", stream), patch("mundane.terminal.discard_pending_input"):
                    code = main(["chat", "--worker", "--no-fixed", "--config", str(config),
                                 "--workspace", str(self.root)])
                self.assertEqual(code, 0, self.error.getvalue())
                self.assertFalse(provider.steps)
                self.assertEqual((self.root / "decision").exists(), answer == "yes")
        self.assertEqual(self.error.getvalue().count("Run this command?"), 2)
        self.assertEqual(self.error.getvalue().count(call["args"]["command"]), 2)
        self.assertIn("Command exited with code 0", self.error.getvalue())
