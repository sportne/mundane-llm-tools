"""Check trusted command boundaries and persistent evidence in port mode."""

import io
import json
import os
import threading
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from mundane import interaction
from mundane.access import Access
from mundane.port import checks, runner, store
from mundane.port.host import LocalHost
from mundane.workspace import WorkspaceError
from port_case import python
from scratch import scratch_workspace


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())

    def execute(self, code, *args, **options):
        cmd = runner.commands({"check": dict(argv=python(code) + list(args), **options)})
        return runner.execute(cmd["check"], self.root)

    def test_fixed_command_and_directory(self):
        self.assertEqual(runner.commands({}), {})
        for table in (None, ["x"], {"x": "echo"}, {"bad name": ["a"]}, {"x": []}, {"x": [""]},
                      {"x": ["a", None]}, {"x": ["bad\0name"]}, {"x": {"argv": ["a"], "cwd": "."}},
                      {"x": {"argv": ["a"], "writes": "yes"}}, {"x": {"argv": ["a"], "output_limit": -1}},
                      {"x": {"argv": ["a"], "timeout_seconds": True}}):
            with self.subTest(table=table), self.assertRaises(ValueError):
                runner.commands(table)
        result = self.execute("import os,sys; print(os.getcwd()); print(sys.argv[1]); print(sys.stdin.read())",
                              "literal & $HOME")
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["output"].splitlines(), [str(self.root), "literal & $HOME", ""])

    def test_output_exit_timeout_and_launch_error(self):
        result = self.execute("import sys; print('head'+'x'*1000000+'tail'); sys.exit(3)", output_limit=80)
        self.assertEqual((result["status"], result["returncode"], result["truncated"]), ("failed", 3, True))
        self.assertLessEqual(len(result["output"]), 80)
        self.assertIn("head", result["output"])
        self.assertIn("tail", result["output"])
        self.assertEqual(self.execute("import time; time.sleep(10)", timeout_seconds=1)["status"], "timeout")
        cmd = runner.commands({"test": ["./not-installed"]})["test"]
        self.assertEqual(runner.execute(cmd, self.root)["status"], "launch_error")

    def test_pause_during_executable_lookup_prevents_launch(self):
        stop = threading.Event()

        def lookup(name, target):
            stop.set()
            return name

        with (interaction.using(None, stop), patch.object(runner, "executable", lookup),
              patch.object(runner.subprocess, "Popen", side_effect=AssertionError) as launch,
              self.assertRaises(interaction.Cancelled)):
            self.execute("pass")
        launch.assert_not_called()

    def test_disconnected_worker_does_not_launch_command(self):
        command = runner.commands({"check": python("pass")})["check"]
        with (patch.object(runner, "readable", return_value=True),
              patch.object(runner.subprocess, "Popen", side_effect=AssertionError)):
            self.assertEqual(runner.execute(command, self.root, monitor_stdin=True)["status"], "cancelled")

    def test_keyboard_interrupt_stops_child(self):
        with (patch.object(runner, "readable", side_effect=KeyboardInterrupt),
              patch.object(runner, "stop", wraps=runner.stop) as stop,
              self.assertRaises(KeyboardInterrupt)):
            self.execute("import time; time.sleep(10)")
        self.assertIsNotNone(stop.call_args.args[0].poll())

    def test_credential_filter(self):
        cmd = runner.commands({"test": python("import os; print(os.getenv('MY_TEST_TOKEN'))")})["test"]
        with patch.dict(os.environ, MY_TEST_TOKEN="secret"):
            result = runner.execute(cmd, self.root, credentials=["MY_TEST_TOKEN"])
        self.assertEqual(result["output"].strip(), "None")


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.source = self.root / "legacy"
        self.target = self.root / "project"
        self.source.mkdir()
        self.target.mkdir()
        access = Access(self.root, (self.root,), (self.target,), self.root / "config.toml")
        self.host = LocalHost(access, {
            "build": python("import sys; print('pre-existing'); sys.exit(1)"),
            "test": python("from pathlib import Path; assert not Path('missing').exists()"),
            "format": {"argv": python("from pathlib import Path; Path('formatted').touch()"), "writes": True}})
        self.enterContext(redirect_stderr(io.StringIO()))

    def create(self):
        return store.create(self.host, "new", self.source, self.target)

    def resume(self):
        return store.resume(self.host, "new")

    def test_saved_output_is_masked_before_tail_and_page_slicing(self):
        self.host.credentials = ("TEST_TOKEN",)
        secrets = ["configured-longer-value", "session-only"]
        with self.create() as record, patch.dict(os.environ, TEST_TOKEN="configured"):
            checks.baseline(record, self.host, lambda _: "yes")
            self.host.stage("conversion")
            # Older checkpoints may contain credentials learned only on resume.
            result = record.state["baseline"]["build"]
            prefix = "configured-longer-value\nAuthorization: Bearer hidden\n" + '🙂\t"' * 6_000
            result["output"] = prefix + "session-only" + "z" * 994
            expected = "[redacted]\n[redacted]\n" + '🙂\t"' * 6_000 + "[redacted]" + "z" * 994
            summary = checks.verification(record, self.host, secrets, include_ids=True)[0]
            self.assertEqual(summary["output_tail"], expected[-1000:])
            tool = checks.ReadCheckOutput(record, self.host, secrets)
            args = {"result_id": summary["result_id"]}
            text = ""
            while True:
                raw = tool.execute(None, tool.validate(args))
                self.assertLessEqual(len(raw), 12_000)
                page = json.loads(raw)
                self.assertEqual(page["start"], len(text) + 1)
                self.assertTrue(page["baseline"])
                self.assertNotIn("definition", page)
                self.assertTrue(page["output"])
                text += page["output"]
                if page["next_start"] is None:
                    break
                self.assertEqual(page["next_start"], len(text) + 1)
                args["start"] = page["next_start"]
            self.assertEqual(text, expected)
            args["start"] = 5
            self.assertTrue(json.loads(tool.execute(None, tool.validate(args)))["output"].startswith("acted]"))

    def test_saved_output_rejects_foreign_ids_paths_commands_and_invalid_cursors(self):
        with self.create() as record:
            checks.baseline(record, self.host, lambda _: "yes")
            foreign = checks.verification(record, self.host, include_ids=True)[0]["result_id"]
        with store.create(self.host, "other", self.source, self.target) as record:
            checks.baseline(record, self.host, lambda _: "yes")
            key = checks.verification(record, self.host, include_ids=True)[0]["result_id"]
            self.assertNotEqual(foreign, key)
            tool = checks.ReadCheckOutput(record, self.host)
            params = tool.schema()["function"]["parameters"]
            self.assertEqual(set(params["properties"]), {"result_id", "start"})
            self.assertEqual(params["required"], ["result_id"])
            self.assertFalse(tool.writes)
            for stage in ("baseline", "planning", "review"):
                self.host.stage(stage)
                with self.subTest(stage=stage), self.assertRaises((ValueError, PermissionError)):
                    tool.execute(None, tool.validate({"result_id": key}))
            self.host.stage("repair")
            with (patch.object(self.host, "command", side_effect=AssertionError),
                  patch.object(self.host, "read", side_effect=AssertionError),
                  patch.object(self.host, "log", side_effect=AssertionError)):
                self.assertIn("pre-existing", tool.execute(None, tool.validate({"result_id": key})))
                for values in ({"result_id": foreign}, {"result_id": "../legacy"}, {"result_id": ""},
                               {"path": "project/output"}, {"command": "test"}, {"start": True},
                               {"start": 0}, {"start": 100_000}):
                    with self.subTest(values=values), self.assertRaises(ValueError):
                        tool.execute(None, tool.validate({"result_id": key, **values}))
        with self.assertRaises((ValueError, PermissionError)):
            tool.execute(None, tool.validate({"result_id": key}))

    def test_saved_output_reports_capture_gaps_and_stale_commands(self):
        with self.create() as record:
            checks.baseline(record, self.host, lambda _: "yes")
            self.host.stage("conversion")
            record.state["execution_approval"] = "never"
            self.host.commands["test"]["argv"] = python("print('HEAD'+'x'*200+'LOST'+'y'*200+'TAIL')")
            tool = checks.ReadCheckOutput(record, self.host)
            for limit in (80, 10):
                self.host.commands["test"]["output_limit"] = limit
                result = json.loads(checks.run(record, self.host, "test", self.fail))
                args = tool.validate({"result_id": result["result_id"]})
                page = json.loads(tool.execute(None, args))
                self.assertTrue(page["truncated"])
                self.assertIn("unavailable", page["capture"])
                self.assertTrue(page["current"])
                self.assertNotIn("LOST", page["output"])
                self.assertIn("HEAD", page["output"])
                if limit == 80:
                    self.assertIn("[output omitted]", page["output"])
                    self.assertIn("TAIL", page["output"])
            record.state["revision"] = 1
            page = json.loads(tool.execute(None, args))
            self.assertFalse(page["current"])
            self.assertTrue(page["stale"])
            self.assertEqual(page["revision"], 0)
            record.state["revision"] = 0
            self.host.commands["test"]["argv"] = python("pass")
            for status in ("changed", "removed"):
                page = json.loads(tool.execute(None, args))
                self.assertFalse(page["current"])
                self.assertEqual(page["command"], status)
                self.host.commands.pop("test", None)

    def test_no_output_distinguishes_skipped_from_quiet_checks(self):
        del self.host.commands["build"]
        with self.create() as record:
            checks.baseline(record, self.host, lambda _: "no")
            self.host.stage("conversion")
            reader = checks.ReadCheckOutput(record, self.host)
            build = checks.verification(record, self.host, include_ids=True)[0]
            args = reader.validate({"result_id": build["result_id"]})
            self.assertEqual(json.loads(reader.execute(None, args))["command"], "unconfigured")
            for approval, capture in (("no", "unavailable"), ("yes", "empty")):
                result = json.loads(checks.run(record, self.host, "test", lambda _: approval))
                args = reader.validate({"result_id": result["result_id"]})
                page = json.loads(reader.execute(None, args))
                self.assertEqual((page["capture"], page["output"], page["next_start"]), (capture, "", None))

    def test_legacy_output_remains_addressable_past_recent_summaries(self):
        with self.create() as record:
            checks.baseline(record, self.host, lambda _: "yes")
            # Older checkpoints have no stored ID and may lack revision tracking.
            old = dict(record.state["baseline"]["build"], baseline=False, output="early error")
            old.pop("tracked", None)
            old.pop("definition", None)
            old.pop("result_id", None)
            record.state["checks"] = [old]
            record.save()
        with self.resume() as record:
            key = checks.verification(record, self.host, include_ids=True)[-1]["result_id"]
            record.state["checks"].extend(dict(old, output=f"later {i}") for i in range(5))
            record.save()
        with self.resume() as record:
            self.host.stage("conversion")
            summaries = checks.verification(record, self.host, include_ids=True)
            self.assertEqual([v["output_tail"] for v in summaries if not v["baseline"]],
                             ["later 1", "later 2", "later 3", "later 4"])
            self.assertNotIn(key, [v["result_id"] for v in summaries])
            tool = checks.ReadCheckOutput(record, self.host)
            page = json.loads(tool.execute(None, tool.validate({"result_id": key})))
            self.assertEqual(page["output"], "early error")
            self.assertEqual(page["command"], "unknown")
            self.assertFalse(page["current"])

    def test_baseline_separate_from_model_checks_and_resume(self):
        prompts = []

        def ask(prompt):
            prompts.append(prompt.kind)
            return "yes"

        with self.create() as record:
            with self.assertRaises(ValueError):
                checks.run(record, self.host, "test", ask)
            self.assertTrue(checks.baseline(record, self.host, ask))
            self.assertEqual(prompts, ["command", "command", "failures"])
            self.assertFalse((self.target / "formatted").exists())
            self.assertNotIn("checks", record.state)
        with self.resume() as record:
            with patch.object(self.host, "command", side_effect=AssertionError):
                self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.host.stage("conversion")
            with self.assertRaises(ValueError):
                checks.run(record, self.host, "unknown", self.fail)
            (self.target / "missing").touch()
            record.state.update(revision=1, current="lib")
            known = json.loads(checks.run(record, self.host, "build", self.fail))
            new = json.loads(checks.run(record, self.host, "test", self.fail))
            self.assertIn("pre-existing", known["comparison"])
            self.assertIn("New failure", new["comparison"])
            self.assertEqual((new["revision"], new["component"]), (1, "lib"))
            self.assertEqual(record.state["baseline"]["test"]["status"], "passed")
            self.host.commands["test"]["argv"] = python("raise SystemExit(7)")
            denied = json.loads(checks.run(record, self.host, "test", lambda _: "no"))
            self.assertEqual(denied["status"], "unrun")
            changed = json.loads(checks.run(record, self.host, "test", ask))
            self.assertIn("uncertain", changed["comparison"])
            self.assertEqual(len(prompts), 4)

    def test_unattended_deferral_and_rewriting_policy(self):
        with self.create() as record:
            record.state.update(mode="unattended", write_policy="file")
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["baseline"]["test"]["status"], "unrun")
            self.host.stage("repair")
            record.state["execution_approval"] = "never"
            denied = checks.run(record, self.host, "format", self.fail)
            self.assertIn("per-file", denied)
            record.state["write_policy"] = "destination"
            self.assertIn("passed", checks.run(record, self.host, "format", self.fail))
            self.assertTrue((self.target / "formatted").is_file())
            self.assertEqual(record.state["revision"], 1)

    def test_unattended_preapproval_and_failed_baseline(self):
        with self.create() as record:
            record.state.update(mode="unattended", write_policy="destination")
            checks.approve(record, self.host, lambda _: "yes")
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["baseline"]["build"]["status"], "failed")
            self.host.stage("conversion")
            record.state["execution_approval"] = "always"
            self.assertIn("unrun", checks.run(record, self.host, "test", self.fail))

    def test_interrupted_baseline_no_replay_of_completed_or_unknown_work(self):
        def lost(name):
            if name == "test":
                raise WorkspaceError("Lost reply")
            return execute(name)

        execute = self.host.command
        with self.create() as record, patch.object(self.host, "command", lost):
            record.state["execution_approval"] = "never"
            with self.assertRaises(WorkspaceError):
                checks.baseline(record, self.host, self.fail)
        with self.resume() as record, patch.object(self.host, "command", side_effect=AssertionError):
            self.assertEqual(record.status, "unknown")
            self.assertFalse(checks.reconcile(record, None))
            self.assertTrue(checks.reconcile(record, lambda _: "yes"))
            self.assertFalse(checks.baseline(record, self.host, lambda _: "no"))
            self.assertTrue(checks.baseline(record, self.host, lambda _: "yes"))
            self.assertEqual(record.state["baseline"]["build"]["status"], "failed")
            self.assertEqual(record.state["baseline"]["test"]["status"], "unknown")

    def test_pause_during_checkpoint_never_dispatches_command(self):
        for step in ("begin", "launch"):
            stop = threading.Event()
            with (self.subTest(step=step), store.create(self.host, step, self.source, self.target) as record,
                  patch.object(self.host, "command", side_effect=AssertionError) as command):
                record.state["execution_approval"] = "never"
                original = getattr(record, step)

                def pause(*args):
                    original(*args)
                    stop.set()

                with (patch.object(record, step, pause), interaction.using(interaction.terminal, stop),
                      self.assertRaises(interaction.Cancelled)):
                    checks.perform(record, self.host, "build", self.fail, before=True)
                command.assert_not_called()
            with store.resume(self.host, step) as record:
                self.assertTrue(checks.reconcile(record, self.fail))
                self.assertNotIn("command_pending", record.state)
                self.assertEqual(record.status, "confirmed")

    def test_cancelled_lookup_does_not_count_as_a_baseline(self):
        with self.create() as record, patch.object(runner, "executable", side_effect=interaction.NotDispatched):
            record.state["execution_approval"] = "never"
            with self.assertRaises(interaction.NotDispatched):
                checks.baseline(record, self.host, self.fail)
        with self.resume() as record:
            self.assertNotIn("command_pending", record.state)
            self.assertNotIn("build", record.state["baseline"])
            self.assertEqual(record.status, "confirmed")

    def test_interrupt_before_launch_rechecks_approval(self):
        with self.create() as record, patch.object(record, "launch", side_effect=KeyboardInterrupt):
            record.state["execution_approval"] = "always"
            with self.assertRaises(KeyboardInterrupt):
                checks.baseline(record, self.host, lambda _: "yes")
        with self.resume() as record, patch.object(self.host, "command", side_effect=AssertionError):
            self.assertEqual(record.status, "pending")
            self.assertTrue(checks.reconcile(record, None))
            self.assertTrue(checks.baseline(record, self.host, lambda _: "no"))
            self.assertEqual(record.state["baseline"]["build"]["reason"], "Developer declined execution.")

    def test_no_baseline_after_edits(self):
        with self.create() as record, patch.object(self.host, "command", side_effect=AssertionError):
            record.state.update(revision=1)
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["baseline"]["build"]["status"], "unrun")
