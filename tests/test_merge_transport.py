"""Exercise Merge's transport boundary with the shipped isolated worker."""

import io
import json
import subprocess
import sys
import unittest
from concurrent.futures import Future
from contextlib import closing, redirect_stderr
from unittest.mock import Mock, patch

from mundane.access import Access
from mundane.client import Client
from mundane.merge import changes
from mundane.merge.host import CheckNotStarted, Files, checks, fingerprint
from mundane.merge.remote import RemoteFiles
from mundane.remote_worker import Worker
from mundane.worker_transport import Disconnected, encode
from mundane.workspace import WorkspaceError
from port_case import command as definition
from scratch import scratch_workspace
from test_ssh import LOCAL, MODEL, settings


class MergeTransport(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        commands = checks({"verify": definition([sys.executable, "-I", "-c", "print('ok')"])})
        self.worker = self.enterContext(closing(Worker(settings(self.root), MODEL, None, None,
                                                        approve=self.fail, merge_commands=commands)))
        self.target = self.root / "target"
        self.target.write_bytes(b"old\n")
        self.edit = dict(name="target", original="old\n", proposed="new\n", donors=[], guard=None,
                         snapshots=[["target", fingerprint("old\n")]])

    def start(self):
        self.workspace = self.worker.start()
        return RemoteFiles(self.worker, self.workspace)

    def test_series_guard_precedes_write_confirmation(self):
        self.start()
        self.edit["snapshots"].append(["other", fingerprint("previous")])
        reply = self.worker.channel.exchange(dict(merge="apply", arguments=self.edit))
        self.assertIn("other", reply["error"])
        self.assertIn("Replan", reply["error"])
        self.assertEqual(self.target.read_bytes(), b"old\n")

    def test_queued_confirmation_followed_by_eof_cannot_write(self):
        # Send one complete exchange and close the controller pipe. By the time
        # the worker finishes its guards the queued approval has no live owner.
        data = self.worker.payload
        request = (encode(dict(self.worker.request, size=len(data))) + data
                   + encode(dict(merge="apply", arguments=self.edit)) + encode({"approved": True}))
        result = subprocess.run(LOCAL, input=request, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        ready, proposal, rejected = map(json.loads, result.stdout.splitlines())
        self.assertIn("ready", ready)
        self.assertEqual(proposal["proposal"]["name"], "target")
        self.assertIn("unchanged", rejected["error"])
        self.assertEqual(self.target.read_bytes(), b"old\n")

    def test_unreadable_series_member_identifies_path_and_recovery(self):
        files = self.start()
        self.target.write_bytes(b"binary\0data")
        with self.assertRaisesRegex(ValueError, "target.*Binary file.*replan"):
            files.series(self.edit["snapshots"])

    def test_collect_has_own_timeout_and_no_repeat_on_timeout(self):
        files = self.start()
        channel = self.worker.channel
        exchange = channel.exchange
        observed = []

        def record(message):
            observed.append(channel.timeout)
            return exchange(message)

        options = dict(mode="text", text="description")
        with patch.object(channel, "exchange", side_effect=record):
            files.collect(options)
            files.read("target")
        self.assertGreaterEqual(observed[0], 300)
        self.assertEqual(observed[1], MODEL.timeout_seconds)
        with patch.object(channel, "exchange", side_effect=Disconnected("SSH worker reply timed out.")):
            with self.assertRaisesRegex(Disconnected, "timed out"):
                files.collect(options)
        self.assertIsNone(self.worker.channel)

    def test_outstanding_write_stops_check_before_prompt_or_checkpoint(self):
        files = self.start()
        self.worker.uncertain = "target"
        ask, save = Mock(), Mock()
        with self.assertRaisesRegex(CheckNotStarted, "target"):
            changes.check(dict(directory="."), dict(name="verify"), Client(MODEL), files, ask, save)
        ask.assert_not_called()
        save.assert_not_called()

    def test_recovery_read_must_start_after_approval_settles(self):
        files = self.start()
        channel = self.worker.channel
        exchange = channel.exchange
        pending = Future()

        def interrupt(message):
            if message == {"approved": True}:
                channel.interrupted = pending
                channel.close_input()
                raise Disconnected("Lost approval.")
            return exchange(message)

        with patch.object(channel, "exchange", interrupt), self.assertRaisesRegex(WorkspaceError, "unknown"):
            files.apply(**self.edit)
        with patch.object(files, "_read") as read, self.assertRaisesRegex(WorkspaceError, "still be writing"):
            files.read("target", recovering=True)
        read.assert_not_called()
        self.assertEqual(self.worker.uncertain, "target")
        pending.set_result({"error": "Unconfirmed"})
        self.assertEqual(files.read("target", recovering=True), "old\n")
        self.assertIsNone(self.worker.uncertain)

    def test_prelaunch_failures_are_distinct_from_lost_results(self):
        files = self.start()
        local = Files(Access(self.root, (self.root,), (), None), files.commands)
        for host in (local, files):
            with self.assertRaisesRegex(CheckNotStarted, "directory changed"):
                host.check("verify", ".", "wrong directory")
        self.worker.close()
        with patch.object(self.worker, "start", side_effect=WorkspaceError("offline")):
            with self.assertRaisesRegex(CheckNotStarted, "offline"):
                files.check("verify", ".", str(self.root))

    def test_lost_connection_before_launch_marks_checkpoint_not_run(self):
        files = self.start()
        record = dict(directory=".", items=[])
        states = []

        def save():
            states.append(record["checks"][-1]["status"])
            self.worker.close()

        with patch.object(self.worker, "start", side_effect=WorkspaceError("offline")):
            with self.assertRaisesRegex(CheckNotStarted, "offline"):
                changes.check(record, dict(name="verify"), Client(MODEL), files, lambda _: True, save)
        self.assertEqual(states, ["unknown", "not run"])

    def test_changed_definition_cannot_run_an_earlier_pinned_check(self):
        files = self.start()
        files.commands["verify"]["argv"][-1] = "print('different')"
        with patch.object(self.worker.channel, "exchange", side_effect=AssertionError):
            with self.assertRaisesRegex(CheckNotStarted, "changed"):
                files.check("verify", ".", str(self.root))
