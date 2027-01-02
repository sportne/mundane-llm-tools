"""Exercise real loopback requests, the shared agent and the CLI in isolation."""

import http.client
import io
import json
import shutil
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import patch

from mundane.browser.__main__ import main
from mundane.browser.approvals import proposal
from mundane.browser.chat import Chat
from mundane.browser.server import ASSETS, MAX_BODY, Server, run_jobs, serve
from mundane.client import Client
from mundane.config import Model
from mundane.access import Access
from mundane.worker_transport import MODULES
from mundane.sessions import Session

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests"))
from fake_provider import EDIT, READ, STOCK, running_provider
from scratch import scratch_workspace


# Exercise the server over real HTTP with a temporary workspace and a scripted model. These
# tests take the place of a tab. frontend.js checks the actual page separately.
class BrowserCase(unittest.TestCase):
    workflows = ()

    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.file = self.root / "stock.py"
        self.file.write_text(STOCK, encoding="utf-8")
        self.provider = self.enterContext(running_provider([]))
        self.chat = Chat(Client(Model(self.provider.url, "test", retries=0)),
                         Access(self.root, (self.root,), (self.root,), self.root / "config.toml",
                                write_approval="disabled"), enabled=self.workflows)
        self.addCleanup(self.chat.session.reset)
        self.server = self.enterContext(Server(self.chat))
        worker = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    # Send the same headers as app.js by default. A test can override a header to check how
    # the server handles an invalid or missing value.
    def request(self, path="/api/state", body=None, *, status=200, timeout=3, **headers):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=timeout)
        try:
            defaults = {"Origin": self.server.origin, "Content-Type": "application/json",
                        "Authorization": "Bearer " + self.server.token}
            data = json.dumps(body).encode() if isinstance(body, dict) else body
            conn.request("GET" if body is None else "POST", path, data, defaults | headers)
            with conn.getresponse() as response:
                self.assertEqual(response.status, status)
                self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                value = response.read()
                if value and response.getheader("Content-Type").startswith("application/json"):
                    return json.loads(value)
                return value
        finally:
            conn.close()

    def submit(self, question="Why?", status=202):
        revision = self.request()["revision"]
        self.request("/api/chat", dict(question=question, revision=revision), status=status)

    # A 202 only places work in the queue. Run one job ourselves, then read state as the
    # next browser poll would.
    def action(self, action, status=202, **options):
        revision = self.request()["revision"]
        self.request("/api/action", dict(action=action, revision=revision, **options), status=status)
        if status == 202:
            self.chat.run_next()
        return self.request()

    def turn(self, question, answer):
        self.provider.steps.append({"text": answer})
        self.submit(question)
        self.chat.run_next()

    def assert_activity_times(self, active, state, key):
        activity = state[key]
        started, finished = activity["startedAt"], activity["finishedAt"]
        self.assertEqual(started, active["startedAt"])
        self.assertEqual(started, state["result"]["startedAt"])
        self.assertEqual(finished, state["result"]["finishedAt"])
        times = [started, *(event["at"] for event in activity["events"]), finished]
        self.assertTrue(all(type(value) is int for value in times))
        self.assertEqual(times, sorted(times))
        self.assertLessEqual(finished, time.time_ns() // 1_000_000)

    def respond(self, answers):
        """Run the real job on this thread and answer prompts over HTTP."""
        if not answers:
            self.chat.run_next()
            return self.request()
        self.chat.disconnect_timeout = 5

        # This helper polls on a second thread while the first runs the workflow. Match each
        # answer to the IDs on the current prompt, just like a click in the page.
        def browser():
            deadline = time.monotonic() + 8
            try:
                for answer in answers:
                    while time.monotonic() < deadline:
                        state = self.request()
                        self.assertIsNotNone(state["active"], state.get("result"))
                        pending = state["approval"]
                        if pending:
                            break
                        time.sleep(0.015)
                    else:
                        self.fail("Missing prompt")
                    ids = dict(id=pending["id"], turn=pending["turn"])
                    if type(answer) is bool:
                        self.assertIn("diff", pending)
                        self.request("/api/approval", dict(ids, approved=answer), status=202)
                    elif callable(answer):
                        answer(state, ids)
                    elif answer is None:
                        self.request("/api/cancel", {"id": ids["turn"]}, status=202)
                    else:
                        self.assertIn("prompt", pending)
                        self.request("/api/approval", dict(ids, approved=True), status=409)
                        self.request("/api/reply", dict(ids, answer=answer), status=202)
                        self.request("/api/reply", dict(ids, answer=answer), status=409)
            except BaseException:
                self.chat.cancel(self.chat.sequence)
                raise

        with ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(browser)
            self.chat.run_next()
            response.result()
        return self.request()


class BrowserTests(BrowserCase):
    def test_configured_illustrations_apply_to_all_chats_without_enabling_workflows(self):
        config = self.provider.write_config(self.root, access='[browser]\ntheme="Nature"\n')
        with patch("mundane.browser.__main__.serve") as launch:
            self.assertEqual(main(["--config", str(config), "--workspace", str(self.root)]), 0)
        self.chat = self.server.chat = launch.call_args.args[0]
        other = self.request("/api/chats", {"action": "open"})["id"]
        for state in (self.request(), self.request(**{"X-Mundane-Chat": other})):
            self.assertEqual(state["illustrationTheme"], "nature")
            self.assertFalse(state["withReview"] or state["withMerge"] or state["withPort"])

    def test_disabled_workflows_reject_direct_requests_without_queueing(self):
        revision = self.request()["revision"]
        evidence = dict(comparison=1, kind="files", index=0)
        self.action("compare", base="main", head="HEAD", status=400)
        self.action("review", comparison=1, status=400)
        self.action("evidence", **evidence, status=400)
        self.request("/api/evidence", evidence, status=400)
        self.action("merge", request={"action": "list"}, status=400)
        self.action("port", task="list", status=400)
        self.assertEqual(self.request()["revision"], revision)
        self.assertFalse(self.provider.requests)
        self.turn("Still working?", "Yes")

    def test_workflows_are_independent_and_belong_to_primary_chat(self):
        for review, merge, port in product((False, True), repeat=3):
            flags = dict(withReview=review, withMerge=merge, withPort=port)
            options = "".join(f"{name}=true\n" for name, on in
                              (("review", review), ("merge", merge), ("port", port)) if on)
            config = self.provider.write_config(self.root, access="[browser]\n" + options if options else "")
            with (self.subTest(**flags), patch("mundane.browser.__main__.serve") as launch,
                  patch("mundane.browser.merges.saved", return_value=[]) as saved):
                self.assertEqual(main(["--config", str(config), "--workspace", str(self.root)]), 0)
                self.chat = self.server.chat = launch.call_args.args[0]
                self.assertEqual(saved.called, merge)
                self.assertEqual(self.chat.merge_files is not None, merge)
                self.assertEqual(self.chat.host is not None, port)
                for state in (self.request(), self.request("/api/chats")):
                    self.assertEqual({key: state[key] for key in flags}, flags)
                other = self.request("/api/chats", {"action": "open"})["id"]
                secondary = self.request(**{"X-Mundane-Chat": other})
                self.assertFalse(any(secondary[key] for key in flags))

    def test_worker_closed_on_startup_warning_failure(self):
        worker = '[worker]\ntype="ssh"\nhost="fixture"\nworkspace="/project"\n'
        config = self.provider.write_config(self.root, access=worker)
        with (patch("mundane.browser.__main__.Chat") as chat, patch("sys.stderr", io.StringIO()),
              patch("mundane.browser.__main__.warn_permissions", side_effect=OSError("warning failed")),
              patch("mundane.browser.__main__.serve") as launch):
            self.assertEqual(main(["--config", str(config), "--worker"]), 1)
        chat.return_value.remote.close.assert_called_once_with()
        launch.assert_not_called()

    def test_idle_shutdown_warns_once_per_dirty_job_without_saving(self):
        self.turn("Private question", "Private reply")
        terminal = io.StringIO()
        terminal.isatty = lambda: True
        run_next = self.chat.run_next

        def interrupt():
            if calls.call_count == 2:
                # Another job after the first warning disarms the exit.
                self.assertTrue(self.chat.enqueue(dict(action="tool", name="all", enabled=False,
                                                       revision=self.chat.revision)))
                run_next()
            if calls.call_count == 3:
                # Polling can report a disconnected SSH worker without any new work.
                self.chat.revision += 1
            if calls.call_count > 3:
                self.fail("A second interrupt without another job must exit")
            raise KeyboardInterrupt

        with (patch("sys.stdin.isatty", return_value=True), patch("sys.stderr", terminal),
              patch("sys.stdout", new_callable=io.StringIO) as launch,
              patch.object(self.chat, "run_next", side_effect=interrupt) as calls,
              self.assertRaises(KeyboardInterrupt)):
            serve(self.chat, launch=False)
        self.assertIn("Save", launch.getvalue())
        self.assertEqual(calls.call_count, 3)
        self.assertEqual(terminal.getvalue().count("Ctrl+C again"), 2)
        self.assertIn("Save in the browser", terminal.getvalue())
        self.assertNotIn("Private", terminal.getvalue())
        self.assertFalse(self.chat.session.choices())
        self.assertEqual(len(self.provider.requests), 1)

    def test_clean_active_and_redirected_shutdown_skip_warning(self):
        terminal = io.StringIO()
        terminal.isatty = lambda: True

        def interrupt(interactive=True):
            with (patch("sys.stdin.isatty", return_value=interactive), patch("sys.stderr", terminal),
                  patch.object(self.chat, "run_next", side_effect=[KeyboardInterrupt]) as calls,
                  self.assertRaises(KeyboardInterrupt)):
                run_jobs(self.chat)
            calls.assert_called_once()
            self.assertEqual(terminal.getvalue(), "")

        interrupt()
        self.turn("Question", "Reply")
        interrupt(interactive=False)
        self.submit("Still working")
        interrupt()

    def test_manual_sessions_switch_and_confirm(self):
        self.turn("First", "One")
        self.assertTrue(self.request()["dirty"])
        self.action("new", status=409)
        state = self.action("save", name="alpha")
        self.assertFalse(state["dirty"])
        selected = state["selected"]
        self.assertTrue(state["sessions"][0]["kept"])
        self.assertIn("error", self.action("delete", id=selected, confirm="alpha")["result"])
        self.assertEqual(self.action("rename", name="beta")["sessions"][0]["name"], "beta")
        self.turn("Second", "Two")
        self.action("save", name="beta")
        self.assertEqual(self.action("new")["turns"], [])
        self.turn("Different", "Other")
        self.assertIn("error", self.action("save", name="beta")["result"])
        self.action("load", id=selected, status=409)
        before = self.request()["revision"]
        self.action("load", id=selected, discard=True)
        restored = self.request(f"/api/state?after={before}&seen=1")
        self.assertTrue(restored["reset"])
        self.assertEqual([t["answer"] for t in restored["turns"]], ["One", "Two"])
        self.assertEqual(len(self.provider.requests), 3)
        self.action("new")
        self.action("delete", id=selected, status=400)
        self.assertIn("error", self.action("delete", id=selected, confirm="alpha")["result"])
        self.assertEqual(self.action("delete", id=selected, confirm="beta")["sessions"], [])

    def test_automatic_history_keep_and_compaction(self):
        access = replace(self.chat.context, history_days=14)
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        self.turn("First question", "An explanation. " * 120)
        state = self.request()
        self.assertIn("search_history", state["tools"])
        self.assertFalse(state["sessions"][0]["kept"])
        self.assertEqual(state["days"], 14)
        self.provider.steps.append({"text": "Brief summary"})
        smaller = self.action("compact")
        self.assertLess(smaller["used"], state["used"])
        self.assertFalse(smaller["dirty"])
        saved = self.action("save", name="keep-me")
        self.assertEqual(saved["selected"], state["selected"])
        self.assertTrue(saved["sessions"][0]["kept"])
        self.action("new")
        loaded = self.action("load", id=state["selected"])
        self.assertEqual(loaded["turns"][0]["question"], "First question")
        self.assertIn("Brief summary", self.chat.messages[1]["content"])
        self.turn("Next turn", "Second answer")
        self.assertEqual(self.request()["sessions"][0]["turns"], 2)

    def test_busy_session_and_stale_delete(self):
        self.turn("Stored", "Answer")
        item = self.action("save", name="old")["selected"]
        self.action("new")
        self.turn("Unsaved", "Retain")
        other = Session(self.chat.context, [], automatic=False)
        self.addCleanup(other.reset)
        other.load(self.chat.client, "old")
        state = self.action("load", id=item, discard=True)
        self.assertIn("busy", state["result"]["error"])
        self.assertEqual(state["turns"][0]["question"], "Unsaved")
        other.rename("renamed")
        other.reset()
        self.assertIn("error", self.action("delete", id=item, confirm="old")["result"])
        self.assertEqual(self.request()["sessions"][0]["name"], "renamed")

    def test_manual_compact_and_model_discovery(self):
        self.provider.models = [{"id": "other", "capabilities": ["tools"]}]
        self.turn("Explain", "A long answer. " * 100)
        discovered = self.action("models")
        self.assertEqual(discovered["model"], "test")
        self.assertEqual(discovered["result"]["models"][0][:3], ["other", "Unknown", "Yes"])
        self.provider.steps.append({"text": "Short"})
        state = self.action("compact")
        self.assertTrue(state["dirty"])
        self.assertEqual(state["turns"][0]["question"], "Explain")
        item = self.action("save", name="short")["selected"]
        self.action("new")
        restored = self.action("load", id=item)
        self.assertIn("Short", restored["turns"][0]["answer"])

    def test_cli_child_survives_browser_turn_and_compaction_privately(self):
        config = self.provider.write_config(self.root)
        self.file.write_text("Only child sees this marker", encoding="utf-8")
        cmd = [sys.executable, "-B", "-S", "-m", "mundane", "chat", "--agents", "--no-fixed",
               "--config", str(config), "--workspace", str(self.root)]
        self.provider.steps.extend([READ, {"text": "Checked"}, {"text": "team"}])
        result = subprocess.run(cmd, cwd=ROOT, input="/agents use explorer\nReview\n/save\n/exit\n",
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        selected = self.action("refresh")["sessions"][0]["id"]
        loaded = self.action("load", id=selected)
        self.assertNotIn("Only child sees", str(loaded))
        key, = self.chat.session.info.agents
        folder = self.chat.session.root / selected
        checkpoint, = folder.glob("agent-*.json")
        original = checkpoint.read_bytes()
        self.turn("Next question", "Browser answer. " * 200)
        self.provider.steps.append({"text": "Brief summary"})
        self.assertFalse(self.action("compact")["dirty"])
        self.assertNotIn("Only child sees", str(self.provider.requests[-2:]))
        self.assertEqual(checkpoint.read_bytes(), original)
        self.action("new")
        self.provider.steps.append({"text": "Follow-up complete"})
        result = subprocess.run(cmd + ["--resume"], cwd=ROOT, input=f"/agents use {key}\nContinue\n/exit\n",
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        messages = self.provider.requests[-1]["messages"]
        self.assertEqual(messages[1]["content"], "Review")
        self.assertIn("Only child sees", str(messages))
        self.assertNotIn("Next question", str(messages))

    def test_round_trip_through_real_cli(self):
        config = self.provider.write_config(self.root)
        self.turn("From browser", "Browser reply")
        saved = self.action("save", name="shared")
        self.action("new")
        self.provider.steps.append({"text": "Terminal reply"})
        result = subprocess.run([sys.executable, "-B", "-m", "mundane", "chat", "--resume",
                                 "--config", str(config), "--workspace", str(self.root)], cwd=ROOT,
                                input="From terminal\n/save\n", text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.provider.requests[-1]["messages"][-2]["content"], "Browser reply")
        self.action("refresh")
        loaded = self.action("load", id=saved["selected"])
        self.assertEqual([t["answer"] for t in loaded["turns"]], ["Browser reply", "Terminal reply"])
        browser, terminal = loaded["turns"]
        self.assertEqual(browser, saved["turns"][0])
        self.assertLessEqual(browser["receivedAt"], terminal["sentAt"])
        self.assertLessEqual(terminal["sentAt"], terminal["receivedAt"])
        self.assertLessEqual(terminal["receivedAt"], time.time_ns() // 1_000_000)
        self.assertEqual(len(self.provider.requests), 2)

    def test_narrower_access_excludes_session(self):
        self.turn("Private", "Hidden")
        item = self.action("save", name="full-scope")["selected"]
        self.action("new")
        folder = self.root / "limited"
        folder.mkdir()
        narrow = replace(self.chat.context, readable=(folder,))
        self.chat = self.server.chat = Chat(self.chat.client, narrow)
        self.addCleanup(self.chat.session.reset)
        self.assertEqual(self.request()["sessions"], [])
        result = self.action("load", id=item)
        self.assertIn("error", result["result"])
        self.assertNotIn("Hidden", str(result))

    def test_cancel_compaction_and_stale_command(self):
        self.turn("Private", "Long answer. " * 100)
        state = self.request()
        request = dict(action="compact", revision=state["revision"])
        self.request("/api/action", request, status=202)
        active = self.request()["active"]
        self.request("/api/cancel", {"id": active["id"]}, status=202)
        self.chat.run_next()
        self.request("/api/action", request, status=409)
        after = self.request()
        self.assertIn("Stopped", after["result"]["error"])
        self.assertEqual(after["turns"], state["turns"])
        self.assertEqual(after["used"], state["used"])
        self.assertEqual(len(self.provider.requests), 1)

    def test_automatic_save_failure_does_not_drop_answer(self):
        self.chat = self.server.chat = Chat(self.chat.client, replace(self.chat.context, history_days=3))
        self.addCleanup(self.chat.session.reset)
        with patch("mundane.session_store.publish", side_effect=OSError("disk full")):
            self.turn("Can this be saved?", "Keep this reply.")
        state = self.request()
        self.assertIn("disk full", state["result"]["error"])
        self.assertTrue(state["dirty"])
        self.assertEqual(state["turns"][0]["answer"], "Keep this reply.")
        self.action("new", status=409)
        self.assertFalse(self.action("save", name="recovered")["dirty"])

    def test_assets_and_access_controls(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ASSETS:
            asset = self.request(path, Authorization="")
            self.assertTrue(asset)
            self.assertNotIn(self.server.token.encode(), asset)
        for path in ("/index.html", "/frontend.js", "/../stock.py", "/%2e%2e/stock.py", "/config.toml", "/api/approval"):
            self.request(path, status=404)
        self.request(status=403, Authorization="")
        self.request(status=403, Host="invalid.example")
        self.request(status=403, Origin="https://invalid.example")
        self.request("/api/chat", {}, status=403, Origin="null")
        self.request("/api/chat", {}, status=403, Authorization="Bearer stale")
        self.assertFalse(self.provider.requests)

    def test_reject_invalid_input(self):
        for body in (b"{", b"null", {"question": " ", "revision": 0},
                     {"question": "test", "revision": False}, {"question": "\ud800", "revision": 0}):
            self.request("/api/chat", body, status=400)
        self.request("/api/chat", b"x" * (MAX_BODY + 1), status=413)
        self.request("/api/chat", {}, status=415, **{"Content-Type": "text/plain"})
        self.request("/api/cancel", {"id": True}, status=400)
        self.action("new", discard="yes", status=400)
        self.action("load", id="example", name="extra", status=400)
        self.action("refresh", discard=True, status=400)
        self.request("/api/state?seen=-1", status=400)
        self.request("/api/state?seen=0&seen=1", status=400)
        self.request("/api/chat", dict(question="Hi", revision=0, action="new"), status=400)
        self.assertIsNone(self.request()["active"])

    def test_follow_up_refresh_and_duplicate_submission(self):
        self.provider.steps.extend([READ, {"text": "Exact match."}, {"text": "Second answer"}])
        self.submit("Read\nstock.py")
        self.submit(status=409)
        self.assertEqual(self.request()["active"]["question"], "Read\nstock.py")
        self.chat.run_next()
        first = self.request()
        self.assertEqual(first, self.request())
        self.assertEqual(first["turns"][0]["answer"], "Exact match.")
        self.assertIn("read_file", [e["tool"] for e in first["activity"]["events"]])
        self.assertNotIn("return available", json.dumps(first))
        self.assertIn("return available", self.provider.requests[1]["messages"][-1]["content"])
        self.request("/api/state?after=" + str(first["revision"]), status=204)
        self.request("/api/chat", {"question": "Read\nstock.py", "revision": 0}, status=409)
        self.submit("Next")
        self.chat.run_next()
        self.assertEqual(len(self.provider.requests), 3)
        self.assertEqual(self.provider.requests[-1]["messages"][-2]["content"], "Exact match.")
        self.assertEqual(len(self.request("/api/state?seen=1")["turns"]), 1)
        self.assertGreater(self.request()["used"], first["used"])

    def test_disabled_never_exposes_or_executes_writes(self):
        self.provider.steps.extend([EDIT, {"text": "No edits"}])
        self.submit()
        self.chat.run_next()
        state = self.request()
        self.assertFalse(set(state["tools"]) & {"edit_file", "write_file", "search_history"})
        sent = self.provider.requests[0]
        self.assertEqual([t["function"]["name"] for t in sent["tools"]], state["tools"])
        self.assertIn("Tool unavailable", self.provider.requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.file.read_text(encoding="utf-8"), STOCK)
        self.assertFalse((self.root / ".mundane-llm-tools").exists())

    def test_cancel_before_chat_dispatch(self):
        self.submit("Never sent")
        active = self.request()["active"]
        self.request("/api/cancel", {"id": active["id"]}, status=202)
        with patch("mundane.browser.chat.chat_turn", side_effect=AssertionError):
            self.chat.run_next()
        state = self.request()
        self.assertIsNone(state["active"])
        self.assertIn("Stopped", state["turns"][-1]["error"])
        self.assert_activity_times(active, state, "activity")
        self.assertEqual(state["activity"]["error"], state["turns"][-1]["error"])
        self.turn("Next", "OK")
        self.assertNotIn("Never sent", str(self.provider.requests))

    def test_cancel_inflight_and_resume(self):
        self.provider.steps.extend([{"text": "Kept"}, dict(READ, delay=4), {"text": "Done"}])
        self.submit("First")
        self.chat.run_next()
        used = self.request()["used"]
        self.submit("Discard")
        self.request("/api/cancel", {"id": 1}, status=409)
        thread = threading.Thread(target=self.chat.run_next)
        thread.start()
        self.addCleanup(thread.join)
        deadline = time.monotonic() + 3
        while len(self.provider.requests) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.provider.requests), 2)
        self.assertTrue(self.request()["active"]["events"])
        self.request("/api/cancel", {"id": 2}, status=202)
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.request()["used"], used)
        self.assertIn("Stopped", self.request()["turns"][-1]["error"])
        self.submit("After")
        self.chat.run_next()
        self.assertNotIn("Discard", str(self.provider.requests[-1]))
        self.assertEqual(self.request()["turns"][-1]["answer"], "Done")

    def test_failed_turn_and_redaction(self):
        self.chat.client.diagnostics.secrets.append("dummy-secret")
        self.provider.steps.extend([{"status": 403}, {"text": "dummy-secret"}])
        self.submit("Failed")
        self.chat.run_next()
        self.assertIn("403", self.request()["turns"][0]["error"])
        self.submit("Retry")
        self.chat.run_next()
        self.assertNotIn("Failed", str(self.provider.requests[-1]))
        self.assertNotIn("dummy-secret", str(self.request()))

    def test_config_and_no_open(self):
        config = self.provider.write_config(self.root, access='writable_dirs=["."]\nwrite_approval="never"')
        with patch("mundane.browser.__main__.serve") as serve:
            self.assertEqual(main(["--config", str(config), "--workspace", str(self.root),
                                   "--model", "custom", "--no-open"]), 0)
        chat, = serve.call_args.args
        self.assertEqual(chat.info["model"], "custom")
        self.assertIn("write_file", chat.tools)
        self.assertEqual(chat.info["policy"], "never")
        self.assertFalse(serve.call_args.kwargs["launch"])


# Check both sides of the approval flow. The HTTP response tells us what the tab saw, and
# reading the temporary files tells us what the tool actually did.
class ApprovalTests(BrowserCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def configure(self, **options):
        access = replace(self.chat.context, **({"write_approval": "always"} | options))
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)
        self.chat.disconnect_timeout = 4

    def decision(self, change, approved, status=202, **extra):
        body = dict(turn=change["turn"], id=change["id"], approved=approved, **extra)
        self.request("/api/approval", body, status=status)

    def run_edit(self, step, respond=None, final=None):
        self.provider.steps.extend([step, final or {"echo": True}])
        self.submit("Change this")

        state = self.respond([lambda state, ids: respond(state["approval"])] if respond else [])
        self.assertIsNone(state["approval"])
        return state["turns"][-1]

    def test_reject_then_accept_and_read_disk(self):
        self.assertIn("available > requested", self.run_edit(READ)["answer"])
        first = []

        def reject(change):
            first.append(change)
            self.assertEqual(change, self.request()["approval"])
            self.assertEqual(change["path"], "stock.py")
            self.assertEqual((change["added"], change["removed"]), (1, 1))
            self.assertIn("-    return available > requested", change["diff"])
            self.assertIn("+    return available >= requested", change["diff"])
            self.assertEqual(self.file.read_text(), STOCK)
            self.decision(change, "yes", status=400)
            self.decision(change, True, status=400, content="other bytes")
            self.decision(dict(change, turn=99), True, status=409)
            self.decision(change, False)
            self.decision(change, True, status=409)

        declined = self.run_edit(EDIT, reject)
        self.assertIn("declined", declined["answer"])
        self.assertEqual(self.file.read_text(), STOCK)

        def accept(change):
            self.decision(first[0], True, status=409)
            self.assertNotEqual(change["id"], first[0]["id"])
            self.decision(change, True)

        saved = self.run_edit(EDIT, accept)
        self.assertIn("Saved stock.py", saved["answer"])
        self.assertIn("saved", [e.get("write") for e in saved["writes"]])
        self.assertNotIn(first[0]["id"], str(self.request()))
        self.assertEqual(self.file.read_text(), STOCK.replace(" > ", " >= "))
        self.assertIn("available >= requested", self.run_edit(READ)["answer"])

    def test_editing_one_of_two_identical_lines_keeps_preview_local(self):
        lines = [f"# line {i}\n" for i in range(6000)]
        lines[1] = lines[-2] = "    return 0\n"
        lines[1234] = "# sample-credential\n"
        before = "".join(lines)
        after = before.replace("return 0", "return 42", 1)
        change = proposal(1, "stock.py", before, after, ["sample-credential"])
        self.assertEqual((change["added"], change["removed"]), (1, 1))
        self.assertIn("+    return 42", change["diff"])

    def test_batch_has_one_preview_decision_and_receipt(self):
        middle = b"# unchanged\r\n" * 6000
        original = b"low = 1\r\n" + middle + b"high = 9\r\n"
        self.file.write_bytes(original)
        step = {"call": "edit_file", "args": {"path": "stock.py", "edits": [
            {"old_text": "high = 9", "new_text": "high = 12"},
            {"old_text": "low = 1", "new_text": "low = 2"},
        ]}}

        def decide(change):
            self.assertEqual(self.file.read_bytes(), original)
            self.assertEqual((change["added"], change["removed"]), (2, 2))
            for line in ("-low = 1", "+low = 2", "-high = 9", "+high = 12"):
                self.assertIn(line, change["diff"])
            self.decision(change, approve)

        for approve, receipt in ((False, "rejected"), (True, "saved")):
            turn = self.run_edit(step, decide)
            self.assertEqual([e["write"] for e in turn["writes"]], [receipt])
            expected = b"low = 2\r\n" + middle + b"high = 12\r\n" if approve else original
            self.assertEqual(self.file.read_bytes(), expected)

    def test_conflict_in_later_edit_skips_approval_and_preserves_file(self):
        step = {"call": "edit_file", "args": {"path": "stock.py", "edits": [
            {"old_text": "available > requested", "new_text": "available >= requested"},
            {"old_text": "missing block", "new_text": "changed"},
        ]}}
        turn = self.run_edit(step)
        self.assertIn("Edit 2", turn["answer"])
        self.assertEqual(self.file.read_text(), STOCK)

    def test_two_proposals_in_one_turn_require_separate_decisions(self):
        create = {"call": "write_file", "args": {"path": "new.txt", "content": "ok"}}
        self.provider.steps.extend([EDIT, create, {"text": "Done"}])
        self.submit()

        first = {}
        waiting = []

        def decline(state, ids):
            waiting.append(state["approval"]["waitingAt"])
            first.update(ids)
            self.decision(ids, False)

        def accept(state, ids):
            waiting.append(state["approval"]["waitingAt"])
            self.assertEqual(first["turn"], ids["turn"])
            self.decision(first, True, status=409)
            self.decision(ids, True)

        state = self.respond([decline, accept])
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual((self.root / "new.txt").read_text(), "ok")
        writes = state["turns"][0]["writes"]
        self.assertEqual([e["write"] for e in writes], ["rejected", "saved"])
        self.assertTrue(all(type(stamp) is int for stamp in waiting))
        self.assertLessEqual(state["result"]["startedAt"], waiting[0])
        self.assertLessEqual(waiting[0], writes[0]["at"])
        self.assertLessEqual(writes[0]["at"], waiting[1])
        self.assertLessEqual(waiting[1], writes[1]["at"])

    def test_create_empty_and_replace_with_controls(self):
        path = self.root / "notes.txt"
        step = {"call": "write_file", "args": {"path": path.name, "content": ""}}

        def create(change):
            self.assertTrue(change["create"])
            self.assertEqual(change["diff"], "")
            self.assertFalse(path.exists())
            self.decision(change, True)

        self.run_edit(step, create)
        self.assertEqual(path.read_bytes(), b"")
        step["args"].update(overwrite=True, content="a\tb\\t\n<test>\r\nend")

        def overwrite(change):
            self.assertFalse(change["create"])
            self.assertIn(r"+a\tb\\t", change["diff"])
            self.assertIn(r"+<test>\r", change["diff"])
            self.assertIn("No newline at end of file", change["diff"])
            self.decision(change, True)

        self.run_edit(step, overwrite)
        self.assertEqual(path.read_bytes(), step["args"]["content"].encode())

    def test_stale_proposal_does_not_authorize_replacement(self):
        def race(change):
            self.file.write_text("Manual changes")
            self.decision(change, True)

        turn = self.run_edit(EDIT, race)
        self.assertIn("Stale proposal", turn["answer"])
        self.assertIn("failed", [e.get("write") for e in turn["writes"]])
        self.assertEqual(self.file.read_text(), "Manual changes")

    def test_create_race_preserves_existing_file(self):
        path = self.root / "new.txt"
        def race(change):
            path.write_text("Created elsewhere")
            self.decision(change, True)

        step = {"call": "write_file", "args": {"path": path.name, "content": "overwrite"}}
        turn = self.run_edit(step, race)
        self.assertIn("failed", [e.get("write") for e in turn["writes"]])
        self.assertEqual(path.read_text(), "Created elsewhere")

    def test_write_failure_warns_even_if_model_answers_successfully(self):
        original = Path.open

        def fail_write(path, mode="r", *args, **kwargs):
            if path == self.file and mode == "w":
                stream = unittest.mock.MagicMock()
                stream.__enter__.return_value.write.side_effect = OSError("No space")
                return stream
            return original(path, mode, *args, **kwargs)

        with patch.object(Path, "open", fail_write):
            turn = self.run_edit(EDIT, lambda change: self.decision(change, True), {"text": "All done"})
        warning, = [e for e in turn["writes"] if e.get("write") == "failed"]
        self.assertIn("partial changes", warning["text"])
        self.assertIn("partial changes", self.provider.requests[-1]["messages"][-1]["content"])

    def test_cancel_pending_rejects_late_decision(self):
        def stop(change):
            self.request("/api/cancel", {"id": change["turn"]}, status=202)
            self.decision(change, True, status=409)

        self.assertIn("Stopped", self.run_edit(EDIT, stop)["error"])
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual(len(self.provider.requests), 1)

    def test_abandoned_tab_cancels_without_writing(self):
        self.chat.disconnect_timeout = 0.05
        turn = self.run_edit(EDIT)
        self.assertIn("Stopped", turn["error"])
        self.assertIn("expired", [e.get("write") for e in turn["writes"]])
        selected = self.action("save", name="expired")["selected"]
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertEqual([row["write"] for row in restored["turns"][-1]["writes"]], ["expired"])
        self.assertEqual(self.file.read_text(), STOCK)
        self.assertEqual(len(self.provider.requests), 1)

    def test_save_report_survives_failure_and_keeps_crlf(self):
        self.file.write_bytes(STOCK.replace("\n", "\r\n").encode())

        def accept(change):
            self.assertTrue(change["crlf"])
            self.decision(change, True)

        turn = self.run_edit(EDIT, accept, {"status": 401})
        self.assertIn("401", turn["error"])
        self.assertIn("saved", [e.get("write") for e in turn["writes"]])
        self.assertIn(b">= requested\r\n", self.file.read_bytes())

    def test_stop_during_write_preserves_file_and_save_report(self):
        original = Path.open

        def interrupt(path, mode="r", *args, **kwargs):
            stream = original(path, mode, *args, **kwargs)
            if path == self.file and mode == "w":
                self.request("/api/cancel", {"id": self.chat.sequence}, status=202)
            return stream

        with patch.object(Path, "open", interrupt):
            turn = self.run_edit(EDIT, lambda change: self.decision(change, True))
        self.assertIn("Stopped", turn["error"])
        self.assertIn("saved", [e.get("write") for e in turn["writes"]])
        self.assertEqual(self.file.read_text(), STOCK.replace(" > ", " >= "))
        self.assertEqual(len(self.provider.requests), 1)
        selected = self.action("save", name="stopped")["selected"]
        self.action("new")
        restored = self.action("load", id=selected)
        self.assertIn("Stopped", restored["turns"][0]["error"])
        self.assertEqual(restored["turns"][0]["writes"][0]["write"], "saved")
        self.assertEqual(len(self.provider.requests), 1)

    def test_policy_and_grants(self):
        self.configure(writable=())
        self.assertNotIn("edit_file", self.chat.tools)
        self.assertEqual(self.request()["policy"], "disabled")
        folder = self.root / "allowed"
        folder.mkdir()
        self.configure(writable=(folder,))
        self.assertIn("denied", self.run_edit(EDIT)["answer"])
        self.assertEqual(self.file.read_text(), STOCK)
        self.configure(writable=(self.root,), write_approval="never")
        self.assertEqual(self.request()["policy"], "never")
        self.assertIn("Saved stock.py", self.run_edit(EDIT)["answer"])
        self.assertIn(">= requested", self.file.read_text())

    def test_configured_secret_cannot_leak_through_diff(self):
        self.chat.session.credentials.append("secret-value")
        self.file.write_text("# secret-value\n" + STOCK)
        turn = self.run_edit(EDIT)
        self.assertIn("Cannot preview", turn["answer"])
        self.assertNotIn("secret-value", str(self.request()))
        self.assertEqual(self.file.read_text(), "# secret-value\n" + STOCK)


class IsolationTests(unittest.TestCase):
    def test_cli_without_browser_package(self):
        root = self.enterContext(scratch_workspace())
        shutil.copytree(ROOT / "mundane", root / "mundane",
                        ignore=shutil.ignore_patterns("browser", "__pycache__"))
        self.assertFalse((root / "mundane/browser").exists())
        self.assertFalse(any("browser" in name for name in MODULES))
        with running_provider([{"text": "CLI works"}]) as provider:
            config = provider.write_config(root)
            result = subprocess.run([sys.executable, "-B", "-m", "mundane", "chat", "--config", str(config)],
                                    input="Hello\n", text=True, capture_output=True, cwd=root, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "CLI works")
