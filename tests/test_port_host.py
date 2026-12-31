"""Exercise the same port operations directly and through the packaged worker."""

import io
import json
import sys
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from mundane.access import Access
from mundane.port import changes, checks, store
from mundane.port.host import connect
from mundane.ssh_transport import Disconnected, archive
from mundane.tools import tool_schemas
from mundane.workspace import WorkspaceError
from port_case import done, passed
from scratch import scratch_workspace
from test_access import link_directory
from test_ssh import LOCAL, execute, settings


class PortHostTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(patch("mundane.ssh.ssh_command", return_value=LOCAL))
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.source.mkdir()
        self.target.mkdir()
        (self.source / "code").write_text("source")
        (self.root / "outside.log").write_text("diagnostic")
        self.remote = replace(settings(self.root), config=self.root.parent / "config.toml")
        self.local = Access(self.root, (self.root,), (self.target,), self.root / "config.toml")
        self.commands = {"build": [sys.executable, "-c", "import os; print(os.getcwd())"],
                         "lint": [sys.executable, "-c", "print('lint')"]}

    def open(self, remote=True):
        host = self.enterContext(connect(self.remote if remote else self.local, self.commands))
        host.prepare("source", "target")
        return host

    def test_only_host_modules_shipped(self):
        with zipfile.ZipFile(io.BytesIO(archive(port=True))) as payload:
            names = {Path(p).stem for p in payload.namelist() if p.startswith("mundane/port/")}
            self.assertEqual(names, {"__init__", "host", "tools", "runner"})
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
            f'writable_dirs=["target"]\n[ssh]\nhost="box"\nworkspace={json.dumps(str(self.root))}\n'
            f'[port.commands]\nbuild={json.dumps(probe)}\n'))
        prefix = ["port", "--ssh", "--config", str(config)]
        with (redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()),
              patch("sys.stdin", io.StringIO("Port view\nextend\nsave\n"))):
            self.assertEqual(main([*prefix, "--source", "source", "--target", "target", "--dry-run"]), 0)
        self.assertEqual(list(self.target.iterdir()), [])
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
        host.stage("conversion")
        for message in ({"op": "command", "name": "build", "argv": []},
                        {"op": "apply", "path": "target/file", "original": None, "proposed": "x", "extra": 1},
                        {"op": "tool", "name": "edit_file", "arguments": {}},
                        {"op": "stage", "name": "chat"},
                        {"op": "shell"}):
            with self.subTest(message=message):
                self.assertIn("error", host.channel.exchange(message))
        self.assertEqual(list(self.target.iterdir()), [])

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
        self.commands["build"] = [sys.executable, "-c", "open('runs','a').write('x')"]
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
