"""Command permission and approval through the browser's loopback API."""

import sys
import time
from unittest.mock import patch

from test_browser import BrowserCase, Chat
from mundane.config import WorkerSettings


class BrowserCommandTests(BrowserCase):
    def setUp(self):
        super().setUp()
        settings = WorkerSettings("command:test", "python", str(self.root), {"readable_dirs": []},
                                  self.root.parent / "config.toml", 0, host_workspace=self.root,
                                  command=(sys.executable, "-I", "-u", "-c", "import sys; exec(sys.argv[-1])"),
                                  execution=dict(approval="always", timeout_seconds=10, output_limit=120))
        self.chat = self.server.chat = Chat(self.chat.client, settings)
        self.addCleanup(self.chat.remote.close)
        self.addCleanup(self.chat.session.reset)

    def test_command_approval_is_independent_of_edit_grants(self):
        command = "echo test > created.txt"
        state = self.request()
        self.assertEqual(state["policy"], "disabled")
        self.assertEqual(state["commandPolicy"], "always")
        self.assertEqual(state["workerSource"], str(self.root))
        self.assertNotIn("run_command", state["writeTools"])
        path = self.root / "created.txt"
        for allow in (False, True):
            def decide(state, ids):
                preview = state["approval"]
                self.assertEqual(preview["command"], command)
                self.assertIn(str(self.root.name), preview["destination"])
                self.assertEqual(preview["directory"], ".")
                self.assertFalse(path.exists())
                self.request("/api/approval", dict(ids, approved=allow), status=202)
                self.request("/api/approval", dict(ids, approved=allow), status=409)
            self.provider.steps.extend([dict(call="run_command", args=dict(command=command)), {"text": "Done"}])
            self.submit()
            state = self.respond([decide])
            self.assertEqual(path.exists(), allow)
            self.assertEqual(state["turns"][-1]["writes"][0]["write"], "command" if allow else "rejected")

    def test_command_access_without_file_grants_tracks_tool_selection(self):
        state = self.request()
        self.assertEqual(state["roots"], [])
        self.assertEqual(state["writable"], [])
        self.assertFalse(self.request("/api/chats")["chats"][0]["readonly"])
        description = state["descriptions"]["run_command"]
        self.assertIn("read and change files", description)
        self.assertIn("Output goes to the model", description)
        for enabled in (False, True):
            state = self.action("tool", name="run_command", enabled=enabled)
            self.assertEqual(state["commandPolicy"], "always" if enabled else "disabled")
            self.assertEqual(self.request("/api/chats")["chats"][0]["readonly"], not enabled)

    def test_masked_command_never_reaches_preview(self):
        self.chat.client.diagnostics.add_secret("private-string")
        self.provider.steps.extend([dict(call="run_command", args=dict(command="echo private-string")), {"echo": True}])
        self.submit()
        self.chat.run_next()
        state = self.request()
        self.assertNotIn("private-string", str(state))
        self.assertIn("configured credential", state["turns"][-1]["answer"])

    def test_stop_before_approval_has_no_uncertain_receipt(self):
        self.provider.steps.append(dict(call="run_command", args=dict(command="echo test > marker")))
        self.submit()
        state = self.respond([None])
        self.assertFalse((self.root / "marker").exists())
        self.assertEqual(state["turns"][-1]["writes"], [])

    def test_stop_during_timeout_cleanup_retains_command_warning(self):
        channel = self.chat.remote.channel
        warning = "Command timed out. Files may have changed."
        self.provider.steps.append(dict(call="run_command", args=dict(command="echo test")))

        def approve(state, ids):
            self.request("/api/approval", dict(ids, approved=True), status=202)

        with (patch.object(channel, "exchange", return_value={"timeout": warning}),
              patch.object(channel, "force_cleanup", side_effect=self.chat.stop.set)):
            self.submit()
            state = self.respond([approve])
        turn = state["turns"][-1]
        self.assertIn("Stopped", turn["error"])
        self.assertEqual([item["text"] for item in turn["writes"]], [warning])

    def test_stop_after_dispatch_preserves_uncertainty_and_cleanup_warning(self):
        channel = self.chat.remote.channel
        channel.cleanup = (sys.executable, "-I", "-c", "raise SystemExit(1)")
        (self.root / "job.py").write_text(
            "import pathlib, time\npathlib.Path('started').touch()\ntime.sleep(1.5)\n"
            "pathlib.Path('late').touch()\n")
        command = f'"{sys.executable}" -I job.py'

        def approve_then_stop(state, ids):
            self.request("/api/approval", dict(ids, approved=True), status=202)
            deadline = time.monotonic() + 4
            while not (self.root / "started").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.request("/api/cancel", {"id": ids["turn"]}, status=202)

        self.provider.steps.append(dict(call="run_command", args=dict(command=command)))
        self.submit()
        state = self.respond([approve_then_stop])
        turn = state["turns"][-1]
        self.assertIn("Stopped", turn["error"])
        self.assertCountEqual([item["write"] for item in turn["writes"]], ["commandFailed", "cleanup"])
        self.assertIn("Command outcome uncertain", str(turn["writes"]))
        warning = f"Worker {channel.run_id} cleanup"
        self.assertIn(warning, str(state["activity"]["events"]))
        self.assertIsNone(self.chat.remote.channel)
        self.turn("Follow up", "OK")
        self.assertIn(warning, str(self.request()["turns"][-2]["writes"]))
        time.sleep(1.6)
        self.assertFalse((self.root / "late").exists())
