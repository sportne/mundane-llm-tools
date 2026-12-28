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
from scratch import scratch_workspace
from test_port_pilots import save, tools


def say(text):
    return {"text": text}


def component(name, *depends):
    return dict(id=name, description="Convert " + name, depends=depends,
                targets=["dst/" + name], sources=["src/x"])


def plan(*parts):
    return say(json.dumps({"components": parts}))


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
            say("DONE first"), say("PASS checked")])
        turns = self.invoke([*self.resume, "--repair", "-"], "failed first\n.\n", [
            save("dst/a", "fixed", old_text="first"), say("DONE fix"), say("PASS fix")])
        self.assertNotIn("dst/b", turns[0]["messages"][1]["content"])
        self.assertFalse((self.root / "dst/b").exists())
        self.assertEqual((self.root / "dst/a").read_text(), "fixed")
        self.invoke([*self.resume, "--instruct", "Preserve IDs"], "\n", [say("PASS affects b")])
        turns = self.invoke(self.resume, "yes\n", [save("dst/b", "second"), say("DONE b"),
                                                  say("PASS b"), say("PASS integrated")])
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
                    say("BLOCKED unsupported"), save("dst/" + mode, "ok"),
                    say("DONE independent"), say("PASS independent"), say("PASS noted exclusions")])
                self.assertTrue((self.root / "dst" / mode).exists())
                self.assertFalse((self.root / "dst/b").exists())

    def test_separate_reviewer_retry_budget_and_no_progress(self):
        with self.config.open("a") as config:
            config.write(f'[port.review_model]\nname="critic"\nbase_url="{self.provider.url}"\n')
        turns = self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "bad"), say("DONE first"), say("FIX a:1 bug"),
            save("dst/a", "better", old_text="bad"), say("DONE fix"), say("FIX a:1 bug"),
            say("PASS nothing else")])
        self.assertEqual([t["model"] for t in turns].count("critic"), 3)
        self.assertTrue(all("save_target" not in tools(t) for t in turns if t["model"] == "critic"))
        part, = self.state()["components"]
        self.assertEqual(part["attempts"], 1)
        self.assertIn("Repeated", part["reason"])
        self.invoke(self.resume, "", [])

    def test_interrupted_correction_keeps_attempt_and_completed_edits(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\n", [
            plan(component("a")), save("dst/a", "a"), say("DONE a"), say("FIX A"),
            save("dst/a", "b", old_text="a"), {"status": 400}], code=1)
        self.assertEqual(self.state()["components"][0]["attempts"], 1)
        self.invoke(self.resume, "", [say("FIX B"), save("dst/a", "c", old_text="b"), say("DONE B"),
                                      say("FIX C"), say("PASS integration")])
        self.assertEqual(self.state()["components"][0]["attempts"], 2)
        self.assertEqual((self.root / "dst/a").read_text(), "c")

    def test_declined_dependency_and_reapproval(self):
        self.invoke(self.new, "Port\n\napprove\nautomatic\ndestination\nyes\nno\ndefer\n", [
            plan(component("build.gradle")), save("dst/build.gradle", "dependencies { }"),
            say("DONE Gradle"), say("PASS integration")])
        self.assertFalse((self.root / "dst/build.gradle").exists())
        self.assertEqual(self.state()["components"][0]["status"], "blocked")
        self.invoke([*self.resume, "--reapprove"], "automatic\ndestination\nyes\nyes\n", [
            save("dst/build.gradle", "dependencies { }"), say("DONE Gradle"), say("PASS file"), say("PASS all")])
        self.assertTrue((self.root / "dst/build.gradle").exists())

    def test_unattended_dependency_deferred_despite_destination_grant(self):
        self.invoke(self.new, "Port\n\napprove\nunattended\ndestination\nyes\n", [
            plan(component("build.gradle"), component("b")), save("dst/build.gradle", "dependencies {}"),
            say("DONE requested"), save("dst/b", "ok"), say("DONE b"), say("PASS b"), say("PASS final")])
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
            save("dst/b", "two"), say("DONE b"), say("PASS both"), say("PASS final")])
        self.assertIn("manual override", turns[0]["messages"][1]["content"])
        self.assertEqual((self.root / "dst/a").read_text(), "manual override")
        self.assertEqual((self.root / "dst/b").read_text(), "two")

    def test_delegated_dry_run_and_menu(self):
        self.provider.write_config(self.root, delegated=True)
        reply = plan(component("a"))["text"]
        turns = self.invoke([*self.new, "--dry-run"], "Port\n\nsave\n",
                            [say("ANSWER: " + reply), say("ANSWER")])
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
                say("DONE a"), say("PASS a"), say("PASS all")])
        state = self.state()
        self.assertEqual(state["baseline"]["test"]["output"].strip(), "False False")
        self.assertEqual(state["checks"][0]["output"].strip(), "True False")
        self.assertNotIn("run_check", tools(turns[-1]))
