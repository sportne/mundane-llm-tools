"""Check trusted command boundaries and persistent evidence in port mode."""

import io
import json
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, call, patch

from mundane import execution, interaction
from mundane.access import Access
from mundane.port import checks, planning, store
from mundane.port.host import LocalHost
from mundane.port.workflow import Workflow
from mundane.workspace import WorkspaceError
from port_case import command, python
from scratch import scratch_workspace


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())

    def execute(self, code, *args, timeout_seconds=180, output_limit=12000, **options):
        return execution.execute(python(code) + list(args), self.root, timeout_seconds=timeout_seconds,
                                 output_limit=output_limit, **options)

    def test_fixed_command_and_directory(self):
        self.assertEqual(execution.definitions({}), {})
        for table in (None, ["x"], {"x": "echo"}, {"bad name": ["a"]}, {"x": []}, {"x": [""]},
                      {"x": ["a", None]}, {"x": ["bad\0name"]}, {"x": {"argv": ["a"], "cwd": "."}},
                      {"x": {"argv": ["a"], "writes": "yes"}}, {"x": {"argv": ["a"], "output_limit": -1}},
                      {"x": {"argv": ["a"], "timeout_seconds": True}}):
            with self.subTest(table=table), self.assertRaises(ValueError):
                execution.definitions(table)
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
        result = execution.execute(["./not-installed"], self.root, timeout_seconds=1, output_limit=100)
        self.assertEqual(result["status"], "launch_error")

    def capture(self, script, limit):
        result = self.execute(script, output_limit=limit)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["output"]), limit)
        return result["output"]

    def test_bursty_writer_keeps_both_ends_of_log(self):
        output = self.capture("for i in range(16384): print(i, 'x'*110)", 500)
        self.assertTrue(output.startswith("0 "))
        self.assertIn("16383 ", output)

    def test_empty_pipe_gets_one_quick_retry_after_data_then_backs_off(self):
        child = Mock(stdout=io.BytesIO(b"chunk"), returncode=0)
        child.poll.side_effect = [None, None, None, None, 0, 0]
        with (patch.object(execution.subprocess, "Popen", return_value=child),
              patch.object(execution, "readable", side_effect=[False, True, False, False, True]),
              patch.object(execution.time, "sleep") as sleep):
            self.assertEqual(self.execute("pass")["output"], "chunk")
        idle, refill, quiet = [args[0] for args, _ in sleep.call_args_list]
        self.assertLess(refill, idle)
        self.assertEqual(quiet, idle)

    def test_cut_inside_header_omits_partial_line_and_keeps_following_diagnostic(self):
        script = ("import sys; sys.stdout.buffer.write(b'begin\\n' + b'x' * 90000 + "
                  "b'\\nAuthorization: Bearer dummy-value\\nfinish\\n')")
        output = self.capture(script, 80)
        self.assertTrue(output.startswith("begin"))
        self.assertIn("[output omitted]", output)
        self.assertNotIn("dummy-value", output)
        self.assertTrue(output.endswith("finish\n"))

    def test_tiny_limits_keep_a_contiguous_prefix(self):
        self.assertEqual(self.capture("print('abcdefghij' + 'x' * 500 + 'other')", 10), "abcdefghij")

    def test_header_split_across_reads_without_a_newline(self):
        script = "import sys; sys.stdout.write('X-Api-Key: ' + 'x' * 180000 + 'dummy-value')"
        output = self.capture(script, 80)
        self.assertNotIn("dummy-value", output)
        self.assertIn("[output omitted]", output)

    def test_pause_during_executable_lookup_prevents_launch(self):
        stop = threading.Event()

        def lookup(name, target):
            stop.set()
            return name

        with (interaction.using(None, stop), patch.object(execution, "executable", lookup),
              patch.object(execution.subprocess, "Popen", side_effect=AssertionError) as launch,
              self.assertRaises(interaction.Cancelled)):
            self.execute("pass")
        launch.assert_not_called()

    def test_disconnected_worker_does_not_launch_command(self):
        with (patch.object(execution, "readable", return_value=True),
              patch.object(execution.subprocess, "Popen", side_effect=AssertionError)):
            self.assertEqual(self.execute("pass", monitor_stdin=True)["status"], "cancelled")

    def test_keyboard_interrupt_stops_child(self):
        with (patch.object(execution, "readable", side_effect=KeyboardInterrupt),
              patch.object(execution, "stop", wraps=execution.stop) as stop,
              self.assertRaises(KeyboardInterrupt)):
            self.execute("import time; time.sleep(10)")
        self.assertIsNotNone(stop.call_args.args[0].poll())

    def test_credential_filter(self):
        with patch.dict(os.environ, MY_TEST_TOKEN="secret"):
            result = self.execute("import os; print(os.getenv('MY_TEST_TOKEN'))", credentials=["MY_TEST_TOKEN"])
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
            "build": command(python("import sys; print('pre-existing'); sys.exit(1)")),
            "test": command(python("from pathlib import Path; assert not Path('missing').exists()")),
            "format": command(python("from pathlib import Path; Path('formatted').touch()"), writes=True),
        }, baseline=["build", "test"])
        self.enterContext(redirect_stderr(io.StringIO()))

    def create(self):
        return store.create(self.host, "new", self.source, self.target)

    def resume(self):
        return store.resume(self.host, "new")

    def test_saved_order_and_identity_survive_new_configuration(self):
        names = ["first", "changed", "dropped", "removed", "last"]
        commands = {key: command(python("pass")) for key in [*reversed(names), "test"]}
        self.host = LocalHost(self.host.access, commands, baseline=names)
        with self.create() as record, self.assertRaises(EOFError):
            checks.baseline(record, self.host, Mock(side_effect=["no", EOFError]))
        commands["changed"]["output_limit"] += 1
        commands["last"].update(permission="allow", description="Updated wording.")
        del commands["removed"]
        self.host = LocalHost(self.host.access, commands, baseline=["last", "test", "changed"])
        with self.resume() as record, patch.object(self.host, "command", wraps=self.host.command) as dispatch:
            saved = record.state["baseline_plan"]
            self.assertEqual([name for name, _ in saved], names)
            record.state.update(objective="convert", tests="none", components=[])
            self.assertIn("Baseline: " + ", ".join(names), planning.display(record))
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(dispatch.call_args_list, [call("last")])
            self.assertEqual(record.state["baseline_plan"], saved)
            self.assertNotIn("command_approvals", record.state)
            results = record.state["baseline"]
            self.assertEqual(list(results), names)
            self.assertIn("declined", results["first"]["reason"])
            self.assertIn("changed", results["changed"]["reason"])
            self.assertIn("eligible", results["dropped"]["reason"])
            self.assertIn("configured", results["removed"]["reason"])
            self.assertEqual(results["last"]["status"], "passed")
            rows = checks.rows(record)
            self.assertEqual([r["name"] for r in rows], ["last", "test", "changed", "dropped", "first"])
            self.assertTrue(all(r["status"] == "unrun" for r in rows))
            self.assertEqual(rows[0]["label"], "Baseline only: passed")
            self.assertEqual(rows[1]["label"], "Not run")
            report = record.report.read_text(encoding="utf-8")
            self.assertNotIn("Current removed:", report)
            self.assertIn("removed at revision 0", report)

    def test_replaced_command_does_not_inherit_a_passing_baseline(self):
        self.host = LocalHost(self.host.access, {"test": command(python("pass"), permission="allow")},
                              baseline=["test"])
        with self.create() as record:
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            saved = record.state["baseline"]["test"]
            self.assertEqual(saved["status"], "passed")
            self.assertEqual(checks.rows(record)[0]["label"], "Baseline only: passed")

        self.host = LocalHost(self.host.access, {"test": command(python("print('replacement')"), permission="allow")},
                              baseline=["test"])
        with self.resume() as record:
            row, = checks.rows(record)
            self.assertEqual((row["status"], row["label"]), ("unrun", "Stale"))
            self.assertEqual(record.state["baseline"]["test"], saved)
            report = record.report.read_text(encoding="utf-8")
            self.assertIn("test: Stale", report)
            self.assertIn("test at revision 0: passed", report)

    def test_empty_plan_stays_empty_after_interrupted_start(self):
        self.host = LocalHost(self.host.access, self.host.commands)
        with self.create() as record, patch.object(self.host, "stage", side_effect=EOFError):
            with self.assertRaises(EOFError):
                checks.baseline(record, self.host, self.fail)
        self.host = LocalHost(self.host.access, self.host.commands, baseline=["test"])
        with self.resume() as record:
            self.assertEqual(record.state["baseline_plan"], [])
            self.assertEqual(checks.baseline_names(record), [])
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["baseline"], {})

    def test_manual_edit_during_partial_baseline_skips_remaining_entries(self):
        with self.create() as record, self.assertRaises(EOFError):
            part = dict(id="a", description="Port A", sources=["legacy/a"], targets=["project/a"],
                        depends=[], excluded=False, status="pending")
            record.state.update(revision=0, components=[part])
            checks.baseline(record, self.host, Mock(side_effect=["no", EOFError]))
        (self.target / "a").write_text("manual")
        with self.resume() as record:
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["revision"], 1)
            self.assertIn("edited", record.state["baseline"]["test"]["reason"])

    def test_edit_while_baseline_approval_is_open_skips_this_and_remaining_entries(self):
        path = self.target / "a"
        path.write_text("before")

        def ask(prompt):
            self.assertEqual(prompt.kind, "command")
            path.write_text("after")
            return "yes"

        with self.create() as record, patch.object(self.host, "command", side_effect=AssertionError):
            record.state.update(revision=0, components=[], files={"project/a": "before"})
            self.assertTrue(checks.baseline(record, self.host, ask))
            self.assertEqual(record.state["revision"], 1)
            results = record.state["baseline"]
            self.assertEqual(list(results), ["build", "test"])
            for result in results.values():
                self.assertEqual(result["status"], "unrun")
                self.assertIn("edited", result["reason"])

    def test_pause_during_second_grant_preserves_prior_policy_and_grants(self):
        with self.create() as record:
            record.state.update(approved=True, objective="convert", tests="none", components=[],
                                mode="guided", write_policy="file", revision=0, current="")
            record.save()
            ask = Mock(side_effect=["unattended", "destination", "yes", "yes", EOFError])
            workflow = Workflow(record, self.host, None, None, ask, 0)
            with redirect_stdout(io.StringIO()), self.assertRaises(EOFError):
                workflow.run(reapprove=True)
            self.assertEqual([entry.args[0].kind for entry in ask.call_args_list],
                             ["mode", "writes", "destination", "command", "command"])
        with self.resume() as record:
            self.assertEqual(record.state["mode"], "guided")
            self.assertEqual(record.state["write_policy"], "file")
            self.assertNotIn("write_roots", record.state)
            self.assertNotIn("command_approvals", record.state)

    def test_combined_summary_budget_keeps_every_status_and_id(self):
        names = [f"check-{n}" for n in range(8)]
        commands = {name: command(python("pass"), permission="allow") for name in names}
        self.host = LocalHost(self.host.access, commands, baseline=names)
        capture = dict(output="x" * 12000, seconds=0, returncode=0, status="passed", truncated=False)
        with self.create() as record, patch.object(self.host, "command", return_value=capture):
            checks.baseline(record, self.host, self.fail)
            self.host.stage("repair")
            checks.run(record, self.host, names[-1], self.fail)
            rows = checks.verification(record, self.host, include_ids=True)
            self.assertEqual(sum(len(row["output_tail"]) for row in rows), 6000)
            self.assertEqual(len({row["result_id"] for row in rows if row["status"] == "passed"}), 9)
            empty = next(row for row in rows if not row["output_tail"])
            reader = checks.ReadCheckOutput(record, self.host)
            page = reader.execute(None, reader.validate({"result_id": empty["result_id"]}))
            self.assertIn("x" * 1000, page)

    def test_rejects_invalid_worker_evidence_without_confirming(self):
        invalid = dict(output="", seconds=0, returncode=0, status="passed", truncated=False, name="test")
        with self.create() as record, patch.object(self.host, "command", return_value=invalid) as dispatch:
            with self.assertRaisesRegex(WorkspaceError, "Outcome of build unknown"):
                checks.baseline(record, self.host, lambda _: "yes")
            dispatch.assert_called_once_with("build")
            self.assertEqual(record.status, "unknown")
            self.assertEqual(record.state["command_pending"]["name"], "build")

    def test_changed_destination_during_approval_cannot_receive_a_grant(self):
        other = self.root / "other"
        other.mkdir()

        def move(question):
            self.assertIn(repr(str(self.target)), question.text)
            self.host.prepare(self.source, other)
            self.host.stage("baseline")
            return "yes"

        with self.create() as record, patch.object(self.host, "command", side_effect=AssertionError):
            checks.baseline(record, self.host, move)
            self.assertNotIn("command_approvals", record.state)
            self.assertTrue(all(result["status"] == "unrun" for result in record.state["baseline"].values()))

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
            self.host.commands["test"]["permission"] = "allow"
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
        with self.create() as record:
            checks.baseline(record, self.host, lambda _: "no")
            self.host.stage("conversion")
            reader = checks.ReadCheckOutput(record, self.host)
            build = checks.verification(record, self.host, include_ids=True)[0]
            args = reader.validate({"result_id": build["result_id"]})
            self.assertEqual(json.loads(reader.execute(None, args))["command"], "unchanged")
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
            self.host.commands["format"]["permission"] = "allow"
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
            self.host.commands["test"]["permission"] = "deny"
            self.assertIn("unrun", checks.run(record, self.host, "test", self.fail))

    def test_interrupted_baseline_no_replay_of_completed_or_unknown_work(self):
        def lost(name):
            if name == "test":
                raise WorkspaceError("Lost reply")
            return execute(name)

        execute = self.host.command
        with self.create() as record, patch.object(self.host, "command", lost):
            self.host.commands["build"]["permission"] = self.host.commands["test"]["permission"] = "allow"
            with self.assertRaisesRegex(WorkspaceError, "Outcome of test unknown.*Inspect.*Lost reply"):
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
                self.host.commands["build"]["permission"] = "allow"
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

    def test_reconcile_only_observes_manual_changes_without_replaying_or_changing_approvals(self):
        tracked = self.target / "tracked.txt"
        tracked.write_text("original", encoding="utf-8")
        with self.create() as record:
            record.state.update(files={"project/tracked.txt": "original"}, approved=True, revision=0,
                                mode="guided", write_policy="file", baseline={})
            self.host.stage("conversion")
            passed = checks.perform(record, self.host, "test", lambda _: "yes", before=False)
            self.assertTrue(checks.current(record, passed))
            with (patch.object(self.host, "command", side_effect=WorkspaceError("Lost reply")),
                  self.assertRaisesRegex(WorkspaceError, "Outcome of build unknown")):
                checks.perform(record, self.host, "build", lambda _: "yes", before=False)
            approvals = record.state["command_approvals"].copy()
        tracked.write_text("manual edit", encoding="utf-8")

        with self.resume() as record, patch.object(self.host, "command", side_effect=AssertionError) as dispatch:
            workflow = Workflow(record, self.host, None, None, lambda _: "no", retries=0)
            with patch.object(self.host, "observations", side_effect=AssertionError):
                workflow.run(reconcile=True)
            self.assertEqual(record.status, "unknown")
            self.assertEqual(record.state["files"]["project/tracked.txt"], "original")
            workflow.ask = lambda _: "yes"
            with patch.object(workflow, "turn", side_effect=AssertionError) as turn:
                workflow.run(reconcile=True)
            dispatch.assert_not_called()
            turn.assert_not_called()

        with self.resume() as record:
            self.assertEqual(record.status, "confirmed")
            self.assertNotIn("command_pending", record.state)
            self.assertEqual(record.state["files"]["project/tracked.txt"], "manual edit")
            self.assertEqual(record.state["command_approvals"], approvals)
            self.assertTrue(record.state["approved"])
            self.assertEqual(record.state["mode"], "guided")
            self.assertEqual(record.state["write_policy"], "file")
            self.assertEqual(record.state["checks"][0], passed)
            self.assertEqual(record.state["checks"][1]["status"], "unknown")
            build = next(row for row in checks.rows(record) if row["name"] == "build")
            self.assertEqual((build["status"], build["label"]), ("unrun", "Stale · outcome unknown"))
            self.assertFalse(checks.current(record, passed))
            report = record.report.read_text(encoding="utf-8")
            self.assertIn("- test: Stale", report)
            self.assertIn(f"- test at revision {passed['revision']}: passed", report)

    def test_cancelled_lookup_does_not_count_as_a_baseline(self):
        with self.create() as record, patch.object(execution, "executable", side_effect=interaction.NotDispatched):
            self.host.commands["build"]["permission"] = "allow"
            with self.assertRaises(interaction.NotDispatched):
                checks.baseline(record, self.host, self.fail)
        with self.resume() as record:
            self.assertNotIn("command_pending", record.state)
            self.assertNotIn("build", record.state["baseline"])
            self.assertEqual(record.status, "confirmed")

    def test_interrupt_before_launch_rechecks_approval(self):
        with self.create() as record, patch.object(record, "launch", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                checks.baseline(record, self.host, lambda _: "yes")
        with self.resume() as record, patch.object(self.host, "command", side_effect=AssertionError):
            self.assertEqual(record.status, "pending")
            self.assertTrue(checks.reconcile(record, None))
            self.host.commands["build"]["permission"] = "deny"
            self.assertTrue(checks.baseline(record, self.host, lambda _: "no"))
            self.assertEqual(record.state["baseline"]["build"]["reason"], "Command denied in Port.")
            self.assertEqual(record.state["baseline"]["test"]["reason"], "Developer declined execution.")

    def test_no_baseline_after_edits(self):
        with self.create() as record, patch.object(self.host, "command", side_effect=AssertionError):
            record.state.update(revision=1)
            self.assertTrue(checks.baseline(record, self.host, self.fail))
            self.assertEqual(record.state["baseline"]["build"]["status"], "unrun")
