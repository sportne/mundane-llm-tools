"""Replace the container runtime with an isolated Python process and record its lifecycle."""

import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from unittest.mock import Mock, patch

from mundane import interaction, terminal
from mundane.chat import prepare_chat
from mundane.config import WorkerSettings
from mundane.diagnostics import Diagnostics
from mundane.remote_worker import Worker
from mundane.worker_transport import Channel, Disconnected
from mundane.workspace import WorkspaceError
from scratch import scratch_workspace
from test_ssh import MODEL, execute


LOG = """
import json, os, sys
with open("events", "a", encoding="utf-8") as log:
    print(json.dumps([*sys.argv[1:4], os.getenv("MUNDANE_SECRET")]), file=log)
"""
LAUNCH = LOG + """
assert sys.argv[4:-1] == ["python3", "-I", "-u", "-c"]
exec(sys.argv[-1])
"""


def command(script, label="start"):
    return (sys.executable, "-I", "-u", "-c", script, label, "{id}", "source={workspace}")


class CommandWorkerTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
        self.host = root / "path with spaces & {id}"
        self.host.mkdir()
        (self.host / "readme").write_text("present")
        self.events = root / "events"
        self.enterContext(patch.dict(os.environ, MUNDANE_SECRET="private"))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.config = WorkerSettings("command:example", "python3", str(self.host),
                                     {"readable_dirs": ["."]}, root / "config.toml", 0,
                                     credentials=("MUNDANE_SECRET",), host_workspace=self.host,
                                     command=command(LAUNCH), cleanup=command(LOG, "cleanup"))

    def start(self, config=None, model=MODEL, **options):
        worker = Worker(config or self.config, model, None, None, **options)
        self.addCleanup(worker.close)
        workspace = worker.start()
        if options.get("chat"):
            workspace.tools = prepare_chat(workspace, Diagnostics(), {}, None)
        return workspace

    def configured(self, script="print('test')", *, permission="allow", timeout=5, **changes):
        job = dict(argv=[sys.executable, "-I", "-c", script], description="Test fixed command",
                   timeout_seconds=timeout, output_limit=1000, permission=permission, writes=False)
        return replace(self.config, commands={"chat": {"probe": job}}, **changes)

    def calls(self):
        events = []
        for line in self.events.read_text(encoding="utf-8").splitlines():
            label, run_id, source, secret = json.loads(line)
            self.assertEqual(source, f"source={self.host}")
            self.assertIsNone(secret)
            events.append((label, run_id))
        return events

    def test_regular_close_no_cleanup_and_reconnect_fresh_id(self):
        workspace = self.start()
        first = workspace.remote.channel.run_id
        workspace.remote.close()
        self.assertIn("present", execute(workspace, "read_file", path="readme"))
        second = workspace.remote.channel.run_id
        self.assertNotEqual(first, second)
        workspace.remote.close()
        self.assertEqual(self.calls(), [("start", first), ("start", second)])

    def test_masked_destination_on_connect_reconnect_and_approval(self):
        config = self.configured(permission="ask")
        approve = Mock(return_value=True)
        with patch.dict(os.environ, MUNDANE_SECRET=self.host.name):
            workspace = self.start(config, chat=True, approve_command=approve)
            workspace.remote.close()
            with self.assertRaisesRegex(ValueError, "configured credential"):
                execute(workspace, "probe")
            approve.assert_not_called()
        self.assertNotIn(self.host.name, self.err.getvalue())
        self.assertIn("[redacted]", self.err.getvalue())

    def test_worker_never_receives_a_credential_in_a_command_definition(self):
        config = self.configured("print('private')")
        with self.assertRaisesRegex(ValueError, "configured credential"):
            self.start(config, chat=True)
        self.assertFalse(self.events.exists())

    def test_argument_overrides_rejected_on_both_sides_and_catalog_pinned(self):
        config = self.configured(permission="ask")
        approve = Mock(return_value=False)
        workspace = self.start(config, chat=True, approve_command=approve)
        worker = workspace.remote
        self.assertEqual(worker.request["chat_commands"]["probe"].keys(),
                         {"argv", "timeout_seconds", "output_limit", "writes"})
        for extra in (dict(argv=["x"]), dict(command="x"), dict(directory=".."), dict(timeout_seconds=4)):
            with self.assertRaisesRegex(ValueError, "Unknown tool argument"):
                execute(workspace, "probe", **extra)
            self.assertIn("error", worker.channel.exchange(dict(chat_command="probe", **extra)))
        self.assertIn("error", worker.channel.exchange(dict(chat_command="missing")))
        self.assertIn("error", worker.channel.exchange(dict(tool="run_command", arguments={"command": "x"})))
        approve.assert_not_called()
        worker.close()
        worker.request["chat_commands"]["probe"]["argv"][-1] = "print('changed')"
        with self.assertRaisesRegex(WorkspaceError, "workspace changed"):
            execute(workspace, "probe")
        approve.assert_not_called()

    def test_shared_worker_keeps_chat_and_merge_commands_separate(self):
        config = self.configured("print('chat')")
        merge = {"verify": self.configured("print('merge')").commands["chat"]["probe"]}
        workspace = self.start(config, chat=True, merge_commands=merge)
        worker = workspace.remote
        self.assertNotIn("verify", workspace.tools)
        self.assertIn("error", worker.channel.exchange({"chat_command": "verify"}))
        self.assertEqual(json.loads(execute(workspace, "probe"))["output"].strip(), "chat")
        check = dict(name="probe", directory=".", expected=str(self.host))
        self.assertIn("not_started", worker.channel.exchange(dict(merge="check", arguments=check))["result"])
        check["name"] = "verify"
        self.assertIn("error", worker.channel.exchange(dict(merge="check", arguments=dict(check, output_limit=99))))
        self.assertEqual(worker.channel.exchange(dict(merge="check", arguments=check))["result"]["output"].strip(),
                         "merge")

    def test_uncertain_save_blocks_chat_command_before_approval(self):
        approve = Mock(return_value=True)
        workspace = self.start(self.configured(permission="ask"), chat=True, approve_command=approve)
        workspace.remote.uncertain = "readme"
        with self.assertRaisesRegex(WorkspaceError, "uncertain write"):
            execute(workspace, "probe")
        approve.assert_not_called()

    def test_interrupt_at_live_footer_boundaries(self):
        config = self.configured("open('marker', 'w').close()")
        workspace = self.start(config, chat=True)
        with patch("mundane.remote_worker.waiting", side_effect=interaction.Cancelled):
            with self.assertRaises(interaction.Cancelled):
                execute(workspace, "probe")
        self.assertFalse((self.host / "marker").exists())
        self.assertNotIn("outcome unknown", self.err.getvalue())

        @contextmanager
        def final_poll(label):
            yield
            print("footer cleared", file=sys.stderr)
            raise KeyboardInterrupt

        with patch("mundane.remote_worker.waiting", final_poll), self.assertRaises(KeyboardInterrupt):
            execute(workspace, "probe")
        self.assertTrue((self.host / "marker").exists())
        self.assertIn("footer cleared\nCommand outcome unknown", self.err.getvalue())
        self.assertIsNone(workspace.remote.channel)

    def test_startup_validation_failure_cleans_its_own_worker(self):
        running = self.start()
        with self.assertRaisesRegex(WorkspaceError, "existing directory"):
            self.start(replace(self.config, workspace=str(self.host / "missing")))
        first, second, cleanup = self.calls()
        self.assertNotEqual(first, second)
        self.assertEqual(cleanup, ("cleanup", second[1]))
        self.assertIn("present", execute(running, "read_file", path="readme"))

    def test_startup_reports_launcher_status_without_stderr(self):
        script = LOG + "print('private details', file=sys.stderr); sys.exit(39)"
        with self.assertRaisesRegex(Disconnected, "exit code 39") as error:
            self.start(replace(self.config, command=command(script)))
        for hint in ("worker.command", "image", "mount", "worker.python", "temporary directory"):
            self.assertIn(hint, str(error.exception))
        self.assertNotIn("private details", str(error.exception) + self.err.getvalue())

    def test_cancel_stops_foreground_command_and_reports_failed_cleanup(self):
        config = self.configured("exec(open('job.py').read())", timeout=10,
                                 cleanup=command(LOG + "sys.exit(7)", "cleanup"))
        ws = self.start(config, chat=True)
        channel = ws.remote.channel
        (self.host / "job.py").write_text("""
from pathlib import Path
import time
Path("started").touch()
time.sleep(1)
Path("finished").touch()
""")
        stop = Mock(spec=threading.Event)
        stop.is_set.side_effect = (self.host / "started").exists
        with interaction.using(terminal, stop), self.assertRaises(interaction.Cancelled):
            execute(ws, "probe")
        self.assertIsNone(ws.remote.channel)
        self.assertEqual(channel.process.returncode, 0)
        self.assertEqual(self.calls()[-1], ("cleanup", channel.run_id))
        self.assertIn(f"Worker {channel.run_id} cleanup", self.err.getvalue())
        self.assertFalse(list(self.host.parent.parent.glob("mundane-worker-*")))
        time.sleep(1.1)
        self.assertFalse((self.host / "finished").exists())

    def test_cleanup_interrupt_preserves_lost_command_warning_and_id(self):
        config = self.configured("print('once', file=open('marker', 'a'))")
        ws = self.start(config, chat=True)
        channel = ws.remote.channel
        exchange = channel.exchange

        def lose(message):
            self.assertIn("result", exchange(message))
            raise Disconnected("lost")

        with (patch.object(channel, "exchange", side_effect=lose),
              patch("subprocess.run", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt)):
            execute(ws, "probe")
        self.assertEqual((self.host / "marker").read_text().strip(), "once")
        self.assertEqual(self.err.getvalue().count("Command outcome unknown"), 1)
        self.assertIn(f"Worker {channel.run_id} cleanup", self.err.getvalue())

    def test_flushed_save_waits_for_surviving_writer_before_verification(self):
        self.cancel_save("late")

    def test_blocked_save_waits_for_surviving_writer_before_verification(self):
        self.cancel_save("late" * 500_000)

    def test_direct_launcher_can_verify_settled_save(self):
        self.cancel_save("late", direct=True)

    def test_interrupted_save_requires_a_terminal_reply_for_its_protocol(self):
        channel = self.start().remote.channel
        for port, reply in ((True, {"result": None}), (True, {"uncertain": "Check partial changes."}),
                            (False, {"result": "Saved readme."})):
            pending = Future()
            pending.set_result(reply)
            with self.subTest(reply=reply), patch.object(channel, "interrupted", pending):
                channel.require_settled("readme", port=port)
                with self.assertRaisesRegex(WorkspaceError, "restart Mundane"):
                    channel.require_settled("readme", port=not port)

    def test_eof_during_save_requires_confirmed_cleanup(self):
        access = dict(readable_dirs=["."], writable_dirs=["."], write_approval="never")
        for cleanup in ((), self.config.cleanup):
            with self.subTest(cleanup=bool(cleanup)):
                ws = self.start(replace(self.config, access=access, cleanup=cleanup))
                channel = ws.remote.channel
                with (patch.object(channel.process.stdout, "readline", return_value=b""),
                      self.assertRaisesRegex(WorkspaceError, "outcome unknown")):
                    execute(ws, "write_file", path="readme", content="late", overwrite=True)
                if cleanup:
                    execute(ws, "read_file", path="readme")
                    self.assertIsNone(ws.remote.uncertain)
                else:
                    with self.assertRaisesRegex(WorkspaceError, f"{channel.run_id} has stopped"):
                        execute(ws, "read_file", path="readme")
                    self.assertEqual(ws.remote.uncertain, "readme")

    def cancel_save(self, content, *, direct=False):
        # Pause the packaged worker immediately after it flushes its ready reply.
        # The wrapper can be killed while its child still holds both pipes.
        child = """
import builtins, sys, time
from pathlib import Path
emit = print
def pause(*args, **kwargs):
    emit(*args, **kwargs)
    if '"ready":' in args[0]:
        deadline = time.monotonic() + 12
        while not Path("release").exists():
            if time.monotonic() > deadline:
                sys.exit(1)
            time.sleep(0.01)
builtins.print = pause
exec(sys.argv[-1])
"""
        wrapper = f"import subprocess, sys; subprocess.run([sys.executable, '-I', '-u', '-c', {child!r}, sys.argv[-1]])"
        access = dict(readable_dirs=["."], writable_dirs=["."], write_approval="never")
        ws = self.start(replace(self.config, command=command(child if direct else wrapper), access=access, cleanup=()))
        channel = ws.remote.channel
        release = self.events.parent / "release"
        # For the small save, wait until flush has returned and readline
        # starts. For the large one stop during the blocked pipe write.
        stream, method = ((channel.process.stdout, "readline") if len(content) == 4
                          else (channel.process.stdin, "write"))

        def stopping():
            if direct and transfer.called:
                release.touch()
            return transfer.called

        stop = Mock(spec=threading.Event)
        stop.is_set.side_effect = stopping
        try:
            with (patch.object(stream, method, wraps=getattr(stream, method)) as transfer,
                  interaction.using(terminal, stop),
                  self.assertRaises(interaction.Cancelled)):
                execute(ws, "write_file", path="readme", content=content, overwrite=True)
            self.assertEqual(ws.remote.uncertain, "readme")
            if not direct:
                self.assertFalse(channel.interrupted.done())
                self.assertEqual((self.host / "readme").read_text(), "present")
                with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                    execute(ws, "read_file", path="readme")
                with self.assertRaisesRegex(WorkspaceError, "uncertain write"):
                    execute(ws, "write_file", path="readme", content="new", overwrite=True)
        finally:
            release.touch()
            channel.errors.join(timeout=4)
        self.assertIn("result", channel.interrupted.result(timeout=1))
        self.assertEqual((self.host / "readme").read_text(), content)
        self.assertIn("late", execute(ws, "read_file", path="readme"))
        self.assertIsNone(ws.remote.uncertain)
        execute(ws, "write_file", path="readme", content="new", overwrite=True)
        self.assertEqual((self.host / "readme").read_text(), "new")

    def test_blocked_writer_never_waits_for_a_wrappers_child_to_read(self):
        # This wrapper's child inherits both pipes. It only starts reading
        # after close() returns and then needs EOF to release stdout.
        child = """
import os, sys, threading, time
from pathlib import Path
timer = threading.Timer(8, os._exit, args=(1,))
timer.start()
Path("ready").touch()
while not Path("release").exists():
    time.sleep(0.01)
sys.stdin.buffer.read()
Path("eof").touch()
timer.cancel()
"""
        wrapper = f"import subprocess, sys; subprocess.run([sys.executable, '-I', '-c', {child!r}])"
        channel = Channel([sys.executable, "-I", "-c", wrapper], 5, run_id="test", cwd=self.host)
        stop = Mock(spec=threading.Event)
        stop.is_set.side_effect = (self.host / "ready").exists
        try:
            with interaction.using(terminal, stop), self.assertRaises(interaction.Cancelled):
                channel.exchange({}, b"x" * 2_000_000)
        finally:
            channel.close()
            (self.host / "release").touch()
        channel.errors.join(timeout=3)
        self.assertTrue((self.host / "eof").exists())
        self.assertFalse(channel.errors.is_alive())

    def test_cancel_and_timeout_while_waiting_for_startup(self):
        config = replace(self.config, command=command(LOG + "import time; time.sleep(60)"))
        with self.assertRaisesRegex(Disconnected, "timed out"):
            self.start(config, replace(MODEL, timeout_seconds=1))
        # Cancel during the next exchange once the second launch has been recorded.
        stop = Mock(spec=threading.Event)
        stop.is_set.side_effect = lambda: self.events.read_bytes().count(b"\n") >= 3
        with interaction.using(terminal, stop), self.assertRaises(interaction.Cancelled):
            self.start(config)
        first, cleanup1, second, cleanup2 = self.calls()
        self.assertEqual(cleanup1, ("cleanup", first[1]))
        self.assertEqual(cleanup2, ("cleanup", second[1]))
        self.assertNotEqual(first, second)

    def test_cleanup_timeout_warns_without_masking_the_failure(self):
        script = LOG + """
stream = sys.stdin.buffer
stream.read(json.loads(stream.readline())['size'])
print('private banner')
"""
        config = replace(self.config, command=command(script))
        with (patch("subprocess.run", side_effect=subprocess.TimeoutExpired("cleanup", 10)) as cleanup,
              self.assertRaisesRegex(Disconnected, "Invalid Command worker reply") as error):
            self.start(config)
        self.assertEqual(cleanup.call_args.kwargs["timeout"], 10)
        self.assertIn(self.calls()[0][1], self.err.getvalue())
        self.assertNotIn("private", str(error.exception) + self.err.getvalue())

    def test_executable_under_host_workspace_rejected_before_launch(self):
        program = self.host / ("cleanup.exe" if os.name == "nt" else "cleanup")
        program.touch(mode=0o755)
        with self.assertRaisesRegex(WorkspaceError, "outside the host workspace"):
            self.start(replace(self.config, cleanup=(str(program),)))
        self.assertFalse(self.events.exists())

    def test_command_approval_and_lost_reply_are_never_replayed(self):
        config = self.configured("print('once', file=open('out', 'a'))", permission="ask", timeout=30)
        self.assertNotIn("probe", self.start(config).tools)
        approve = Mock(side_effect=[False, True])
        ws = self.start(config, chat=True, approve_command=approve)
        channel = ws.remote.channel
        run_id = channel.run_id
        exchange = channel.exchange

        def lose(request):
            self.assertGreater(channel.timeout, 30)
            self.assertIn("result", exchange(request))
            raise Disconnected("Lost reply.")

        with patch.object(channel, "exchange", side_effect=lose) as dispatch:
            self.assertIn("declined", execute(ws, "probe"))
            dispatch.assert_not_called()
            with self.assertRaisesRegex(WorkspaceError, "outcome unknown"):
                execute(ws, "probe")
            dispatch.assert_called_once()
        self.assertIn(self.host.name, approve.call_args.args[1])
        self.assertEqual((self.host / "out").read_text().strip(), "once")
        self.assertIsNone(ws.remote.channel)
        self.assertEqual(self.calls()[-1], ("cleanup", run_id))
        self.assertIn("present", execute(ws, "read_file", path="readme"))
        self.assertNotEqual(run_id, ws.remote.channel.run_id)
