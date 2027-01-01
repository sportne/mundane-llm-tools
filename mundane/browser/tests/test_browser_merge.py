"""Exercise Merge through the authenticated browser controller."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat
from port_case import command
from mundane import interaction
from mundane.browser.demo import repository
from mundane.browser.server import MAX_BODY
from mundane.config import WorkerSettings
from mundane.merge import engine
from mundane.worker_transport import LAUNCHER


PATCH = """--- a/stock.py
+++ b/stock.py
@@ -1,2 +1,2 @@
 def can_fulfill(available, requested):
-    return available > requested
+    return available >= requested
"""


class BrowserMerge(BrowserCase):
    workflows = ("merge",)

    def merge(self, task, **options):
        return self.action("merge", request=dict(action=task, **options))

    def start(self, task, **options):
        data = dict(action="merge", request=dict(action=task, **options), revision=self.request()["revision"])
        receipt = self.request("/api/action", data, status=202)
        active = self.request()["active"]
        self.assertEqual(receipt, {"id": active["id"]})
        return active

    def test_plan_ask_open_and_chat_are_separate(self):
        self.turn("Private chat", "Not for the merge")
        before = self.request()
        self.assertEqual(before["maxActionBytes"], MAX_BODY)
        original = self.file.read_bytes()
        self.chat.credentials.extend(["secret-value", self.root.parent.name])
        self.provider.steps.append({"text": "Check exact stock. secret-value"})
        state = self.merge("plan", options=dict(mode="text", text=PATCH, target="stock.py",
                                                instructions="Keep stock counts positive."))
        self.assertNotIn("error", state["result"])
        self.assertNotIn("secret-value", str(state))
        self.assertNotIn("Private chat", str(self.provider.requests[-1]))
        record = state["merge"]
        self.assertNotIn(self.root.parent.name, record["directory"])
        self.assertIn("[redacted]", record["directory"])
        self.assertIn("stock.py", state["mergePlans"][0]["title"])
        self.assertEqual(record["instructions"], "Keep stock counts positive.")
        self.assertEqual(record["id"], state["mergePlans"][0]["id"])
        self.assertEqual(record["items"][0]["target"], "stock.py")
        self.assertIn("Check exact stock", record["items"][0]["analysis"])
        self.assertNotIn("before", record["items"][0])
        self.provider.steps.append({"text": "Five units available and five requested."})
        updated = self.merge("ask", id=record["id"], index=0, question="Example?")
        self.assertIn("Five units", updated["merge"]["items"][0]["answer"])
        self.assertEqual(updated["turns"], before["turns"])
        self.assertEqual(updated["activity"], before["activity"])
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn("merge", self.request(f"/api/state?after={updated['mergeRevision']}"))
        self.chat = self.server.chat = Chat(self.chat.client, self.chat.context, enabled=self.workflows)
        self.addCleanup(self.chat.session.reset)
        self.assertEqual(self.request()["mergePlans"][0]["id"], record["id"])
        reopened = self.merge("open", id=record["id"])
        self.assertEqual(reopened["merge"], updated["merge"])
        self.assertEqual(len(self.provider.requests), 3)

    def test_exclusive_analysis_stop_then_resume(self):
        entered, release = threading.Event(), threading.Event()

        def consult(*args):
            entered.set()
            release.wait(4)
            interaction.check_cancelled()

        active = self.start("plan", options=dict(mode="text", text=PATCH))
        with patch.object(engine, "consult", consult), ThreadPoolExecutor(1) as worker:
            job = worker.submit(self.chat.run_next)
            try:
                self.assertTrue(entered.wait(3))
                state = self.request()
                self.assertEqual(state["merge"]["items"][0]["status"], "pending")
                self.submit(status=409)
                self.request("/api/cancel", {"id": active["id"]}, status=202)
            finally:
                release.set()
            job.result()
        stopped = self.request()
        self.assertIn("Stopped", stopped["mergeResult"]["error"])
        self.assert_activity_times(active, stopped, "mergeActivity")
        self.provider.steps.append({"text": "Resumed analysis"})
        resumed = self.merge("resume", id=stopped["merge"]["id"])
        self.assertEqual(resumed["merge"]["items"][0]["analysis"], "Resumed analysis")

    def test_reject_invalid_requests_and_secondary_owners(self):
        for request in [
            [], {"action": "open", "id": "../secrets"},
            {"action": "plan", "options": {"mode": "commit", "head": ["A", "C"]}},
            {"action": "plan", "options": {"mode": "series", "head": "C"}},
            {"action": "plan", "options": {"mode": "text", "patch": "test", "text": "other"}},
            {"action": "plan", "options": {"mode": "active", "destination": "other"}},
            {"action": "plan", "options": {"mode": "active", "argv": "test"}},
            {"action": "ask", "id": "f" * 32, "index": True, "question": "Which?"},
        ]:
            self.action("merge", request=request, status=400)
        other = self.request("/api/chats", {"action": "open"})["id"]
        headers = {"X-Mundane-Chat": other}
        state = self.request(**headers)
        self.assertFalse(state.get("withMerge"))
        self.request("/api/action", dict(action="merge", request={"action": "list"},
                                         revision=state["revision"]), status=400, **headers)
        self.assertFalse(self.provider.requests)

    def plan(self):
        self.provider.steps.append({"text": "Review the comparison."})
        state = self.merge("plan", options={"mode": "text", "text": PATCH})
        return self.item(state)

    def test_incomplete_saved_change_does_not_stop_server(self):
        plan = self.plan()
        with engine.store.locked(self.chat.context, plan["id"]) as (record, save):
            # An old receipt without the corresponding previous-transfer note.
            record["items"][0]["receipt_method"] = "exact"
            save()
        plan["updated"] = record["updated"]
        state = self.merge("draft", **plan)
        self.assertIn("error", state["mergeResult"])
        self.assertFalse(state["active"])
        self.assertNotIn("error", self.merge("list")["result"])

    @staticmethod
    def item(state):
        record = state["merge"]
        return dict(index=0, id=record["id"], updated=record["updated"])

    def test_exact_draft_requires_one_time_preview_even_when_automatic(self):
        access = replace(self.chat.context, write_approval="never")
        self.chat = self.server.chat = Chat(self.chat.client, access, enabled=self.workflows)
        self.addCleanup(self.chat.session.reset)
        original = self.file.read_bytes()
        plan = self.plan()
        draft = self.merge("draft", **plan)
        item = draft["merge"]["items"][0]
        self.assertEqual(item["method"], "exact")
        self.assertIn("available >= requested", item["diff"])
        self.assertNotIn("proposed", item)
        stale = self.merge("apply", **plan)
        self.assertIn("changed", stale["result"]["error"])
        self.start("apply", **self.item(draft))
        rejected = self.respond([False])
        self.assertEqual(rejected["merge"]["items"][0]["status"], "rejected")
        self.assertEqual(self.file.read_bytes(), original)
        updated = self.merge("draft", **self.item(rejected))
        self.start("apply", **self.item(updated))
        saved = self.respond([True])
        self.assertEqual(saved["merge"]["items"][0]["status"], "saved")
        self.assertEqual(self.file.read_bytes(), original.replace(b" > ", b" >= "))

    def test_ssh_merge_reconnect_approval_and_configured_check(self):
        settings = WorkerSettings("sample", "python3", str(self.root),
                                  {"readable_dirs": ["."], "writable_dirs": ["."]}, self.root / "config.toml", 0,
                                  commands={"merge": {"test": command([sys.executable, "-I", "-c", "print('ok')"])}})
        launcher = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=launcher))
        self.chat = self.server.chat = Chat(self.chat.client, settings, enabled=self.workflows)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        state = self.request()
        self.assertTrue(state["withMerge"])
        self.assertNotIn("test", state["availableTools"])
        self.assertFalse(state["withPort"])
        self.assertEqual(state["host"], "sample")
        plan = self.plan()
        self.chat.remote.close()
        draft = self.merge("draft", **plan)
        self.start("apply", **self.item(draft))
        saved = self.respond([True])
        self.assertEqual(saved["merge"]["items"][0]["status"], "saved")
        self.assertIn(b"available >= requested", self.file.read_bytes())
        self.start("check", name="test", id=plan["id"], updated=saved["merge"]["updated"])
        checked = self.respond(["yes"])
        self.assertEqual(checked["merge"]["checks"][0]["status"], "passed")

    def test_disabled_writes_and_supplied_diffs_cannot_bypass_review(self):
        draft = self.merge("draft", **self.plan())
        request = dict(action="apply", **self.item(draft))
        self.action("merge", status=400, request=dict(request, proposed="replacement"))
        self.assertIn("disabled", self.action("merge", request=request)["result"]["error"])
        skipped = self.merge("skip", **self.item(draft))
        self.assertEqual(skipped["merge"]["items"][0]["status"], "skipped")
        self.assertNotIn("diff", skipped["merge"]["items"][0])

    def test_replan_discards_draft_and_uses_latest_destination(self):
        draft = self.merge("draft", **self.plan())
        request = self.item(draft)
        for extra in (dict(strategy="reimplement"), dict(strategy="other", instructions="Change")):
            self.action("merge", request=dict(action="draft", **request, **extra), status=400)
        self.file.write_text("# New work\n" + self.file.read_text(encoding="utf-8"), encoding="utf-8")
        self.provider.steps.append({"text": "Updated analysis."})
        state = self.merge("replan", id=request["id"], updated=request["updated"])
        item = state["merge"]["items"][0]
        self.assertEqual(item["analysis"], "Updated analysis.")
        self.assertIn("New work", item["current"])
        self.assertNotIn("diff", item)
        self.assertIn("changed", self.merge("apply", **request)["mergeResult"]["error"])

    def test_series_skip_requires_resume_before_drafting(self):
        (self.root / "test_stock.py").write_text("import stock\n", encoding="utf-8")
        if not repository(self.root):
            self.skipTest("Git unavailable")
        self.provider.steps.extend([{"text": "First."}, {"text": "Second."}, {"text": "Rechecked."}])
        plan = self.merge("plan", options=dict(mode="series", base="baseline", head="HEAD"))
        skipped = self.merge("skip", **self.item(plan))
        self.assertEqual([i["status"] for i in skipped["merge"]["items"]], ["skipped", "pending"])
        blocked = self.merge("draft", **dict(self.item(skipped), index=1))
        self.assertIn("Resume", blocked["mergeResult"]["error"])
        resumed = self.merge("resume", id=skipped["merge"]["id"])
        self.assertEqual(resumed["merge"]["items"][1]["analysis"], "Rechecked.")
        self.assertEqual(resumed["merge"]["items"][0]["status"], "skipped")

    def test_checks_require_named_nonwriting_command_and_approval(self):
        plan = self.plan()
        request = dict(action="check", name="test", id=plan["id"], updated=plan["updated"])
        self.action("merge", status=400, request=request)
        commands = {"merge": {
            "test": command([sys.executable, "-I", "-c", "print('test passed')"]),
            "unit": command([sys.executable, "-I", "-c", "print('unit passed')"], permission="allow"),
            "format": command(["unused"], writes=True),
        }}
        access = replace(self.chat.context, commands=commands)
        self.chat = self.server.chat = Chat(self.chat.client, access, enabled=self.workflows)
        self.addCleanup(self.chat.session.reset)
        self.assertEqual(self.request()["mergeCommands"], {"test": "ask", "unit": "allow"})
        opened = self.merge("open", id=plan["id"])
        self.assertEqual(opened["merge"]["directory"], str(self.root))
        self.assertEqual(opened["merge"]["checks"], [])
        self.action("merge", status=400, request=dict(request, name="format"))
        self.action("merge", status=400, request=dict(request, name=[]))
        self.action("merge", status=400, request=dict(request, argv=["untrusted"]))
        self.start("check", id=plan["id"], name="test", updated=plan["updated"])
        declined = self.respond(["no"])
        self.assertIn("declined", declined["result"]["error"])
        self.start("check", id=plan["id"], name="test", updated=plan["updated"])
        checked = self.respond(["yes"])
        run = checked["merge"]["checks"][-1]
        self.assertIn("test passed", run["output"])
        self.assertIn("print(", run["command"])
        self.assertTrue(run["started"])
        self.assertFalse(checked["turns"])
        with patch.object(self.chat, "wait_reply", side_effect=AssertionError("unexpected approval")):
            allowed = self.merge("check", name="unit", id=plan["id"], updated=checked["merge"]["updated"])
        self.assertEqual(len(allowed["merge"]["checks"]), 2)
        self.assertIn("unit passed", allowed["merge"]["checks"][-1]["output"])
