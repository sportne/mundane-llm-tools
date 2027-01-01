"""Exercise durable port state in separate CLI processes with a scripted provider."""

import json

from port_case import (baseline_config, AUTOMATIC, NEW, RESUME, PortCase, blocked, component, done,
                       fix, passed, plan, python, save, tools)


GUIDED = "Port\n\napprove\nguided\ndestination\nyes\n"
SAVE_A = save("dst/a", "original")
FIRST = [plan(component("a")), SAVE_A, done("a"), passed("a")]
CHECK = {"call": "test", "args": {}}


class RecoveryTests(PortCase):
    def configure_test(self, script):
        self.provider.write_config(self.root, access='writable_dirs=["dst"]\n'
                                   + baseline_config("test", python(script)))

    def test_only_destination_edits_invalidate_the_recorded_check(self):
        self.configure_test("print('passed')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               done("a"), passed("a"), passed("integration")])
        (self.root / "src/x").write_text("different source")
        self.assertEqual(self.invoke(RESUME, "", []), [])
        self.assertIn("Current test: passed", self.record("report.md"))
        self.target.write_text("manual")
        self.invoke(RESUME, "", [passed("manual edit"), passed("integration")])
        self.assertEqual(self.target.read_text(), "manual")
        self.assertIn("Current test: unrun", self.record("report.md"))
        self.assertEqual(len(self.state()["checks"]), 1)

    def test_inspection_rechecks_targets_without_calling_the_model(self):
        self.configure_test("print('passed')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               done("a"), passed("a"), passed("integration")])
        for flag in ("--setup", "--dry-run"):
            self.target.write_text(flag)
            self.assertEqual(self.invoke([*RESUME, flag], "", []), [])
            self.assertIn("Current test: unrun", self.record("report.md"))
            self.assertEqual(self.state()["files"]["dst/a"], flag)
            self.assertEqual(self.state()["components"][0]["status"], "review")
            self.assertEqual(len(self.state()["checks"]), 1)

    def test_successful_reapproval_clears_active_blockers(self):
        self.invoke(NEW, AUTOMATIC + "no\ndefer\n", [
            plan(component("build.gradle")), save("dst/build.gradle", "apply plugin: 'java'"),
            blocked("approval needed"), passed("noted deferral")])
        self.assertIn("## Blockers", self.record("report.md"))
        self.invoke([*RESUME, "--reapprove"], "automatic\ndestination\nyes\nyes\n", [
            save("dst/build.gradle", "apply plugin: 'java'"), done("saved"),
            passed("approved file"), passed("integration")])
        self.assertEqual(self.state()["components"][0]["status"], "complete")
        self.assertNotIn("## Blockers\n\n- build.gradle:", self.record("report.md"))

    def test_declining_reopen_protects_target_from_final_correction(self):
        self.invoke(NEW, AUTOMATIC, [*FIRST, passed("integration")])
        self.invoke([*RESUME, "--instruct", "Change the API"], "\n", [passed("Affects a")])
        self.invoke(RESUME, "", [fix("a to change the API")])
        self.assertEqual(self.target.read_text(), "original")
        self.assertEqual(self.state()["final"]["status"], "unresolved")
        self.invoke([*RESUME, "--instruct", "Now change the API"], "a\n", [passed("Affects a")])
        self.invoke(RESUME, "", [save("dst/a", "changed", old_text="original"),
                                 done("changed"), passed("a"), passed("integration")])
        self.assertEqual(self.target.read_text(), "changed")

    def test_reopened_component_cannot_edit_target_shared_with_closed_component(self):
        formatter = python("from pathlib import Path; Path('a').write_text('formatted')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[commands.format]\nport="allow"\ndescription="Format."\nwrites=true\nargv='
                         + json.dumps(formatter))
        shared = component("b")
        shared["targets"].append("dst/a")
        self.invoke(NEW, AUTOMATIC, [plan(component("a"), shared), SAVE_A, done("a"), passed("a"),
                                     save("dst/b", "other"), done("b"), passed("b"), passed("all")])
        self.invoke([*RESUME, "--instruct", "Change both"], "b\n", [passed("Affects both")])
        self.invoke(RESUME, "defer\n", [
            save("dst/a", "changed", old_text="original"), save("dst/b", "new", old_text="other"),
            {"call": "format", "args": {}}, done("both"), passed("final")])
        self.assertEqual(self.target.read_text(), "original")
        self.assertEqual((self.destination / "b").read_text(), "new")
        self.assertFalse(self.state().get("checks"))
        self.assertEqual(self.state()["components"][1]["status"], "blocked")

    def configure_rewrite(self):
        rewrite = python("from pathlib import Path; p = Path('a'); p.write_text(p.read_text() + '!')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[port]\ncorrection_retries=1\n[commands.format]\nport="allow"\n'
                         'description="Format."\nwrites=true\nargv=' + json.dumps(rewrite))

    def test_rewriting_command_keeps_integration_retry_limit_across_resume(self):
        self.configure_rewrite()
        self.invoke(NEW, AUTOMATIC, [*FIRST, fix("format a"), {"call": "format", "args": {}}, done("formatted")])
        state = self.state()
        self.assertEqual(state["components"][0]["status"], "review")
        self.assertEqual(state["final"]["attempts"], 1)
        self.assertEqual(state["final"]["status"], "review")
        self.invoke(RESUME, "", [passed("checked rewritten a"), fix("different issue")])
        self.assertEqual(self.invoke(RESUME, "", []), [])
        final = self.state()["final"]
        self.assertEqual(final["attempts"], 1)
        self.assertEqual(final["status"], "unresolved")
        self.assertIn("different issue", final["reason"])
        self.assertEqual(len(self.state()["checks"]), 1)
        self.assertEqual(self.target.read_text(), "original!")

    def test_later_component_rewrites_earlier_target_before_integration(self):
        self.configure_rewrite()
        self.invoke(NEW, AUTOMATIC, [plan(component("a"), component("b")), SAVE_A, done("a"), passed("a"),
                                     save("dst/b", "b"), {"call": "format", "args": {}}, done("b"), passed("b")])
        self.assertEqual(self.state()["components"][0]["status"], "review")
        self.invoke(RESUME, "", [passed("updated a"), passed("integration")])
        self.assertEqual([review["id"] for review in self.state()["reviews"]], ["a", "b", "a", "@final"])

    def test_shared_target_save_requires_fresh_review_before_integration(self):
        shared = component("b", "a")
        shared["targets"] = ["dst/a"]
        self.invoke(NEW, AUTOMATIC, [
            plan(component("a"), shared), SAVE_A, done("a"), fix("adjust a"),
            save("dst/a", "adjusted", old_text="original"), done("adjusted"), passed("a"),
            save("dst/a", "shared", old_text="adjusted"), done("b"), passed("b")])
        state = self.state()
        self.assertEqual([part["status"] for part in state["components"]], ["review", "complete"])
        self.assertEqual(state["components"][0]["attempts"], 1)
        self.assertNotIn("dst/a", state.get("manual", {}))
        self.invoke(RESUME, "", [passed("updated a"), passed("integration")])
        state = self.state()
        self.assertEqual([(r["id"], r["revision"]) for r in state["reviews"]],
                         [("a", 1), ("a", 2), ("b", 3), ("a", 3), ("@final", 3)])
        self.assertEqual(state["final"]["status"], "complete")

    def test_dependency_awaiting_review_does_not_permanently_block_next_component(self):
        self.configure_rewrite()
        self.invoke(NEW, AUTOMATIC, [plan(component("a"), component("b"), component("c", "a")),
                                     SAVE_A, done("a"), passed("a"), save("dst/b", "b"),
                                     {"call": "format", "args": {}}, done("b"), passed("b")])
        self.assertEqual(self.state()["components"][2]["status"], "pending")
        self.invoke(RESUME, "", [passed("updated a"), save("dst/c", "c"), done("c"), passed("c"), passed("all")])
        self.assertEqual(self.state()["components"][2]["status"], "complete")
        self.assertEqual(self.state()["final"]["status"], "complete")

    def test_edit_after_completed_integration_starts_a_new_correction_budget(self):
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[port]\ncorrection_retries=1\n')
        self.invoke(NEW, AUTOMATIC, [*FIRST, fix("first"), save("dst/a", "fixed", old_text="original"),
                                     done("fixed"), passed("integration")])
        self.target.write_text("manual")
        self.invoke(RESUME, "", [passed("manual"), fix("new issue"), save("dst/a", "new", old_text="manual"),
                                 done("new fix"), passed("integration")])
        self.assertEqual(self.target.read_text(), "new")
        self.assertEqual(self.state()["final"]["attempts"], 1)
        self.assertEqual(self.state()["final"]["status"], "complete")

    def test_deleted_target_cannot_be_verified_by_pass(self):
        self.invoke(NEW, AUTOMATIC, [*FIRST, passed("integration")])
        self.target.unlink()
        self.invoke(RESUME, "", [passed("inspected a"), passed("integration")])
        self.assertFalse(self.target.exists())
        part, = self.state()["components"]
        self.assertEqual(part["status"], "unresolved")
        self.assertIn("dst/a", part["reason"])

    def test_pass_for_old_test_definition_is_not_current(self):
        self.configure_test("print('first test')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               done("a"), passed("a"), passed("integration")])
        self.assertIn("Current test: passed", self.record("report.md"))
        original = self.state()["checks"]
        self.configure_test("raise SystemExit(1)")
        self.invoke(RESUME, "", [])
        self.assertEqual(self.state()["checks"], original)
        self.assertNotIn("Current test: passed", self.record("report.md"))

    def test_edit_to_next_planned_build_file_invalidates_test(self):
        build = self.root / "dst/CMakeLists.txt"
        build.write_text("original")
        self.configure_test("from pathlib import Path; assert Path('CMakeLists.txt').read_text() == 'original'")
        self.invoke(NEW, GUIDED + "yes\nno\n", [
            plan(component("a"), component("CMakeLists.txt")), SAVE_A, CHECK, done("a"), passed("a")])
        self.assertIn("Current test: passed", self.record("report.md"))
        build.write_text("manually changed")
        self.invoke(RESUME, "yes\n", [done("build"), passed("build"), passed("integration")])
        self.assertEqual(build.read_text(), "manually changed")
        self.assertNotIn("Current test: passed", self.record("report.md"))

    def test_pause_at_second_correction_approval_preserves_pending_finding(self):
        self.invoke(NEW, GUIDED + "yes\n/pause\n", [
            plan(component("a")), SAVE_A, done("a"), fix("first"),
            save("dst/a", "better", old_text="original"),
            done("first fix"), fix("second")])
        self.assertEqual(self.state()["components"][0]["attempts"], 1)
        requests = self.invoke(RESUME, "yes\nyes\n", [
            save("dst/a", "fixed", old_text="better"), done("second fix"),
            passed("a"), passed("integration")])
        self.assertIn("save_target", tools(requests[0]))
        self.assertIn("FIX second", requests[0]["messages"][1]["content"])
        self.assertEqual(self.target.read_text(), "fixed")
        part, = self.state()["components"]
        self.assertEqual((part["attempts"], part["status"]), (2, "complete"))
        self.assertEqual(len(self.state()["reviews"]), 4)

    def test_manual_edit_while_awaiting_correction_requires_fresh_review(self):
        self.invoke(NEW, GUIDED + "/pause\n", [
            plan(component("a")), SAVE_A, done("a"), fix("old issue")])
        self.target.write_text("manual")
        requests = self.invoke(RESUME, "yes\n", [passed("manual fix"), passed("integration")])
        self.assertNotIn("save_target", tools(requests[0]))
        self.assertEqual(self.target.read_text(), "manual")
        part, = self.state()["components"]
        self.assertEqual((part.get("attempts", 0), part["status"]), (0, "complete"))

    def test_published_pass_survives_exit_before_next_turn(self):
        # Exit at the first durable review result, before any further state updates.
        script = """
import os, sys
from mundane.__main__ import main
from mundane.port.store import Migration
save = Migration.save
def interrupt(record):
    save(record)
    if record.state.get("reviews"):
        os._exit(73)
Migration.save = interrupt
sys.exit(main())
"""
        self.invoke(NEW, AUTOMATIC, FIRST, code=73, entry=("-c", script))
        self.assertEqual(self.state()["reviews"][0]["result"], "PASS a")
        self.invoke(RESUME, "", [passed("integration")])
        self.assertEqual([review["id"] for review in self.state()["reviews"]], ["a", "@final"])

    def test_interrupted_external_repair_restores_conversion_position(self):
        self.invoke(NEW, GUIDED + "no\n", [plan(component("a"), component("b", "a")),
                                          SAVE_A, done("a"), passed("a")])
        self.invoke([*RESUME, "--repair", "-"], "bad output\n.\n", [
            save("dst/a", "fixed", old_text="original"), {"status": 400}], code=1)
        self.assertEqual(self.target.read_text(), "fixed")
        interrupted = self.state()
        self.assertEqual(interrupted["repair"]["prior"], "a")
        resumed = self.invoke(RESUME, "", [done("repair"), passed("repair")])
        self.assertIn("bad output", resumed[0]["messages"][1]["content"])
        state = self.state()
        self.assertNotIn("repair", state)
        self.assertEqual(state["revision"], interrupted["revision"])
        self.assertEqual(state["current"], "a")
        self.assertFalse((self.root / "dst/b").exists())
        self.invoke(RESUME, "yes\n", [save("dst/b", "b"), done("b"),
                                      passed("b"), passed("integration")])
        self.assertEqual((self.root / "dst/b").read_text(), "b")
        self.assertEqual(self.target.read_text(), "fixed")
        self.assertEqual(self.state()["final"]["status"], "complete")
