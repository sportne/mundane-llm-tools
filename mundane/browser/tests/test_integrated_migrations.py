"""Exercise chat and migration through one server and one approval queue."""

import io
import json
import os
import sys
import tomllib
import zipfile
from concurrent.futures import Future
from contextlib import redirect_stderr
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat, Client, READ
from port_case import command
from mundane.browser import demo
from mundane.browser.__main__ import main
from mundane.browser.server import access_summary
from mundane.config import WorkerSettings
from mundane.merge.host import CheckNotStarted
from mundane.port import store
from mundane.port.host import LocalHost, connect
from mundane.worker_transport import Disconnected, LAUNCHER
from mundane.workspace import WorkspaceError


class IntegratedMigrationTests(BrowserCase):
    def test_launch_summary_separates_read_only_file_tools_from_merge_and_port(self):
        check = command(["example"], permission="allow")
        access = replace(self.chat.context, commands={"merge": {"suite": check}})
        host = LocalHost(access, {"build": command(["build"])})
        chat = Chat(self.chat.client, access, enabled={"merge"}, migrations=(host,))
        self.addCleanup(chat.session.reset)
        summary = access_summary(chat)
        self.assertIn("File tools are read-only", summary)
        self.assertIn("Merge · suite · allow", summary)
        self.assertIn("outside file grants", summary)
        self.assertIn("Port · build · ask", summary)

    def test_browser_rejects_removed_migration_flags(self):
        for flag in ("--port", "--with-port"):
            with self.subTest(flag=flag), redirect_stderr(io.StringIO()) as errors:
                with patch("mundane.browser.__main__.serve"), self.assertRaises(SystemExit) as stopped:
                    main([flag])
                self.assertEqual(stopped.exception.code, 2)
                self.assertIn(f"unrecognized arguments: {flag}", errors.getvalue())

    def test_migration_enabled_browser_requires_chat_model(self):
        config = self.root / "config.toml"
        config.write_text("[browser]\nport=true\n", encoding="utf-8")
        with patch("mundane.browser.__main__.serve") as serve, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main(["--config", str(config), "--workspace", str(self.root)]), 1)
        serve.assert_not_called()
        self.assertIn("model.base_url", errors.getvalue())

    def test_workflow_settings_and_workspace_grants(self):
        for directory in ("legacy", "target", "private"):
            (self.root / directory).mkdir()
        config = self.root / "config.toml"
        config.write_text(f'[model]\nname="test"\nbase_url="{self.provider.url}"\n'
                          '[access]\nreadable_dirs=["legacy","target"]\nwritable_dirs=["target"]\n'
                          '[port]\nbaseline=["unit"]\n[commands.unit]\nargv=["example"]\n'
                          'description="Check the build."\nport="ask"\nmerge="allow"\n', encoding="utf-8")
        args = ["--config", str(config), "--workspace", str(self.root), "--no-open"]

        def launch():
            with patch("mundane.browser.__main__.serve") as serve, patch("tomllib.load", wraps=tomllib.load) as read:
                self.assertEqual(main(args), 0)
                read.assert_called_once()
            self.chat = self.server.chat = serve.call_args.args[0]
            self.addCleanup(self.chat.session.reset)
            return self.request()

        chat = launch()
        self.assertFalse(chat["withPort"])
        self.assertFalse(chat["withMerge"])
        self.assertNotIn("mergeCommands", chat)
        self.assertNotIn("commands", chat)
        self.assertNotIn("unit", chat["availableTools"])
        self.action("port", task="list", status=400)
        with config.open("a", encoding="utf-8") as stream:
            stream.write("[browser]\nmerge=true\nport=true\n")
        state = launch()
        self.assertTrue(state["withPort"])
        self.assertTrue(state["withMerge"])
        self.assertFalse(state["withReview"])
        self.assertNotIn("unit", state["availableTools"])
        self.assertEqual(state["commands"], {"unit": {"permission": "ask", "writes": False}})
        self.assertEqual(state["baseline"], ["unit"])
        self.assertEqual(state["mergeCommands"], {"unit": "allow"})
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

    def test_combined_launch_checks_credentials_and_endpoints_before_workers(self):
        config = self.root / "config.toml"
        settings = ('[browser]\nport=true\n[worker]\ntype="ssh"\nhost="example"\nworkspace="/project"\n'
                    '[model]\nname="test"\nbase_url="https://example.invalid"\n')
        for extra, message in [
            ('api_key_env="BROWSER_KEY"\n', "Missing reasoning model key"),
            ('[port.review_model]\nname="check"\nbase_url="https://example.invalid"\napi_key_env="BROWSER_KEY"\n',
             "Missing review model key"),
            ('[services.jira]\nbase_url="http://example.invalid"\ntoken_env="BROWSER_TOKEN"\n', "HTTPS"),
        ]:
            with (self.subTest(extra=extra), patch.dict(os.environ, BROWSER_KEY="", BROWSER_TOKEN="token"),
                  patch("mundane.remote_worker.open_channel", side_effect=AssertionError("worker opened")),
                  redirect_stderr(io.StringIO()) as errors):
                config.write_text(settings + extra, encoding="utf-8")
                self.assertEqual(main(["--worker", "--config", str(config), "--no-open"]), 1)
                self.assertIn(message, errors.getvalue())

    def test_worker_startup_only_includes_enabled_workflows(self):
        worker = f'[worker]\ntype="ssh"\nhost="fixture"\nworkspace={json.dumps(str(self.root), ensure_ascii=False)}\n'
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        for merge, port in ((False, False), (True, False), (False, True), (True, True)):
            switches = ("merge=true\n" if merge else "") + ("port=true\n" if port else "")
            config = self.provider.write_config(self.root, access=worker + "[browser]\n" + switches)
            with (self.subTest(merge=merge, port=port), redirect_stderr(io.StringIO()) as errors,
                  patch("mundane.remote_worker.ssh_command", return_value=command) as start,
                  patch("mundane.browser.__main__.serve") as serve):
                self.assertEqual(main(["--config", str(config), "--worker"]), 0, errors.getvalue())
                chat = serve.call_args.args[0]
                self.assertEqual(start.call_count, 2 if port else 1)
                self.assertEqual(chat.remote.request.get("merge_commands"), {} if merge else None)
                with zipfile.ZipFile(io.BytesIO(chat.remote.payload)) as archive:
                    self.assertEqual("mundane/merge/host.py" in archive.namelist(), merge)
                self.assertIsNone(chat.remote.channel)
                if port:
                    self.assertIsNone(chat.host.channel)

    def test_integrated_migration_ignores_chat_agent_settings(self):
        config = self.provider.write_config(self.root, access="[browser]\nport=true\n")
        args = ["--config", str(config), "--workspace", str(self.root)]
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
                         dict(write_approval="never"), dict(worker_identity="other")):
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                self.chat.configure_migrations(LocalHost(replace(access, **mismatch), {}))
        self.action("port", task="list", status=400)

    def test_review_credentials_are_masked_in_the_first_chat_listing(self):
        secret = "test-review-secret"
        self.turn("Original chat", "Saved")
        selected = self.action("save", name=secret)["selected"]
        self.action("new")
        host = LocalHost(replace(self.chat.context, credentials=("REVIEW_TOKEN",)), {})
        for enabled in (False, True):
            access = replace(host.access, agents=replace(host.access.agents, enabled=enabled,
                                                         allowed_models=("other", secret)))
            client = Client(replace(self.chat.client.model, name=secret))
            with patch.dict(os.environ, REVIEW_TOKEN=secret):
                self.chat = self.server.chat = Chat(client, access, migrations=(host,))
            self.addCleanup(self.chat.session.reset)
            state = self.request()
            self.assertEqual(state["sessions"][0]["id"], selected)
            self.assertEqual(state["agents"]["models"], ["other"])
            self.assertNotIn(secret, str(state))

    def command_worker(self):
        return WorkerSettings("command:test", "python", str(self.root),
                              dict(readable_dirs=["."], writable_dirs=["."]),
                              self.root.parent / "config.toml", 0, host_workspace=self.root,
                              command=(sys.executable, "-I", "-u", "-c", "import sys; exec(sys.argv[-1])"))

    def test_worker_labels_use_configured_credentials(self):
        settings = replace(self.command_worker(), credentials=("TEST_LABEL",))
        secret = self.root.name
        with patch.dict(os.environ, TEST_LABEL=secret):
            host = self.enterContext(connect(settings, model=self.chat.client.model))
            for migrations in (None, (host,)):
                chat = Chat(self.chat.client, settings, migrations=migrations)
                self.addCleanup(chat.remote.close)
                self.addCleanup(chat.session.reset)
                state = chat.snapshot()
                for key in ("workerSource", "workspace", "name"):
                    self.assertNotIn(secret, state[key])

    def migrate(self, task, answers):
        data = dict(action="port", task=task, name="Inventory", revision=self.request()["revision"])
        self.request("/api/action", data, status=202)
        return self.respond(answers)

    def test_pausing_at_second_command_keeps_previous_policy_and_grants(self):
        for folder in ("legacy", "target"):
            (self.root / folder).mkdir()
        client = demo.DemoClient(self.chat.client.model)
        self.enterContext(patch.object(demo, "pause"))
        access = replace(self.chat.context, write_approval="always")
        commands = {name: command([sys.executable, "-c", "pass"]) for name in ("first", "second")}
        host = LocalHost(access, commands, baseline=["first", "second"])
        self.chat = self.server.chat = Chat(client, access, migrations=(host,))
        self.addCleanup(self.chat.session.reset)
        self.action("port", task="create", name="Inventory", source="legacy", target="target")
        self.migrate("resume", ["Port stock", "none", "approve", "guided", "file", None])
        paused = self.migrate("reapprove", ["unattended", "destination", "yes", "yes", None])
        self.assertEqual(paused["portResult"]["pausedTask"], "reapprove")
        with store.resume(host, "Inventory") as record:
            self.assertEqual(record.state["mode"], "guided")
            self.assertEqual(record.state["write_policy"], "file")
            self.assertFalse(record.state.get("command_approvals"))
        self.assertEqual(paused["migration"]["commandPolicy"], {"first": "ask", "second": "ask"})

    def pause_reapproval(self):
        for folder in ("legacy", "target"):
            (self.root / folder).mkdir()
        settings = self.command_worker()
        client = demo.DemoClient(self.chat.client.model)
        self.enterContext(patch.object(demo, "pause"))
        commands = {"test": command([sys.executable, "-c", "pass"])}
        settings = replace(settings, commands={"port": commands})
        host = self.enterContext(connect(settings, baseline=["test"], model=client.model))
        self.chat = self.server.chat = Chat(client, settings, migrations=(host,))
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        self.action("port", task="create", name="Inventory", source="legacy", target="target")

        # Pause at command approval before the new per-file policy is committed.
        self.migrate("resume", ["Port stock", "none", "approve", "guided", "destination", "yes", None])
        paused = self.migrate("reapprove", ["unattended", "file", None])
        self.assertEqual(paused["migration"]["policy"], "destination")
        self.assertEqual(paused["portResult"]["pausedTask"], "reapprove")
        return host, paused["portResult"]["pausedTask"]

    def finish_reapproval(self, result):
        target = self.root / "target/stock.js"
        self.assertEqual(result["pausedTask"], "reapprove")
        preview = self.migrate(result["pausedTask"], ["automatic", "file", "no", None])
        self.assertEqual(preview["migration"]["policy"], "file")
        self.assertIn("file approval for target/stock.js", preview["portResult"]["message"])
        self.assertFalse(target.exists())
        finished = self.migrate("resume", [True])
        self.assertEqual(finished["migration"]["final"], "complete")
        self.assertTrue(target.exists())

    def test_paused_reapproval_survives_failed_worker_reconnect(self):
        host, task = self.pause_reapproval()
        host.close()
        with patch.object(host, "reconnect", side_effect=Disconnected("Reconnect failed.")):
            result = self.action("port", task=task, name="Inventory")["portResult"]
        self.assertIn("Reconnect failed.", result["error"])
        self.finish_reapproval(result)

    def test_paused_reapproval_survives_busy_checkpoint(self):
        host, task = self.pause_reapproval()
        with store.resume(host, "Inventory", refresh=False):
            result = self.action("port", task=task, name="Inventory")["portResult"]
        self.assertIn("Migration is busy", result["error"])
        self.finish_reapproval(result)

    def test_paused_reapproval_survives_uncertain_chat_save(self):
        self.pause_reapproval()
        channel = self.chat.remote.channel
        exchange = channel.exchange

        def lose_reply(request):
            result = exchange(request)
            if request.get("approved"):
                raise Disconnected("Lost save reply.")
            return result

        with patch.object(channel, "exchange", side_effect=lose_reply):
            self.submit("Fix stock")
            state = self.respond([True])
        self.assertEqual(state["uncertain"], "stock.py")
        self.assertNotIn("error", self.action("port", task="list")["portResult"])
        for task in (state["portResult"]["pausedTask"], "resume"):
            result = self.action("port", task=task, name="Inventory")["portResult"]
            self.assertIn("read_file", result["error"])
            self.assertIn("stock.py", result["error"])
            self.assertEqual(result["pausedTask"], "reapprove")
        self.submit("Show stock.py")
        self.chat.run_next()
        self.assertIsNone(self.request()["uncertain"])
        refreshed = self.action("port", task="list")["portResult"]
        self.finish_reapproval(refreshed)

    def test_interrupted_migration_blocks_competing_chat_and_merge_writes(self):
        settings = self.command_worker()
        settings.access["write_approval"] = "never"
        client = self.chat.client
        host = self.enterContext(connect(settings, model=client.model))
        self.chat = self.server.chat = Chat(client, settings, enabled={"merge"}, migrations=(host,))
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
        channel = host.channel
        pending = Future()

        def interrupt(request):
            channel.interrupted = pending
            channel.close_input()
            raise Disconnected("Interrupted during save.")

        original = self.file.read_bytes()
        with patch.object(channel, "exchange", interrupt), self.assertRaises(Disconnected):
            host.apply("stock.py", "old", "late")
        try:
            self.assertNotIn("error", self.action("port", task="list")["portResult"])
            self.assertIn("still be writing", self.action("port", task="resume", name="Inventory")["portResult"]["error"])
            self.provider.steps.append(dict(call="write_file", args=dict(path="stock.py", content="new", overwrite=True)))
            self.submit()
            self.chat.run_next()
            self.assertIn("still be writing", self.request()["turns"][-1]["error"])
            self.assertEqual(self.file.read_bytes(), original)
            files = self.chat.merge_files
            self.assertIn("available", files.read("stock.py"))
            with self.assertRaisesRegex(WorkspaceError, "still be writing"):
                files.read("stock.py", writing=True)
            with self.assertRaisesRegex(CheckNotStarted, "still be writing"):
                files.directory(".")
        finally:
            pending.set_result({"result": None})
        self.assertIn("available", files.read("stock.py", writing=True))

    def test_reconnecting_migration_worker_does_not_interrupt_remote_chat(self):
        settings = WorkerSettings("sample", "python3", str(self.root), {"readable_dirs": ["."]},
                               self.root / "config.toml", 0)
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=command))
        host = self.enterContext(connect(settings, model=self.chat.client.model))
        self.chat = self.server.chat = Chat(self.chat.client, settings, migrations=(host,))
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)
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

        def pause(state, ids):
            self.assertIn("target/stock.js", state["approval"]["path"])
            old_approval.update(ids)
            self.submit("Busy", status=409)
            self.request("/api/reply", dict(ids, answer="yes"), status=409)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        paused = self.migrate("resume", ["extend", "approve", "automatic", "file", pause])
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
        finished = self.migrate("resume", [True, True])
        self.assertEqual(finished["migration"]["final"], "complete")
        self.assertTrue((project / "target/stock.js").exists())
        self.assertEqual(finished["turns"], chatted["turns"])
        self.assertEqual(finished["activity"], chatted["activity"])
        self.action("new")
        loaded = self.action("load", id=saved["selected"])
        self.assertEqual([t["question"] for t in loaded["turns"]], ["Show stock.py", "Fix stock"])
        self.assertEqual(loaded["migration"], finished["migration"])
