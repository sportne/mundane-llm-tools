"""Route several live chats through one authenticated browser server."""

import io
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, EDIT, STOCK
from fake_provider import Handler
from test_image_inputs import PNG
from mundane import session_store
from mundane.browser import chat
from mundane.browser.__main__ import main
from mundane.browser.demo import DemoClient, DemoJira
from mundane.browser.server import Server, run_jobs
from mundane.config import WorkerSettings
from mundane.port.host import LocalHost
from mundane.session_store import metadata, open_session, publish
from mundane.worker_transport import LAUNCHER
from mundane.tools.git import WorkingTree
from mundane.tools.jira import TOOLS


class ConcurrentChats(BrowserCase):
    workflows = ("review",)

    def configure(self, *, migrations=None, **settings):
        access = replace(self.chat.context, **settings)
        self.chat = self.server.chat = Chat(self.chat.client, access, migrations=migrations, enabled=self.workflows)
        self.addCleanup(self.chat.session.reset)

    def on(self, live, path="/api/state", body=None, *, status=200, **headers):
        return self.request(path, body, status=status, **{"X-Mundane-Chat": live}, **headers)

    def open_chat(self):
        return self.request("/api/chats", {"action": "open"})["id"]

    def act(self, live, action, *, status=202, **fields):
        revision = self.on(live)["revision"]
        self.on(live, "/api/action", dict(action=action, revision=revision, **fields), status=status)
        if status == 202:
            self.chat.run_next()
        return self.on(live)

    def submit_to(self, live, question, *, status=202, **fields):
        revision = self.on(live)["revision"]
        self.on(live, "/api/chat", dict(question=question, revision=revision, **fields), status=status)
        return self.on(live)["active"]

    def ask(self, live, question, answer):
        self.provider.steps.append({"text": answer})
        self.submit_to(live, question)
        self.chat.run_next()
        state = self.on(live)
        self.assertEqual(state["turns"][-1]["answer"], answer)
        return state

    def test_browser_launch_escapes_invalid_grant_path(self):
        config = self.provider.write_config(self.root, access='writable_dirs=["bad\\u001b[2J\\nOK fake"]')
        with redirect_stderr(io.StringIO()) as log:
            self.assertEqual(main(["--config", str(config), "--no-open"]), 1)
        self.assertIn(r"bad\x1b[2J\nOK fake", log.getvalue())
        self.assertEqual(len(log.getvalue().splitlines()), 1)

    def test_local_launch_explains_unused_ssh_across_chats_without_contacting_it(self):
        config = self.provider.write_config(self.root, access='[browser]\nport=true\n'
                                            '[worker]\ntype="ssh"\nhost="box"\nworkspace="/remote"')
        args = ["--config", str(config), "--workspace", str(self.root), "--no-open"]
        with (redirect_stderr(io.StringIO()) as log, patch("mundane.remote_worker.Worker") as worker,
              patch("mundane.browser.__main__.serve") as serve):
            self.assertEqual(main(args), 0)
        worker.assert_not_called()
        self.assertEqual(log.getvalue().count("--worker"), 1)
        self.chat = self.server.chat = serve.call_args.args[0]
        warnings = self.request()["setupWarnings"]
        self.assertIn("--worker", " ".join(warnings))
        self.assertEqual(self.on(self.open_chat())["setupWarnings"], warnings)
        self.assertFalse(self.provider.requests)
        self.turn("Hello", "Hi")
        self.assertNotIn("--worker", str(self.provider.requests))

    def test_registry_authentication_header_validation_and_capacity(self):
        self.request("/api/chats", Authorization="", status=403)
        self.request("/api/chats", {"action": "open"}, Origin="https://other.invalid", status=403)
        listing = self.request("/api/chats")
        primary = listing["primary"]
        self.assertEqual([row["id"] for row in listing["chats"]], [primary])
        self.assertEqual(listing["limit"], 8)
        self.assertEqual(self.request()["chatId"], primary)
        self.assertTrue(self.on(primary)["primaryChat"])
        self.on(primary, Authorization="Bearer " + primary, status=403)
        self.on(primary, **{"x-mundane-chat": primary}, status=400)
        self.on("unknown", status=404)
        self.on("unknown", "/api/chat", dict(question="Misrouted", revision=0), status=404)
        self.on(primary, "/api/chats", dict(action="close", revision=0, discard=True), status=409)
        for data in ({}, dict(action="open", model="other"), dict(action="close", revision=True),
                     dict(action="close", revision=0, discard=1)):
            self.request("/api/chats", data, status=400)
        ids = [primary] + [self.open_chat() for _ in range(listing["limit"] - 1)]
        self.assertEqual(len(set(ids)), len(ids))
        self.request("/api/chats", dict(action="open"), status=409)
        self.assertEqual({row["id"] for row in self.request("/api/chats")["chats"]}, set(ids))
        self.assertFalse(self.provider.requests)

    def test_settings_paging_and_export_follow_the_live_chat(self):
        primary = self.request()["chatId"]
        self.action("model", role="primary", name="custom")
        self.action("tool", name="read_file", enabled=False)
        first = self.ask(primary, "Private first prompt", "First answer")
        other = self.open_chat()
        initial = self.on(other)
        self.assertFalse(initial["primaryChat"])
        self.assertEqual(initial["model"], "test")
        self.assertIn("read_file", initial["tools"])
        self.assertEqual(initial["turns"], [])
        self.act(other, "model", role="translator", name="other-helper")
        second = self.ask(other, "Private second prompt", "Second answer")
        a, b = self.provider.requests
        self.assertEqual([a["model"], b["model"]], ["custom", "test"])
        self.assertNotIn("read_file", [t["function"]["name"] for t in a["tools"]])
        self.assertIn("read_file", [t["function"]["name"] for t in b["tools"]])
        self.assertNotIn("Private first", str(b))
        self.assertNotIn("Private second", str(self.request()))
        self.assertEqual(self.request()["translator"], first["translator"])
        self.assertEqual(self.request()["turns"], first["turns"])
        for live, state in ((primary, first), (other, second)):
            path = f"/api/transcript?conversation={state['conversation']}&count=1"
            self.assertEqual(self.on(live, path), state["turns"])
            self.assertEqual(self.on(live, path + "&start=0"), state["turns"])
            self.on(live, f"/api/state?after={state['revision']}&seen=1", status=204)
        self.assertNotIn("Private", str(self.request("/api/chats")))

    def test_ssh_launch_cannot_open_a_second_controller(self):
        settings = WorkerSettings("sample", "python3", str(self.root), {"readable_dirs": ["."]},
                               self.root / "config.toml", 0)
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=command))
        self.chat = self.server.chat = Chat(self.chat.client, settings)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        self.assertEqual(self.request("/api/chats")["limit"], 1)
        self.assertNotIn("merge_commands", self.chat.remote.request)
        self.request("/api/chats", {"action": "open"}, status=409)
        self.assertEqual(self.request()["connection"], "Connected")

    def test_demo_preserves_simulated_services_without_contacting_a_provider(self):
        jira = DemoJira()
        self.chat = self.server.chat = Chat(DemoClient(self.chat.client.model), self.chat.context,
                                            extra_tools=[tool(jira) for tool in TOOLS])
        self.chat.info.update(demo=True, demoGit=False)
        self.addCleanup(self.chat.session.reset)
        other = self.open_chat()
        state = self.on(other)
        self.assertTrue(state["demo"])
        self.assertFalse(state["demoGit"])
        self.on(other, "/api/chat", dict(question="Read Jira STOCK-42", revision=state["revision"]), status=202)
        with patch("mundane.browser.demo.pause"):
            self.chat.run_next()
        self.assertIn("STOCK-42", self.on(other)["turns"][-1]["answer"])
        self.assertEqual(self.request()["turns"], [])
        self.assertFalse(self.provider.requests)

    def test_close_requires_current_revision_and_explicit_discard(self):
        live = self.open_chat()
        before = self.on(live)["revision"]
        dirty = self.ask(live, "Unsaved", "Keep me")
        self.on(live, "/api/action", dict(action="new", revision=before, discard=True), status=409)
        self.on(live, "/api/chats", dict(action="close", revision=before, discard=True), status=409)
        close = dict(action="close", revision=dirty["revision"])
        self.on(live, "/api/chats", close, status=409)
        self.assertEqual(self.on(live)["turns"], dirty["turns"])
        close["discard"] = True
        self.assertEqual(self.on(live, "/api/chats", close)["id"], live)
        self.assertNotEqual(self.open_chat(), live)
        self.on(live, status=404)
        self.on(live, "/api/chats", close, status=404)
        self.on(live, "/api/chats", dict(action="open"), status=404)
        self.on(live, "/api/action", dict(action="new", revision=0), status=404)
        self.assertEqual(self.request()["turns"], [])

    def test_session_catalog_and_exclusive_writer_follow_close(self):
        live = self.open_chat()
        self.ask(live, "Remember", "Original")
        saved = self.act(live, "save", name="alpha")
        selected = saved["selected"]
        self.assertNotEqual(selected, live)
        self.assertEqual(self.request()["sessions"][0]["id"], selected)
        renamed = self.act(live, "rename", name="beta")
        self.assertEqual(self.request()["sessions"][0]["name"], "beta")
        self.action("load", id=selected, status=409)
        self.action("delete", id=selected, confirm="beta", status=409)
        self.on(live, "/api/chats", dict(action="close", revision=renamed["revision"]))
        restored = self.action("load", id=selected)
        self.assertEqual(restored["turns"][0]["answer"], "Original")
        live = self.open_chat()
        self.act(live, "load", id=selected, status=409)
        self.action("new")
        self.action("delete", id=selected, confirm="beta")
        self.assertEqual(self.on(live)["sessions"], [])

    def test_open_started_from_a_closed_chat_does_not_publish_an_orphan(self):
        live = self.open_chat()
        revision = self.on(live)["revision"]
        original = self.chat.open_chat
        creating, release = threading.Event(), threading.Event()

        def delayed():
            creating.set()
            self.assertTrue(release.wait(8))
            return original()

        with patch.object(self.chat, "open_chat", delayed), ThreadPoolExecutor(1) as pool:
            opening = pool.submit(self.on, live, "/api/chats", {"action": "open"}, status=404, timeout=10)
            try:
                self.assertTrue(creating.wait(5))
                self.on(live, "/api/chats", dict(action="close", revision=revision))
            finally:
                release.set()
            opening.result()
        listing = self.request("/api/chats")
        self.assertEqual([row["id"] for row in listing["chats"]], [listing["primary"]])

    def test_close_after_failed_turn_releases_pending_message_without_replay(self):
        live = self.open_chat()
        self.ask(live, "Remember", "Original")
        saved = self.act(live, "save", name="alpha")
        self.provider.steps.append({"status": 400})
        self.on(live, "/api/chat", dict(question="Interrupted", revision=saved["revision"]), status=202)
        self.chat.run_next()
        failed = self.on(live)
        self.assertTrue(failed["turns"][-1]["error"])
        self.on(live, "/api/chats", dict(action="close", revision=failed["revision"]))
        restored = self.action("load", id=saved["selected"])
        self.assertEqual(restored["turns"][-1]["question"], "Interrupted")
        self.assertIsNone(restored["turns"][-1]["answer"])
        self.turn("Continue", "Done")
        sent = self.provider.requests[-1]["messages"]
        self.assertEqual([m["content"] for m in sent[1:]], ["Remember", "Original", "Continue"])

    def test_interrupt_releases_all_locks_without_dispatching_queued_prompt(self):
        self.configure(history_days=14)
        root = self.chat.session.root
        paths = []
        other = self.open_chat()
        for live in (self.request()["chatId"], other):
            saved = self.ask(live, "Keep this", "Answer")
            paths.append(root / saved["selected"])
        for path in paths:
            with self.assertRaisesRegex(ValueError, "busy"):
                open_session(path).close()
        before = metadata(paths[1])
        self.submit("Current")
        self.assertTrue(self.submit_to(other, "Never sent")["queued"])
        with patch.object(self.chat.client, "complete", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            run_jobs(self.chat)
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual(metadata(paths[1]), before)
        self.assertEqual(len(self.provider.requests), 2)
        for path in paths:
            open_session(path).close()

    def test_fifo_order_and_positions_while_primary_is_blocked(self):
        waiting, resume = threading.Event(), threading.Event()
        original = self.chat.client.complete

        def hold(*args, **kwargs):
            waiting.set()
            self.assertTrue(resume.wait(10))
            return original(*args, **kwargs)

        self.provider.steps.extend([{"text": "Ready"}, {"text": "Second"}, {"text": "Third"}])
        self.submit("Take a moment")
        with patch.object(self.chat.client, "complete", hold), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.chat.run_next)
            try:
                self.assertTrue(waiting.wait(5))
                # Submit in the opposite order to the live chat list.
                last, other = self.open_chat(), self.open_chat()
                self.assertEqual(self.submit_to(other, "Another")["position"], 1)
                self.assertEqual(self.submit_to(last, "Later")["position"], 2)
                self.submit_to(other, "Duplicate", status=409)
                self.act(other, "model", role="primary", name="changed", status=409)
                listing = self.request("/api/chats")
                self.assertEqual(listing["mode"], "queue")
                self.assertEqual({row["id"]: row["position"] for row in listing["chats"]
                                  if row["status"] == "queued"}, {other: 1, last: 2})
                self.assertEqual(self.request()["active"]["question"], "Take a moment")
                self.assertFalse(self.request()["active"]["queued"])
                self.assertTrue(self.on(other)["active"]["queued"])
                self.assertFalse(self.provider.requests)
            finally:
                resume.set()
            job.result()
        self.assertEqual(self.request()["turns"][-1]["answer"], "Ready")
        self.assertEqual(self.on(other)["turns"], [])
        self.chat.run_next()
        self.assertEqual(self.on(other)["turns"][-1]["answer"], "Second")
        self.chat.run_next()
        self.assertEqual(self.on(last)["turns"][-1]["answer"], "Third")
        self.assertEqual([r["messages"][-1]["content"] for r in self.provider.requests],
                         ["Take a moment", "Another", "Later"])

    def test_cancel_model_actions_before_execution_preserves_picker_role(self):
        other = self.open_chat()
        discovery = dict(action="models", revision=self.request()["revision"])
        first = self.request("/api/action", discovery, status=202)
        for request in (dict(action="models"), dict(action="models", role="translator"),
                        dict(action="model", role="translator", name="unused")):
            with self.subTest(request=request):
                body = dict(request, revision=self.on(other)["revision"])
                self.on(other, "/api/action", body, status=202)
                waiting = self.on(other)["active"]
                self.assertTrue(waiting["queued"])
                self.on(other, "/api/cancel", {"id": waiting["id"]}, status=202)
                state = self.on(other)
                self.assertEqual(state["result"]["role"], request.get("role", "primary"))
                self.assertIn("Cancelled before starting", state["result"]["error"])
                self.assertEqual(state["translator"], "test")
        self.request("/api/cancel", {"id": first["id"]}, status=202)
        self.chat.run_next()
        self.assertEqual(self.request()["result"]["role"], "primary")
        self.assertFalse(self.provider.requests)

    def test_cancel_waiting_image_turn_skips_provider_disk_and_future_context(self):
        self.configure(history_days=14)
        other, last = self.open_chat(), self.open_chat()
        saved = self.ask(other, "Prior", "First")
        folder = self.chat.session.root / saved["selected"]
        before = {p: p.read_bytes() for p in folder.glob("*.json*")}
        self.submit("Run first")
        waiting = self.submit_to(other, "Cancelled question", images=[PNG])
        self.assertTrue(waiting["queued"])
        self.assertEqual(self.submit_to(last, "Run second")["position"], 2)
        revision = self.on(last)["revision"]
        self.on(other, "/api/cancel", {"id": waiting["id"]}, status=202)
        cancelled = self.on(other)
        self.assertIsNone(cancelled["active"])
        turn = cancelled["turns"][-1]
        self.assertIn("Cancelled before starting", turn["error"])
        self.assertEqual(turn["imageCount"], 1)
        self.assertIsNone(turn["answer"])
        self.assertNotIn(PNG, str(cancelled))
        self.assertEqual(before, {p: p.read_bytes() for p in folder.glob("*.json*")})
        moved = self.on(last, f"/api/state?after={revision}")
        self.assertEqual(moved["active"]["position"], 1)
        self.assertEqual(len(self.provider.requests), 1)
        self.provider.steps.extend([{"text": "Done"}, {"text": "Next"}])
        self.chat.run_next()
        self.chat.run_next()
        self.ask(other, "New question", "OK")
        self.assertNotIn("Cancelled question", str(self.provider.requests))
        self.assertNotIn(PNG, str(self.provider.requests))

    def test_queued_load_and_delete_reserve_and_revalidate_the_selected_snapshot(self):
        self.turn("Earlier", "Original")
        selected = self.action("save", name="kept")["selected"]
        self.action("new")
        owner, other = self.open_chat(), self.open_chat()
        folder = self.chat.session.root / selected
        for action, extra in (("load", {}), ("delete", {"confirm": "kept"})):
            with self.subTest(action=action):
                self.provider.steps.append({"text": "Done"})
                self.submit("Refresh catalog")
                body = dict(action=action, id=selected, revision=self.on(owner)["revision"], **extra)
                self.on(owner, "/api/action", body, status=202)
                self.act(other, "load", id=selected, status=409)
                self.act(other, "delete", id=selected, confirm="kept", status=409)
                # Another process published a new version under the same ID and name.
                latest = metadata(folder)
                publish(folder, replace(latest, updated=latest.updated + 1))
                self.chat.run_next()
                self.chat.run_next()
                result = self.on(owner)
                self.assertIn("error", result["result"])
                self.assertIsNone(result["selected"])
                self.assertEqual(metadata(folder).updated, latest.updated + 1)
        self.provider.steps.append({"text": "Done"})
        self.submit("Active")
        deletion = dict(action="delete", id=selected, confirm="kept", revision=self.on(owner)["revision"])
        self.on(owner, "/api/action", deletion, status=202)
        waiting = self.on(owner)["active"]
        self.assertTrue(waiting["cancellable"])
        self.on(owner, "/api/cancel", {"id": waiting["id"]}, status=202)
        self.on(other, "/api/action", dict(action="load", id=selected, revision=self.on(other)["revision"]), status=202)
        self.chat.run_next()
        self.chat.run_next()
        self.assertEqual(self.on(other)["selected"], selected)

    def test_search_history_only_sees_the_owning_chat(self):
        self.configure(history_days=14)
        a, b = self.request()["chatId"], self.open_chat()
        first = self.ask(a, "Ticket A-101", "First")
        second = self.ask(b, "Ticket B-202", "Second")
        self.assertNotEqual(first["selected"], second["selected"])
        for live, own, other in ((b, "B-202", "A-101"), (a, "A-101", "B-202")):
            self.provider.steps.append({"call": "search_history", "args": {"query": "Ticket", "role": "user"}})
            self.ask(live, "Find earlier requests", "Done")
            result = self.provider.requests[-1]["messages"][-1]
            self.assertEqual(result["role"], "tool")
            self.assertIn(own, result["content"])
            self.assertNotIn(other, str(self.provider.requests[-1]))

    def test_secondary_cannot_run_workspace_actions_but_masks_reviewer_credentials(self):
        secret = "review-token-value"
        self.turn("Original chat", "Saved")
        self.action("save", name=secret)
        self.action("new")
        host = LocalHost(replace(self.chat.context, credentials=("REVIEW_TOKEN",)), {})
        with patch.dict(os.environ, REVIEW_TOKEN=secret):
            self.configure(migrations=(host,), credentials=host.access.credentials)
            other = self.open_chat()
        self.assertTrue(self.request()["withPort"])
        initial = self.on(other)
        self.assertFalse(initial["withPort"])
        self.assertIn("[redacted]", initial["sessions"][0]["name"])
        self.assertNotIn(secret, str(initial))
        self.act(other, "compare", base="baseline", head="HEAD", status=400)
        self.act(other, "review", comparison=0, status=400)
        self.act(other, "port", task="list", status=400)
        self.on(other, "/api/evidence", dict(comparison=0, kind="files", index=0), status=400)
        state = self.ask(other, secret, "Safe")
        self.assertNotIn(secret, str(state))
        self.assertNotIn(secret, str(self.on(other, "/api/transcript?conversation=0&count=1")))
        self.assertNotIn(secret, str(self.request("/api/chats")))
        self.assertNotIn("error", self.action("port", task="list")["result"])

    def test_approval_cannot_be_accepted_cancelled_or_kept_alive_by_other_chat(self):
        self.configure(write_approval="always")
        self.provider.steps.extend([EDIT, {"text": "Declined"}])
        self.submit("Edit stock.py")

        def check_routing(state, ids):
            last_poll = self.chat.last_poll
            other = self.open_chat()
            listing = self.request("/api/chats")
            owner, = [row for row in listing["chats"] if row["id"] == listing["primary"]]
            self.assertEqual(owner["status"], "waiting")
            self.assertNotIn("stock.py", str(listing))
            self.assertIsNone(self.on(other)["approval"])
            self.assertEqual(self.chat.last_poll, last_poll)
            waiting = self.submit_to(other, "Independent question")
            self.assertTrue(waiting["queued"])
            self.on(other, "/api/approval", dict(ids, approved=True), status=409)
            self.on(other, "/api/cancel", {"id": ids["turn"]}, status=409)
            self.on(other, "/api/cancel", {"id": waiting["id"]}, status=202)
            self.assertEqual(self.request()["approval"]["id"], ids["id"])
            self.request("/api/approval", dict(ids, approved=False), status=202)

        state = self.respond([check_routing])
        self.assertEqual(state["turns"][-1]["answer"], "Declined")
        self.assertEqual(self.file.read_text(), STOCK)

    def test_busy_owner_rejects_close_and_queued_comparison_can_be_cancelled(self):
        live = self.open_chat()
        state = self.on(live)
        self.on(live, "/api/chat", dict(question="Wait", revision=state["revision"]), status=202)
        busy = self.on(live)
        self.assertEqual(busy["active"]["question"], "Wait")
        self.assertIsNone(self.request()["active"])
        self.on(live, "/api/chats", dict(action="close", revision=busy["revision"], discard=True), status=409)
        self.request("/api/action", dict(action="compare", base="release", head="HEAD",
                                         revision=self.request()["revision"]), status=202)
        waiting = self.request()["active"]
        self.assertTrue(waiting["queued"])
        self.request("/api/cancel", {"id": waiting["id"]}, status=202)
        self.assertIn("error", self.request()["result"])
        self.assertIsNone(self.request()["active"])
        self.request("/api/cancel", {"id": busy["active"]["id"]}, status=409)
        self.on(live, "/api/cancel", {"id": busy["active"]["id"]}, status=202)
        self.chat.run_next()
        self.assertIsNone(self.on(live)["active"])
        self.assertFalse(self.provider.requests)
        self.provider.steps.append({"text": "Independent"})
        self.submit("Fresh")
        self.request("/api/cancel", {"id": busy["active"]["id"]}, status=409)
        self.chat.run_next()
        self.assertEqual(self.request()["turns"][-1]["answer"], "Independent")

    def test_cancel_queued_migration_updates_dashboard_and_preserves_paused_plan(self):
        access = replace(self.chat.context, write_approval="always")
        self.configure(migrations=(LocalHost(access, {}),), write_approval="always")
        for name in ("legacy", "target"):
            (self.root / name).mkdir()
        created = self.action("port", task="create", name="sample", source="legacy", target="target")
        self.request("/api/action", dict(action="port", name="sample", task="plan",
                                         revision=created["revision"]), status=202)
        paused = self.respond([None])
        self.assertEqual(paused["portResult"]["pausedTask"], "plan")
        self.submit_to(self.open_chat(), "First")
        self.request("/api/action", dict(action="port", task="list", revision=paused["revision"]), status=202)
        waiting = self.request()["active"]
        self.assertTrue(waiting["queued"])
        self.request("/api/cancel", dict(id=waiting["id"]), status=202)
        cancelled = self.request()
        self.assertEqual(cancelled["portResult"], cancelled["result"])
        self.assertEqual(cancelled["portResult"]["id"], waiting["id"])
        self.assertIn("Cancelled before starting", cancelled["portResult"]["error"])
        self.assertEqual(cancelled["portResult"]["pausedTask"], "plan")
        self.assertEqual(cancelled["migration"], paused["migration"])

    def parallel(self, *, limit=0, writes=False, history=False, port=False):
        access = replace(self.chat.context, write_approval="never" if writes else "disabled",
                         history_days=14 if history else 0)
        model = replace(self.chat.client.model, tokens_per_minute=limit)
        migrations = (LocalHost(access, {}),) if port else None
        self.chat = Chat(Client(model), access, migrations=migrations, enabled=self.workflows)
        self.server = self.enterContext(Server(self.chat, parallel=True))
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        listing = self.request("/api/chats")
        self.assertEqual(listing["mode"], "parallel")
        self.assertEqual(listing["parallelLimit"], 1 if limit else 2)
        return listing["primary"]

    def idle(self, live):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            state = self.on(live)
            if not state["active"]:
                return state
            time.sleep(0.01)
        self.fail(f"Chat did not finish: {state['active']}")

    def hold_replies(self, *texts):
        # Wait inside the HTTP provider so a second request proves real overlap.
        gates = {text: (threading.Event(), threading.Event()) for text in texts}
        reply = Handler.reply

        def delayed(handler, status, value, *args):
            if status == 200 and "choices" in value:
                text = value["choices"][0]["message"]["content"]
                if text in gates:
                    started, release = gates[text]
                    started.set()
                    release.wait(15)
            reply(handler, status, value, *args)

        self.enterContext(patch.object(Handler, "reply", delayed))
        for _, release in gates.values():
            self.addCleanup(release.set)
        return list(gates.values())

    def test_parallel_flag_is_local_and_opt_in(self):
        config = self.provider.write_config(self.root)
        args = ["--config", str(config), "--workspace", str(self.root), "--no-open"]
        with patch("mundane.browser.__main__.serve") as serve:
            self.assertEqual(main(args), 0)
            self.assertFalse(serve.call_args.kwargs.get("parallel"))
            self.assertEqual(main(args + ["--parallel-chats"]), 0)
            self.assertTrue(serve.call_args.kwargs["parallel"])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(args + ["--parallel-chats", "--worker"])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(serve.call_count, 2)

    def test_parallel_reads_overlap_and_cancellation_is_local(self):
        a, b = self.parallel(), self.open_chat()
        (held, release), = self.hold_replies("Slow reply")
        self.provider.steps.extend([{"text": "Slow reply"}, {"text": "Fast reply"}])
        slow = self.submit_to(a, "Slow question")
        self.chat.run_next()
        self.assertTrue(held.wait(5))
        self.submit_to(b, "Fast question")
        self.chat.run_next()
        fast = self.idle(b)
        self.assertEqual(fast["turns"][-1]["answer"], "Fast reply")
        self.assertNotIn("Slow question", str(self.provider.requests[1]))
        self.assertEqual(self.on(a)["active"]["id"], slow["id"])
        self.on(a, "/api/cancel", dict(id=slow["id"]), status=202)
        release.set()
        stopped = self.idle(a)["turns"][-1]
        self.assertIsNone(stopped["answer"])
        self.assertIn("Stopped", stopped["error"])
        self.assertEqual(self.on(b)["turns"], fast["turns"])
        self.provider.steps.append({"text": "Continued"})
        self.submit_to(a, "Continue")
        self.chat.run_next()
        self.assertEqual(self.idle(a)["turns"][-1]["answer"], "Continued")
        self.assertEqual([m["content"] for m in self.provider.requests[-1]["messages"][1:]], ["Continue"])

    def test_parallel_budget_serializes_even_independent_readers(self):
        a, b = self.parallel(limit=100000), self.open_chat()
        self.assertIs(self.chat.client.budget, self.server.registry.chats[b].client.budget)
        self.provider.steps.extend([{"text": "First"}, {"text": "Second"}])
        self.submit_to(a, "A")
        self.assertTrue(self.submit_to(b, "B")["queued"])
        self.chat.run_next()
        self.idle(a)
        self.assertEqual(len(self.provider.requests), 1)
        self.chat.run_next()
        self.assertEqual(self.idle(b)["turns"][-1]["answer"], "Second")

    def test_reader_followup_joins_behind_waiting_writer(self):
        writer = self.parallel(writes=True)
        reader = self.open_chat()
        (started, release), = self.hold_replies("First answer")
        self.provider.steps.extend([{"text": "First answer"}, {"text": "Writer"}, {"text": "Second answer"}])
        job = self.submit_to(reader, "First")
        self.chat.run_next()
        try:
            self.assertTrue(started.wait(5))
            self.on(reader, "/api/input", dict(action="queue", conversation=0, id="next",
                                               turn=job["id"], text="Second"), status=202)
            self.assertEqual(self.submit_to(writer, "Write")["position"], 1)
            self.assertIsNone(self.on(writer)["pendingInput"])
        finally:
            release.set()
        registry = self.server.registry
        with registry.lock:
            self.assertTrue(registry.lock.wait_for(lambda: not registry.readers, 5))
        next_job = self.on(reader)["active"]
        self.assertNotEqual(next_job["id"], job["id"])
        self.assertEqual(next_job["position"], 2)
        self.chat.run_next()
        self.chat.run_next()
        self.assertEqual(self.idle(reader)["turns"][-1]["answer"], "Second answer")
        self.assertEqual([r["messages"][-1]["content"] for r in self.provider.requests],
                         ["First", "Write", "Second"])

    def test_cancel_queued_turn_holds_its_followup_and_blocks_close(self):
        other = self.open_chat()
        self.submit("First")
        job = self.submit_to(other, "Waiting")
        self.assertTrue(job["queued"])
        self.on(other, "/api/input", dict(action="queue", conversation=0, id="next",
                                          turn=job["id"], text="Not sent"), status=202)
        self.on(other, "/api/cancel", dict(id=job["id"]), status=202)
        state = self.on(other)
        self.assertTrue(state["pendingInput"]["held"])
        self.assertIsNone(state["active"])
        self.on(other, "/api/chats", dict(action="close", revision=state["revision"], discard=True), status=409)
        self.on(other, "/api/input", dict(action="remove", id="next", conversation=0), status=202)
        self.on(other, "/api/chats", dict(action="close", revision=self.on(other)["revision"]))
        self.assertFalse(self.provider.requests)

    def test_read_only_chat_still_distrusts_git_in_original_writable_directories(self):
        self.parallel(writes=True)
        other = self.open_chat()
        access = self.server.registry.chats[other].context
        self.assertFalse(access.writable)
        candidate = self.root / ("git.exe" if os.name == "nt" else "git")
        candidate.touch(mode=0o755)
        with patch.dict(os.environ, PATH=str(self.root)), self.assertRaisesRegex(RuntimeError, "outside writable"):
            WorkingTree(access)

    def test_unexpected_reader_failure_is_private_and_does_not_wedge_the_chat(self):
        live = self.parallel()
        with patch.object(self.chat.client, "complete", side_effect=AssertionError("sensitive detail")):
            self.submit_to(live, "Question")
            self.chat.run_next()
            failed = self.idle(live)
        self.assertIn("unexpected", failed["turns"][-1]["error"])
        self.assertNotIn("sensitive detail", str(failed))
        self.provider.steps.append({"text": "Recovered"})
        self.submit_to(live, "Retry")
        self.chat.run_next()
        self.assertEqual(self.idle(live)["turns"][-1]["answer"], "Recovered")

    def test_slow_timing_output_does_not_advertise_idle_before_accepting_new_work(self):
        live = self.parallel()
        self.chat.diagnostics.verbose = True
        logging, release = threading.Event(), threading.Event()

        def delay(event, label, *args, **kwargs):
            if event == "action" and label == "chat":
                logging.set()
                release.wait(8)

        self.provider.steps.extend([{"text": "First"}, {"text": "Next"}])
        with patch.object(self.chat.diagnostics, "report", delay):
            self.submit_to(live, "Start")
            self.chat.run_next()
            try:
                self.assertTrue(logging.wait(5))
                finishing = self.on(live)["active"]
                self.assertIsNotNone(finishing)
                self.assertFalse(finishing["cancellable"])
                self.submit_to(live, "Too soon", status=409)
            finally:
                release.set()
            idle = self.idle(live)
            self.on(live, "/api/chat", dict(question="Continue", revision=idle["revision"]), status=202)
            self.chat.run_next()
            self.assertEqual([t["answer"] for t in self.idle(live)["turns"]], ["First", "Next"])

    def test_two_readers_then_writer_then_later_reader_preserve_fifo(self):
        writer = self.parallel(writes=True)
        b, c, later = self.open_chat(), self.open_chat(), self.open_chat()
        for reader in (b, c, later):
            self.assertEqual(self.on(reader)["configuredWritable"], [])
            self.act(reader, "tool", name="edit_file", enabled=True, status=400)
        (first, release_first), (second, release_second) = self.hold_replies("B", "C")
        self.provider.steps.extend([{"text": "B"}, {"text": "C"}, EDIT, {"text": "Edited"}, {"text": "Later"}])
        self.submit_to(b, "Read first")
        self.chat.run_next()
        self.assertTrue(first.wait(5))
        self.submit_to(c, "Read second")
        self.chat.run_next()
        self.assertTrue(second.wait(5))
        self.assertEqual(self.submit_to(writer, "Write")["position"], 1)
        self.assertEqual(self.submit_to(later, "After write")["position"], 2)
        release_first.set()
        self.idle(b)
        self.chat.run_next(timeout=0.02)
        self.assertEqual(len(self.provider.requests), 2)
        self.assertEqual(self.file.read_text(), STOCK)
        release_second.set()
        self.idle(c)
        self.chat.run_next()
        self.assertEqual(self.on(writer)["turns"][-1]["answer"], "Edited")
        self.assertIn("available >= requested", self.file.read_text())
        self.chat.run_next()
        self.assertEqual(self.idle(later)["turns"][-1]["answer"], "Later")
        self.assertEqual([r["messages"][-1]["content"] for r in self.provider.requests if
                          r["messages"][-1]["role"] == "user"], ["Read first", "Read second", "Write", "After write"])

    def test_disabling_all_writers_allows_overlap_but_does_not_grant_edits(self):
        a, b = self.parallel(writes=True), self.open_chat()
        self.assertFalse(next(row for row in self.request("/api/chats")["chats"] if row["id"] == a)["readonly"])
        self.action("tool", names=["edit_file", "write_file"], enabled=False)
        self.assertTrue(all(row["readonly"] for row in self.request("/api/chats")["chats"]))
        (started, release), = self.hold_replies("Slow")
        self.provider.steps.extend([{"text": "Slow"}, EDIT, {"echo": True}])
        self.submit_to(b, "Slow")
        self.chat.run_next()
        self.assertTrue(started.wait(5))
        self.submit_to(a, "Attempt edit")
        self.chat.run_next()
        self.assertIn("Tool unavailable", self.idle(a)["turns"][-1]["answer"])
        self.assertEqual(self.file.read_text(), STOCK)
        release.set()
        self.idle(b)
        self.assertIn("edit_file", self.action("tool", name="edit_file", enabled=True)["tools"])

    def test_out_of_order_history_refresh_cannot_remove_a_newer_session(self):
        a, b = self.parallel(history=True), self.open_chat()
        captured, release = threading.Event(), threading.Event()
        catalog = chat.catalog

        def stale_catalog(session):
            result = catalog(session)
            if session is self.chat.session:
                captured.set()
                release.wait(10)
            return result

        self.provider.steps.extend([{"text": "First"}, {"text": "Second"}])
        with patch.object(chat, "catalog", stale_catalog):
            self.submit_to(a, "First session")
            self.chat.run_next()
            try:
                self.assertTrue(captured.wait(5))
                self.submit_to(b, "Second session")
                self.chat.run_next()
                newer = self.idle(b)
                self.assertEqual(len(newer["sessions"]), 2)
            finally:
                release.set()
            older = self.idle(a)
        self.assertNotEqual(older["selected"], newer["selected"])
        self.assertEqual(older["sessions"], newer["sessions"])
        self.assertEqual(self.on(b)["sessions"], newer["sessions"])

    def test_catalog_read_closes_metadata_before_concurrent_publication(self):
        self.turn("Original", "Answer")
        selected = self.action("save", name="saved")["selected"]
        folder = self.chat.session.root / selected
        path = folder / "metadata.json"
        earlier = metadata(folder)
        later = replace(earlier, updated=earlier.updated + 1)
        opened, contended, release = threading.Event(), threading.Event(), threading.Event()
        read_text, lock = Path.read_text, session_store.catalog_lock

        def read_slowly(file, *args, **kwargs):
            if file != path:
                return read_text(file, *args, **kwargs)
            # Windows refuses to replace this file while the handle is open.
            with file.open(encoding="utf-8") as stream:
                opened.set()
                self.assertTrue(release.wait(8))
                return stream.read()

        def acquire():
            # Observe the real lock attempt rather than relying on a delay.
            if lock.locked():
                contended.set()
            return lock.__enter__()

        with (patch.object(Path, "read_text", read_slowly), patch.object(session_store, "catalog_lock") as guard,
              ThreadPoolExecutor(2) as pool):
            guard.__enter__.side_effect = acquire
            guard.__exit__.side_effect = lock.__exit__
            scan = pool.submit(chat.catalog, self.chat.session)
            try:
                self.assertTrue(opened.wait(5))
                writer = pool.submit(publish, folder, later)
                self.assertTrue(contended.wait(5))
                self.assertFalse(writer.done())
            finally:
                release.set()
            self.assertEqual(scan.result()[0][selected], earlier)
            writer.result()
        self.assertEqual(metadata(folder), later)

    def test_management_review_and_migration_run_exclusively_on_main_thread(self):
        a, b = self.parallel(port=True), self.open_chat()
        running = []
        original = self.chat.run_job

        def record(queued, data):
            running.append((data["action"], threading.current_thread()))
            return original(queued, data)

        jobs = [dict(action="model", role="primary", name="alternate"),
                dict(action="compare", base="bad-ref", head="HEAD"),
                dict(action="port", task="list")]
        gates = self.hold_replies(*(job["action"] for job in jobs))
        with patch.object(self.chat, "run_job", record):
            for index, (job, (started, release)) in enumerate(zip(jobs, gates)):
                self.provider.steps.append({"text": job["action"]})
                self.submit_to(b, "Read")
                self.chat.run_next()
                self.assertTrue(started.wait(5))
                self.on(a, "/api/action", dict(job, revision=self.on(a)["revision"]), status=202)
                self.chat.run_next(timeout=0.02)
                self.assertEqual(len(running), index)
                self.assertTrue(self.on(a)["active"]["queued"])
                release.set()
                self.idle(b)
                self.chat.run_next()
                self.assertEqual(running[-1], (job["action"], threading.main_thread()))
                self.assertIsNone(self.on(a)["active"])

    def test_failed_worker_releases_slot_and_shutdown_joins_active_readers(self):
        a, b, c = self.parallel(), self.open_chat(), self.open_chat()
        (first, release_first), (last, release_last) = self.hold_replies("A", "C")
        self.provider.steps.extend([{"text": "A"}, {"status": 400}, {"text": "C"}])
        threads = []
        original = chat.Chat.run_job

        def record(owner, queued, data):
            threads.append(threading.current_thread())
            return original(owner, queued, data)

        with patch.object(chat.Chat, "run_job", record):
            self.submit_to(a, "Held")
            self.chat.run_next()
            self.assertTrue(first.wait(5))
            self.submit_to(b, "Fail")
            self.chat.run_next()
            self.assertTrue(self.idle(b)["turns"][-1]["error"])
            self.submit_to(c, "Next")
            self.chat.run_next()
            self.assertTrue(last.wait(5))
            waiting = self.submit_to(b, "Never dispatched")
            self.assertTrue(waiting["queued"])
            self.chat.run_next(timeout=0.02)
            self.assertEqual(len(self.provider.requests), 3)
            self.server.shutdown()
            release_first.set()
            release_last.set()
            self.server.server_close()
        self.assertEqual(len(threads), 3)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertFalse(any(owner.active for owner in self.server.registry.chats.values()))
