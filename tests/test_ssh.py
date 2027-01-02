"""Exercise the real worker without a server or login.

Substitute only the SSH command with isolated Python over pipes. Run the
archive against temporary files and Git and compare the fake provider's
requests with local execution. Lose replies at specific protocol steps.
"""

import io
import json
import os
import shlex
import subprocess
import sys
import unittest
import zipfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import patch

from fake_provider import EDIT, READ, STOCK, running_provider
from mundane.__main__ import main, parse_args
from mundane.config import Model, WorkerSettings, load
from mundane.session_store import metadata
from mundane.sessions import Session
from mundane.remote_worker import Worker, approve_proposal, connect
from mundane.worker_transport import Channel, Disconnected, LAUNCHER, archive, encode, ssh_command
from mundane.workspace import WorkspaceError
from scratch import scratch_workspace
from test_client import call
from test_git import GitFixture


LOCAL = [sys.executable, "-I", "-u", "-c", LAUNCHER]
MODEL = Model("http://localhost", "fake", retries=1, timeout_seconds=10)


def settings(root):
    access = {"readable_dirs": ["."], "writable_dirs": ["."]}
    return WorkerSettings("example-host", "python3", str(root), access, root / "config.toml", 30)


def execute(workspace, name, **values):
    tool = workspace.tools[name]
    return tool.execute(workspace.context, tool.validate(values))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())

    def test_fixed_command_and_archive(self):
        config = settings(self.root)
        executable = self.root / ("ssh.exe" if os.name == "nt" else "ssh")
        executable.touch(mode=0o755)
        with patch.dict(os.environ, PATH=str(self.root)):
            command = ssh_command(config, 12)
        self.assertEqual(command[-2], "example-host")
        self.assertIn("ConnectTimeout=12", command)
        self.assertNotIn(str(self.root), command[-1])
        argv = shlex.split(command[-1])
        self.assertEqual(argv[:4], ["python3", "-I", "-u", "-c"])
        data = archive()
        with zipfile.ZipFile(io.BytesIO(data)) as files:
            self.assertIn("mundane/worker.py", files.namelist())
            self.assertFalse(any(name.endswith((".toml", "client.py", "jira.py", "sessions.py"))
                                 for name in files.namelist()))
        channel = Channel([sys.executable, *argv[1:]], 10)
        self.addCleanup(channel.close)
        ready = channel.exchange({"workspace": str(self.root), "access": {"readable_dirs": ["."]}, "interactive": False,
                                  "base": None, "head": None}, data)
        self.assertIn("read_file", ready["ready"]["tools"])
        self.assertEqual(ready["ready"]["python"], list(sys.version_info[:3]))
        denied = channel.exchange({"tool": "write_file", "arguments": {}})
        self.assertIn("unavailable", denied["error"])
        invalid = channel.exchange({"tool": "read_file", "arguments": {"path": ".", "extra": 1}})
        self.assertIn("Unknown tool argument", invalid["error"])

    def test_windows_launcher_is_a_fixed_choice(self):
        path = self.root / "test.toml"
        prefix = ('[model]\nbase_url="http://localhost"\nname="test"\n'
                  '[worker]\ntype="ssh"\nhost="box"\nworkspace="C:/project"\npython=')
        args = parse_args(["chat", "--worker", "--config", str(path)])
        for invalid in ("py", "py -3 ", "py -3.11", "py -3 -V", "py -3 & echo"):
            path.write_text(prefix + json.dumps(invalid))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "worker.python"):
                load(args)
        path.write_text(prefix + '"py -3"')
        config = load(args)[1]
        executable = self.root / ("ssh.exe" if os.name == "nt" else "ssh")
        executable.touch(mode=0o755)
        with patch.dict(os.environ, PATH=str(self.root)):
            command = ssh_command(config, 12)
        self.assertEqual(shlex.split(command[-1])[:-1], ["py", "-3", "-I", "-u", "-c"])

    def test_cleanup_on_eof_transfer_failure_and_worker_error(self):
        temp = self.root / "temp"
        temp.mkdir()
        workspace = self.root / "project"
        workspace.mkdir()
        data = archive()
        start = encode({"workspace": str(workspace), "size": len(data), "access": {},
                        "interactive": False, "base": None, "head": None})
        for body, success in [(data, True), (data[:10], False), (data + b"bad\n", False)]:
            env = dict(os.environ, TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
            result = subprocess.run(LOCAL, input=start + body, env=env, capture_output=True,
                                    cwd=self.root, timeout=10)
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertEqual(list(temp.iterdir()), [])
            self.assertEqual(list(workspace.iterdir()), [])

    def test_ssh_startup_isolates_credentials_and_windows_ctrl_c(self):
        path = self.root / "test.toml"
        path.write_text('[model]\nbase_url="https://example.invalid"\nname="primary"\n'
                        'api_key_env="TEST_PRIMARY"\n[translator]\nname="translator"\n'
                        'base_url="https://example.invalid"\napi_key_env="TEST_TRANSLATOR"\n'
                        '[services.jira]\ntoken_env="TEST_JIRA"\n'
                        '[worker]\ntype="ssh"\nhost="example-host"\nworkspace="/project"\n')
        config = load(parse_args(["chat", "--worker", "--config", str(path)]))[1]
        keys = {"TEST_PRIMARY": "first", "TEST_TRANSLATOR": "second", "TEST_JIRA": "third"}
        with patch.dict(os.environ, keys), patch("subprocess.Popen") as start:
            start.return_value.stderr = io.BytesIO()
            Channel(["ssh"], 10, config.credentials)
            flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            self.assertEqual(start.call_args.kwargs.get("creationflags", 0), flags)
            env = start.call_args.kwargs["env"]
            self.assertFalse(keys.keys() & env.keys())
            self.assertEqual(env["PATH"], os.environ["PATH"])
            self.assertEqual(os.environ["TEST_PRIMARY"], "first")

    def test_interrupt_during_transfer_start_terminates_active_ssh(self):
        with patch("subprocess.Popen") as start:
            start.return_value.stderr = io.BytesIO()
            channel = Channel(["ssh"], 10)
            with patch("threading.Thread.start", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                channel.exchange({})
            start.return_value.kill.assert_called_once()
            self.assertTrue(channel.interrupted)

    def test_interrupt_starting_stderr_reader_cleans_up_ssh(self):
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            with (patch("subprocess.Popen", return_value=process),
                  patch("threading.Thread.start", side_effect=KeyboardInterrupt),
                  self.assertRaises(KeyboardInterrupt)):
                Channel(["ssh"], 10)
            self.assertIsNotNone(process.returncode)
            self.assertTrue(all(stream.closed for stream in (process.stdin, process.stdout, process.stderr)))

    def test_ssh_failures_report_one_reason(self):
        for diagnostic, startup, expected in [
                ("Connection timed out during banner exchange", True, "SSH connection timed out"),
                ("Read from remote host vm: Connection timed out", False, "SSH connection timed out"),
                ("ssh_dispatch_run_fatal: Connection to vm port 22: Connection timed out", True, "SSH connection timed out"),
                ("agent refused operation\nTimeout, server vm not responding.", True, "SSH connection timed out"),
                ("Connection to vm port 22 timed out", True, "SSH connection timed out"),
                ("ssh: connect to host vm port 2222: Operation timed out", True, "SSH connection timed out"),
                ("Idle sessions are timed out after 15 minutes\nPermission denied", True, "SSH authentication"),
                ("Notice: connection timed out after idle period", False, "SSH connection lost"),
                ("Welcome! Operation timed out", True, "BatchMode=yes"),
                ("Timeout, server sample not responding.", False, "SSH connection timed out"),
                ("user@timeout-vm: Permission denied (publickey).", True, "Permission denied.*SSH agent"),
                ("Received disconnect: Too many authentication failures", True, "SSH agent.*IdentitiesOnly"),
                ("No supported authentication methods available", True, "SSH authentication"),
                ("sign_and_send_pubkey: signing failed: agent refused operation", True, "SSH agent"),
                ("Bad owner or permissions on /secret/.ssh/config", True, "permissions.*SSH config"),
                ("Could not open user config file /secret: Permission denied", True, "permissions.*SSH config"),
                ("Bad configuration option: xx", True, "Invalid OpenSSH configuration"),
                ("Host key verification failed.", True, "Verify the host fingerprint"),
                ("REMOTE HOST IDENTIFICATION HAS CHANGED!\nConnection closed.", True, "Verify the host fingerprint"),
                ("Could not resolve hostname bad", True, "OpenSSH alias"),
                ("ssh: connect to host sun port 22: Connection refused", True, "SSH port"),
                ("Certificate invalid: expired", True, "SSH certificate.*validity"),
                ("unexpected banner", True, "BatchMode=yes"),
                ("Connection closed by remote host.", False, "SSH connection lost")]:
            with self.subTest(diagnostic=diagnostic), redirect_stderr(io.StringIO()) as err:
                script = f"import sys; print('private-host\\n' + {diagnostic!r}, file=sys.stderr); sys.exit(255)"
                channel = Channel([sys.executable, "-c", script], 10)
                try:
                    with self.assertRaisesRegex(Disconnected, expected) as raised:
                        channel.exchange({}, b"payload" if startup else None)
                    self.assertNotIn("private-host", str(raised.exception))
                finally:
                    channel.close()
                self.assertEqual(err.getvalue(), "")

    def test_unexpected_stdout_hints_at_shell_banners_only_on_startup(self):
        script = "import sys; print('private banner'); sys.stdin.buffer.readline()"
        for payload in (b"payload", None):
            channel = Channel([sys.executable, "-u", "-c", script], 10)
            try:
                with self.assertRaisesRegex(Disconnected, "Invalid SSH worker reply") as raised:
                    channel.exchange({}, payload)
                message = str(raised.exception)
                self.assertNotIn("private banner", message)
                self.assertEqual("shell startup" in message, payload is not None)
            finally:
                channel.close()

    def test_remote_startup_errors_after_successful_ssh_login(self):
        for detail, expected in [
                ("PermissionError: Permission denied: worker.pyz", "temporary directory"),
                ("OSError: [Errno 110] Connection timed out", "worker.python"),
                ("Load key: invalid format\nsh: python3: command not found", "Remote Python unavailable")]:
            script = f"import sys; print({detail!r}, file=sys.stderr); sys.exit(1)"
            channel = Channel([sys.executable, "-c", script], 10)
            try:
                with self.assertRaisesRegex(Disconnected, expected):
                    channel.exchange({}, b"payload")
            finally:
                channel.close()

    def test_unexpected_shutdown_still_warns_about_cleanup(self):
        script = "import sys; sys.stdin.read(); sys.exit(1)"
        with redirect_stderr(io.StringIO()) as err:
            Channel([sys.executable, "-c", script], 10).close()
        self.assertIn("cleanup could not be confirmed", err.getvalue())

    def test_timeout_terminates_blocked_process(self):
        channel = Channel([sys.executable, "-c", "import time; time.sleep(30)"], .15)
        with redirect_stderr(io.StringIO()) as err:
            try:
                with self.assertRaisesRegex(Disconnected, "reply timed out"):
                    channel.exchange({})
            finally:
                channel.close()
        self.assertEqual(err.getvalue(), "")
        self.assertIsNotNone(channel.process.poll())

    def test_config_is_explicit_and_remote_paths_are_unchanged(self):
        path = self.root / "test.toml"
        prefix = '[model]\nbase_url="http://localhost"\nname="test"\n'
        cli = ["chat", "--config", str(path)]
        for invalid in ('host="-bad"', 'host="a b"', 'host="test"\npython="sh"',
                        'host="test"\noptions=["-v"]'):
            path.write_text(prefix + '[worker]\ntype="ssh"\nworkspace="/project"\n' + invalid)
            self.assertFalse(load(parse_args(cli))[1].worker_identity)
            with self.assertRaises(ValueError):
                load(parse_args(cli + ["--worker"]))
        path.write_text(prefix + '[access]\nreadable_dirs=["/only/on/server"]\n'
                        '[worker]\ntype="ssh"\nhost="box"\nworkspace="/project"\npython="python"')
        config = load(parse_args(cli + ["--worker", "--workspace", "C:/Program Files/project"]))[1]
        self.assertEqual(config.workspace, "C:/Program Files/project")
        self.assertEqual(config.python, "python")
        self.assertEqual(config.access, {"readable_dirs": ["/only/on/server"]})
        with self.assertRaisesRegex(ValueError, "trace"):
            load(parse_args(cli + ["--worker", "--trace", "log"]))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.remote = self.root / "remote project"
        self.remote.mkdir()
        self.stock = self.remote / "stock.py"
        self.stock.write_text(STOCK)
        (self.remote / "AGENTS.md").write_text("Remote guidance")
        (self.root / "stock.py").write_text("LOCAL")
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))

    def chat(self, steps, questions, *, host="example-host", delegated=False, interactive=True,
             extra="", resume=False, ssh=True, expected=0):
        with running_provider(steps) as provider:
            config = provider.write_config(self.root, delegated=delegated, access=(
                'writable_dirs=["."]\n[history]\nenabled=true\n[worker]\ntype="ssh"\n'
                f'host="{host}"\nworkspace={json.dumps(str(self.remote))}\n' + extra))
            stream = io.StringIO(questions + "/exit\n")
            stream.isatty = lambda: interactive
            self.err.isatty = lambda: interactive
            args = ["chat", "--no-fixed", "--config", str(config)]
            args += ["--worker"] if ssh else ["--workspace", str(self.remote)]
            with patch("sys.stdin", stream):
                code = main(args + (["--resume"] if resume else []))
            self.assertEqual(code, expected, self.err.getvalue())
            self.assertFalse(provider.steps, self.err.getvalue())
            return provider.requests

    def test_attach_is_local_only(self):
        self.assertEqual(self.chat([], "/attach photo.png\n", interactive=False, expected=1), [])
        self.assertIn("File attachments are unavailable in worker chat.", self.err.getvalue())

    def test_chat_warns_when_remote_grant_is_outside_workspace(self):
        (self.root / "other").mkdir()
        config = self.root / "config.toml"
        config.write_text('[model]\nbase_url="http://localhost"\nname="test"\n'
                          '[access]\nreadable_dirs=["../other"]\nwritable_dirs=["."]\n'
                          '[worker]\ntype="ssh"\nhost="example-host"\nworkspace=' + json.dumps(str(self.remote)))
        with patch("sys.stdin", io.StringIO("/exit\n")):
            self.assertEqual(main(["chat", "--no-fixed", "--worker", "--config", str(config)]), 0)
        self.assertRegex(self.err.getvalue(), r"access\.readable_dirs: .*does not grant access in workspace")
        self.assertNotIn("access.writable_dirs:", self.err.getvalue())

    def test_identical_model_requests_for_local_and_ssh_in_both_modes(self):
        for delegated in (False, True):
            steps = [READ, {"text": "OK"}]
            if delegated:
                steps = [{"text": "Read stock"}, READ, {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
            local = self.chat(steps, "Inspect\n", delegated=delegated, ssh=False, interactive=False)
            remote = self.chat(steps, "Inspect\n", delegated=delegated, interactive=False)
            self.assertEqual(remote, local)
            self.assertIn("Remote guidance", str(remote))
            self.assertIn("available > requested", str(remote))
            self.assertNotIn("example-host", str(remote))
            for request in remote:
                self.assertNotIn("edit_file", [t["function"]["name"] for t in request.get("tools", [])])
        self.assertIn("SSH workspace on example-host", self.err.getvalue())

    def test_search_views_in_native_and_delegated_chat(self):
        search = {"call": "search_text", "args": {"query": "return", "path": "stock.py", "context": 1}}
        files = {"call": "search_text", "args": {"query": "return", "path": "stock.py", "view": "files"}}
        for delegated in (False, True):
            steps = [search, files, {"text": "OK"}]
            if delegated:
                steps = [{"text": "Search around return"}, search, {"text": "Count matching lines"}, files,
                         {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
            local = self.chat(steps, "Inspect\n", delegated=delegated, ssh=False, interactive=False)
            remote = self.chat(steps, "Inspect\n", delegated=delegated, interactive=False)
            self.assertEqual(remote, local)
            request = remote[1 if delegated else 0]
            schema = next(t["function"] for t in request["tools"] if t["function"]["name"] == "search_text")
            self.assertIn("context", schema["parameters"]["properties"])
            self.assertIn("view", schema["parameters"]["properties"])
            result = remote[2 if delegated else 1]["messages"][-1]["content"]
            self.assertIn("stock.py\n  1: def can_fulfill", result)
            self.assertIn("> 2:     return available > requested", result)
            summary = remote[4 if delegated else 2]["messages"][-1]["content"]
            self.assertIn("stock.py | 1 matching line | 2", summary)
            self.assertNotIn("return available", summary)

    def test_ambiguous_edit_feedback_in_native_and_delegated_chat(self):
        original = (STOCK + "\n" + STOCK.replace("can_fulfill", "can_reserve")).encode()
        self.stock.write_bytes(original)
        for delegated in (False, True):
            steps = [EDIT, {"text": "OK"}]
            if delegated:
                steps = [{"text": "Edit stock"}, EDIT, {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
            with self.subTest(delegated=delegated):
                local = self.chat(steps, "Fix\n", delegated=delegated, ssh=False)
                remote = self.chat(steps, "Fix\n", delegated=delegated)
                self.assertEqual(remote, local)
                result = remote[2 if delegated else 1]["messages"][-1]["content"]
                self.assertIn("lines 2 and 5", result)
                self.assertIn("unique", result)
                self.assertNotIn("Proposed change", self.err.getvalue())
                self.assertEqual(self.stock.read_bytes(), original)

    def test_batch_edit_in_native_and_delegated_chat(self):
        args = {"path": "stock.py", "edits": [
            {"old_text": "available > requested", "new_text": "available >= requested"},
            {"old_text": "can_fulfill", "new_text": "can_reserve"}]}
        edit = {"call": "edit_file", "args": args}
        expected = STOCK.replace("can_fulfill", "can_reserve").replace(" > ", " >= ")
        for delegated in (False, True):
            steps = [edit, {"text": "OK"}]
            if delegated:
                steps = [{"text": "REQUEST: edit_file " + json.dumps(args)}, edit,
                         {"text": "ANSWER: OK"}, {"text": "ANSWER"}]
            runs = []
            for ssh in (False, True):
                with self.subTest(ssh=ssh, delegated=delegated), patch("mundane.terminal.discard_pending_input"):
                    self.stock.write_text(STOCK)
                    before = self.err.tell()
                    turns = self.chat(steps, "Edit\nyes\n", delegated=delegated, ssh=ssh)
                    runs.append(turns)
                    self.assertEqual(self.err.getvalue()[before:].count("Proposed change"), 1)
                    self.assertIn("Saved stock.py.", turns[2 if delegated else 1]["messages"][-1]["content"])
                    self.assertEqual(self.stock.read_text(), expected)
            self.assertEqual(*runs)
            request = runs[1][1 if delegated else 0]
            schema = next(t["function"] for t in request["tools"] if t["function"]["name"] == "edit_file")
            self.assertIn("edits", schema["parameters"]["properties"])

    def test_worker_validates_nested_edits_even_if_client_validation_is_bypassed(self):
        config = settings(self.remote)
        config.access["write_approval"] = "never"
        pair = dict(old_text="can_fulfill", new_text="can_reserve")
        with connect(config, MODEL) as ws:
            channel = ws.tools["edit_file"].worker.channel
            for values in (dict(edits=[]), dict(edits=[pair] * 33), dict(edits=[pair], **pair),
                           dict(edits=[pair, None]), dict(edits=[dict(pair, new_text=False)]),
                           dict(edits=[dict(pair, path="other")]), dict(edits=[pair, pair])):
                with self.subTest(values=values):
                    reply = channel.exchange({"tool": "edit_file", "arguments": dict(path="stock.py", **values)})
                    self.assertIn("error", reply)
                    self.assertEqual(self.stock.read_text(), STOCK)
            self.assertIn("Saved", execute(ws, "edit_file", path="stock.py", edits=[pair]))
            self.assertEqual(self.stock.read_text(), STOCK.replace("can_fulfill", "can_reserve"))

    def test_duplicate_keys_in_nested_edits_are_rejected_before_approval(self):
        invalid = call("edit_file", {})
        invalid["function"]["arguments"] = (
            '{"path":"stock.py","edits":[{"old_text":"can_fulfill","new_text":"x","new_text":"y"}]}')
        batch = {"role": "assistant", "content": None, "tool_calls": [invalid]}
        with patch("mundane.remote_worker.confirm", side_effect=AssertionError):
            turns = self.chat([{"message": batch}, {"text": "OK"}], "Edit\n")
        self.assertIn("Duplicate tool argument", turns[1]["messages"][-1]["content"])
        self.assertEqual(self.stock.read_text(), STOCK)

    def test_remote_waits_stop_for_approval(self):
        events = []

        @contextmanager
        def wait(label, **options):
            events.append(label)
            try:
                yield
            finally:
                events.append("cleared")

        def approve(*args):
            events.append("prompt")
            return True

        with patch("mundane.remote_worker.waiting", wait), patch("mundane.remote_worker.confirm", approve):
            self.chat([READ, EDIT, {"text": "Done"}], "Fix\n")
        self.assertEqual(events, [
            "Connecting to example-host", "cleared", "Waiting for remote read_file", "cleared",
            "Waiting for remote edit_file", "cleared", "prompt", "Saving remote file", "cleared"])

    def test_redirected_retry_reports_reason_and_count_once(self):
        exchange = Channel.exchange
        errors = iter(["SSH worker reply timed out.", "SSH connection lost."])

        def interrupt(channel, message, payload=None):
            if message.get("tool") and (error := next(errors, None)):
                raise Disconnected(error)
            return exchange(channel, message, payload)

        with patch.object(Channel, "exchange", interrupt):
            requests = self.chat([READ, {"text": "Done"}], "Read\n", interactive=False)
        output = self.err.getvalue()
        self.assertEqual(output.count("Connecting to"), 1)
        self.assertEqual(output.count("Retrying"), 2)
        self.assertIn("SSH worker reply timed out. Retrying read_file (1/2)", output)
        self.assertIn("SSH connection lost. Retrying read_file (2/2)", output)
        self.assertNotIn("Waiting for remote", output)
        self.assertNotIn("Retrying", str(requests))
        self.assertNotIn("Retrying", self.out.getvalue())

    def test_local_confirmation_and_remote_recheck(self):
        with patch("mundane.terminal.discard_pending_input"):
            self.chat([EDIT, {"echo": True}], "Change\nno\n")
            self.assertEqual(self.stock.read_text(), STOCK)
            self.assertIn("User declined", self.out.getvalue())
            self.assertNotIn("Saved stock.py", self.err.getvalue())
            self.chat([EDIT, {"echo": True}], "Change\nyes\n")
        self.assertIn("Proposed change", self.err.getvalue())
        self.assertEqual(self.err.getvalue().count("Saved stock.py"), 1)
        self.assertIn("available >=", self.stock.read_text())
        self.assertEqual((self.root / "stock.py").read_text(), "LOCAL")
        self.stock.write_text(STOCK)

        def stale(*args):
            self.stock.write_text("concurrent edit")
            return True

        with patch("mundane.remote_worker.confirm", stale):
            self.chat([EDIT, {"echo": True}], "Change\n")
        self.assertIn("Stale proposal", self.out.getvalue())
        self.assertEqual(self.stock.read_text(), "concurrent edit")

    def test_failed_approval_stops_turn_without_desynchronizing_next_read(self):
        with patch("mundane.remote_worker.confirm", side_effect=ValueError("terminal failure")):
            requests = self.chat([EDIT, READ, {"text": "Done"}], "Change\nRead\n")
        self.assertIn("Could not confirm", self.err.getvalue())
        self.assertIn("available > requested", requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.stock.read_text(), STOCK)
        with self.assertRaisesRegex(Disconnected, "Invalid edit proposal"):
            approve_proposal("stock.py", {"name": "stock.py", "proposed": "new"})

    def test_cancelled_approval_discards_proposal_and_reconnects(self):
        with patch("mundane.remote_worker.confirm", side_effect=KeyboardInterrupt):
            requests = self.chat([EDIT, READ, {"text": "Done"}], "Change\nRead\n")
        self.assertEqual(self.stock.read_text(), STOCK)
        self.assertNotIn("Change", [m["content"] for m in requests[1]["messages"]])
        self.assertIn("Cancelled", self.err.getvalue())
        self.assertIn("available > requested", str(requests[-1]))

    def test_lost_write_reply_stops_batch_and_requires_verification(self):
        batch = {"role": "assistant", "content": None, "tool_calls": [
            call("edit_file", EDIT["args"], "first"),
            call("write_file", {"path": "other", "content": "never"}, "second")]}
        exchange = Channel.exchange
        writes = []

        def lose_response(channel, message, payload=None):
            result = exchange(channel, message, payload)
            if message.get("approved"):
                writes.append(message)
                raise Disconnected("SSH connection lost.")
            return result

        with patch("mundane.remote_worker.confirm", return_value=True), patch.object(Channel, "exchange", lose_response):
            self.chat([{"message": batch}, EDIT, READ, {"text": "Verified"}], "Edit\nTry again\nCheck\n")
        self.assertIn(">=", self.stock.read_text())
        self.assertEqual(len(writes), 1)
        self.assertFalse((self.remote / "other").exists())
        self.assertIn("Turn failed: SSH connection lost. Write outcome unknown", self.err.getvalue())
        self.assertNotIn("Retrying", self.err.getvalue())
        self.assertIn("Verify the uncertain write", self.err.getvalue())

    def test_services_and_session_history_stay_local(self):
        lookup = {"call": "search_history", "args": {"query": "requested", "role": "tool"}}
        jira = {"call": "search_jira", "args": {"jql": "project=AB"}}
        extra = '[services.jira]\nbase_url="https://example.invalid"\ntoken_env="TEST_JIRA"\n'
        with (patch.dict(os.environ, TEST_JIRA="local-only"),
              patch("mundane.tools.remote.Service.fetch", return_value={"total": 0, "issues": []}) as fetch):
            self.chat([READ, {"text": "Checked"}, jira, {"text": "No issues"}], "Read\nIssues\n", extra=extra)
            fetch.assert_called_once()
        self.stock.unlink()
        requests = self.chat([lookup, {"text": "Done"}], "/where\nRecover\n", resume=True)
        self.assertIn("available > requested", requests[-1]["messages"][-1]["content"])
        self.assertFalse((self.remote / ".mundane-llm-tools").exists())
        folder, = (self.root / ".mundane-llm-tools/sessions").glob("*/metadata.json")
        self.assertEqual(metadata(folder.parent).ssh_host, "example-host")
        self.assertIn(f"Local session folder\n{folder.parent}", self.err.getvalue())
        self.chat([], "", host="other", resume=True, expected=1)
        self.chat([], "", ssh=False, resume=True, expected=1)

    def test_two_workers_have_separate_temporary_directories_and_disabled_writes(self):
        temp = self.root / "temp"
        temp.mkdir()
        config = settings(self.remote)
        config.access["write_approval"] = "disabled"
        with patch.dict(os.environ, TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp)):
            with connect(config, MODEL) as first:
                self.assertNotIn("write_file", first.tools)
                with connect(config, MODEL):
                    self.assertEqual(len(list(temp.glob("mundane-worker-*/worker.pyz"))), 2)
                self.assertIn("available", execute(first, "read_file", path="stock.py"))
                self.assertEqual(len(list(temp.iterdir())), 1)
        self.assertFalse(list(temp.iterdir()))

    def test_session_scopes_use_worker_path_rules(self):
        config = replace(settings(self.remote), config=self.root / "config.toml")
        for windows, name in [(False, "/srv/my app"), (True, "D:\\My App")]:
            worker = Worker(config, MODEL, None, None)
            ready = dict(windows=windows, workspace=name, readable=["src"], writable=[], tools=[],
                         guidance="", base="", head="", changed="", python=[3, 11, 0])
            access = worker._ready({"ready": ready}).access
            self.assertEqual(access.grant_misses(), {})
            self.assertEqual(worker._ready({"ready": dict(ready, grant_misses={"readable_dirs": []})}).access,
                             access)
            session = Session(access, [], automatic=True)
            self.addCleanup(session.reset)
            session.history.begin("Question", 1)
            session.completed("Question", "Answer", [{"role": "system", "content": "test"},
                              {"role": "user", "content": "Question"}, {"role": "assistant", "content": "Answer"}])
            info = metadata(session.history.path.parent)
            self.assertTrue(info.compatible(access))
            self.assertFalse(info.compatible(replace(access, readable=(access.workspace / "src" / "part",))))
            self.assertFalse(info.compatible(replace(access, worker_identity="different")))
            session.reset()

    def test_worker_keeps_session_hard_links_out_of_chat(self):
        folder = self.remote / ".mundane-llm-tools"
        folder.mkdir()
        private = folder / "history"
        private.write_text("private marker")
        (self.remote / "alias.txt").hardlink_to(private)
        guidance = self.remote / "AGENTS.md"
        guidance.unlink()
        guidance.hardlink_to(private)
        config = settings(self.remote)
        config.access["write_approval"] = "never"
        with connect(config, MODEL) as ws:
            self.assertFalse(ws.guidance)
            self.assertIn("alias.txt", execute(ws, "list_directory"))
            self.assertIn("alias.txt", execute(ws, "find_files", pattern="*.txt"))
            for tool in ("read_file", "get_file_info"):
                with self.assertRaisesRegex(ValueError, "Directory access denied"):
                    execute(ws, tool, path="alias.txt")
            with self.assertRaisesRegex(ValueError, "Directory access denied"):
                execute(ws, "write_file", path="alias.txt", content="changed", overwrite=True)
            self.assertNotIn("private marker", execute(ws, "search_text", query="marker"))
        self.assertEqual(private.read_text(), "private marker")

    def test_remote_scope_and_link_boundary(self):
        src = self.remote / "src"
        src.mkdir()
        target = self.remote / "private"
        target.mkdir()
        (target / "secret").write_text("restricted")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(src / "alias"))
        else:
            (src / "alias").symlink_to(target, target_is_directory=True)
        config = replace(settings(self.remote), access={"readable_dirs": ["src"],
                         "writable_dirs": [str(src)], "write_approval": "never"})
        with connect(config, MODEL) as ws:
            self.assertEqual(ws.guidance, "")
            for path in ("private/secret", "src/alias/secret", "src/../private/secret", "../stock.py"):
                with self.assertRaises(ValueError):
                    execute(ws, "read_file", path=path)
                with self.assertRaises(ValueError):
                    execute(ws, "write_file", path=path, content="bad", overwrite=True)
            execute(ws, "write_file", path="src/hello.txt", content="hello")
            self.assertEqual((src / "hello.txt").read_text(), "hello")
            self.assertIn("hello", execute(ws, "read_file", path="src/hello.txt"))
            self.assertEqual((target / "secret").read_text(), "restricted")

    def test_invalid_workspace_reports_path_before_startup(self):
        for name in ("relative", str(self.root / "missing")):
            config = replace(settings(self.remote), workspace=name)
            with self.assertRaisesRegex(WorkspaceError, "worker.workspace.*(relative|missing)"):
                with connect(config, MODEL):
                    self.fail("Invalid workspace accepted")

    def test_linked_default_config_is_protected(self):
        target = self.remote / "settings"
        target.mkdir()
        link = self.remote / ".mundane"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        config = settings(self.remote)
        config.access["write_approval"] = "never"
        with connect(config, MODEL) as ws:
            with self.assertRaisesRegex(ValueError, "Directory access denied"):
                execute(ws, "write_file", path="settings/config.toml", content="bad")
            self.assertFalse((link / "config.toml").exists())

    def test_idle_disconnect_before_write(self):
        config = settings(self.remote)
        config.access["write_approval"] = "never"
        with connect(config, MODEL) as ws:
            process = ws.tools["write_file"].worker.channel.process
            process.stdin.close()
            self.assertEqual(process.wait(timeout=10), 0)
            execute(ws, "write_file", path="new.txt", content="ok")
            self.assertEqual((self.remote / "new.txt").read_text(), "ok")

    def test_reconnect_rejects_changed_grants(self):
        worker = Worker(settings(self.remote), MODEL, None, None)
        self.addCleanup(worker.close)
        ws = worker.start()
        worker.channel.process.stdin.close()
        worker.channel.process.wait(timeout=10)
        worker.request["access"]["readable_dirs"] = []
        with self.assertRaisesRegex(WorkspaceError, "changed"):
            execute(ws, "read_file", path="stock.py")


class GitWorkspaceTests(GitFixture):
    def test_chat_shows_names_but_only_forwards_permitted_contents(self):
        folder = self.root / "src/work"
        folder.mkdir()
        for name in ("visible", "hidden"):
            (folder / name).write_text("old")
        self.git("add", "src/work")
        (folder / "visible").write_bytes(b"public change\n")
        (folder / "hidden").write_bytes(b"private marker\n")
        (self.root / "private").hardlink_to(folder / "hidden")
        (folder / ".gitignore").write_text("ignored\n")
        (folder / "ignored").write_text("private marker\n")
        steps = [
            {"call": "git_status", "args": {"path": "src/work"}},
            {"call": "list_directory", "args": {"path": "src/work"}},
            {"call": "find_files", "args": {"pattern": "hidden"}},
            {"call": "git_diff", "args": {"path": "src/work"}},
            {"call": "search_text", "args": {"query": "marker", "path": "src/work"}},
            {"call": "search_text", "args": {"query": "marker", "path": "src/work", "view": "files"}},
            {"call": "read_file", "args": {"path": "src/work/hidden"}},
        ]
        for flags in ([], ["--worker"]):
            with (self.subTest(flags=flags), running_provider(steps + [{"text": "OK"}]) as provider,
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                  patch("sys.stdin", io.StringIO("Inspect changes\n")),
                  patch("mundane.remote_worker.ssh_command", return_value=LOCAL)):
                config = provider.write_config(self.root, access='[worker]\ntype="ssh"\nhost="example-host"\n')
                args = ["chat", "--config", str(config), "--workspace", str(self.root), *flags]
                self.assertEqual(main(args), 0)
                replies = [m["content"] for m in provider.requests[-1]["messages"] if m["role"] == "tool"]
                status, listing, found, diff, search, files, read = replies
                self.assertIn("src/work/visible", status)
                self.assertIn("src/work/hidden", status)
                self.assertIn("hidden", listing)
                self.assertIn("src/work/hidden", found)
                self.assertIn("+public change", diff)
                self.assertNotIn("hidden", diff)
                self.assertNotIn("hidden", search)
                self.assertTrue(files.endswith("(no files)"))
                self.assertIn("Directory access denied", read)
                self.assertNotIn("private marker", str(replies))

    def test_review_cli_sends_same_pinned_evidence_to_provider(self):
        # Both CLI paths compare the supplied commits even with unrelated history.
        base = self.git("commit-tree", self.base + "^{tree}", "-m", "unrelated base")
        steps = [{"call": "git_diff", "args": {"path": "src/file.txt"}}, {"text": "Reviewed"}]
        runs = []
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for flags in ([], ["--worker"]):
                with running_provider(steps) as provider:
                    path = provider.write_config(self.root, access='[worker]\ntype="ssh"\nhost="example-host"\n')
                    args = ["review", base, self.head, "--config", str(path),
                            "--workspace", str(self.root), *flags]
                    with patch("mundane.remote_worker.ssh_command", return_value=LOCAL):
                        self.assertEqual(main(args), 0)
                    self.assertFalse(provider.steps)
                    runs.append(provider.requests)
        self.assertEqual(*runs)
        self.assertIn(base, str(runs[1]))
        self.assertIn("base guidance", str(runs[1]))
        self.assertIn("+new", str(runs[1]))
        self.assertNotIn("uncommitted", str(runs[1]))

    def test_pinned_review_and_reconnect(self):
        sibling = self.git("commit-tree", "HEAD^{tree}", "-p", self.base, "-m", "sibling")
        with (patch("mundane.remote_worker.ssh_command", return_value=LOCAL), redirect_stderr(io.StringIO()),
              connect(settings(self.root), MODEL, sibling, "HEAD", merge_base=True) as ws):
            self.assertEqual(ws.base, self.base)
            self.assertEqual(ws.head, self.head)
            self.assertIn("base guidance", ws.guidance)
            self.assertNotIn("edit_file", ws.tools)
            self.assertIn("src/file.txt", ws.changed)
            self.git("add", "src/file.txt")
            self.git("commit", "-qm", "moved")
            worker = ws.tools["git_read_file"].worker
            self.assertFalse(worker.request["merge_base"])
            channel = worker.channel
            with patch.object(channel, "exchange", side_effect=Disconnected("lost reply")):
                result = execute(ws, "git_read_file", revision="head", path="src/file.txt")
            self.assertIsNot(worker.channel, channel)
            self.assertIn("1: old", execute(ws, "git_read_file", revision="base", path="src/file.txt"))
            self.assertIn("1: new", result)
            self.assertNotIn("uncommitted", result)
