"""Exercise configured Chat commands locally, through a real worker and via the CLI."""

import io
import json
import os
import sys
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from fake_provider import running_provider
from mundane import interaction, terminal
from mundane.__main__ import main
from mundane.access import Access
from mundane.agent import execute_tool, run_turn, system_message
from mundane.agent_runner import readers
from mundane.chat import prepare_chat, set_delegation
from mundane.client import Client
from mundane.config import Model, WorkerSettings
from mundane.diagnostics import Diagnostics
from mundane.remote_worker import Worker
from mundane.tools import ProjectCommand
from mundane.worker_transport import LAUNCHER
from mundane.workspace import WorkspaceError, prepare
from scratch import scratch_workspace
from test_client import call


def job(script="print('ready')", permission="allow", *, writes=False):
    return dict(argv=[sys.executable, "-I", "-c", script], description="Exercise the configured project",
                permission=permission, writes=writes, timeout_seconds=1, output_limit=100)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.error = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.diagnostics = Diagnostics()

    def chat(self, commands, *, remote=False, approve=None, grants=(), policy="disabled", credentials=()):
        config = self.root / "config.toml"
        if remote:
            options = {"readable_dirs": ["."], "writable_dirs": list(map(str, grants)), "write_approval": policy}
            settings = WorkerSettings("example-host", "python", str(self.root), options, config, 0,
                                      commands={"chat": commands}, credentials=credentials)
            worker = Worker(settings, Model("http://localhost"), None, None, chat=True, approve_command=approve)
            self.addCleanup(worker.close)
            self.enterContext(patch("mundane.remote_worker.ssh_command",
                                    return_value=[sys.executable, "-I", "-u", "-c", LAUNCHER]))
            self.workspace = worker.start()
        else:
            access = Access(self.root, (self.root,), grants, config, write_approval=policy,
                            commands={"chat": commands}, credentials=credentials)
            self.workspace = prepare(access)
        return prepare_chat(self.workspace, self.diagnostics, {}, None, approve_command=approve)

    def ask(self, provider, tools, delegated=False):
        translator = Model(provider.url, "translator") if delegated else None
        client = Client(Model(provider.url, "test", translator=translator), self.diagnostics)
        messages = [system_message(client.model, tools.instructions, tools), {"role": "user", "content": "Check"}]
        run_turn(client, messages, tools, self.workspace.context, base_prompt=tools.instructions)

    def test_permissions_schemas_and_selection(self):
        for remote in (False, True):
            approve = Mock(return_value=False)
            tools = self.chat({"run_command": job(), "run_check": job(permission="ask"),
                               "denied": job(permission="deny")}, remote=remote, approve=approve)
            self.assertNotIn("denied", tools.registry)
            self.assertNotIn("write_file", tools)
            self.assertNotIn("run_command", self.workspace.tools)
            self.assertNotIn("run_command", readers(self.workspace, tools))
            tool = tools["run_command"]
            self.assertTrue(tool.writes)
            self.assertFalse(tool.rewrites)
            self.assertEqual(tool.schema()["function"]["parameters"],
                             dict(type="object", properties={}, required=[], additionalProperties=False))
            for values in (None, [], {"argv": []}, {"directory": "."}, {"timeout_seconds": 300}):
                with self.assertRaises(ValueError):
                    tools["run_check"].validate(values)
            self.assertEqual(json.loads(tool.execute(None, tool.validate({})))["output"].strip(), "ready")
            approve.assert_not_called()
            refusal = json.loads(tools["run_check"].execute(None, tools["run_check"].validate({})))
            self.assertEqual(refusal["status"], "declined")
            approve.assert_called_once()
            tools.set_enabled("all", False, Model("test"), [{}])
            self.assertNotIn("run_command", tools)
            self.assertNotIn("Project commands", tools.instructions)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                tools.set_enabled("denied", True, Model("test"), [{}])
            tools.set_enabled("all", True, Model("test"), [{}])
            self.assertIn("Runs immediately: run_command", self.error.getvalue())
            self.assertIn("Asks each time: run_check", self.error.getvalue())

    def test_rewrites_need_both_whole_workspace_and_no_file_prompts(self):
        subdir = self.root / "subdir"
        subdir.mkdir()
        for remote in (False, True):
            for policy, grant in (("never", subdir), ("always", self.root), ("never", self.root)):
                tools = self.chat({"format": job(writes=True)}, remote=remote, policy=policy, grants=(grant,))
                if policy == "never" and grant == self.root:
                    self.assertTrue(tools["format"].rewrites)
                else:
                    self.assertNotIn("format", tools)
                    self.assertIn("whole workspace", tools.unavailable_commands["format"])
                    if remote:
                        reply = self.workspace.remote.channel.exchange({"chat_command": "format"})
                        self.assertIn("error", reply)

    def test_no_interactive_prompt_or_secondary(self):
        with patch("sys.stdin", io.StringIO()):
            for remote in (False, True):
                tools = self.chat({"ask_me": job(permission="ask"), "probe": job()}, remote=remote)
                self.assertNotIn("ask_me", tools)
                self.assertIn("interactive", tools.unavailable_commands["ask_me"])
                if remote:
                    self.assertNotIn("ask_me", self.workspace.remote.request["chat_commands"])
                readonly = prepare_chat(self.workspace, self.diagnostics, {}, None, commands=False)
                self.assertNotIn("probe", readonly)

    def test_reauthorize_changed_definition_and_refuse_credential_in_preview(self):
        command = job(permission="ask")

        def change(name, host, directory, proposal):
            self.assertEqual(name, "probe")
            self.assertEqual(host, "this computer")
            self.assertEqual(directory, str(self.root))
            command["argv"][-1] = "print('second')"
            return True

        approve = Mock(side_effect=change)
        tool = self.chat({"probe": command}, approve=approve)["probe"]
        self.assertEqual(json.loads(tool.execute(None, tool.validate({})))["output"].strip(), "second")
        self.assertEqual(approve.call_count, 2)
        self.diagnostics.add_secret("second")
        with self.assertRaisesRegex(ValueError, "credential"):
            tool.execute(None, tool.validate({}))
        self.assertEqual(approve.call_count, 2)

    def test_decline_blocks_same_name_in_batch_and_remaining_rounds_until_next_turn(self):
        approve = Mock(side_effect=[False, True, True])
        tools = self.chat({"probe": job(permission="ask"), "other": job(permission="ask")}, approve=approve)
        calls = [call(name, {}, str(i)) for i, name in enumerate(("probe", "probe", "other"))]
        steps = [{"message": dict(role="assistant", content=None, tool_calls=calls)},
                 {"call": "probe"}, {"text": "Done"}, {"call": "probe"}, {"text": "Done"}]
        with running_provider(steps) as provider:
            self.ask(provider, tools)
            self.assertEqual([args.args[0] for args in approve.call_args_list], ["probe", "other"])
            self.assertIn("already declined", provider.requests[-1]["messages"][-1]["content"])
            self.ask(provider, tools)
            self.assertEqual(approve.call_count, 3)

    def translated_steps(self, text, names):
        calls = [call(name, {"path": "evidence"} if name == "read_file" else {}, str(i))
                 for i, name in enumerate(names)]
        return [{"text": text}, {"message": dict(role="assistant", content=None, tool_calls=calls)},
                {"text": "ANSWER: Done"}, {"text": "ANSWER"}]

    def test_translated_commands_require_matching_explicit_requests_before_any_tool_runs(self):
        tools = self.chat({"run-tests": job(), "lint": job()})
        run = "REQUEST: run-tests {}"
        reader = 'REQUEST: read_file {"path":"evidence"}'
        rejected = [
            ("run-tests", ["run-tests"]),
            ("The answer is run-tests.", ["run-tests"]),
            ("ANSWER: run-tests", ["run-tests"]),
            ("REQUEST:", ["run-tests"]),
            ("REQUEST: run-tests", ["run-tests"]),
            ('REQUEST: run-tests {"argv":[]}', ["run-tests"]),
            (f'"{run}"', ["run-tests"]),
            (f"> {run}", ["run-tests"]),
            (f"Example:\n{run}", ["run-tests"]),
            (f"```\n{run}\n```", ["run-tests"]),
            (f"{run}\nREQUEST: lint {{}}", ["lint", "run-tests"]),
            (run, ["run-tests", "run-tests"]),
            (f"{run}\n{run}", ["run-tests"]),
            (reader, ["read_file", "run-tests"]),
            ('REQUEST: read_file {broken}\n' + run, ["read_file", "run-tests"]),
            (f"{reader}\n{run}", ["run-tests", "read_file"]),
            (f"{reader}\n{run}", ["read_file", "lint"]),
        ]
        with patch.object(tools["read_file"], "execute") as read, patch("mundane.execution.execute") as launch:
            for text, names in rejected:
                steps = self.translated_steps(text, names)
                with self.subTest(text=text, names=names), running_provider(steps) as provider:
                    self.ask(provider, tools, delegated=True)
                    self.assertIn("No tool ran", provider.requests[2]["messages"][-1]["content"])
                    launch.assert_not_called()
                    read.assert_not_called()

    def test_matching_translated_batch_preserves_order_multiplicity_and_reader_prose(self):
        tools = self.chat({"run-tests": job("open('ran','a').write('A')"),
                           "lint": job("open('ran','a').write('B')")})
        (self.root / "evidence").write_text("evidence here")
        request = ('REQUEST: read_file {"path":"evidence"}\nREQUEST: run-tests {}\n'
                   'REQUEST: lint {}\nREQUEST: run-tests {}\nEND_REQUEST')
        names = ["read_file", "run-tests", "lint", "run-tests"]
        with running_provider(self.translated_steps(request, names)) as provider:
            self.ask(provider, tools, delegated=True)
            feedback = provider.requests[2]["messages"][-len(names):]
            self.assertIn("evidence here", feedback[0]["content"])
            for item, name in zip(feedback, names):
                self.assertTrue(item["content"].startswith(f"Tool result for {name}:"))
            self.assertEqual((self.root / "ran").read_text(), "ABA")
        with running_provider(self.translated_steps("Please read evidence", ["read_file"])) as provider:
            self.ask(provider, tools, delegated=True)
            self.assertIn("evidence here", provider.requests[2]["messages"][-1]["content"])

    def test_live_switch_to_delegated_rejects_name_only_and_preserves_approval(self):
        approve = Mock(return_value=True)
        tools = self.chat({"run-tests": job("open('ran', 'a').write('A')", permission="ask")}, approve=approve)
        steps = [{"call": "run-tests"}, {"text": "Done"}]
        steps += self.translated_steps("run-tests", ["run-tests"])
        steps += self.translated_steps("REQUEST: run-tests {}", ["run-tests"])
        with running_provider(steps) as provider:
            client = Client(Model(provider.url, "test"), self.diagnostics)
            messages = [system_message(client.model, tools.instructions, tools)]
            turns = (("Run tests", 1), ("Just tell me its name", 1), ("Run tests again", 2))
            for index, (question, count) in enumerate(turns):
                if index == 1:
                    set_delegation(client, True, messages, tools)
                    self.assertIn("REQUEST", messages[0]["content"])
                messages.append(dict(role="user", content=question))
                run_turn(client, messages, tools, self.workspace.context, base_prompt=tools.instructions)
                self.assertEqual(approve.call_count, count)
                self.assertEqual((self.root / "ran").read_text(), "A" * count)

    def test_timeout_and_truncation_return_structured_evidence_without_replay(self):
        for remote in (False, True):
            receipt = self.root / f"receipt-{remote}"
            script = f"import time; print('once', file=open('{receipt.name}', 'a')); time.sleep(8)"
            tools = self.chat({"slow": job(script), "failure": job("print('x' * 200); exit(7)")}, remote=remote)
            slow, failure = tools["slow"], tools["failure"]
            result = json.loads(slow.execute(None, slow.validate({})))
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(receipt.read_text().strip(), "once")
            if remote:
                self.assertIsNone(self.workspace.remote.channel)
            result = json.loads(failure.execute(None, failure.validate({})))
            self.assertEqual(result["returncode"], 7)
            self.assertTrue(result["truncated"])
            self.assertIn("[output omitted]", result["output"])
            self.assertLessEqual(len(result["output"]), 100)

    def test_worker_timeout_preserves_later_calls_in_one_batch(self):
        slow = job("import time; print('slow', file=open('runs','a')); time.sleep(8)")
        following = job("print('next', file=open('runs','a'))")
        tools = self.chat({"slow": slow, "following": following}, remote=True)
        worker = self.workspace.remote
        original = worker.channel
        calls = [call("slow", {}, "first"), call("following", {}, "second")]
        steps = [{"message": dict(role="assistant", content=None, tool_calls=calls)}, {"text": "Done"}]
        with running_provider(steps) as provider:
            self.ask(provider, tools)
            replies = provider.requests[-1]["messages"][-2:]
            self.assertEqual([json.loads(r["content"])["status"] for r in replies], ["timeout", "passed"])
        self.assertIsNot(worker.channel, original)
        self.assertEqual((self.root / "runs").read_text().splitlines(), ["slow", "next"])

    def test_worker_cancellation_stops_the_batch(self):
        tools = self.chat({"stop": job(), "next": job("open('next','w').close()")}, remote=True)
        worker = self.workspace.remote
        calls = [call("stop", {}, "first"), call("next", {}, "second")]
        steps = [{"message": dict(role="assistant", content=None, tool_calls=calls)}]
        cancelled = dict(status="cancelled", seconds=1, returncode=None, output="", truncated=False)
        with (running_provider(steps) as provider,
              patch.object(worker.channel, "exchange", return_value=dict(result=cancelled)) as exchange,
              self.assertRaisesRegex(WorkspaceError, "stop cancelled")):
            self.ask(provider, tools)
        exchange.assert_called_once()
        self.assertIsNone(worker.channel)
        self.assertFalse((self.root / "next").exists())

    def test_local_receipt_only_after_dispatch_and_footer_cleanup(self):
        tool = self.chat({"probe": job("open('ran','w').close()")})["probe"]
        with (patch("mundane.interaction.waiting", side_effect=interaction.Cancelled),
              self.assertRaises(interaction.Cancelled)):
            tool.execute(None, tool.validate({}))
        with (patch("mundane.execution.execute", side_effect=interaction.NotDispatched),
              self.assertRaises(interaction.NotDispatched)):
            tool.execute(None, tool.validate({}))
        self.assertFalse((self.root / "ran").exists())
        self.assertNotIn("interrupted", self.error.getvalue())

        @contextmanager
        def final_poll(label):
            yield
            print("footer cleared", file=sys.stderr)
            raise KeyboardInterrupt

        with patch("mundane.interaction.waiting", final_poll), self.assertRaises(KeyboardInterrupt):
            tool.execute(None, tool.validate({}))
        self.assertTrue((self.root / "ran").exists())
        self.assertIn("footer cleared\nprobe interrupted", self.error.getvalue())
        self.assertEqual(self.error.getvalue().count("probe interrupted"), 1)

    def test_local_stop_during_execution_keeps_a_receipt(self):
        marker = self.root / "started"
        tool = self.chat({"slow": job("import time; open('started','w').close(); time.sleep(5)")})["slow"]
        stop = Mock()
        stop.is_set.side_effect = marker.exists
        with interaction.using(terminal, stop), self.assertRaises(interaction.Cancelled):
            tool.execute(None, tool.validate({}))
        self.assertIn("slow interrupted. Inspect the workspace", self.error.getvalue())

    def test_output_masked_before_native_and_delegated_feedback(self):
        (self.root / "sample.log").write_text("known-value\nAuthorization: Bearer example\ndone\n")
        script = "import os; assert not os.getenv('CHAT_SECRET'); print(open('sample.log').read(), end='')"
        with patch.dict(os.environ, CHAT_SECRET="known-value"):
            for remote in (False, True):
                tools = self.chat({"read-log": job(script)}, remote=remote, credentials=("CHAT_SECRET",))
                for delegated in (False, True):
                    request = dict(call="read-log")
                    steps = ([{"text": "REQUEST: read-log {}"}, request, {"text": "ANSWER: Done"}, {"text": "ANSWER"}]
                             if delegated else [request, {"text": "Done"}])
                    with self.subTest(delegated=delegated, remote=remote), running_provider(steps) as provider:
                        self.ask(provider, tools, delegated)
                        feedback = provider.requests[2 if delegated else 1]["messages"][-1]["content"]
                        outcome = json.loads(feedback.removeprefix("Tool result for read-log:\n"))
                        self.assertEqual(outcome["output"].splitlines(), ["[redacted]", "[redacted]", "done"])
                        self.assertIn("seconds", outcome)
        self.assertNotIn("sample.log", self.error.getvalue())
        self.assertNotIn("known-value", self.error.getvalue())
        self.assertIn("read-log · passed · exit 0", self.error.getvalue())

    def test_command_errors_masked_in_feedback_and_receipt(self):
        tools = self.chat({"probe": job()})
        self.diagnostics.add_secret("known-value")
        error = ValueError("known-value\nX-Api-Key: dummy")
        with (running_provider([{"call": "probe"}, {"text": "Done"}]) as provider,
              patch.object(tools["probe"], "execute", side_effect=error)):
            self.ask(provider, tools)
            feedback = provider.requests[-1]["messages"][-1]["content"]
            self.assertEqual(feedback, "Tool error: [redacted]\n[redacted]")
        self.assertIn("probe · [redacted]\n[redacted]", self.error.getvalue())

    def test_repeats_ignore_timing_but_compare_output_and_exit_code(self):
        tools = self.chat({"probe": job()})
        results = [json.dumps(dict(status="failed", returncode=code, truncated=False, output=text, seconds=i))
                   for i, (text, code) in enumerate([("a", 1), ("b", 1), ("b", 2), ("b", 2), ("b", 2)])]
        with (running_provider([{"call": "probe"}] * 5) as provider,
              patch.object(tools["probe"], "execute", side_effect=results)):
            with self.assertRaisesRegex(RuntimeError, "three identical tool calls"):
                self.ask(provider, tools)
            replies = [m["content"] for m in provider.requests[-1]["messages"] if m["role"] == "tool"]
            self.assertEqual([json.loads(r.splitlines()[0])["seconds"] for r in replies], [0, 1, 2, 3])
            self.assertEqual([i for i, r in enumerate(replies) if "Repeated result" in r], [3])

    def test_port_repeat_key_preserves_revision_and_omits_capture_id_and_timing(self):
        replies = [dict(status="passed", output="ok", revision=revision, seconds=i, result_id=str(i))
                   for i, revision in enumerate([1, 1, 2])]
        command = ProjectCommand("suite", "Run the suite.", Mock(side_effect=list(map(json.dumps, replies))))
        keys = []
        for i, reply in enumerate(replies):
            key, result = execute_tool(command, None, "{}", str(i), self.diagnostics)
            self.assertEqual(json.loads(result), reply)
            keys.append(key)
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[1], keys[2])

    def test_terminal_confirmation_native_and_delegated(self):
        request = dict(call="probe")
        argv = [sys.executable, "-I", "-c", "open('decision', 'w').close()"]
        settings = f"""[commands.probe]
description="Exercise CLI approval"
argv={json.dumps(argv)}
chat="ask"
"""
        self.error.isatty = lambda: True
        for delegated, answer in ((False, "no"), (True, "yes")):
            steps = ([{"text": "REQUEST: probe {}"}, request, {"text": "ANSWER: Done"}, {"text": "ANSWER"}]
                     if delegated else [request, {"text": "Done"}])
            with running_provider(steps) as provider:
                config = provider.write_config(self.root, delegated=delegated, access=settings)
                stream = io.StringIO(f"/tools\nTest\n{answer}\n/exit\ndiscard\n")
                stream.isatty = lambda: True
                with patch("sys.stdin", stream), patch("mundane.terminal.discard_pending_input"):
                    code = main(["chat", "--no-fixed", "--config", str(config), "--workspace", str(self.root)])
                self.assertEqual(code, 0, self.error.getvalue())
                self.assertFalse(provider.steps)
                self.assertEqual((self.root / "decision").exists(), answer == "yes")
        output = self.error.getvalue()
        self.assertEqual(output.count("Run this command?"), 2)
        self.assertEqual(output.count(json.dumps(argv)), 2)
        for text in ("Project commands", "Exercise CLI approval", "Asks each time", "once on this computer",
                     "Timeout 180 seconds", "12000 bytes", "outside file grants", "probe · passed · exit 0"):
            self.assertIn(text, output)
