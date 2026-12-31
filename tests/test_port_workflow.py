"""Exercise the workflow across separate turns, approvals and CLI restarts."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from mundane.port.host import LocalHost
from mundane.workspace import WorkspaceError
from port_case import blocked, component, done, fix, passed, plan, save, say, tools
from scratch import scratch_workspace


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        (self.root / "src").mkdir()
        (self.root / "src/x").write_text("legacy")
        (self.root / "dst").mkdir()
        self.provider = self.enterContext(running_provider([]))
        self.config = self.provider.write_config(self.root, access='writable_dirs=["dst"]\n')
        self.new = ["--source", "src", "--target", "dst"]
        self.resume = ["--resume", "dst"]

    def invoke(self, flags, answers, steps, *, code=0):
        output, errors = io.StringIO(), io.StringIO()
        self.provider.steps.extend(steps)
        start = len(self.provider.requests)
        with (patch("sys.stdin", io.StringIO(answers)), redirect_stdout(output), redirect_stderr(errors)):
            result = main(["port", "--config", str(self.config), "--workspace", str(self.root), *flags])
        self.assertEqual(result, code, errors.getvalue())
        self.assertFalse(self.provider.steps, errors.getvalue() + output.getvalue())
        return self.provider.requests[start:]

    def state(self):
        path, = (self.root / ".mundane-llm-tools/ports").glob("*/migration.json")
        return json.loads(path.read_text())["state"]

    def test_guided_pause_pasted_repair_and_instruction(self):
        self.invoke(self.new, "Port\n\napprove\nguided\ndestination\nyes\nno\n", [
            plan(component("a"), component("b", "a")), save("dst/a", "first"),
            done("first"), passed("checked")])
        turns = self.invoke([*self.resume, "--repair", "-"], "failed first\n.\n", [
            save("dst/a", "fixed", old_text="first"), done("fix"), passed("fix")])
        self.assertNotIn("dst/b", turns[0]["messages"][1]["content"])
        self.assertFalse((self.root / "dst/b").exists())
        self.assertEqual((self.root / "dst/a").read_text(), "fixed")
        self.invoke([*self.resume, "--instruct", "Preserve IDs"], "\n", [passed("affects b")])
        turns = self.invoke(self.resume, "yes\n", [save("dst/b", "second"), done("b"),
                                                  passed("b"), passed("integrated")])
        self.assertIn("Preserve IDs", turns[0]["messages"][1]["content"])
        self.assertEqual(self.state()["final"]["status"], "complete")

    def test_modes_defer_dependents_but_continue_independent_work(self):
        for mode in ("guided", "automatic", "unattended"):
            with self.subTest(mode=mode):
                flags = [*self.new, "--name", mode]
                answers = f"Port\n\napprove\n{mode}\ndestination\nyes\n"
                if mode != "unattended":
                    answers += "defer\n"
                if mode == "guided":
                    answers += "yes\n"
                self.invoke(flags, answers, [
                    plan(component("a"), component("b", "a"), component(mode)),
                    blocked("unsupported"), save("dst/" + mode, "ok"),
                    done("independent"), passed("independent"), passed("noted exclusions")])
                self.assertTrue((self.root / "dst" / mode).exists())
                self.assertFalse((self.root / "dst/b").exists())

    def test_separate_reviewer_retry_budget_and_no_progress(self):
        with self.config.open("a") as config:
            config.write(f'[port.review_model]\nname="critic"\nbase_url="{self.provider.url}"\n')
        turns = self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "bad"), done("first"), fix("a:1 bug"),
            save("dst/a", "better", old_text="bad"), done("fix"), fix("a:1 bug"),
            passed("nothing else")])
        self.assertEqual([t["model"] for t in turns].count("critic"), 3)
        self.assertTrue(all("save_target" not in tools(t) for t in turns if t["model"] == "critic"))
        part, = self.state()["components"]
        self.assertEqual(part["attempts"], 1)
        self.assertIn("Repeated", part["reason"])
        self.invoke(self.resume, "", [])

    def test_interrupted_correction_keeps_attempt_and_completed_edits(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "a"), done("a"), fix("A"),
            save("dst/a", "b", old_text="a"), {"status": 400}], code=1)
        self.assertEqual(self.state()["components"][0]["attempts"], 1)
        self.invoke(self.resume, "", [fix("B"), save("dst/a", "c", old_text="b"), done("B"),
                                      fix("C"), passed("integration")])
        self.assertEqual(self.state()["components"][0]["attempts"], 2)
        self.assertEqual((self.root / "dst/a").read_text(), "c")

    def test_interrupted_failed_correction_cannot_pass_on_resume(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "original"), done("a"), fix("A"),
            save("dst/a", "corrected", old_text="not present"), {"status": 400}], code=1)
        self.invoke(self.resume, "", [passed("inspected"), passed("integration")])
        part, = self.state()["components"]
        self.assertEqual(part["status"], "unresolved")
        self.assertIn("No exact match", part["reason"])
        self.assertEqual((self.root / "dst/a").read_text(), "original")

    def interrupt_correction(self, *, written):
        apply = LocalHost.apply

        def lose_reply(host, path, old, new):
            if new != "corrected":
                return apply(host, path, old, new)
            if written:
                apply(host, path, old, new)
            raise WorkspaceError("Lost write reply.")

        with patch.object(LocalHost, "apply", lose_reply):
            self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
                plan(component("a")), save("dst/a", "original"), done("a"), fix("A"),
                save("dst/a", "corrected", old_text="original")], code=1)
        state = self.state()
        self.assertIn("dst/a", state["components"][0]["failed_edits"])
        self.assertEqual(state["pending_edit"]["content"], "corrected")
        with patch.object(LocalHost, "apply", self.fail):
            self.invoke(self.resume, "", [passed("inspected"), passed("integration")])
        return self.state()["components"][0]

    def test_lost_correction_reply_with_unchanged_file_blocks_completion(self):
        part = self.interrupt_correction(written=False)
        self.assertEqual(part["status"], "unresolved")
        self.assertIn("dst/a: Save not confirmed", part["reason"])
        self.assertEqual((self.root / "dst/a").read_text(), "original")

    def test_lost_correction_reply_with_verified_file_clears_failure(self):
        part = self.interrupt_correction(written=True)
        self.assertEqual(part["status"], "complete")
        self.assertFalse(part.get("failed_edits"))
        self.assertEqual((self.root / "dst/a").read_text(), "corrected")

    def test_interrupted_external_repair_keeps_unresolved_outcome(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "original"), done("a"), passed("a"), passed("integration")])
        prior = self.state()["current"]
        with patch.object(LocalHost, "apply", side_effect=WorkspaceError("Lost write reply.")):
            self.invoke([*self.resume, "--repair", "-"], "bad output\n.\n", [
                done("repair"), fix("A"), save("dst/a", "corrected", old_text="original")], code=1)
        with patch.object(LocalHost, "apply", self.fail), patch("mundane.port.workflow.show_answer") as show:
            self.invoke(self.resume, "", [passed("inspected")])
        state = self.state()
        self.assertEqual(state["current"], prior)
        self.assertNotIn("repair", state)
        self.assertEqual(state["reviews"][-1]["result"], "PASS inspected")
        outcome = "@repair unresolved: dst/a: Save not confirmed."
        self.assertEqual(state["repairs"][-1], outcome)
        show.assert_called_with(outcome)
        self.assertEqual((self.root / "dst/a").read_text(), "original")
        self.invoke(self.resume, "", [passed("integration")])
        report, = (self.root / ".mundane-llm-tools/ports").glob("*/report.md")
        self.assertEqual(report.read_text(encoding="utf-8").count(outcome), 1)

    def test_declined_dependency_and_reapproval(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\nno\ndefer\n", [
            plan(component("build.gradle")), save("dst/build.gradle", "dependencies { }"),
            done("Gradle"), passed("integration")])
        self.assertFalse((self.root / "dst/build.gradle").exists())
        self.assertEqual(self.state()["components"][0]["status"], "blocked")
        self.invoke([*self.resume, "--reapprove"], "automatic\ndestination\nyes\nyes\n", [
            save("dst/build.gradle", "dependencies { }"), done("Gradle"), passed("file"), passed("all")])
        self.assertTrue((self.root / "dst/build.gradle").exists())

    def test_unattended_dependency_deferred_despite_destination_grant(self):
        self.invoke(self.new, "Port\n\napprove\nunattended\ndestination\nyes\n", [
            plan(component("build.gradle"), component("b")), save("dst/build.gradle", "dependencies {}"),
            done("requested"), save("dst/b", "ok"), done("b"), passed("b"), passed("final")])
        self.assertFalse((self.root / "dst/build.gradle").exists())
        self.assertEqual(self.state()["components"][0]["status"], "blocked")
        self.assertTrue((self.root / "dst/b").exists())

    def test_partial_conversion_preserves_manual_changes_on_restart(self):
        pair = component("a")
        pair["targets"].append("dst/b")
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(pair), save("dst/a", "one"), {"status": 400}], code=1)
        (self.root / "dst/a").write_text("manual override")
        turns = self.invoke(self.resume, "", [
            save("dst/b", "two"), done("b"), passed("both"), passed("final")])
        self.assertIn("manual override", turns[0]["messages"][1]["content"])
        self.assertEqual((self.root / "dst/a").read_text(), "manual override")
        self.assertEqual((self.root / "dst/b").read_text(), "two")

    def test_delegated_dry_run_and_menu(self):
        self.provider.write_config(self.root, delegated=True)
        reply = plan(component("a"))
        turns = self.invoke([*self.new, "--dry-run"], "Port\n\nsave\n",
                            [say("REQUEST: submit_plan " + json.dumps(reply["args"])), reply])
        self.assertEqual(len(turns), 2)
        self.assertNotIn("save_target", turns[0]["messages"][0]["content"])
        self.assertNotIn("run_check", tools(turns[1]))
        path, = (self.root / ".mundane-llm-tools/ports").glob("*/report.md")
        path.write_text("stale")
        self.invoke(["--dry-run"], "1\nsave\n", [])
        self.assertIn("dst/a", path.read_text(encoding="utf-8"))

    def test_model_selects_named_check_after_baseline(self):
        argv = [sys.executable, "-c", "import os;print(os.path.exists('a'), 'MY_SERVICE' in os.environ)"]
        with self.config.open("a") as config:
            config.write('[services.jira]\ntoken_env="MY_SERVICE"\n[port.commands]\ntest=' + json.dumps(argv))
        with patch.dict(os.environ, MY_SERVICE="private"):
            turns = self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\nyes\n", [
                plan(component("a")), save("dst/a", "code"), {"call": "run_check", "args": {"name": "test"}},
                done("a"), passed("a"), passed("all")])
        state = self.state()
        self.assertEqual(state["baseline"]["test"]["output"].strip(), "False False")
        self.assertEqual(state["checks"][0]["output"].strip(), "True False")
        self.assertNotIn("run_check", tools(turns[-1]))
