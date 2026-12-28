"""Exercise durable port state in separate CLI processes with a scripted provider."""

import json

from port_case import AUTOMATIC, NEW, RESUME, PortCase
from test_port_pilots import save, tools
from test_port_runner import python
from test_port_workflow import component, plan, say


GUIDED = "Port\n\napprove\nguided\ndestination\nyes\n"
SAVE_A = save("dst/a", "original")
FIRST = [plan(component("a")), SAVE_A, say("DONE a"), say("PASS a")]
CHECK = {"call": "run_check", "args": {"name": "test"}}


class RecoveryTests(PortCase):
    def configure_test(self, script):
        self.provider.write_config(self.root, access='writable_dirs=["dst"]\n[port.commands]\ntest='
                                   + json.dumps(python(script)))

    def test_only_destination_edits_invalidate_the_recorded_check(self):
        self.configure_test("print('passed')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               say("DONE a"), say("PASS a"), say("PASS integration")])
        (self.root / "src/x").write_text("different source")
        self.assertEqual(self.invoke(RESUME, "", []), [])
        self.assertIn("Current test: passed", self.record("report.md"))
        self.target.write_text("manual")
        self.invoke(RESUME, "", [say("PASS manual edit"), say("PASS integration")])
        self.assertEqual(self.target.read_text(), "manual")
        self.assertIn("Current test: unrun", self.record("report.md"))
        self.assertEqual(len(self.state()["checks"]), 1)

    def test_inspection_rechecks_targets_without_calling_the_model(self):
        self.configure_test("print('passed')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               say("DONE a"), say("PASS a"), say("PASS integration")])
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
            say("BLOCKED approval needed"), say("PASS noted deferral")])
        self.assertIn("## Blockers", self.record("report.md"))
        self.invoke([*RESUME, "--reapprove"], "automatic\ndestination\nyes\nyes\n", [
            save("dst/build.gradle", "apply plugin: 'java'"), say("DONE saved"),
            say("PASS approved file"), say("PASS integration")])
        self.assertEqual(self.state()["components"][0]["status"], "complete")
        self.assertNotIn("## Blockers\n\n- build.gradle:", self.record("report.md"))

    def test_declining_reopen_protects_target_from_final_correction(self):
        self.invoke(NEW, AUTOMATIC, [*FIRST, say("PASS integration")])
        self.invoke([*RESUME, "--instruct", "Change the API"], "\n", [say("Affects a")])
        self.invoke(RESUME, "", [say("FIX a to change the API")])
        self.assertEqual(self.target.read_text(), "original")
        self.assertEqual(self.state()["final"]["status"], "unresolved")
        self.invoke([*RESUME, "--instruct", "Now change the API"], "a\n", [say("Affects a")])
        self.invoke(RESUME, "", [save("dst/a", "changed", old_text="original"),
                                 say("DONE changed"), say("PASS a"), say("PASS integration")])
        self.assertEqual(self.target.read_text(), "changed")

    def test_reopened_component_cannot_edit_target_shared_with_closed_component(self):
        formatter = python("from pathlib import Path; Path('a').write_text('formatted')")
        with self.config.open("a", encoding="utf-8") as config:
            config.write('[port]\nexecution_approval="never"\n[port.commands.format]\nwrites=true\nargv='
                         + json.dumps(formatter))
        shared = component("b")
        shared["targets"].append("dst/a")
        self.invoke(NEW, AUTOMATIC, [plan(component("a"), shared), SAVE_A, say("DONE a"), say("PASS a"),
                                     save("dst/b", "other"), say("DONE b"), say("PASS b"), say("PASS all")])
        self.invoke([*RESUME, "--instruct", "Change both"], "b\n", [say("Affects both")])
        self.invoke(RESUME, "defer\n", [
            save("dst/a", "changed", old_text="original"), save("dst/b", "new", old_text="other"),
            {"call": "run_check", "args": {"name": "format"}}, say("DONE both"), say("PASS final")])
        self.assertEqual(self.target.read_text(), "original")
        self.assertEqual((self.destination / "b").read_text(), "new")
        self.assertEqual(self.state()["checks"][0]["status"], "unrun")
        self.assertEqual(self.state()["components"][1]["status"], "blocked")

    def test_deleted_target_cannot_be_verified_by_pass(self):
        self.invoke(NEW, AUTOMATIC, [*FIRST, say("PASS integration")])
        self.target.unlink()
        self.invoke(RESUME, "", [say("PASS inspected a"), say("PASS integration")])
        self.assertFalse(self.target.exists())
        part, = self.state()["components"]
        self.assertEqual(part["status"], "unresolved")
        self.assertIn("dst/a", part["reason"])

    def test_pass_for_old_test_definition_is_not_current(self):
        self.configure_test("print('first test')")
        self.invoke(NEW, AUTOMATIC + "yes\n", [plan(component("a")), SAVE_A, CHECK,
                                               say("DONE a"), say("PASS a"), say("PASS integration")])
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
            plan(component("a"), component("CMakeLists.txt")), SAVE_A, CHECK, say("DONE a"), say("PASS a")])
        self.assertIn("Current test: passed", self.record("report.md"))
        build.write_text("manually changed")
        self.invoke(RESUME, "yes\n", [say("DONE build"), say("PASS build"), say("PASS integration")])
        self.assertEqual(build.read_text(), "manually changed")
        self.assertNotIn("Current test: passed", self.record("report.md"))

    def test_pause_at_second_correction_approval_preserves_pending_finding(self):
        self.invoke(NEW, GUIDED + "yes\n/pause\n", [
            plan(component("a")), SAVE_A, say("DONE a"), say("FIX first"),
            save("dst/a", "better", old_text="original"),
            say("DONE first fix"), say("FIX second")])
        self.assertEqual(self.state()["components"][0]["attempts"], 1)
        requests = self.invoke(RESUME, "yes\nyes\n", [
            save("dst/a", "fixed", old_text="better"), say("DONE second fix"),
            say("PASS a"), say("PASS integration")])
        self.assertIn("save_target", tools(requests[0]))
        self.assertIn("FIX second", requests[0]["messages"][1]["content"])
        self.assertEqual(self.target.read_text(), "fixed")
        part, = self.state()["components"]
        self.assertEqual((part["attempts"], part["status"]), (2, "complete"))
        self.assertEqual(len(self.state()["reviews"]), 4)

    def test_manual_edit_while_awaiting_correction_requires_fresh_review(self):
        self.invoke(NEW, GUIDED + "/pause\n", [
            plan(component("a")), SAVE_A, say("DONE a"), say("FIX old issue")])
        self.target.write_text("manual")
        requests = self.invoke(RESUME, "yes\n", [say("PASS manual fix"), say("PASS integration")])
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
        self.invoke(RESUME, "", [say("PASS integration")])
        self.assertEqual([review["id"] for review in self.state()["reviews"]], ["a", "@final"])

    def test_interrupted_external_repair_restores_conversion_position(self):
        self.invoke(NEW, GUIDED + "no\n", [plan(component("a"), component("b", "a")),
                                          SAVE_A, say("DONE a"), say("PASS a")])
        self.invoke([*RESUME, "--repair", "-"], "bad output\n.\n", [
            save("dst/a", "fixed", old_text="original"), {"status": 400}], code=1)
        self.assertEqual(self.target.read_text(), "fixed")
        interrupted = self.state()
        self.assertEqual(interrupted["repair"]["prior"], "a")
        resumed = self.invoke(RESUME, "", [say("DONE repair"), say("PASS repair")])
        self.assertIn("bad output", resumed[0]["messages"][1]["content"])
        state = self.state()
        self.assertNotIn("repair", state)
        self.assertEqual(state["revision"], interrupted["revision"])
        self.assertEqual(state["current"], "a")
        self.assertFalse((self.root / "dst/b").exists())
        self.invoke(RESUME, "yes\n", [save("dst/b", "b"), say("DONE b"),
                                      say("PASS b"), say("PASS integration")])
        self.assertEqual((self.root / "dst/b").read_text(), "b")
        self.assertEqual(self.target.read_text(), "fixed")
        self.assertEqual(self.state()["final"]["status"], "complete")
