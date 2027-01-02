"""Command permission and approval through the browser's loopback API."""

import sys
import time
from dataclasses import replace
from unittest.mock import patch

from test_browser import BrowserCase, Chat
from port_case import command, python
from mundane.config import WorkerSettings


class LocalCommandTests(BrowserCase):
    def setUp(self):
        super().setUp()
        self.log = self.root / "runs"
        argv = python("with open('runs', 'a') as f: f.write('ran')")
        commands = {"run_check": command(argv, permission="allow"), "unit": command(argv),
                    "rewrite": command(argv, writes=True), "hidden": command(argv, permission="deny")}
        access = replace(self.chat.context, commands={"chat": commands})
        self.server.parallel = True
        self.chat = self.server.chat = Chat(self.chat.client, access)
        self.addCleanup(self.chat.session.reset)

    def test_rejected_arguments_do_not_record_an_unrun_command(self):
        self.provider.steps.extend([dict(call="unit", args={"argv": []}), {"status": 401}])
        self.submit()
        self.chat.run_next()
        self.assertFalse(self.log.exists())
        self.assertIn("Unknown tool argument", str(self.request()["turns"]))
        self.assertEqual(self.request()["recentWork"], [])

    def test_saved_command_receipt_does_not_run_it_again(self):
        self.provider.steps.extend([dict(call="run_check", args={}), {"status": 401}])
        self.submit()
        self.chat.run_next()
        selected = self.action("save", name="check")["selected"]
        self.action("new")
        turn, = self.action("load", id=selected)["turns"]
        self.assertEqual(turn["writes"][0]["text"], "run_check")
        self.assertIn("Commands passed: 1", turn["error"])
        self.assertEqual(self.log.read_text(), "ran")
        self.assertEqual(len(self.provider.requests), 2)

    def test_local_commands_are_not_file_editors_or_parallel_readers(self):
        state = self.request()
        self.assertEqual(state["chatCommands"], {"run_check": {"permission": "allow", "writes": False},
                                                 "unit": {"permission": "ask", "writes": False}})
        self.assertNotIn("hidden", str(state["chatCommands"]))
        self.assertIn("write_approval", state["unavailableCommands"]["rewrite"])
        self.assertNotIn("rewrite", state["availableTools"])
        self.assertEqual(state["commandDirectory"], str(self.root))
        self.assertEqual(state["writeTools"], [])
        self.assertFalse(self.server.registry.can_overlap(self.chat, {"action": "chat"}))
        key = self.request("/api/chats", {"action": "open"})["id"]
        other = self.request(**{"X-Mundane-Chat": key})
        self.assertEqual(other["chatCommands"], {})
        self.assertNotIn("run_check", other["availableTools"])
        self.assertNotIn("unit", other["availableTools"])

    def test_allow_runs_once_and_unavailable_or_overridden_calls_never_run(self):
        with patch.object(self.chat, "wait_reply", side_effect=AssertionError("Unexpected approval")):
            for call, args in (("hidden", {}), ("rewrite", {}), ("unit", {"argv": []}), ("run_check", {})):
                self.provider.steps.extend([dict(call=call, args=args), {"text": "Done"}])
                self.submit()
                self.chat.run_next()
            self.assertEqual(self.log.read_text(), "ran")
            receipt, = self.request()["turns"][-1]["writes"]
            self.assertEqual(receipt["write"], "command")
            self.assertIn("run_check · passed", receipt["text"])
            self.assertEqual(self.request()["recentWork"][-1]["name"], "run_check")
            self.action("tool", name="run_check", enabled=False)
            self.provider.steps.extend([dict(call="run_check", args={}), {"text": "Done"}])
            self.submit()
            self.chat.run_next()
            self.assertEqual(self.log.read_text(), "ran")


