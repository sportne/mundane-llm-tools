"""Exercise pinned Git, a local SSH worker process, and port checkpoints."""

import io
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat, EDIT, READ
from port_case import command
from mundane.browser.demo import DemoClient, DemoJira, call, repository
from mundane.browser.reviews import review_details
from mundane.tools.jira import TOOLS
from mundane.config import WorkerSettings
from mundane.port.host import LocalHost
from mundane.port.questions import Prompt
from mundane.worker_transport import LAUNCHER, Channel, Disconnected


class Workflows(BrowserCase):
    workflows = ("review",)

    def test_demo_jira_and_chat_without_git(self):
        with patch.dict(os.environ, PATH=""):
            self.assertFalse(repository(self.root))
            jira = DemoJira()
            self.chat = self.server.chat = Chat(DemoClient(self.chat.client.model), self.chat.context,
                                                extra_tools=[tool(jira) for tool in TOOLS])
            self.submit("Read Jira STOCK-42")
            self.chat.run_next()
            answer = self.request()["turns"][-1]["answer"]
            self.assertIn("STOCK-42", answer)
            self.assertIn("Simulated Jira issue", answer)

    def repo(self):
        (self.root / "test_stock.py").write_text("from stock import can_fulfill\n\nassert can_fulfill(5, 5)\n")
        repository(self.root)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        return subprocess.check_output(["git", *args], cwd=self.root, env=env, text=True).strip()

    # Launch the SSH worker locally so requests cross the real process boundary without
    # needing an SSH host.
    def remote(self):
        settings = WorkerSettings("sample", "python3", str(self.root),
                               {"readable_dirs": ["."], "writable_dirs": ["."]}, self.root / "config.toml", 0)
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=[sys.executable, "-I", "-u", "-c", LAUNCHER]))
        self.chat = self.server.chat = Chat(self.chat.client, settings, enabled=self.workflows)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)

    def test_review_uses_pinned_pair_and_keeps_dirty_chat(self):
        self.repo()
        self.turn("Private chat", "Chat response")
        self.assertEqual(self.action("tool", name="all", enabled=False)["tools"], [])
        state = self.action("compare", base="release", head="HEAD")
        pair = state["comparison"]
        self.assertEqual(pair["mode"], "merge-base")
        self.assertEqual(pair["refs"], ["release", "HEAD"])
        self.assertEqual(pair["base"], self.git("rev-parse", "baseline"))
        self.assertEqual(pair["files"], [{"path": "stock.py", "status": "M"}])
        preview = state["result"]["evidence"]
        self.assertIn("available > requested", preview["text"])
        self.assertEqual(pair["findings"], [])
        self.assertEqual(len(self.provider.requests), 1)
        self.git("branch", "-f", "release", "HEAD")
        self.file.write_text("DO NOT USE WORKTREE")
        self.provider.steps.extend([{"call": "git_diff", "args": {}}, {"text": "See head:stock.py:2"}])
        state = self.action("review", comparison=pair["id"])
        self.assertEqual(state["turns"][0]["question"], "Private chat")
        self.assertTrue(state["dirty"])
        self.assertEqual(state["comparison"]["mode"], "merge-base")
        self.assertEqual(state["comparison"]["report"], "See head:stock.py:2")
        self.assertEqual(state["comparison"]["findings"], [])
        self.assertNotIn("evidence", state["result"])
        self.assertNotIn("Private chat", str(self.provider.requests[-1]))
        self.assertNotIn("DO NOT USE WORKTREE", str(self.provider.requests[-1]))
        self.assertIn("available > requested", self.provider.requests[-1]["messages"][-1]["content"])
        self.assertEqual(state["tools"], [])
        self.assertIn(pair["base"], str(self.provider.requests[-1]))
        self.assertNotIn("edit_file", str(self.provider.requests[-1]))
        args = dict(comparison=pair["id"], index=0)
        self.assertEqual(self.action("evidence", kind="files", **args)["result"]["evidence"], preview)
        state = self.action("evidence", kind="references", **args)
        self.assertIn("available > requested", state["result"]["evidence"]["text"])
        self.assertEqual(state["result"]["evidence"]["patch"], preview["text"])
        self.assertEqual(state["count"], 1)

    def test_review_keeps_unicode_line_separator_in_filename(self):
        self.repo()
        path = "stock\u2028check.py"
        (self.root / path).write_bytes(b"check_stock()\n")
        self.git("-c", "core.autocrlf=false", "add", "--", path)
        head = self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit-tree", self.git("write-tree"), "-p", "HEAD", "-m", "Add check")
        state = self.action("compare", base="HEAD", head=head)
        pair = state["comparison"]
        self.assertEqual(pair["files"], [{"path": path, "status": "A"}])
        self.assertNotIn("evidence", state["result"])  # Nonprintable paths cannot be opened.
        self.provider.steps.append({"text": f"### Low · Missing argument — `head:{path}:1`\n\nPass a quantity."})
        review = self.action("review", comparison=pair["id"])["comparison"]
        self.assertEqual(review["references"], [dict(side="head", path=path, line=1)])
        self.assertEqual(review["findings"][0]["primary"], 0)

    def test_local_review_compares_the_selected_snapshot_and_rejects_stale_evidence(self):
        self.repo()
        self.file.write_bytes(b"def can_fulfill(available, requested):\n    return False\n")
        self.git("add", "stock.py")
        self.file.write_bytes(b"def can_fulfill(available, requested):\n    return available >= requested\n")
        staged = self.action("compare", mode="staged")
        pair = staged["comparison"]
        self.assertEqual(pair["mode"], "staged")
        self.assertIn("+    return False", staged["result"]["evidence"]["text"])
        self.assertFalse(self.provider.requests)
        self.provider.steps.append({"text": "### High · Rejects stock — `head:stock.py:2`\n\nReturns false."})
        reviewed = self.action("review", comparison=pair["id"])["comparison"]
        self.assertTrue(reviewed["findings"])
        ref = dict(comparison=pair["id"], kind="references", index=0)
        self.assertIn("2:     return False", self.request("/api/evidence", ref, timeout=20)["text"])

        working = self.action("compare", mode="uncommitted")
        pair = working["comparison"]
        self.assertEqual(pair["mode"], "uncommitted")
        self.assertIn("+    return available >= requested", working["result"]["evidence"]["text"])
        self.assertEqual(pair["findings"], [])
        self.request("/api/evidence", ref, status=409)
        self.file.write_bytes(b"changed again\n")
        error = self.request("/api/evidence", dict(comparison=pair["id"], kind="files", index=0),
                             status=422, timeout=20)
        self.assertIn("Compare again", error["error"])

    def test_native_and_delegated_review_use_the_same_staged_evidence(self):
        self.repo()
        self.file.write_bytes(b"def can_fulfill(available, requested):\n    return requested < available\n")
        self.git("add", "stock.py")
        index = self.git("write-tree")
        working = b"def can_fulfill(available, requested):\n    return requested <= available\n"
        self.file.write_bytes(working)
        report = "### High · Rejects exact orders — `head:stock.py:2`\n\nEquality must pass."
        diff = {"call": "git_diff", "args": {"path": "stock.py"}}
        for delegated in (False, True):
            with self.subTest(delegated=delegated):
                start = len(self.provider.requests)
                if delegated:
                    self.action("delegation", enabled=True)
                pair = self.action("compare", mode="staged")["comparison"]
                self.assertEqual(len(self.provider.requests), start)
                if delegated:
                    steps = [{"text": 'REQUEST: git_diff {"path":"stock.py"}'}, diff,
                             {"text": "ANSWER: " + report}, {"text": "ANSWER"}]
                else:
                    steps = [diff, {"text": report}]
                self.provider.steps.extend(steps)
                reviewed = self.action("review", comparison=pair["id"])["comparison"]
                requests = self.provider.requests[start:]
                self.assertEqual(len(requests), len(steps))
                evidence = requests[2 if delegated else 1]["messages"][-1]["content"]
                self.assertIn("+    return requested < available", evidence)
                self.assertNotIn("requested <= available", str(requests))
                self.assertIn("Staged changes", reviewed["report"])
                self.assertIn(report, reviewed["report"])
                self.assertEqual(reviewed["references"], [dict(side="head", path="stock.py", line=2)])
                ref = dict(comparison=pair["id"], kind="references", index=0)
                self.assertIn("2:     return requested < available", self.request("/api/evidence", ref)["text"])
                self.assertEqual(self.git("write-tree"), index)
                self.assertEqual(self.file.read_bytes(), working)

    def test_unsupported_working_tree_filter_preserves_staged_comparison(self):
        self.repo()
        (self.root / ".gitattributes").write_bytes(b"stock.py filter=mundane-offline-review-test\n")
        self.git("add", ".gitattributes")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Assign a clean filter")
        self.file.write_bytes(b"staged change\n")
        self.git("add", "stock.py")
        staged = self.action("compare", mode="staged")["comparison"]
        self.assertEqual(staged["files"], [{"path": "stock.py", "status": "M"}])
        failed = self.action("compare", mode="uncommitted")
        self.assertIn("external clean filter: stock.py", failed["result"]["error"])
        self.assertEqual(failed["comparison"], staged)
        self.assertFalse(self.provider.requests)

    def test_direct_review_keeps_base_only_changes_and_citations(self):
        self.repo()
        pair = self.action("compare", base="release", head="HEAD", mode="direct")["comparison"]
        self.assertEqual(pair["mode"], "direct")
        self.assertEqual(pair["base"], self.git("rev-parse", "release"))
        self.assertEqual(pair["files"], [{"path": "release-notes.md", "status": "D"},
                                         {"path": "stock.py", "status": "M"}])
        self.git("branch", "-f", "release", "HEAD")
        self.provider.steps.append({"text": "See base:release-notes.md:1"})
        review = self.action("review", comparison=pair["id"])["comparison"]
        self.assertEqual(review["mode"], "direct")
        self.assertIn("release-notes.md", str(self.provider.requests[-1]))
        state = self.action("evidence", comparison=pair["id"], kind="references", index=0)
        self.assertIn("Inventory release notes", state["result"]["evidence"]["text"])

    def test_same_pinned_comparison_preserves_review_and_renews_evidence_id(self):
        self.repo()
        pair = self.action("compare", base="release", head="HEAD")["comparison"]
        report = "### High · Incorrect boundary — `head:stock.py:2`\nExact stock is rejected."
        self.provider.steps.append({"text": report})
        reviewed = self.action("review", comparison=pair["id"])
        self.assertTrue(reviewed["comparison"]["findings"])
        self.assertTrue(reviewed["reviewActivity"]["events"])
        # Different labels resolve to the same effective merge base and head.
        current = self.action("compare", base="baseline", head="main")
        updated = current["comparison"]
        self.assertNotEqual(updated["id"], pair["id"])
        self.assertEqual(updated["refs"], ["baseline", "main"])
        for key in ("mode", "base", "head", "report", "findings", "references"):
            self.assertEqual(updated[key], reviewed["comparison"][key])
        self.assertEqual(current["reviewActivity"], reviewed["reviewActivity"])
        self.assertIsNone(current["previousReport"])
        data = dict(kind="references", index=0, comparison=pair["id"])
        self.request("/api/evidence", data, status=409)
        source = self.request("/api/evidence", dict(data, comparison=updated["id"]))
        self.assertIn("available > requested", source["text"])
        self.assertEqual(len(self.provider.requests), 1)

    def test_changed_mode_and_moving_branch_rotate_only_the_last_reviewed_report(self):
        self.repo()
        # Distinct object IDs can have identical public labels after redaction.
        self.chat.credentials.extend(["private-value", self.git("rev-parse", "baseline"),
                                      self.git("rev-parse", "release")])
        refs = dict(base="baseline", head="HEAD")
        pair = self.action("compare", **refs)["comparison"]
        self.provider.steps.extend([{"text": "First private-value at head:stock.py:2"}, {"text": "Second"}])
        first = self.action("review", comparison=pair["id"])["comparison"]
        self.assertIn("[redacted]", first["report"])
        direct = self.action("compare", mode="direct", **refs)
        self.assertEqual(direct["previousReport"], {k: first[k] for k in ("mode", "base", "head", "report")})
        self.assertNotIn("private-value", str(direct))
        self.assertEqual(direct["comparison"]["references"], [])
        self.assertIsNone(direct["comparison"]["report"])
        self.assertIsNone(direct["reviewActivity"])
        reviewed = self.action("review", comparison=direct["comparison"]["id"])
        self.assertEqual(reviewed["previousReport"], direct["previousReport"])
        failed = self.action("compare", base="missing-branch", head="HEAD")
        self.assertIn("error", failed["result"])
        for key in ("comparison", "previousReport", "reviewActivity"):
            self.assertEqual(failed[key], reviewed[key])
        self.git("branch", "-f", "baseline", "release")
        changed = self.action("compare", mode="direct", **refs)
        second = reviewed["comparison"]
        self.assertEqual(changed["comparison"]["base"], "[redacted]")
        self.assertNotEqual(changed["comparison"]["files"], second["files"])
        self.assertEqual(changed["previousReport"], {k: second[k] for k in ("mode", "base", "head", "report")})
        self.assertIsNone(changed["comparison"]["report"])
        unreviewed = self.action("compare", base="HEAD", head="HEAD")
        self.assertEqual(unreviewed["previousReport"], changed["previousReport"])
        self.assertEqual(len(self.provider.requests), 2)

    def test_rerun_archives_only_distinct_published_reports(self):
        self.repo()
        self.chat.credentials.extend(["private-first", "private-second"])
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        self.provider.steps.extend([{"text": "First private-first at head:stock.py:2"},
                                    {"text": "Updated private-first"}, {"text": "Updated private-second"},
                                    {"status": 400}])
        first = self.action("review", comparison=pair["id"])["comparison"]
        archive = {key: first[key] for key in ("base", "head", "mode", "report")}
        self.assertIn("[redacted]", archive["report"])
        for attempt in range(3):
            state = self.action("review", comparison=pair["id"])
            self.assertEqual("error" in state["result"], attempt == 2)
            self.assertEqual(state["comparison"]["report"], "Updated [redacted]")
            self.assertEqual(state["comparison"]["references"], [])
            self.assertEqual(state["previousReport"], archive)
            self.assertNotIn("private-", str(state))

    def test_browse_other_file_during_review_without_touching_the_job(self):
        self.repo()
        pair = self.action("compare", base="release", head="HEAD", mode="direct")["comparison"]
        self.assertEqual(pair["files"][0]["path"], "release-notes.md")
        self.file.write_text("Uncommitted work", encoding="utf-8")
        self.git("branch", "-f", "release", "HEAD")
        self.provider.steps.append({"text": "See head:stock.py:2"})
        waiting, resume = threading.Event(), threading.Event()
        complete = self.chat.client.complete

        def wait_for_browser(*args, **kwargs):
            waiting.set()
            self.assertTrue(resume.wait(10))
            return complete(*args, **kwargs)

        data = dict(comparison=pair["id"], kind="files", index=1)
        with patch.object(self.chat.client, "complete", wait_for_browser), ThreadPoolExecutor(1) as pool:
            before = time.time_ns() // 1_000_000
            job = pool.submit(self.action, "review", comparison=pair["id"])
            try:
                self.assertTrue(waiting.wait(10))
                active = self.request()
                self.assertEqual(active["active"]["action"], "review")
                self.assertLessEqual(before, active["active"]["startedAt"])
                other = self.request("/api/evidence", data)
                self.assertEqual(other["path"], "stock.py")
                self.assertIn("available > requested", other["text"])
                self.assertNotIn("Uncommitted work", other["text"])
                self.assertEqual(self.request(), active)
            finally:
                resume.set()
            result = job.result()
        self.assertEqual(result["comparison"]["report"], "See head:stock.py:2")
        self.assertTrue(result["reviewActivity"]["events"])
        self.assert_activity_times(active["active"], result, "reviewActivity")
        self.assertEqual(result["reviewActivity"], dict(events=result["result"]["events"], error=None,
                                                       startedAt=result["result"]["startedAt"],
                                                       finishedAt=result["result"]["finishedAt"]))
        source = self.request("/api/evidence", dict(data, kind="references", index=0))
        self.assertEqual(source["patch"], other["text"])
        self.assertEqual(self.request(), result)
        self.assertIsNone(self.action("compare", base="baseline", head="HEAD")["reviewActivity"])
        self.request("/api/evidence", data, status=409)

    def test_evidence_requires_authentication_valid_indexes_and_matching_scope(self):
        self.repo()
        self.chat.credentials.append("stock.py")
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        data = dict(comparison=pair["id"], kind="files", index=0)
        self.request("/api/evidence", data, status=403, Authorization="")
        self.request("/api/evidence", data, status=403, Origin="null")
        for extra in (dict(path="stock.py"), dict(index=-1), dict(index=True), dict(index=1),
                      dict(comparison=True), dict(kind="references"), dict(kind="unknown")):
            self.request("/api/evidence", data | extra, status=400)
        evidence = self.request("/api/evidence", data)
        self.assertIn("available > requested", evidence["text"])
        self.assertNotIn("stock.py", str(evidence))
        self.chat.credentials.append("private-key")
        self.chat.diagnostics.verbose = True
        with (patch("mundane.browser.reviews.evidence", side_effect=OSError("Read failed: private-key")),
              redirect_stderr(io.StringIO()) as log):
            failed = self.request("/api/evidence", data, status=422)
        self.assertRegex(log.getvalue(), r"action evidence \(\d+\.\d+s\)")
        self.assertNotIn("private-key", log.getvalue())
        self.assertNotIn("Read failed", log.getvalue())
        self.chat.diagnostics.verbose = False
        self.assertIn("Read failed", failed["error"])
        self.assertNotIn("private-key", str(failed))
        restricted = self.root / "restricted"
        restricted.mkdir()
        with patch.object(self.chat, "settings", replace(self.chat.settings, readable=(restricted,))):
            denied = self.request("/api/evidence", data, status=422)
        self.assertIn("scope", denied["error"].lower())
        self.assertNotIn("available > requested", str(denied))
        self.assertFalse(self.provider.requests)

    def test_pending_reference_reads_are_bounded_and_discarded_when_report_changes(self):
        self.repo()
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        self.provider.steps.extend([{"text": "See head:stock.py:2"}, {"text": "See base:stock.py:1"}])
        self.action("review", comparison=pair["id"])
        data = dict(comparison=pair["id"], kind="references", index=0)
        reading, release = threading.Barrier(3, timeout=6), threading.Event()

        def wait_for_report(*args, **kwargs):
            reading.wait()
            release.wait(6)
            return {"text": "Old citation"}

        with patch("mundane.browser.reviews.evidence", wait_for_report), ThreadPoolExecutor(2) as pool:
            reads = [pool.submit(self.request, "/api/evidence", data, status=409, timeout=10) for _ in range(2)]
            try:
                reading.wait()
                self.request("/api/evidence", data, status=429)
                newer = self.action("review", comparison=pair["id"])
                self.assertEqual(newer["comparison"]["report"], "See base:stock.py:1")
            finally:
                release.set()
            for read in reads:
                self.assertNotIn("Old citation", str(read.result()))
        self.assertEqual(self.request("/api/evidence", data)["side"], "base")

    def test_demo_review_uses_local_evidence(self):
        self.repo()
        self.chat.client = DemoClient(self.chat.client.model)
        self.file.write_text("def can_fulfill(available, requested):\n    return available >= requested\n")
        self.git("add", "stock.py")
        for mode in ("staged", "uncommitted"):
            with self.subTest(mode=mode), patch("mundane.browser.demo.pause"):
                pair = self.action("compare", mode=mode)["comparison"]
                report = self.action("review", comparison=pair["id"])["comparison"]["report"]
                self.assertIn("No actionable findings", report)
                self.assertIn("## Coverage", report)
                self.assertNotIn("Tool error", report)

    def test_delegated_demo_review_uses_review_tools_with_either_stop_policy(self):
        self.repo()
        model = self.chat.client.model
        for local in (False, True):
            with self.subTest(local=local), patch("mundane.browser.demo.pause"):
                self.chat.client = DemoClient(replace(model, local_stop_models=(model.name,) if local else ()))
                self.assertTrue(self.action("delegation", enabled=True)["delegated"])
                pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
                review = self.action("review", comparison=pair["id"])["comparison"]
                self.assertIn("Exact-stock orders are rejected", review["report"])
                self.assertIn("## Coverage", review["report"])
                self.assertFalse(self.provider.requests)

    def test_demo_review_distinguishes_primary_line_and_supporting_test(self):
        self.repo()
        self.chat.client = DemoClient(self.chat.client.model)
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        with patch("mundane.browser.demo.pause"):
            review = self.action("review", comparison=pair["id"])["comparison"]
        finding, = review["findings"]
        self.assertEqual(finding["primary"], 0)
        self.assertEqual(finding["severity"], "High")
        self.assertEqual(finding["title"], "Exact-stock orders are rejected")
        self.assertIn("`head:test_stock.py:3`", finding["body"])
        self.assertIn("## Coverage", review["report"])
        self.assertNotIn("## Coverage", finding["body"])
        self.assertEqual(review["references"], [dict(side="head", path="stock.py", line=2),
                                                dict(side="head", path="test_stock.py", line=3)])
        source = self.action("evidence", comparison=pair["id"], kind="references", index=1)["result"]["evidence"]
        self.assertIn("3: assert can_fulfill", source["text"])
        self.assertNotIn("patch", source)

    def test_review_anchors_only_explicit_headings_outside_code(self):
        report = """See `head:order.py:4`.

### Medium · Removed guard — `base:old file.py:2`
The caller in `head:order.py:4` passes zero.

~~~~md
### High · Quoted heading — `head:order.py:4`
~~~
~~~~

### Low · Outdated hint — `head:order.py:4`
Fix the hint."""
        details = review_details(report)
        self.assertEqual(details["report"], report)
        self.assertEqual(len(details["references"]), 2)
        first, second = details["findings"]
        self.assertEqual(first["primary"], 1)
        self.assertIn("Quoted heading", first["body"])
        self.assertEqual(second, dict(severity="Low", title="Outdated hint", primary=0, body="Fix the hint."))
        for text in ("No regression at head:stock.py:2", "```md\n" + report + "\n```",
                     "### High · Two sites `base:x:3` — `head:x:4`\nUnclear.",
                     "### High · Empty — `head:x:4`\n## Coverage\nReviewed."):
            details = review_details(text)
            self.assertEqual(details["report"], text)
            self.assertTrue(details["references"])
            self.assertEqual(details["findings"], [])

    def test_review_optional_patch_failure_keeps_comparison_and_source(self):
        self.repo()
        self.provider.steps.append({"text": "See head:stock.py:2"})
        with patch("mundane.browser.reviews.patch", side_effect=ValueError("No patch")):
            state = self.action("compare", base="baseline", head="HEAD")
            self.assertNotIn("evidence", state["result"])
            pair = state["comparison"]
            self.action("review", comparison=pair["id"])
            state = self.action("evidence", comparison=pair["id"], kind="references", index=0)
            self.assertIn("available > requested", state["result"]["evidence"]["text"])
            self.assertNotIn("patch", state["result"]["evidence"])
            self.assertIn("error", self.action("evidence", comparison=pair["id"], kind="files", index=0)["result"])

    def test_stopped_review_comparison_never_publishes_a_stale_patch(self):
        self.repo()
        pair = self.action("compare", base="HEAD", head="HEAD")["comparison"]

        def stop(workspace, path):
            self.assertTrue(self.chat.cancel(self.chat.sequence))
            return {"text": "Cancelled preview"}

        with patch("mundane.browser.reviews.patch", stop):
            state = self.action("compare", base="baseline", head="HEAD")
        self.assertEqual(state["comparison"], pair)
        self.assertIn("Stopped", state["result"]["error"])
        self.assertNotIn("evidence", state["result"])

    def test_no_common_ancestor_preserves_review_until_direct_retry(self):
        self.repo()
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        self.provider.steps.append({"text": "First report"})
        previous = self.action("review", comparison=pair["id"])["comparison"]
        self.assertEqual(previous["report"], "First report")

        orphan = self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                          "commit-tree", "release^{tree}", "-m", "Unrelated root")
        state = self.action("compare", base=orphan, head="HEAD")
        self.assertRegex(state["result"]["error"], "No common ancestor.*Branch tips")
        self.assertNotIn("field", state["result"])
        self.assertEqual(state["comparison"], previous)

        direct = self.action("compare", base=orphan, head="HEAD", mode="direct")["comparison"]
        self.assertEqual(direct["base"], orphan)
        self.assertIsNone(direct["report"])
        self.assertIn({"path": "release-notes.md", "status": "D"}, direct["files"])

    def test_bad_refs_stale_actions_and_empty_review(self):
        self.repo()
        self.action("compare", base="", head="HEAD", status=400)
        for mode in ("unknown", None, ["direct"]):
            self.action("compare", base="baseline", head="HEAD", mode=mode, status=400)
        self.action("port", task="list", status=400)
        for field, ref in (("base", "--help"), ("head", "missing-branch")):
            result = self.action("compare", **{"base": "HEAD", "head": "HEAD", field: ref})["result"]
            self.assertEqual(result["field"], field)
            self.assertIn("local branch", result["error"])
            self.assertNotIn(ref, result["error"])
        state = self.action("compare", base="HEAD", head="HEAD")
        self.assertNotIn("evidence", state["result"])
        pair = state["comparison"]
        self.action("evidence", kind="files", index=0, comparison=pair["id"], path="a", status=400)
        self.action("review", comparison=pair["id"], mode="direct", status=400)
        self.assertIn("error", self.action("review", comparison=0)["result"])
        self.assertIn("No changes", self.action("review", comparison=pair["id"])["comparison"]["report"])
        self.assertFalse(self.provider.requests)

    def test_citation_after_long_line_and_out_of_range(self):
        self.file.write_text("#" * 13000 + "\n\n\n\n\nreturn available > requested\n")
        self.repo()
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        self.provider.steps.append({"text": "See head:stock.py:6 and head:stock.py:99"})
        self.action("review", comparison=pair["id"])
        args = dict(comparison=pair["id"], kind="references")
        result = self.action("evidence", index=0, **args)["result"]
        self.assertIn("6: return available > requested", result["evidence"]["text"])
        result = self.action("evidence", index=1, **args)["result"]
        self.assertIn("Line 99 is outside head:stock.py", result["error"])
        self.assertNotIn("evidence", result)

    def check_local_comparisons(self):
        self.file.write_bytes(b"staged version\n")
        self.git("add", "stock.py")
        self.file.write_bytes(b"working version\n")
        staged = self.action("compare", mode="staged")
        self.assertIn("+staged version", staged["result"]["evidence"]["text"])
        pair = staged["comparison"]
        self.provider.steps.append({"text": "See head:stock.py:1"})
        self.action("review", comparison=pair["id"])
        self.file.write_bytes(b"new working version\n")
        evidence = dict(comparison=pair["id"], kind="files", index=0)
        self.assertIn("+staged version", self.request("/api/evidence", evidence, timeout=15)["text"])
        self.git("add", "stock.py")
        error = self.request("/api/evidence", evidence, status=422, timeout=15)
        self.assertIn("Compare again", error["error"])
        working = self.action("compare", mode="uncommitted")
        self.assertIn("+new working version", working["result"]["evidence"]["text"])
        self.assertEqual(working["previousReport"]["mode"], "staged")
        self.assertIsNone(working["comparison"]["report"])
        self.assertEqual(working["comparison"]["references"], [])
        self.file.write_bytes(b"changed since compare\n")
        stale = self.action("review", comparison=working["comparison"]["id"])
        self.assertIn("Compare again", stale["result"]["error"])
        self.assertEqual(len(self.provider.requests), 1)

    def test_local_comparisons_refresh_and_isolate_reports(self):
        self.repo()
        self.check_local_comparisons()

    def test_local_comparisons_on_worker(self):
        self.repo()
        self.remote()
        self.check_local_comparisons()

    def test_remote_preview_recovers_lost_continuation_on_pinned_snapshot(self):
        self.repo()
        self.file.write_bytes(b"changed\n" * 6000 + b"tail\n")
        self.git("-c", "core.autocrlf=false", "add", "stock.py")
        self.chat.client.model = replace(self.chat.client.model, retries=1)
        self.remote()
        state = self.action("compare", mode="staged")
        first = state["result"]["evidence"]
        self.assertEqual(len(first["text"].split("\n")), 5000)
        args = dict(comparison=state["comparison"]["id"], kind="files", index=0, start=first["next"])
        calls = []
        original = Channel.exchange

        def lose_first(channel, message, payload=None):
            result = original(channel, message, payload)
            if "preview" in message:
                calls.append(message)
                if len(calls) == 1:
                    raise Disconnected("Lost preview")
            return result

        with patch.object(Channel, "exchange", lose_first):
            last = self.request("/api/evidence", args, timeout=20)
        self.assertEqual(calls, [{"preview": "stock.py", "start": first["next"]}] * 2)
        self.assertIn("hunk", last)
        self.assertTrue(last["text"].endswith("+tail"))
        self.assertNotIn("next", last)

    def test_remote_review(self):
        self.repo()
        self.remote()
        self.assertEqual(self.action("compare", base="missing", head="HEAD")["result"]["field"], "base")
        pair = self.action("compare", base="release", head="HEAD", mode="merge-base")["comparison"]
        self.assertEqual(pair["base"], self.git("rev-parse", "baseline"))
        result = self.action("evidence", comparison=pair["id"], kind="files", index=0)["result"]
        self.assertIn("available > requested", result["evidence"]["text"])
        direct = self.action("compare", base="release", head="HEAD", mode="direct")["comparison"]
        self.assertEqual(direct["base"], self.git("rev-parse", "release"))
        result = self.action("evidence", comparison=direct["id"], kind="files", index=0)["result"]
        self.assertIn("-Inventory release notes", result["evidence"]["text"])

        # A Stop belongs to the running reviewer, even while another worker reads a patch.
        def stop_review(*args, **kwargs):
            active = self.request()["active"]
            self.request("/api/cancel", {"id": active["id"]}, status=202)
            stopping = self.request()
            self.assertTrue(stopping["active"]["stopping"])
            data = dict(comparison=direct["id"], kind="files", index=1)
            evidence = self.request("/api/evidence", data, timeout=10)
            self.assertIn("available > requested", evidence["text"])
            self.assertEqual(self.request(), stopping)
            return dict(role="assistant", content="Late reply")

        with patch.object(self.chat.client, "complete", stop_review):
            stopped = self.action("review", comparison=direct["id"])
        self.assertIn("Stopped", stopped["reviewActivity"]["error"])
        self.assertIsNone(stopped["comparison"]["report"])

    def test_remote_browser_approval_and_uncertain_write(self):
        self.remote()
        self.assertEqual(self.request()["connection"], "Connected")
        self.provider.steps.extend([EDIT, {"echo": True}, EDIT, EDIT, READ, {"text": "Verified"}])
        self.submit()
        state = self.respond([False])
        self.assertIn("declined", state["turns"][-1]["answer"])
        original = Channel.exchange

        def lost(channel, message, payload=None):
            result = original(channel, message, payload)
            if message.get("approved"):
                raise Disconnected("Lost reply")
            return result

        with patch.object(Channel, "exchange", lost):
            self.submit()
            state = self.respond([True])
        self.assertEqual(state["uncertain"], "stock.py")
        self.assertEqual(state["uncertainId"], 1)
        self.assertEqual(state["connection"], "Disconnected")
        self.assertEqual(state["recentWork"][-1]["outcome"], "unknown")
        selected = self.action("save", name="uncertain")["selected"]
        self.action("new")
        self.assertEqual(self.action("load", id=selected)["turns"][-1]["writes"][-1]["write"], "unknown")
        self.submit("Retry before verification")
        self.chat.run_next()
        blocked = self.request()
        self.assertIn("Verify", blocked["turns"][-1]["error"])
        self.assertEqual([row["outcome"] for row in blocked["recentWork"]], ["rejected", "unknown"])
        self.assertIn(">=", self.file.read_text())
        self.submit()
        self.chat.run_next()
        self.assertIsNone(self.request()["uncertain"])
        self.assertNotIn("uncertainId", self.request())
        self.assertEqual(self.request()["connection"], "Connected")

    # A scripted model runs the normal workflow in the temporary source and target folders.
    def create_migration(self, commands=None, baseline=()):
        host = LocalHost(replace(self.chat.context, write_approval="always"), commands or {}, baseline=baseline)
        client = DemoClient(self.chat.client.model)
        self.chat = self.server.chat = Chat(client, host.access, migrations=(host,))
        self.addCleanup(self.chat.session.reset)
        self.enterContext(patch("mundane.browser.demo.pause"))
        for name in ("legacy", "target"):
            (self.root / name).mkdir()
        return self.action("port", task="create", name="sample", source="legacy", target="target")

    # Submit one task like port.js, then act as the user responding to the questions and
    # file approvals it generates.
    def migrate(self, task, answers, **options):
        self.request("/api/action", dict(action="port", task=task, name="sample",
                                        revision=self.request()["revision"], **options), status=202)
        return self.respond(answers)

    def test_pause_queued_create_does_not_touch_the_host_or_store(self):
        state = self.create_migration()
        self.request("/api/action", dict(action="port", revision=state["revision"], task="create",
                                        name="other", source="legacy", target="target"), status=202)
        self.request("/api/cancel", {"id": self.request()["active"]["id"]}, status=202)
        with (patch.object(self.chat, "choices", side_effect=AssertionError),
              patch("mundane.port.store.create", side_effect=AssertionError)):
            self.chat.run_next()
        paused = self.request()
        self.assertIsNone(paused["active"])
        self.assertIn("Paused", paused["result"]["message"])
        self.assertEqual(paused["migration"], state["migration"])
        self.assertEqual(self.action("port", task="list")["migrations"], state["migrations"])

    def test_create_can_pause_until_the_checkpoint_is_committed(self):
        self.create_migration()
        self.migrate("plan", ["Port stock", "extend", None])
        prepare = self.chat.host.prepare

        def interrupt(*args):
            roots = prepare(*args)
            self.assertTrue(self.chat.cancel(self.chat.sequence))
            return roots

        task = dict(task="create", name="other", source="legacy", target="target")
        with patch.object(self.chat.host, "prepare", interrupt):
            paused = self.action("port", **task)
        self.assertEqual(paused["result"]["message"], "Paused before creating the migration.")
        self.assertEqual(paused["result"]["pausedTask"], "plan")

        from mundane.port.store import Migration
        save = Migration._save

        def commit(record, *args):
            self.assertFalse(self.chat.cancel(self.chat.sequence))
            save(record, *args)

        with patch.object(Migration, "_save", commit):
            created = self.action("port", **task)
        self.assertEqual(created["migration"]["name"], "other")
        self.assertNotIn("error", created["result"])

    def test_progress_skips_unchanged_migration_only_for_up_to_date_tabs(self):
        initial = self.create_migration()
        revision = initial["revision"]
        self.assertTrue(self.chat.enqueue(dict(action="port", revision=revision, task="list")))
        self.chat.track_context(self.chat.client.model, [{"role": "user", "content": "stage"}], {})
        self.assertIs(self.chat.current, self.chat.messages)
        for i in range(70):
            self.chat.progress(f"Step {i}")
            self.chat.write_result("Saved file", failed=False)
        self.chat.progress("Working")
        delta = self.request(f"/api/state?after={revision}")
        self.assertNotIn("migration", delta)
        self.assertEqual(delta["turns"], initial["turns"])
        self.assertEqual(delta["used"], initial["used"])
        self.assertEqual(len(delta["active"]["events"]), 60)
        self.assertEqual(delta["active"]["eventStart"], 81)
        self.assertEqual(delta["active"]["events"][-1]["text"], "Working")
        for route in ("/api/state?after=0", "/api/state"):
            self.assertEqual(self.request(route)["migration"], initial["migration"])
        self.chat.run_next()

    def test_model_clarification_never_becomes_an_approval_control(self):
        self.create_migration()
        question = "Approve writes across the project?"

        def clarify(prompt, messages):
            return call(messages, "submit_plan", question=question)

        def inspect(state, ids):
            self.assertEqual(state["approval"]["kind"], "text")
            self.assertEqual(state["approval"]["prompt"].strip(), question)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        with patch("mundane.browser.demo.demo_migration", clarify):
            self.migrate("plan", ["Convert stock", "extend", inspect])

    def test_permission_checks_are_independent_of_prompt_wording(self):
        self.create_migration()
        self.chat.credentials.append("secret-value")
        with patch.object(self.chat, "publish"), patch.object(self.chat, "wait_reply", return_value="no") as reply:
            self.chat.ask_migration(Prompt("command", "Run this test?"))
            self.assertEqual(reply.call_args.args[0]["kind"], "command")
            with self.assertRaisesRegex(ValueError, "credential"):
                self.chat.ask_migration(Prompt("command", "Run test secret-value?"))
            reply.assert_called_once()

    def test_port_choice_types_and_test_strategy(self):
        self.create_migration()

        def choose(kind, value):
            def respond(state, ids):
                self.assertEqual(state["approval"]["kind"], kind)
                self.request("/api/reply", dict(ids, answer=value), status=202)
            return respond

        result = self.migrate("plan", [choose("goal", "Port stock"), choose("tests", "extend"),
                                      choose("dryRun", "tests none"), choose("dryRun", "save")])
        plan = result["migration"]
        self.assertEqual(plan["tests"], "none")
        self.assertEqual([p["id"] for p in plan["components"]], ["stock"])
        state = self.migrate("resume", [choose("plan", "approve"), choose("mode", "guided"),
                                        choose("writes", "file"), True, choose("continue", "no")])
        self.assertEqual(state["migration"]["components"][0]["status"], "complete")
        self.assertIsNone(state["migration"]["final"])
        self.assertEqual(state["result"]["message"], "Paused · before final review")

    def test_port_plan_blocks_invalid_order_but_allows_exclusion_warnings(self):
        self.create_migration()

        def edit(answer, errors):
            def respond(state, ids):
                self.assertEqual(state["approval"]["errors"], errors)
                self.request("/api/reply", dict(ids, answer=answer), status=202)
            return respond

        order = ["Move stock before tests."]
        result = self.migrate("resume", [
            "Port stock", "extend", edit("order tests stock", []), edit("approve", order),
            edit("exclude stock", order), edit("exclude tests", []),
            edit("include stock", ["Include at least one component."]),
            edit("include tests", []), edit("order stock tests", order), edit("approve", []),
            "guided", "file", True, "no"])
        self.assertEqual(result["result"]["message"], "Paused · before tests")
        self.assertEqual(result["result"]["pausedTask"], "resume")

    def test_port_guided_skips_exclusions_and_paused_dry_run_stays_read_only(self):
        self.create_migration()
        paused = self.migrate("plan", ["Port stock", "extend", None])
        self.assertEqual(paused["result"]["pausedTask"], "plan")
        self.assertIn("plan editing", paused["result"]["message"])
        # Refreshing the sidebar must not change Resume into a request for conversion.
        refreshed = self.action("port", task="list")
        self.assertEqual(refreshed["result"]["pausedTask"], "plan")
        self.assertEqual(refreshed["result"]["recovery"]["task"], "plan")
        self.assertEqual(refreshed["result"]["message"], "Migrations refreshed.")
        saved = self.migrate(refreshed["result"]["pausedTask"], ["save"])
        self.assertNotIn("pausedTask", self.action("port", task="list")["result"])
        self.assertFalse(saved["migration"]["approved"])
        state = self.migrate("resume", ["exclude tests", "approve", "guided", "file", True, "no"])
        self.assertEqual(state["result"]["message"], "Paused · before final review")

    def test_unsaved_repair_returns_to_draft_on_file_error(self):
        self.create_migration()
        self.migrate("resume", ["Port stock", "extend", "approve", "guided", "file", True, "no"])
        target = self.root / "target/stock.js"
        target.unlink()
        target.mkdir()
        failed = self.migrate("repair", [], text="Fix stock")
        self.assertIn("regular text file", failed["result"]["error"])
        self.assertFalse(failed["migration"]["repairPending"])
        self.assertEqual(failed["result"]["recovery"]["task"], "draft")

    def test_port_interrupted_assessment_and_repair_distinguish_saved_work(self):
        from mundane.interaction import Cancelled
        self.create_migration()
        self.migrate("resume", ["Port stock", "extend", "approve", "guided", "file", True, "no"])
        assessment = self.migrate("instruct", [None], text="Revise stock")
        self.assertEqual(assessment["result"]["pausedTask"], "instruct")
        self.assertEqual(self.action("port", task="list")["result"]["pausedTask"], "instruct")
        unavailable = self.action("port", task="open", name="missing")
        self.assertIn("error", unavailable["result"])
        self.assertEqual(unavailable["result"]["pausedTask"], "instruct")
        reopened = self.action("port", task="open", name="sample")["result"]
        self.assertNotIn("pausedTask", reopened)
        self.assertNotIn("recovery", reopened)
        self.assertEqual(reopened["message"], "Checkpoint loaded.")
        self.assertNotIn("Revise stock", assessment["migration"]["report"])
        self.assertEqual(assessment["migration"]["components"][1]["status"], "pending")
        with patch("mundane.browser.migrations.Workflow.run", side_effect=Cancelled):
            early = self.migrate("repair", [], text="Fix stock")
        self.assertEqual(early["result"]["pausedTask"], "repair")
        self.assertFalse(early["migration"]["repairPending"])
        self.assertEqual(early["result"]["recovery"]["task"], "draft")
        with patch("mundane.browser.migrations.Workflow.change", side_effect=Cancelled):
            saved = self.migrate("repair", [], text="Fix stock")
        self.assertTrue(saved["migration"]["repairPending"])
        self.assertEqual(saved["migration"]["recovery"]["label"], "Continue repair")
        other = self.action("port", task="create", name="other", source="legacy", target="target")
        self.assertEqual(other["migration"]["name"], "other")
        self.assertNotIn("pausedTask", other["result"])

    def test_port_cancellation_before_checkpoint_preserves_the_new_action(self):
        from mundane.interaction import Cancelled

        self.create_migration()
        saved = self.migrate("resume", ["Port stock", "extend", "approve", "guided", "file", True, "no"])
        self.assertEqual(saved["result"]["pausedTask"], "resume")
        for task, recovery, options in (
                ("plan", "plan", {}), ("instruct", "draft", {"text": "Revise stock"}),
                ("repair", "draft", {"text": "Fix stock"}), ("reapprove", "reapprove", {})):
            with self.subTest(task=task), patch("mundane.browser.migrations.store.resume", side_effect=Cancelled):
                paused = self.migrate(task, [], **options)
                self.assertEqual(paused["result"]["pausedTask"], task)
                self.assertEqual(paused["result"]["recovery"]["task"], recovery)
                self.assertEqual(paused["migration"], saved["migration"])

    def test_port_reloads_rejected_repair_and_accepts_replacement(self):
        from mundane.client import ContextTooLarge

        self.create_migration()
        self.migrate("resume", ["Port stock", "extend", "approve", "guided", "file", True, "no"])
        target = self.root / "target/stock.js"
        original = target.read_bytes()
        with patch("mundane.browser.migrations.Workflow.change", side_effect=ContextTooLarge("Too large")):
            failed = self.migrate("repair", [], text="Oversized diagnostics")
        self.assertIn("error", failed["result"])
        reopened = self.action("port", task="open", name="sample")["migration"]
        self.assertEqual(reopened["recovery"]["task"], "replace")
        self.assertTrue(reopened["recovery"]["retry"])

        def change(item, request, stage):
            self.assertEqual(stage, "repair")
            self.assertEqual(item["diagnostics"], "Short log")
            self.assertNotIn("context_rejected", item)
            return True, "No edits needed"

        with (patch("mundane.browser.migrations.Workflow.change", side_effect=change),
              patch("mundane.browser.migrations.Workflow.review")):
            replaced = self.migrate("repair", [], text="Short log")
        self.assertNotIn("error", replaced["result"])
        self.assertFalse(replaced["migration"]["repairPending"])
        self.assertEqual(replaced["migration"]["components"], reopened["components"])
        self.assertEqual(target.read_bytes(), original)

    def test_port_plan_pause_resume_and_approve(self):
        self.assertEqual(self.create_migration()["migration"]["name"], "sample")
        self.action("port", task="create", name="wrong", source="legacy", target="legacy", status=202)
        result = self.migrate("plan", ["Port stock", "extend", "exclude tests", "include tests", "save"])
        self.assertFalse(result["migration"]["approved"])
        self.assertEqual(result["migration"]["components"][1]["depends"], ["stock"])
        self.assertFalse(list((self.root / "target").iterdir()))
        paused = self.migrate("resume", ["approve", "automatic", "file", None])
        self.assertTrue(paused["migration"]["approved"])
        self.assertEqual(paused["result"]["message"], "Paused · file approval for target/stock.js")
        self.assertNotIn("export const", str(paused["result"]))
        self.assertIsNone(paused["approval"])
        self.assertFalse(list((self.root / "target").iterdir()))
        state = self.migrate("resume", [True, True])
        self.assertNotIn("error", state["result"])
        self.assertTrue((self.root / "target" / "test.js").exists())
        self.assertEqual(state["migration"]["final"], "complete")
        self.assertNotIn("export const", str(state["migration"]))
        self.assertIn("Integration", state["migration"]["report"])
        reopened = self.action("port", task="open", name="sample")
        self.assertEqual(reopened["migrations"][0]["done"], 2)

    def test_port_save_recovery_requires_confirmation_of_the_inspected_file(self):
        self.create_migration()
        target = self.root / "target/stock.js"

        def interrupt(path, original, proposed):
            target.write_text(proposed[:4])
            raise Disconnected("Interrupted save")

        with patch.object(self.chat.host, "apply", interrupt):
            failed = self.migrate("resume", ["Port stock", "extend", "approve", "automatic", "file", True])
        self.assertEqual(failed["migration"]["checkpoint"], "unknown")
        paused = self.migrate("resume", ["no"])
        self.assertEqual(paused["result"]["message"], "Paused · save recovery")
        self.assertEqual(paused["migration"], failed["migration"])

        def edit_during_confirmation(state, ids):
            self.assertEqual(state["approval"]["kind"], "recover")
            self.assertIn("target/stock.js", state["approval"]["prompt"])
            self.assertNotIn("export const", str(state["approval"]))
            target.write_text("manual repair")
            self.request("/api/reply", dict(ids, answer="yes"), status=202)

        changed = self.migrate("resume", [edit_during_confirmation])
        self.assertIn("changed during confirmation", changed["result"]["error"])
        self.assertEqual(changed["migration"]["checkpoint"], "unknown")
        self.assertEqual(target.read_text(), "manual repair")

    def test_pause_during_reapproval_shows_saved_permissions(self):
        self.create_migration({"test": command([sys.executable, "-c", "pass"])}, ["test"])
        original = self.migrate("resume", ["Convert stock", "extend", "approve", "guided",
                                            "destination", "yes", None])
        self.assertEqual(original["migration"]["policy"], "destination")
        paused = self.migrate("reapprove", ["unattended", "file", None])
        self.assertIn("Paused", paused["result"]["message"])
        self.assertEqual(paused["result"]["pausedTask"], "reapprove")
        reopened = self.action("port", task="open", name="sample")
        # Opening rechecks the files tracked at baseline start and timestamps the report.
        def saved_state(page):
            return {k: v for k, v in page["migration"].items() if k not in ("updated", "report")}
        self.assertEqual(saved_state(paused), saved_state(reopened))
        self.assertEqual(paused["migration"]["policy"], "destination")
        self.assertEqual(paused["migration"]["mode"], "guided")

    def test_port_pause_after_reapproval_continues_without_repeating_setup(self):
        self.create_migration()
        self.migrate("resume", ["Port stock", "extend", "approve", "guided", "file", None])
        # Even if the selected permissions are unchanged, setup has committed.
        interrupted = self.migrate("reapprove", ["guided", "file", None])
        self.assertEqual(interrupted["result"]["pausedTask"], "resume")
        guided = self.migrate("reapprove", ["guided", "file", True, "no"])
        self.assertEqual(guided["result"]["pausedTask"], "resume")
        self.assertEqual(guided["result"]["message"], "Paused · before tests")
        finished = self.migrate(guided["result"]["pausedTask"], [True, "yes"])
        self.assertEqual(finished["migration"]["final"], "complete")

    def test_failed_save_preserves_error_and_clears_unverified_view(self):
        self.create_migration()

        def fail_save(worker, **kwargs):
            with patch("mundane.session_store.atomic_write", side_effect=OSError("Disk full")):
                worker.record.save()

        with patch("mundane.browser.migrations.Workflow.run", fail_save):
            failed = self.action("port", task="resume", name="sample")
        self.assertIn("Disk full", failed["result"]["error"])
        self.assertIsNone(failed["migration"])
        self.assertEqual(self.action("port", task="open", name="sample")["migration"]["name"], "sample")

    def test_failed_open_does_not_publish_unsaved_changes(self):
        self.create_migration()
        from mundane.port.store import resume
        with resume(self.chat.host, "sample") as record:
            record.state.update(files={"first": "a", "second": "b"}, revision=0, components=[],
                                final={"status": "complete"})
            record.save()
        with patch.object(self.chat.host, "read", side_effect=["changed", OSError("Read failed")]):
            failed = self.action("port", task="open", name="sample")
        self.assertIn("Read failed", failed["result"]["error"])
        self.assertEqual(failed["migration"]["final"], "complete")

    def test_check_approval_and_stop_during_local_command(self):
        script = "from pathlib import Path; import time; Path('running').touch(); time.sleep(10)"
        self.create_migration({"test": command([sys.executable, "-c", script])}, ["test"])

        def confirm(state, ids):
            self.assertEqual(state["approval"]["kind"], "command")
            self.assertLessEqual(state["active"]["startedAt"], state["approval"]["waitingAt"])
            self.assertLessEqual(state["approval"]["waitingAt"], time.time_ns() // 1_000_000)
            self.assertIn("Command test", state["approval"]["prompt"])
            self.request("/api/reply", dict(ids, answer="yes"), status=202)
            deadline = time.monotonic() + 4
            while not (self.root / "target" / "running").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        result = self.migrate("resume", ["Convert stock", "extend", "approve", "guided", "file", confirm])
        self.assertEqual(result["migration"]["checkpoint"], "confirmed")
        self.assertEqual(result["migration"]["checks"][-1]["status"], "cancelled")
        self.assertEqual(result["result"]["message"], "Paused · baseline checks")

    def test_check_output_and_approval_scope(self):
        self.create_migration({"test": command([sys.executable, "-c", "print('test complete')"])}, ["test"])
        self.chat.diagnostics.verbose = True
        self.action("port", task="resume", name="sample", argv=["untrusted"], status=400)
        with redirect_stderr(io.StringIO()) as log:
            result = self.migrate("resume", ["Convert stock", "port", "approve", "automatic", "file", "yes", True, True])
        self.assertRegex(log.getvalue(), r"command test \(\d+\.\d+s\)")
        self.assertRegex(log.getvalue(), r"action port\.resume \(\d+\.\d+s\)")
        self.assertNotIn("test complete", log.getvalue())
        self.assertNotIn("Convert stock", log.getvalue())
        check = result["migration"]["checks"][-1]
        self.assertTrue(check["baseline"])
        self.assertEqual(check["status"], "passed")
        self.assertIn("test complete", check["output"])
        self.assertNotIn("command_approvals", str(result))

    def test_baseline_is_explicit_and_verification_matches_the_report(self):
        check = command([sys.executable, "-c", "print('ok')"], permission="allow")
        state = self.create_migration({"test": check, "unit": check, "lint": check}, ["lint", "unit"])
        self.assertEqual(state["baseline"], ["lint", "unit"])
        result = self.migrate("resume", ["Convert stock", "port", "approve", "automatic", "file", True, True])
        page = result["migration"]
        self.assertEqual([item["name"] for item in page["checks"]], ["lint", "unit"])
        self.assertEqual([item["name"] for item in page["verification"]], ["lint", "unit", "test"])
        self.assertTrue(all(item["status"] == "unrun" for item in page["verification"]))
        for item in page["verification"]:
            self.assertIn(item["name"], page["report"])

    def test_edit_at_guided_continue_retires_passing_check_before_final_review(self):
        script = "from pathlib import Path; assert '>=' in Path('stock.js').read_text()"
        self.create_migration({"verify": command([sys.executable, "-c", script], permission="allow")})

        def verify_after_save(messages, name, **args):
            if name == "submit_conversion" and messages[-2]["tool_calls"][0]["function"]["name"] == "save_target":
                return call(messages, "verify")
            return call(messages, name, **args)

        def edit(state, ids):
            self.assertEqual(state["approval"]["kind"], "continue")
            self.assertEqual(state["migration"]["verification"][0]["status"], "passed")
            (self.root / "target/stock.js").write_text("manual change")
            self.request("/api/reply", dict(ids, answer="yes"), status=202)

        with patch("mundane.browser.demo.call", verify_after_save):
            result = self.migrate("resume", ["Port stock", "none", "approve", "guided", "file", True, edit])
        page = result["migration"]
        self.assertEqual(page["verification"][0]["status"], "unrun")
        self.assertFalse(page["checks"][0]["current"])
        self.assertEqual(page["verification"][0]["label"], "Stale")
        self.assertIn("- verify: Stale", page["report"])
        previous = page["checks"][0]
        self.assertEqual(previous["status"], "passed")
        self.assertIn(f"- verify at revision {previous['revision']}: passed", page["report"])
        self.assertEqual(page["components"][0]["status"], "review")
        self.assertIsNone(page["final"])
        self.assertIn("Destination files changed", result["result"]["message"])
        self.assertEqual(result["result"]["pausedTask"], "resume")
        resumed = self.migrate("resume", ["yes"])["migration"]
        self.assertEqual(resumed["final"], "complete")
        self.assertEqual(resumed["verification"][0]["status"], "unrun")

    def test_reopened_migration_uses_saved_baseline_and_current_grants(self):
        check = command([sys.executable, "-c", "pass"])
        commands = {"unit": check, "lint": check, "rewrite": dict(check, permission="allow", writes=True)}
        self.create_migration(commands, ["unit", "lint"])
        self.migrate("resume", ["Convert stock", "none", "approve", "guided", "file", "yes", None])

        def reopen(catalog):
            host = LocalHost(self.chat.host.access, catalog, baseline=["lint", "new", "unit"])
            self.chat = self.server.chat = Chat(self.chat.client, host.access, migrations=(host,))
            self.addCleanup(self.chat.session.reset)
            state = self.action("port", task="open", name="sample")
            self.assertEqual(state["baseline"], ["lint", "new", "unit"])
            self.assertEqual(state["migration"]["baseline"], ["unit", "lint"])
            self.assertNotIn("command_approvals", str(state))
            return state["migration"]["commandPolicy"]

        commands["new"] = check
        policy = reopen(commands)
        self.assertEqual(policy["unit"], "approved")
        self.assertEqual(policy["lint"], "ask")
        self.assertIn("per-file", policy["rewrite"])
        self.assertEqual(reopen(dict(commands, unit=dict(check, timeout_seconds=99)))["unit"], "ask")

    def test_unattended_command_without_grant_is_shown_as_skipped(self):
        self.create_migration({"unit": command([sys.executable, "-c", "pass"])}, ["unit"])
        result = self.migrate("resume", ["Convert stock", "none", "approve", "unattended", "destination", "yes", "no"])
        self.assertIn("Skipped", result["migration"]["commandPolicy"]["unit"])
        self.assertEqual(result["migration"]["checks"][0]["status"], "unrun")

    def test_port_reject_stale_checkpoint(self):
        from mundane.port.store import resume
        self.create_migration()
        with resume(self.chat.host, "sample") as record:
            record.state["objective"] = "Changed externally"
            record.save()
        self.assertIn("Reopen", self.action("port", task="resume", name="sample")["result"]["error"])
        state = self.action("port", task="open", name="sample")
        self.assertEqual(state["migration"]["objective"], "Changed externally")

    def test_stopped_review_keeps_previous_report(self):
        self.repo()
        pair = self.action("compare", base="baseline", head="HEAD")["comparison"]
        self.provider.steps.append({"text": "First report"})
        self.action("review", comparison=pair["id"])
        self.request("/api/action", dict(action="review", comparison=pair["id"],
                                        revision=self.request()["revision"]), status=202)
        self.request("/api/cancel", {"id": self.request()["active"]["id"]}, status=202)
        self.chat.run_next()
        state = self.request()
        self.assertIn("Stopped", state["result"]["error"])
        self.assertEqual(state["comparison"]["report"], "First report")
        self.assertEqual(len(self.provider.requests), 1)

    def test_remote_migration_reconnect_and_resume(self):
        from mundane.port.host import connect
        for name in ("legacy", "target"):
            (self.root / name).mkdir()
        settings = WorkerSettings("sample", "python3", str(self.root),
                               {"readable_dirs": ["."], "writable_dirs": ["target"]}, self.root / "config.toml", 0)
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=[sys.executable, "-I", "-u", "-c", LAUNCHER]))
        self.enterContext(patch("mundane.browser.demo.pause"))
        client = DemoClient(self.chat.client.model)
        host = self.enterContext(connect(settings, model=client.model))
        self.chat = self.server.chat = Chat(client, settings, migrations=(host,))
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        self.action("port", task="create", name="sample", source="legacy", target="target")
        host.close()
        self.assertEqual(self.request()["portConnection"], "Disconnected")
        result = self.migrate("resume", ["Port stock", "extend", "approve", "automatic", "file", True, True])
        self.assertEqual(result["portConnection"], "Connected")
        self.assertEqual(result["migration"]["final"], "complete")
        self.assertTrue((self.root / "target" / "stock.js").exists())
