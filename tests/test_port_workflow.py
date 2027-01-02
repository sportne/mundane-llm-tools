"""Exercise the workflow across separate turns, approvals and CLI restarts."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fake_provider import running_provider
from mundane.__main__ import main
from mundane.port import cli
from mundane.port.host import LocalHost
from mundane.port.workflow import Workflow
from mundane.workspace import WorkspaceError
from port_case import baseline_config, blocked, component, done, fix, passed, plan, save, say, tools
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
        self.errors = errors.getvalue()
        self.assertFalse(self.provider.steps, errors.getvalue() + output.getvalue())
        return self.provider.requests[start:]

    def checkpoint(self):
        path, = (self.root / ".mundane-llm-tools/ports").glob("*/migration.json")
        return json.loads(path.read_text())

    def state(self):
        return self.checkpoint()["state"]

    def test_pause_guidance_distinguishes_unsaved_choices_from_saved_work(self):
        self.invoke([*self.new, "--dry-run"], "Port\n\n/pause\n", [plan(component("a"))])
        self.assertIn("--resume NAME --dry-run", self.errors)
        self.invoke([*self.resume, "--dry-run"], "pause\n", [])
        self.assertIn("--resume NAME --dry-run", self.errors)
        self.invoke([*self.resume, "--reapprove"], "approve\nguided\ndestination\nyes\n/pause\n", [
            save("dst/a", "first"), done("first"), passed("checked")])
        self.assertIn("--resume NAME. Reuse the same --config and --workspace.", self.errors)
        self.invoke([*self.resume, "--instruct", "Preserve IDs"], "/pause\n", [passed("affected")])
        self.assertIn("--resume NAME --instruct", self.errors)
        self.assertNotIn("Preserve IDs", self.errors)
        self.invoke([*self.resume, "--repair", "-"], "unfinished paste\n", [])
        self.assertIn("--resume NAME --repair -", self.errors)
        self.invoke([*self.resume, "--reapprove"], "/pause\n", [])
        self.assertIn("--resume NAME --reapprove", self.errors)
        self.invoke([*self.resume, "--reapprove"], "guided\ndestination\nyes\n/pause\n", [fix("A")])
        self.assertIn("--resume NAME. Reuse the same --config and --workspace.", self.errors)
        self.invoke([*self.resume, "--repair", "-"], "bad output\n.\n/pause\n", [done("repair"), fix("A")])
        self.assertIn("repair", self.state())
        self.assertIn("--resume NAME. Reuse the same --config and --workspace.", self.errors)

    def test_repair_review_that_fits_clears_rejection_before_correction_pause(self):
        self.invoke(self.new, "Port\n\napprove\nguided\ndestination\nyes\nno\n", [
            plan(component("a")), save("dst/a", "first"), done("first"), passed("checked")])
        self.invoke([*self.resume, "--repair", "-", "--context-window", "8192"],
                    "Original diagnostic\n.\n", [done("repair"), {"status": 413}], code=1)
        rejected = self.state()["repair"]
        self.assertEqual(rejected["status"], "review")
        self.assertTrue(rejected["context_rejected"])

        review, = self.invoke([*self.resume, "--context-window", "32768"], "/pause\n", [fix("A")])
        self.assertIn("Check against the external diagnostic evidence:\nOriginal diagnostic",
                      review["messages"][1]["content"])
        paused = self.state()["repair"]
        self.assertNotIn("context_rejected", paused)
        self.assertEqual(paused["diagnostics"], rejected["diagnostics"])
        self.assertEqual(paused["pending_correction"], self.state()["revision"])
        self.assertIn("Paused. Continue repair:", self.errors)
        self.assertNotIn("Paused. Replace diagnostics:", self.errors)

    def test_pausing_at_unattended_command_reconciliation_requires_acknowledgement(self):
        with self.config.open("a") as config:
            config.write(baseline_config("test", [sys.executable, "-c", "pass"]))
        with patch.object(LocalHost, "command", side_effect=WorkspaceError("Lost reply.")):
            self.invoke(self.new, "Port\n\napprove\nunattended\nfile\nyes\n", [plan(component("a"))], code=1)
        self.assertEqual(self.checkpoint()["status"], "unknown")
        self.invoke([*self.resume, "--reapprove"], "unattended\nfile\n/pause\n", [])
        self.assertIn("Outcome of test unknown", self.errors)
        self.assertIn("Paused. Reconcile command:", self.errors)
        self.assertIn("--resume NAME --reconcile", self.errors)
        with patch.object(LocalHost, "command", side_effect=AssertionError):
            self.invoke([*self.resume, "--reconcile"], "yes\n", [])
        self.assertEqual(self.checkpoint()["status"], "confirmed")
        self.assertNotIn("command_pending", self.state())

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

    def edit_during_review(self, text, *, final=False):
        turn = Workflow.turn

        def edit(workflow, prompt, task, **kwargs):
            result = turn(workflow, prompt, task, **kwargs)
            if kwargs.get("stage") == "review" and (not final or "Final review of all components" in task):
                (self.root / "dst/a").write_text(text)
            return result

        return patch.object(Workflow, "turn", edit)

    def test_edit_during_correction_prompt_does_not_spend_approval_or_attempt(self):
        target = self.root / "dst/a"
        ask = cli.ask

        def edit(prompt):
            if prompt.kind == "correction" and target.read_text() == "first fix":
                target.write_text("manual")
            return ask(prompt)

        with patch.object(cli, "ask", edit):
            self.invoke(self.new, "Port\n\napprove\nguided\ndestination\nyes\nyes\nyes\n", [
                plan(component("a")), save("dst/a", "original"), done("a"), fix("first"),
                save("dst/a", "first fix", old_text="original"), done("fixed"), fix("second")])
        part, = self.state()["components"]
        self.assertEqual(part["attempts"], 1)
        self.assertEqual(target.read_text(), "manual")
        with self.edit_during_review("updated"):
            self.invoke(self.resume, "", [fix("second")])
        # This finding has not been attempted, even if the fresh review agrees.
        self.invoke(self.resume, "yes\nyes\n", [fix("second"), save("dst/a", "fixed", old_text="updated"),
                                               done("second fix"), passed("verified"), passed("integration")])
        self.assertEqual(self.state()["components"][0]["attempts"], 2)
        self.assertEqual(target.read_text(), "fixed")

    def test_edit_during_final_review_discards_stale_verdict(self):
        with self.edit_during_review("manual", final=True):
            self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
                plan(component("a")), save("dst/a", "original"), done("a"), passed("a"), passed("obsolete")])
        state = self.state()
        self.assertEqual(state["files"]["dst/a"], "manual")
        self.assertEqual(state["components"][0]["status"], "review")
        self.assertEqual(state["final"]["status"], "review")
        self.assertEqual([review["id"] for review in state["reviews"]], ["a"])
        self.invoke(self.resume, "", [passed("manual fix"), passed("integration")])
        self.assertEqual(self.state()["final"]["status"], "complete")

    def test_interrupted_failed_correction_cannot_pass_on_resume(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "original"), done("a"), fix("A"),
            save("dst/a", "corrected", old_text="not present"), {"status": 400}], code=1)
        self.invoke(self.resume, "", [passed("inspected"), passed("integration")])
        part, = self.state()["components"]
        self.assertEqual(part["status"], "unresolved")
        self.assertIn("No exact match", part["reason"])
        self.assertIn("--resume NAME --instruct TEXT", self.errors)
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

    def partial_correction(self, length, mode="automatic", *, integration=False):
        target = self.root / "dst/a"
        original = "local data " * 680 + "unique ending"
        target.write_text(original)
        open_file = Path.open

        class FailedFlush(io.StringIO):
            def close(self):
                super().close()
                raise OSError("Flush failed")

        def fail_write(path, mode="r", *args, **kwargs):
            stream = open_file(path, mode, *args, **kwargs)
            if path == target and mode == "w":
                if length == 0:
                    # Opening truncated the real file. The buffered write fails on close.
                    stream.close()
                    return FailedFlush()
                write = stream.write

                def partial(text):
                    write(text[:length])
                    raise OSError("Disk full")

                stream.write = partial
            return stream

        reviews = [passed("component")] if integration else []
        with patch.object(Path, "open", fail_write):
            self.invoke(self.new, f"Port\n\napprove\n{mode}\ndestination\nyes\n", [
                plan(component("a")), done("a"), *reviews, fix("A"),
                save("dst/a", "corrected", old_text=original)], code=1)
        self.assertEqual(target.read_text(), "corrected"[:length])
        self.assertEqual(self.checkpoint()["status"], "unknown")
        self.assertEqual(self.state()["files"]["dst/a"], original)
        self.assertEqual(self.state()["pending_edit"]["content"], "corrected")
        return target

    def test_partial_correction_preserves_both_versions_until_verified(self):
        target = self.partial_correction(4)
        checkpoint = self.checkpoint()
        with patch.object(LocalHost, "apply", self.fail):
            self.invoke([*self.resume, "--setup"], "", [])
            self.assertEqual(self.checkpoint(), checkpoint)
            for answer in ("no\n", "/pause\n"):
                self.assertEqual(self.invoke(self.resume, answer, []), [])
                self.assertEqual(self.checkpoint(), checkpoint)
                self.assertEqual(target.read_text(), "corr")
            target.write_bytes(b"corr\xe2\x82")  # Truncated UTF-8 character.
            self.assertEqual(self.invoke(self.resume, "yes\n", [], code=1), [])
            self.assertEqual(self.checkpoint(), checkpoint)
            target.write_text("corrected")
            self.invoke(self.resume, "", [passed("inspected"), passed("integration")])
        state = self.state()
        self.assertNotIn("pending_edit", state)
        self.assertFalse(state["components"][0]["failed_edits"])
        self.assertEqual(state["files"]["dst/a"], "corrected")
        self.assertEqual(state["final"]["status"], "complete")

    def test_reapproval_keeps_failed_integration_save_when_original_restored(self):
        target = self.partial_correction(4, integration=True)
        original = self.state()["files"]["dst/a"]
        self.invoke([*self.resume, "--reapprove"], "automatic\ndestination\nyes\nno\n", [])
        self.assertEqual(self.state()["pending_edit"]["content"], "corrected")
        target.write_text(original)
        self.invoke(self.resume, "", [passed("integration")])
        final = self.state()["final"]
        self.assertEqual(final["status"], "unresolved")
        self.assertIn("--resume NAME --reapprove", self.errors)
        self.assertIn("dst/a: Save not confirmed", final["reason"])
        self.assertEqual(target.read_text(), original)

    def test_reapproval_refreshes_pending_integration_finding_when_scope_changes(self):
        for name in ("a", "b"):
            (self.root / "dst" / name).write_text("existing")
        self.invoke(self.new, "Port\n\napprove\nguided\ndestination\nyes\nyes\ndefer\n/pause\n", [
            plan(component("a"), component("b")), done("a"), passed("a"), blocked("deferred"), fix("b absent")])
        turns = self.invoke([*self.resume, "--reapprove"], "automatic\ndestination\nyes\n",
                            [done("b"), passed("b"), passed("integration")])
        self.assertIn("submit_review", tools(turns[-1]))
        self.assertEqual(self.state()["final"]["status"], "complete")

    def test_reapproval_includes_retried_component_in_interrupted_integration_review(self):
        target = self.root / "dst/a"
        target.write_text("old")
        with patch.object(LocalHost, "apply", side_effect=WorkspaceError("Lost write reply.")):
            self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\ndefer\n", [
                plan(component("a"), component("b")), done("a"), passed("a"), blocked("deferred"),
                fix("correct a"), save("dst/a", "fixed", old_text="old")], code=1)
        target.write_text("fixed")
        self.invoke([*self.resume, "--reapprove"], "automatic\ndestination\nyes\n", [
            save("dst/b", "initial"), done("b"), passed("b"), fix("correct b"),
            save("dst/b", "corrected", old_text="initial"), done("fixed b"), passed("integration")])
        final = self.state()["final"]
        self.assertEqual((self.root / "dst/b").read_text(), "corrected")
        self.assertEqual(final["targets"], ["dst/a", "dst/b"])
        self.assertEqual(final["attempts"], 2)
        self.assertEqual(final["status"], "complete")

    def test_failed_flush_needs_explicit_acceptance_of_manual_repair(self):
        target = self.partial_correction(0, "unattended")
        checkpoint = self.checkpoint()
        self.assertEqual(self.invoke(self.resume, "yes\n", [], code=1), [])
        self.assertEqual(self.checkpoint(), checkpoint)
        self.assertEqual(target.read_bytes(), b"")
        target.write_text("manual repair")
        reapprove = [*self.resume, "--reapprove"]
        self.invoke(reapprove, "unattended\ndestination\nyes\n/pause\n", [])
        self.assertIn("Paused. Reconcile save:", self.errors)
        self.assertIn("--resume NAME --reconcile", self.errors)
        self.invoke(reapprove, "unattended\ndestination\nyes\nno\n", [])
        self.assertEqual(self.checkpoint()["status"], "unknown")
        self.assertEqual(self.state()["files"], checkpoint["state"]["files"])
        turns = self.invoke(reapprove, "unattended\ndestination\nyes\nyes\n",
                            [passed("inspected"), passed("integration")])
        self.assertIn("External change to dst/a", turns[0]["messages"][1]["content"])
        self.assertEqual(target.read_text(), "manual repair")
        self.assertEqual(self.state()["files"]["dst/a"], "manual repair")
        self.assertNotIn("pending_edit", self.state())

    def test_interrupted_external_repair_keeps_unresolved_outcome(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "original"), done("a"), passed("a"), passed("integration")])
        prior = self.state()["current"]
        with patch.object(LocalHost, "apply", side_effect=WorkspaceError("Lost write reply.")):
            self.invoke([*self.resume, "--repair", "-"], "bad output\n.\n", [
                done("repair"), fix("A"), save("dst/a", "corrected", old_text="original")], code=1)
        target = self.root / "dst/a"
        target.write_text("partial")
        self.invoke([*self.resume, "--instruct", "Preserve IDs"], "/pause\n", [])
        self.assertIn("Paused. Reconcile save:", self.errors)
        self.assertIn("--resume NAME --reconcile. Reuse the same --config and --workspace.", self.errors)
        target.write_text("original")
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
        self.assertIn("--resume NAME --reapprove", self.errors)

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
            config.write('[services.jira]\ntoken_env="MY_SERVICE"\n' + baseline_config("test", argv))
        with patch.dict(os.environ, MY_SERVICE="private"):
            turns = self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\nyes\n", [
                plan(component("a")), save("dst/a", "code"), {"call": "test", "args": {}},
                done("a"), passed("a"), passed("all")])
        state = self.state()
        self.assertEqual(state["baseline"]["test"]["output"].strip(), "False False")
        self.assertEqual(state["checks"][0]["output"].strip(), "True False")
        self.assertNotIn("test", tools(turns[-1]))