class BrowserCommandTests(BrowserCase):
    def setUp(self):
        super().setUp()
        self.argv = python("from pathlib import Path; Path('created.txt').touch()")
        definitions = {"run_command": command(self.argv), "slow": command([sys.executable, "-I", "job.py"])}
        settings = WorkerSettings("command:test", "python", str(self.root), {"readable_dirs": []},
                                  self.root.parent / "config.toml", 0, host_workspace=self.root,
                                  command=(sys.executable, "-I", "-u", "-c", "import sys; exec(sys.argv[-1])"),
                                  commands={"chat": definitions})
        self.chat = self.server.chat = Chat(self.chat.client, settings)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)

    def test_command_approval_is_independent_of_edit_grants(self):
        state = self.request()
        self.assertEqual(state["policy"], "disabled")
        self.assertEqual(state["chatCommands"]["run_command"], {"permission": "ask", "writes": False})
        self.assertEqual(state["workerSource"], str(self.root))
        self.assertNotIn("run_command", state["writeTools"])
        path = self.root / "created.txt"
        for allow in (False, True):
            def decide(state, ids):
                preview = state["approval"]
                self.assertEqual(preview["name"], "run_command")
                self.assertEqual(preview["command"], dict(argv=self.argv, timeout_seconds=180,
                                                         output_limit=12000, writes=False))
                self.assertIn(str(self.root.name), preview["destination"])
                self.assertEqual(preview["directory"], str(self.root))
                self.assertFalse(path.exists())
                self.request("/api/approval", dict(ids, approved=allow), status=202)
                self.request("/api/approval", dict(ids, approved=allow), status=409)
            self.provider.steps.extend([dict(call="run_command", args={}), {"text": "Done"}])
            self.submit()
            state = self.respond([decide])
            self.assertEqual(path.exists(), allow)
            self.assertEqual(state["turns"][-1]["writes"][0]["write"], "command" if allow else "rejected")

    def test_command_access_without_file_grants_tracks_tool_selection(self):
        state = self.request()
        self.assertEqual(state["roots"], [])
        self.assertEqual(state["writable"], [])
        self.assertFalse(self.request("/api/chats")["chats"][0]["readonly"])
        self.assertEqual(state["descriptions"]["run_command"], "Run a project check.")
        for enabled in (False, True):
            state = self.action("tool", names=["run_command", "slow"], enabled=enabled)
            self.assertEqual("run_command" in state["tools"], enabled)
            self.assertEqual(self.request("/api/chats")["chats"][0]["readonly"], not enabled)

    def test_masked_command_never_reaches_preview(self):
        self.chat.client.diagnostics.add_secret("created.txt")
        self.provider.steps.extend([dict(call="run_command", args={}), {"echo": True}])
        self.submit()
        self.chat.run_next()
        state = self.request()
        self.assertNotIn("created.txt", str(state))
        self.assertIn("configured credential", state["turns"][-1]["answer"])

    def test_stop_before_approval_has_no_uncertain_receipt(self):
        self.provider.steps.append(dict(call="run_command", args={}))
        self.submit()
        state = self.respond([None])
        self.assertFalse((self.root / "created.txt").exists())
        self.assertEqual(state["turns"][-1]["writes"], [])

    def test_stop_during_timeout_cleanup_retains_command_warning(self):
        channel = self.chat.remote.channel
        timeout = dict(status="timeout", returncode=None, seconds=180, output="", truncated=False)
        self.provider.steps.append(dict(call="run_command", args={}))

        def approve(state, ids):
            self.request("/api/approval", dict(ids, approved=True), status=202)

        with (patch.object(channel, "exchange", return_value={"result": timeout}),
              patch.object(channel, "force_cleanup", side_effect=self.chat.stop.set)):
            self.submit()
            state = self.respond([approve])
        turn = state["turns"][-1]
        self.assertIn("Stopped", turn["error"])
        self.assertEqual([item["write"] for item in turn["writes"]], ["commandFailed"])
        self.assertIn("timeout", turn["writes"][0]["text"])

    def test_stop_after_dispatch_preserves_uncertainty_and_cleanup_warning(self):
        channel = self.chat.remote.channel
        channel.cleanup = (sys.executable, "-I", "-c", "raise SystemExit(1)")
        (self.root / "job.py").write_text(
            "import pathlib, time\npathlib.Path('started').touch()\ntime.sleep(1.5)\n"
            "pathlib.Path('late').touch()\n")

        def approve_then_stop(state, ids):
            self.request("/api/approval", dict(ids, approved=True), status=202)
            deadline = time.monotonic() + 4
            while not (self.root / "started").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        self.provider.steps.append(dict(call="slow", args={}))
        self.submit()
        state = self.respond([approve_then_stop])
        turn = state["turns"][-1]
        self.assertIn("Stopped", turn["error"])
        self.assertCountEqual([item["write"] for item in turn["writes"]], ["commandFailed", "cleanup"])
        self.assertCountEqual([item["outcome"] for item in state["recentWork"]], ["commandUnknown", "cleanup"])
        self.assertIn("Command outcome unknown", str(turn["writes"]))
        warning = f"Worker {channel.run_id} cleanup"
        self.assertIn(warning, str(state["activity"]["events"]))
        self.assertIsNone(self.chat.remote.channel)
        self.turn("Follow up", "OK")
        self.assertIn(warning, str(self.request()["turns"][-2]["writes"]))
        time.sleep(1.6)
        self.assertFalse((self.root / "late").exists())
