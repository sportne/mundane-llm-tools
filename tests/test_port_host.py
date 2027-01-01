"""Exercise the same port operations directly and through the packaged worker."""

import io
import json
import os
import sys
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from fake_provider import running_provider
from mundane import interaction, terminal
from mundane.__main__ import main
from mundane.access import Access
from mundane.port import changes, checks, planning, store
from mundane.port.host import FINGERPRINT_BATCH, connect
from mundane.worker_transport import Disconnected, archive
from mundane.tools import tool_schemas
from mundane.workspace import WorkspaceError
from port_case import baseline_config, command, done, passed
from scratch import scratch_workspace
from test_access import link_directory
from test_ssh import LOCAL, execute, settings


class PortHostTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        self.target.mkdir()
        (self.source / "code").write_text("source")
        (self.root / "outside.log").write_text("diagnostic")
        self.remote = replace(settings(self.root), config=self.root.parent / "config.toml")
        self.local = Access(self.root, (self.root,), (self.target,), self.root / "config.toml")
        self.commands = {"build": command([sys.executable, "-c", "import os; print(os.getcwd())"]),
                         "lint": command([sys.executable, "-c", "print('lint')"])}
        self.local = replace(self.local, commands={"port": self.commands})
        self.remote = replace(self.remote, commands={"port": self.commands})

    def open(self, remote=True):
        host = self.enterContext(connect(self.remote if remote else self.local, baseline=["build"]))
        host.prepare("source", "target")
        return host

    def test_large_manual_edits_keep_bounded_evidence_near_the_change(self):
        for separator in ("\n", "\r", "\u2028"):
            prefix = ("progress" + separator) * 75000
            state = dict(files={"target/view": prefix + "old"}, revision=0, components=[])
            with patch("difflib.unified_diff", side_effect=AssertionError):
                changes.observe_file(state, "target/view", prefix + "new")
            self.assertEqual(state["revision"], 1)
            excerpt = state["manual"]["target/view"]
            self.assertLessEqual(len(excerpt), 3000)
            self.assertIn("old", excerpt)
            self.assertIn("new", excerpt)

    def test_only_host_modules_shipped(self):
        with zipfile.ZipFile(io.BytesIO(archive(port=True))) as payload:
            names = {Path(p).stem for p in payload.namelist() if p.startswith("mundane/port/")}
            self.assertEqual(names, {"__init__", "host", "tools"})
            self.assertIn("mundane/execution.py", payload.namelist())
            self.assertNotIn("mundane/config.py", payload.namelist())

    def test_dry_run_then_resume_with_remote_baseline_and_conversion(self):
        plan = {"components": [{"id": "view", "description": "Port view",
                                "sources": ["source/code"], "targets": ["target/view"]}]}
        provider = self.enterContext(running_provider([
            {"call": "read_file", "args": {"path": "source/code"}}, {"call": "submit_plan", "args": plan},
            {"call": "save_target", "args": {"path": "target/view", "content": "converted"}},
            done("Updated view."), passed("Checked."), passed("Complete.")]))
        probe = [sys.executable, "-c", "from pathlib import Path; assert not Path('view').exists(); "
                 "Path('baseline').touch()"]
        config = provider.write_config(self.root.parent, access=(
            f'writable_dirs=["target"]\n[worker]\ntype="ssh"\nhost="box"\nworkspace={json.dumps(str(self.root))}\n'
            + baseline_config("build", probe)))
        prefix = ["port", "--worker", "--config", str(config)]
        with (redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()),
              patch("sys.stdin", io.StringIO("Port view\nextend\nsave\n"))):
            self.assertEqual(main([*prefix, "--source", "source", "--target", "target", "--dry-run"]), 0)
        self.assertEqual(list(self.target.iterdir()), [])
        checkpoint, = (self.root.parent / ".mundane-llm-tools/ports").glob("*/migration.json")
        self.assertNotIn("baseline_plan", json.loads(checkpoint.read_text())["state"])
        with (redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()),
              patch("sys.stdin", io.StringIO("approve\nautomatic\ndestination\nyes\nyes\n"))):
            self.assertEqual(main([*prefix, "--resume", "target"]), 0)
        self.assertTrue((self.target / "baseline").exists())
        self.assertEqual((self.target / "view").read_text(), "converted")
        self.assertFalse(provider.steps)

    def test_stage_parity_and_commands(self):
        local, remote = self.open(False), self.open()
        for stage in ("planning", "review", "baseline", "conversion", "repair"):
            with self.subTest(stage=stage):
                local.stage(stage)
                remote.stage(stage)
                self.assertEqual(tool_schemas(local.workspace.tools), tool_schemas(remote.workspace.tools))
                for host in (local, remote):
                    if stage in ("planning", "review"):
                        with self.assertRaises((ValueError, PermissionError)):
                            host.command("build")
                    if stage in ("planning", "review", "baseline"):
                        with self.assertRaises((ValueError, PermissionError)):
                            host.apply("target/code", None, "blocked")
                        with self.assertRaises((ValueError, PermissionError)):
                            host.command("lint")
                        self.assertFalse((self.target / "code").exists())
                    else:
                        self.assertEqual(host.command("lint")["status"], "passed")
                    if stage == "baseline":
                        result = host.command("build")
                        self.assertEqual(result["status"], "passed", result)
                        self.assertEqual(Path(result["output"].strip()), self.target)
                    with self.assertRaises((ValueError, PermissionError)):
                        host.command("unknown")
                    self.assertIn("source", execute(host.workspace, "read_file", path="source/code"))
                    self.assertEqual(host.log("outside.log"), "diagnostic")
                    with self.assertRaises((ValueError, PermissionError)):
                        execute(host.workspace, "read_file", path="outside.log")

    def test_worker_rejects_extra_arguments_and_unavailable_operations(self):
        host = self.open()
        self.assertEqual(host.identity["baseline"], ["build"])
        self.assertEqual(set(host.identity["commands"]["build"]), {"argv", "writes", "timeout_seconds", "output_limit"})
        host.stage("conversion")
        for message in ({"op": "command", "name": "build", "argv": []},
                        {"op": "command", "name": "build", "timeout_seconds": 1},
                        {"op": "command", "name": "build", "output_limit": 12},
                        {"op": "apply", "path": "target/file", "original": None, "proposed": "x", "extra": 1},
                        {"op": "fingerprints", "paths": ["target/file", "outside.log"]},
                        {"op": "fingerprints", "paths": ["target/file"] * (FINGERPRINT_BATCH + 1)},
                        {"op": "fingerprints", "paths": [None]},
                        {"op": "tool", "name": "edit_file", "arguments": {}},
                        {"op": "stage", "name": "chat"},
                        {"op": "shell"}):
            with self.subTest(message=message):
                self.assertIn("error", host.channel.exchange(message))
        self.assertEqual(list(self.target.iterdir()), [])

    def test_remote_check_observes_unchanged_targets_in_batches(self):
        host = self.open()
        paths = [f"target/file{i}" for i in range(FINGERPRINT_BATCH + 1)]
        for path in paths:
            (self.root / path).write_bytes(b"text\r\n")
        with store.create(host, "app", "source", "target") as record:
            record.state.update(baseline={}, baseline_decision=True, revision=0, components=[],
                                files=dict.fromkeys(paths, "text\r\n"))
            host.stage("conversion")
            with patch.object(host, "_exchange", wraps=host._exchange) as exchange:
                checks.run(record, host, "lint", lambda _: "yes")
            self.assertEqual([c.args[0] for c in exchange.call_args_list],
                             ["fingerprints", "fingerprints", "command", "fingerprints", "fingerprints"])
            self.assertTrue(checks.current(record, record.state["checks"][-1]))

    def test_remote_observation_fetches_new_and_changed_targets_only(self):
        host = self.open()
        paths = ["target/absent", "target/empty", "target/stable", "target/text", "target/new"]
        (self.target / "empty").touch()
        (self.target / "text").write_bytes(b"line\r\n")
        (self.target / "stable").write_bytes(b"same")
        with store.create(host, "app", "source", "target") as record:
            record.state.update(revision=0, components=[])
            changes.observe(record, host, paths[:-1])
            (self.target / "absent").touch()
            (self.target / "empty").unlink()
            (self.target / "text").write_bytes(b"line\n")
            with patch.object(host, "read", wraps=host.read) as read:
                changes.observe(record, host, paths)
            self.assertEqual([c.args[0] for c in read.call_args_list], [paths[i] for i in (0, 1, 3, 4)])
        with store.resume(host, "app") as record:
            self.assertEqual(record.state["revision"], 3)
            self.assertEqual(record.state["files"], dict(zip(paths, ["", None, "same", "line\n", None])))
            with patch.object(host, "_exchange", return_value=[]), self.assertRaises(WorkspaceError):
                changes.refresh_files(record, host)

    def test_baseline_membership_and_writes_enforced_on_both_hosts(self):
        self.commands["format"] = command(["formatter"], writes=True)
        for settings, error in ((self.local, ValueError), (self.remote, WorkspaceError)):
            for baseline in (["unknown"], ["format"], ["lint", "lint"]):
                with self.subTest(settings=settings, baseline=baseline), self.assertRaisesRegex(error, baseline[0]):
                    with connect(settings, baseline=baseline):
                        self.fail("Invalid baseline accepted")
            with connect(settings, baseline=["lint"]) as host:
                host.prepare("source", "target")
                host.stage("baseline")
                with self.assertRaises(ValueError):
                    host.command("build")
                self.assertEqual(host.command("lint")["status"], "passed")

    def test_worker_rechecks_baseline_and_definitions_on_reconnect(self):
        host = self.open()
        host.baseline = ("lint",)
        with self.assertRaisesRegex(WorkspaceError, "permissions changed"):
            host.reconnect()
        host.baseline = ("build",)
        host.commands["lint"]["timeout_seconds"] = 2
        with self.assertRaisesRegex(WorkspaceError, "permissions changed"):
            host.reconnect()

    def test_failed_reconnect_before_baseline_dispatch_keeps_entry_eligible(self):
        host = self.open()

        def disconnect(prompt):
            self.assertEqual(prompt.kind, "command")
            host.channel.process.kill()
            host.channel.process.wait(timeout=10)
            return "yes"

        with store.create(host, "app", "source", "target") as record:
            with (patch.object(host, "_start", side_effect=Disconnected("offline")),
                  patch.object(host, "_send", wraps=host._send) as send,
                  self.assertRaisesRegex(WorkspaceError, "Command not sent.*offline")):
                checks.baseline(record, host, disconnect)
            self.assertNotIn("command", [entry.args[0] for entry in send.call_args_list])
            self.assertNotIn("command_pending", record.state)
            self.assertEqual(record.state["baseline"], {})
        reopened = self.open()
        with store.resume(reopened, "app") as record:
            self.assertTrue(checks.reconcile(record, self.fail))
            self.assertTrue(checks.baseline(record, reopened, self.fail))
            self.assertEqual(record.state["baseline"]["build"]["status"], "passed")

    def test_plan_masks_host_label_without_authorizing_a_masked_preview(self):
        self.remote = replace(self.remote, credentials=("PORT_HOST_LABEL",))
        with patch.dict(os.environ, PORT_HOST_LABEL=self.remote.host):
            host = self.open()
            with store.create(host, "app", "source", "target") as record:
                record.state.update(objective="convert", tests="none", components=[])
                self.assertIn("Project commands on [redacted]", planning.display(record))
                record.save()
            with store.resume(host, "app") as record:
                self.assertNotIn(self.remote.host, planning.display(record))
                with patch.object(host, "command", side_effect=AssertionError):
                    self.assertTrue(checks.baseline(record, host, self.fail))
                self.assertIn("credentials", record.state["baseline"]["build"]["reason"])

    def test_nested_creation_then_stale_repair_and_no_link_writes(self):
        link_directory(self.source, self.target / "linked")
        for remote in (False, True):
            host = self.open(remote)
            with self.assertRaises((PermissionError, ValueError)):
                host.log("target/linked/code")
            host.stage("conversion")
            name = f"target/{remote}/pkg/View.java"
            self.assertIsNone(host.read(name))
            host.apply(name, None, "one\r\n")
            self.assertEqual(host.read(name), "one\r\n")
            host.stage("repair")
            host.apply(name, "one\r\n", "two")
            with self.assertRaisesRegex(ValueError, "Stale"):
                host.apply(name, "one\r\n", "bad")
            self.assertEqual(host.read(name), "two")
            for path in ("source/new", "target/linked/new", "target/linked/deep/new",
                         "target/.mundane/config.toml", "target/../file", "target/.git/config"):
                with self.subTest(path=path), self.assertRaises((PermissionError, ValueError)):
                    host.apply(path, None, "bad")
        self.assertEqual(list(self.source.iterdir()), [self.source / "code"])
        self.assertFalse((self.target / ".mundane").exists())

    def test_disabled_remote_writes(self):
        self.remote.access["write_approval"] = "disabled"
        host = self.open()
        host.stage("conversion")
        with self.assertRaises(ValueError):
            host.apply("target/sub/file", None, "bad")
        self.assertFalse((self.target / "sub").exists())

    def test_populating_an_empty_target_preserves_the_original_for_approval(self):
        path = "target/empty"
        file = self.target / "empty"
        for remote in (False, True):
            host = self.open(remote)
            file.write_bytes(b"")
            with self.subTest(remote=remote), store.create(host, str(remote), "source", "target") as record:
                record.state.update(mode="guided", write_policy="file", components=[], revision=0, current="app")
                host.stage("conversion")
                changes.observe(record, host, [path])
                proposal = changes.Change(path, "contents")
                save = changes.SaveTarget(record, host, self.fail, [path], approve=self.fail)
                with self.assertRaises(ValueError):
                    save.execute(None, replace(proposal, old_text="missing"))

                def race(name, old, new):
                    self.assertEqual((name, old, new), (path, "", "contents"))
                    file.write_bytes(b"manual")
                    return True

                save.approve = race
                self.assertIn("Stale", save.execute(None, proposal))
                self.assertEqual(file.read_bytes(), b"manual")
                file.write_bytes(b"")
                save.approve = lambda *args: True
                save.execute(None, proposal)
                self.assertEqual(file.read_bytes(), b"contents")

    def test_reconnect_with_current_stage_rechecks_grants(self):
        host = self.open()
        host.stage("conversion")
        host.channel.process.stdin.close()
        host.channel.process.wait(timeout=10)
        host.apply("target/file", None, "saved")
        host.channel.process.stdin.close()
        host.channel.process.wait(timeout=10)
        self.remote.access["writable_dirs"] = []
        with self.assertRaisesRegex(WorkspaceError, "permissions changed"):
            host.apply("target/file", "saved", "bad")
        self.assertEqual((self.target / "file").read_text(), "saved")

    def test_remote_approval_baseline_and_interrupted_repair(self):
        host = self.open()
        path = "target/file"
        (self.target / "file").write_text("before")
        with store.create(host, "app", "source", "target") as record:
            record.state.update(mode="guided", write_policy="file", components=[],
                                revision=0, current="app")
            changes.observe(record, host, [path])
            prompts = []

            def approve(question):
                prompts.append(question)
                return "yes"

            self.assertTrue(checks.baseline(record, host, approve))
            self.assertEqual(len(prompts), 1)
            self.assertEqual(record.state["baseline"]["build"]["status"], "passed")
            host.stage("repair")
            with patch.object(host.channel, "exchange", side_effect=AssertionError):
                reader = checks.ReadCheckOutput(record, host)
                result = checks.verification(record, host, include_ids=True)[0]
                page = reader.execute(None, reader.validate({"result_id": result["result_id"]}))
                self.assertEqual(Path(json.loads(page)["output"].strip()), self.target)
            save = changes.SaveTarget(record, host, self.fail, [path])
            args = save.validate({"path": path, "old_text": "before", "content": "after"})
            with patch("mundane.port.changes.confirm", return_value=False) as confirm:
                for target in ("", "absent", "e"):
                    with self.subTest(target=target), self.assertRaises(ValueError):
                        save.execute(None, replace(args, old_text=target))
                confirm.assert_not_called()
                self.assertEqual(host.read(path), "before")
                save.execute(None, args)
            self.assertEqual(host.read(path), "before")
            exchange = host.channel.exchange

            def lose_write(message):
                reply = exchange(message)
                if message["op"] == "apply":
                    raise Disconnected("Lost reply.")
                return reply

            with (patch("mundane.port.changes.confirm", return_value=True),
                  patch.object(host.channel, "exchange", lose_write), self.assertRaises(WorkspaceError)):
                save.execute(None, args)
            self.assertEqual(record.status, "unknown")
        reopened = self.open()
        with store.resume(reopened, "app") as record:
            changes.recover(record, reopened)
            self.assertEqual(record.status, "confirmed")
            self.assertEqual(record.state["files"][path], "after")
            self.assertTrue(checks.baseline(record, reopened, self.fail))
            self.assertFalse((self.root / ".mundane-llm-tools").exists())

    def test_lost_apply_or_command_reply_never_replays(self):
        self.commands["build"]["argv"] = [sys.executable, "-c", "open('runs','a').write('x')"]
        for operation in ("apply", "command"):
            host = self.open()
            host.stage("conversion")
            exchange = host.channel.exchange

            def lose(message):
                self.assertIn("result", exchange(message))
                raise Disconnected("Lost reply.")

            with patch.object(host.channel, "exchange", lose), self.assertRaises(WorkspaceError):
                if operation == "command":
                    host.command("build")
                else:
                    host.apply("target/out", None, "approved")
            with self.assertRaises(WorkspaceError):
                host.command("build")
        self.assertEqual((self.target / "out").read_text(), "approved")
        self.assertEqual((self.target / "runs").read_text(), "x")

    def test_recovery_waits_for_worker_before_stale_check(self):
        self.interrupt_apply("rb")

    def test_recovery_waits_for_worker_after_stale_check(self):
        self.interrupt_apply("w")

    def test_direct_worker_finishes_during_stop(self):
        self.interrupt_apply("w", direct=True)

    def interrupt_apply(self, mode, *, direct=False):
        # Arm only after the controller's preview. Pause the actual packaged
        # worker on its first comparison or immediately before truncation.
        child = """
import sys, time
from pathlib import Path
original = Path.open
def pause(path, mode="r", *args, **kwargs):
    if path.name == "file" and mode == sys.argv[1] and Path("armed").exists():
        Path("armed").rename("started")
        deadline = time.monotonic() + 15
        while not Path("release").exists():
            if time.monotonic() > deadline:
                sys.exit(1)
            time.sleep(0.01)
    return original(path, mode, *args, **kwargs)
Path.open = pause
exec(sys.argv[-1])
"""
        wrapper = ("import subprocess, sys; subprocess.run([sys.executable, '-I', '-u', '-c', "
                   f"{child!r}, sys.argv[1], sys.argv[-1]])")
        command = (sys.executable, "-I", "-u", "-c", child if direct else wrapper, mode)
        self.remote = replace(self.remote, command=command, host_workspace=self.root)
        host = self.open()
        channel = host.channel
        path = "target/file"
        file = self.root / path
        file.write_text("old")
        release = self.root.parent / "release"

        def approve(*args):
            (self.root.parent / "armed").touch()
            return True

        def stopping():
            if not (self.root.parent / "started").exists():
                return False
            if direct:
                release.touch()
            return True

        stop = Mock()
        stop.is_set.side_effect = stopping
        try:
            with store.create(host, "app", "source", "target") as record:
                record.state.update(mode="guided", write_policy="file", components=[], current="app", revision=0)
                host.stage("conversion")
                changes.observe(record, host, [path])
                save = changes.SaveTarget(record, host, self.fail, [path], approve=approve)
                with (redirect_stderr(io.StringIO()) as err, interaction.using(terminal, stop),
                      self.assertRaises(interaction.Cancelled)):
                    save.execute(None, changes.Change(path, "late", "old"))
                self.assertEqual(record.status, "unknown")
            host.reconnect()
            if not direct:
                self.assertIn(channel.run_id, err.getvalue())
                with store.resume(host, "app") as record:
                    self.assertEqual(host.read("source/code"), "source")
                    host.stage("conversion")
                    with patch.object(host.channel, "exchange", side_effect=AssertionError):
                        with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                            changes.recover(record, host)
                        with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                            changes.refresh_files(record, host)
                        with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                            host.apply("target/other", None, "unsafe")
                        with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                            host.command("build")
                    self.assertEqual(record.status, "unknown")
                    self.assertIn("pending_edit", record.state)
                    self.assertEqual(file.read_text(), "old")
                if mode == "rb":
                    file.write_text("external")
        finally:
            release.touch()
            channel.errors.join(timeout=4)
        reply = channel.interrupted.result(timeout=1)
        with store.resume(host, "app") as record:
            if mode == "rb":
                self.assertFalse(changes.recover(record, host, lambda prompt: "no"))
                self.assertEqual(record.status, "unknown")
                self.assertEqual(record.state["files"][path], "old")
                self.assertEqual(record.state["pending_edit"]["content"], "late")
                self.assertTrue(changes.recover(record, host, lambda prompt: "yes"))
            else:
                changes.recover(record, host, self.fail)
            self.assertEqual(record.status, "confirmed")
            if mode == "rb":
                self.assertIn("Stale", reply["error"])
                self.assertIn("Preserve", record.outcome)
                self.assertEqual(record.state["files"][path], "external")
            else:
                self.assertEqual(reply, {"result": None})
                self.assertEqual(record.state["files"][path], "late")
            host.stage("conversion")
            host.apply(path, file.read_text(), "new")
            self.assertEqual(file.read_text(), "new")

    def test_pre_dispatch_stop_does_not_block_future_saves(self):
        host = self.open()
        host.stage("conversion")
        stop = Mock()
        stop.is_set.return_value = True
        with interaction.using(terminal, stop), self.assertRaises(interaction.NotDispatched):
            host.apply("target/file", None, "unsent")
        host.reconnect()
        host.prepare("source", "target")
        host.stage("conversion")
        host.apply("target/file", None, "new")
        self.assertEqual(host.read("target/file"), "new")

    def test_eof_or_invalid_apply_reply_requires_manual_recovery(self):
        for reply in (b"", b'{"result":"saved"}\n', b'{"other":null}\n'):
            with self.subTest(reply=reply):
                host = self.open()
                host.stage("conversion")
                with (patch.object(host.channel.process.stdout, "readline", return_value=reply),
                      redirect_stderr(io.StringIO()) as err, self.assertRaises(WorkspaceError)):
                    host.apply("target/file", None, "uncertain")
                self.assertIn("restart Mundane", err.getvalue())
                host.reconnect()
                host.prepare("source", "target")
                with self.assertRaisesRegex(WorkspaceError, "restart Mundane"):
                    host.require_settled()
                with self.assertRaisesRegex(WorkspaceError, "restart Mundane"):
                    host.read("target/file")
