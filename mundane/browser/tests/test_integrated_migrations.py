"""Exercise chat and migration through one server and one approval queue."""

import io
import os
import sys
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, READ
from mundane.browser import demo
from mundane.browser.__main__ import main
from mundane.config import SSHSettings
from mundane.port.host import LocalHost, connect
from mundane.ssh_transport import LAUNCHER


class IntegratedMigrationTests(BrowserCase):
    def test_launch_modes_and_workspace_grants(self):
        for directory in ("legacy", "target", "private"):
            (self.root / directory).mkdir()
        config = self.root / "config.toml"
        config.write_text(f'[model]\nname="test"\nbase_url="{self.provider.url}"\n'
                          '[access]\nreadable_dirs=["legacy","target"]\nwritable_dirs=["target"]\n'
                          '[port.commands]\ntest=["example"]\n', encoding="utf-8")
        args = ["--config", str(config), "--workspace", str(self.root), "--no-open"]
        with (patch("mundane.browser.__main__.serve"), redirect_stderr(io.StringIO()),
              self.assertRaises(SystemExit)):
            main(args + ["--port", "--with-port"])

        def launch(*flags):
            with patch("mundane.browser.__main__.serve") as serve:
                self.assertEqual(main(args + list(flags)), 0)
            self.chat = self.server.chat = serve.call_args.args[0]
            if self.chat.session:
                self.addCleanup(self.chat.session.reset)
            return self.request()

        self.assertFalse(launch().get("withPort"))
        self.action("port", task="list", status=400)
        self.assertTrue(launch("--port")["port"])
        self.submit(status=400)
        state = launch("--with-port")
        self.assertFalse(state["port"])
        self.assertTrue(state["withPort"])
        self.assertEqual(state["commands"], ["test"])
        self.assertEqual(state["writable"], ["target"])
        denied = self.action("port", task="create", name="denied", source="private", target="target")
        self.assertIn("error", denied["result"])
        self.assertEqual(denied["migrations"], [])
        created = self.action("port", task="create", name="allowed", source="legacy", target="target")
        self.assertEqual(created["migration"]["name"], "allowed")
        self.action("port", task="resume", name="allowed", argv=["untrusted"], status=400)
        self.turn("Still here?", "Yes")
        self.assertEqual(self.request()["migration"], created["migration"])
        self.assertEqual(len(self.provider.requests), 1)

    def test_integrated_migration_ignores_chat_agent_settings(self):
        config = self.provider.write_config(self.root)
        args = ["--config", str(config), "--workspace", str(self.root), "--with-port"]
        with patch("mundane.browser.__main__.serve") as serve:
            self.assertEqual(main([*args, "--agents"]), 0)
            chat, = serve.call_args.args
            self.addCleanup(chat.session.reset)
            self.assertTrue(chat.info["withPort"])
            self.assertTrue(chat.info["agents"]["enabled"])
            with config.open("a", encoding="utf-8") as stream:
                stream.write('[agents]\nenabled=true\nmax_agents=4\nallowed_models=["other"]\n')
            self.assertEqual(main([*args, "--no-agents"]), 0)
            chat, = serve.call_args.args
            self.addCleanup(chat.session.reset)
            self.assertTrue(chat.info["withPort"])
            self.assertFalse(chat.info["agents"]["enabled"])
            self.assertEqual(chat.info["agents"]["max"], 4)

    def test_migration_host_must_match_chat_access(self):
        access = self.chat.context
        for mismatch in (dict(workspace=self.root.parent), dict(readable=()), dict(writable=()),
                         dict(write_approval="never"), dict(ssh_host="other")):
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                self.chat.configure_migrations(LocalHost(replace(access, **mismatch), {}), {})
        self.action("port", task="list", status=400)

    def test_review_credentials_are_masked_in_the_first_chat_listing(self):
        secret = "test-review-secret"
        self.turn("Original chat", "Saved")
        selected = self.action("save", name=secret)["selected"]
        self.action("new")
        host = LocalHost(self.chat.context, {}, credentials=("REVIEW_TOKEN",))
        for enabled in (False, True):
            access = replace(host.access, agents=replace(host.access.agents, enabled=enabled,
                                                         allowed_models=("other", secret)))
            client = Client(replace(self.chat.client.model, name=secret))
            with patch.dict(os.environ, REVIEW_TOKEN=secret):
                self.chat = self.server.chat = Chat(client, access, migrations=(host, {}))
            self.addCleanup(self.chat.session.reset)
            state = self.request()
            self.assertEqual(state["sessions"][0]["id"], selected)
            self.assertEqual(state["agents"]["models"], ["other"])
            self.assertNotIn(secret, str(state))

    def test_reconnecting_migration_worker_does_not_interrupt_remote_chat(self):
        settings = SSHSettings("sample", "python3", str(self.root), {"readable_dirs": ["."]},
                               self.root / "config.toml", 0)
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        self.enterContext(patch("mundane.ssh.ssh_command", return_value=command))
        self.chat = self.server.chat = Chat(self.chat.client, settings)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        host = self.enterContext(connect(settings, {}, model=self.chat.client.model))
        self.chat.configure_migrations(host, {})
        host.close()
        self.assertEqual(self.request()["portConnection"], "Disconnected")
        self.provider.steps.extend([READ, {"echo": True}])
        self.submit("Show stock.py")
        self.chat.run_next()
        state = self.request()
        self.assertEqual(state["connection"], "Connected")
        self.assertIn("available > requested", state["turns"][-1]["answer"])
        self.assertEqual(state["portConnection"], "Disconnected")
        refreshed = self.action("port", task="list")
        self.assertEqual(refreshed["portConnection"], "Connected")
        self.assertEqual(refreshed["turns"], state["turns"])

    def test_default_demo_pause_chat_and_resume_without_crossing_approvals(self):
        def exercise(chat, *, launch, parallel):
            self.assertFalse(parallel)
            self.chat = self.server.chat = chat
            try:
                self.exercise_demo()
            finally:
                chat.session.reset()

        with (patch.object(sys, "argv", ["demo", "--no-open"]), patch.object(sys, "path", sys.path.copy()),
              patch.object(demo, "serve", exercise), patch.object(demo, "pause"),
              patch.object(demo, "repository", return_value=False)):
            demo.main()

    def exercise_demo(self):
        state = self.request()
        self.assertTrue(state["withPort"])
        self.assertEqual(state["migration"]["name"], "Inventory")
        project = self.chat.context.workspace
        self.submit("Show stock.py")
        self.chat.run_next()
        saved = self.action("save", name="my-chat")
        self.assertTrue(self.action("delegation", enabled=True)["delegated"])
        old_approval = {}

        def resume(answers):
            data = dict(action="port", task="resume", name="Inventory", revision=self.request()["revision"])
            self.request("/api/action", data, status=202)
            return self.respond(answers)

        def pause(state, ids):
            self.assertIn("target/stock.js", state["approval"]["path"])
            old_approval.update(ids)
            self.submit("Busy", status=409)
            self.request("/api/reply", dict(ids, answer="yes"), status=409)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        paused = resume(["extend", "approve", "automatic", "file", pause])
        self.assertEqual(paused["portResult"]["pausedTask"], "resume")
        self.assertEqual(paused["turns"], saved["turns"])
        self.assertEqual(paused["selected"], saved["selected"])
        self.assertFalse((project / "target/stock.js").exists())

        def decline(state, ids):
            self.assertEqual(state["approval"]["path"], "stock.py")
            self.action("port", task="list", status=409)
            self.request("/api/approval", dict(old_approval, approved=True), status=409)
            self.request("/api/reply", dict(ids, answer="yes"), status=409)
            self.request("/api/approval", dict(ids, approved=False), status=202)

        self.submit("Fix stock")
        chatted = self.respond([decline])
        self.assertIn("available > requested", (project / "stock.py").read_text(encoding="utf-8"))
        self.assertEqual(chatted["portResult"], paused["portResult"])
        self.assertEqual(chatted["migration"], paused["migration"])
        self.assertEqual(chatted["migrationRevision"], paused["migrationRevision"])
        self.assertEqual(chatted["completed"], 2)
        finished = resume([True, True])
        self.assertEqual(finished["migration"]["final"], "complete")
        self.assertTrue((project / "target/stock.js").exists())
        self.assertEqual(finished["turns"], chatted["turns"])
        self.assertEqual(finished["activity"], chatted["activity"])
        self.action("new")
        loaded = self.action("load", id=saved["selected"])
        self.assertEqual([t["question"] for t in loaded["turns"]], ["Show stock.py", "Fix stock"])
        self.assertEqual(loaded["migration"], finished["migration"])
