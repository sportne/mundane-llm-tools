"""Run the shipped Merge worker over pipes, including lost approval replies."""

import io
import os
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from threading import Event
from unittest.mock import Mock, patch

from fake_provider import running_provider
from mundane import interaction, terminal
from mundane.__main__ import main
from mundane.access import Access
from mundane.client import Client
from mundane.merge import engine, store
from mundane.merge.host import Files, checks
from mundane.merge.remote import RemoteFiles
from mundane.remote_worker import Worker
from mundane.worker_transport import Disconnected
from mundane.workspace import WorkspaceError
from port_case import command as definition
from scratch import scratch_workspace
from test_client import call
from test_ssh import LOCAL, MODEL, settings


class RemoteMerge(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(redirect_stderr(io.StringIO()))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        self.project = self.root / "remote"
        self.project.mkdir()
        self.target = self.project / "file"
        self.target.write_bytes(b"old\n")
        self.config = replace(settings(self.project), config=self.root / "config.toml")
        self.approval = Mock(return_value=True)
        self.client = Client(MODEL)
        self.complete = self.enterContext(patch.object(self.client, "complete",
                                                       return_value=dict(role="assistant", content="Review.")))
        self.options = dict(mode="text", text="1c1\n< old\n---\n> new\n", target="file")

    def start(self, commands=None):
        worker = self.enterContext(closing(Worker(self.config, MODEL, None, None, approve=self.approval,
                                                 merge_commands=checks(commands or {}))))
        workspace = worker.start()
        self.files = RemoteFiles(worker, workspace)
        self.access = self.files.access
        return worker

    def request(self, action, **fields):
        return engine.run(self.client, self.files, dict(action=action, **fields), confirm=self.approval)

    def draft(self):
        plan = self.request("plan", options=self.options)
        key = plan["id"]
        self.assertEqual(self.request("draft", id=key, index=0)["items"][0]["method"], "exact")
        return key

    def test_local_plan_scoped_to_host_and_remote_reader(self):
        worker = self.start()
        (self.project / "note").write_bytes(b"remote evidence")
        read = call("read_file", dict(path="note"))
        self.complete.side_effect = [dict(role="assistant", content=None, tool_calls=[read]),
                                     dict(role="assistant", content="Done")]
        key = self.draft()
        self.assertIn("remote evidence", str(self.complete.call_args_list[-1].args))
        self.assertNotIn("write_file", self.files.tools())
        self.assertTrue((store.folder(self.access) / key / "plan.json").is_file())
        self.assertFalse((self.project / ".mundane-llm-tools").exists())
        for access in (replace(self.access, worker_identity="other"), replace(self.access, worker_identity=None),
                       replace(self.access, readable=())):
            self.assertEqual(engine.saved(access), [])
            with self.assertRaises(ValueError):
                store.load(access, key)
        worker.close()
        self.assertEqual(self.request("apply", id=key, index=0)["items"][0]["status"], "saved")
        self.approval.assert_called_once_with("file", "old\n", "new\n")
        self.assertEqual(self.target.read_bytes(), b"new\n")

    def test_lost_acknowledgement_reopens_without_repeating_write(self):
        worker = self.start()
        key = self.draft()
        exchange = worker.channel.exchange

        def lose(message):
            reply = exchange(message)
            if message == {"approved": True}:
                raise Disconnected("lost")
            return reply

        with patch.object(worker.channel, "exchange", side_effect=lose):
            with self.assertRaisesRegex(WorkspaceError, "outcome unknown"):
                self.request("apply", id=key, index=0)
        self.assertEqual(worker.uncertain, "file")
        self.assertEqual(self.target.read_bytes(), b"new\n")
        self.assertEqual(store.load(self.access, key)["items"][0]["status"], "saving")
        self.assertEqual(self.request("open", id=key)["items"][0]["status"], "saved")
        self.assertIsNone(worker.uncertain)
        self.approval.assert_called_once()

    def test_mismatched_remote_proposal_never_gets_write_authority(self):
        worker = self.start()
        key = self.draft()
        exchange = worker.channel.exchange

        def substitute(message):
            reply = exchange(message)
            if "proposal" in reply:
                reply["proposal"]["proposed"] = "different"
            return reply

        with patch.object(worker.channel, "exchange", side_effect=substitute):
            with self.assertRaisesRegex(WorkspaceError, "differs"):
                self.request("apply", id=key, index=0)
        self.assertIsNone(worker.channel)
        self.assertEqual(self.target.read_bytes(), b"old\n")
        self.assertEqual(self.request("open", id=key)["items"][0]["status"], "blocked")

    def test_late_save_reconciles_on_second_open_without_replay(self):
        worker = self.start()
        key = self.draft()
        exchange = worker.channel.exchange

        def disconnect(message):
            if message == {"approved": True}:
                raise Disconnected("Connection lost during approval.")
            return exchange(message)

        with patch.object(worker.channel, "exchange", side_effect=disconnect):
            with self.assertRaisesRegex(WorkspaceError, "outcome unknown"):
                self.request("apply", id=key, index=0)
        self.assertEqual(self.request("open", id=key)["items"][0]["status"], "blocked")
        self.assertEqual(self.target.read_bytes(), b"old\n")
        # Simulate the remote write finishing after the first verification.
        self.target.write_bytes(b"new\n")
        with patch.object(self.files, "apply", side_effect=AssertionError):
            recovered, = self.request("open", id=key)["items"]
        self.assertEqual(recovered["status"], "saved")
        self.assertEqual(recovered["current"], "new\n")
        self.approval.assert_called_once()

    def added_series(self):
        source = self.project / "source"
        source.mkdir()
        target = self.project / "target"
        target.mkdir()
        (source / "api.py").write_bytes(b"def parse(): pass\n")
        (source / "caller.py").write_bytes(b"parse()\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "Add API and caller"]):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                           cwd=source, env=env, check=True, capture_output=True)

        return target

    def test_new_files_can_be_adapted_with_plan_instructions_and_saved_dependencies(self):
        root = self.added_series()
        review = dict(role="assistant", content="Review the local convention.")
        for remote in (False, True):
            with self.subTest(ssh=remote):
                if remote:
                    self.start()
                else:
                    self.access = Access(self.project, (self.project,), (self.project,), self.config.config,
                                         approve=self.approval)
                    self.files = Files(self.access)
                target = root / ("ssh" if remote else "local")
                target.mkdir()
                self.complete.return_value = review
                plan = self.request("plan", options=dict(mode="series", source="source",
                                                         destination="target/" + target.name, base="HEAD", head="HEAD",
                                                         instructions="Use parse_value for this project."))
                paths = [item["path"] for item in plan["items"]]
                for name in ("api.py", "caller.py"):
                    index = paths.index(name)
                    edit = dict(old_text="parse()", new_text="parse_value()")
                    change = call("propose_change", dict(reason="Use local name.", edits=[edit]))
                    self.complete.return_value = dict(role="assistant", content=None, tool_calls=[change])
                    draft = self.request("draft", id=plan["id"], index=index)
                    self.assertIn("parse_value()", draft["items"][index]["diff"])
                    self.assertFalse((target / name).exists())
                    self.complete.return_value = review
                    self.request("resume", id=plan["id"])
                    self.request("apply", id=plan["id"], index=index)
                    self.assertIn(b"parse_value()", (target / name).read_bytes())

    def draft_series(self):
        target = self.added_series()
        worker = self.start()
        plan = self.request("plan", options=dict(mode="series", source="source", destination="target",
                                                 base="HEAD", head="HEAD"))
        key = plan["id"]
        paths = [item["path"] for item in plan["items"]]
        api, caller = map(paths.index, ("api.py", "caller.py"))
        for index in (api, caller):
            item = self.request("draft", id=key, index=index)["items"][index]
            self.assertEqual(item["status"], "proposed")
        return target, worker, key, api, caller

    def test_stop_before_dispatching_approval_preserves_both_series_drafts(self):
        target, worker, key, api, _ = self.draft_series()
        before = store.load(self.access, key)["items"]
        exchange = worker.channel.exchange
        stop = Event()

        def cancel(message):
            if message == {"approved": True}:
                stop.set()
            return exchange(message)

        with (interaction.using(terminal, stop), patch.object(worker.channel, "exchange", side_effect=cancel),
              self.assertRaises(interaction.NotDispatched)):
            self.request("apply", id=key, index=api)
        self.assertEqual(list(target.iterdir()), [])
        self.assertIsNone(worker.uncertain)
        self.assertEqual(store.load(self.access, key)["items"], before)
        reopened = self.request("open", id=key)
        self.assertEqual([item["status"] for item in reopened["items"]], ["proposed", "proposed"])
        self.approval.assert_called_once()
        self.approval.return_value = False
        declined = self.request("apply", id=key, index=api, updated=reopened["updated"])
        self.assertEqual(self.approval.call_count, 2)
        self.assertEqual(declined["items"][api]["status"], "rejected")
        self.assertEqual(list(target.iterdir()), [])

    def test_lost_series_approval_before_write_invalidates_the_caller(self):
        target, worker, key, api, caller = self.draft_series()
        exchange = worker.channel.exchange

        def disconnect(message):
            if message == {"approved": True}:
                raise Disconnected("Approval never reached the worker.")
            return exchange(message)

        with patch.object(worker.channel, "exchange", side_effect=disconnect):
            with self.assertRaisesRegex(WorkspaceError, "outcome unknown"):
                self.request("apply", id=key, index=api)
        items = self.request("open", id=key)["items"]
        self.assertEqual(items[api]["status"], "blocked")
        self.assertEqual(items[caller]["status"], "pending")
        self.assertNotIn("diff", items[caller])
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=caller)
        self.approval.assert_called_once()
        self.assertIsNone(worker.uncertain)
        self.assertEqual(list(target.iterdir()), [])

    def test_lost_read_retries_but_lost_check_stays_unknown(self):
        worker = self.start({"test": definition([sys.executable, "-I", "-c", "print('ok')"])})
        with patch.object(worker.channel, "exchange", side_effect=Disconnected("lost")):
            self.assertEqual(self.files.read("file"), "old\n")
        key = self.draft()
        exchange = worker.channel.exchange

        def lose(message):
            reply = exchange(message)
            if message["merge"] == "check":
                raise Disconnected("lost")
            return reply

        with patch.object(worker.channel, "exchange", side_effect=lose):
            with self.assertRaisesRegex(WorkspaceError, "check outcome unknown"):
                self.request("check", id=key, name="test")
        self.approval.assert_called_once()
        result, = self.request("open", id=key)["checks"]
        self.assertEqual(result["status"], "unknown")

    def test_remote_write_grants_and_stale_files(self):
        self.config.access["writable_dirs"] = []
        self.start()
        key = self.draft()
        with self.assertRaisesRegex(ValueError, "denied"):
            self.request("apply", id=key, index=0)
        self.approval.assert_not_called()
        self.config.access["writable_dirs"] = ["."]
        self.start()
        self.approval.side_effect = lambda *_: self.target.write_bytes(b"manual\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.request("apply", id=key, index=0)
        self.assertEqual(self.target.read_bytes(), b"manual\n")

    def test_check_on_file_host_only_after_confirmation(self):
        self.start({"check": definition([sys.executable, "-I", "-c", "print(open('file').read())"]),
                    "format": {"argv": ["unused"], "writes": True}})
        self.assertEqual(list(self.files.commands), ["check"])
        key = self.draft()
        self.approval.return_value = False
        with self.assertRaisesRegex(PermissionError, "declined"):
            self.request("check", id=key, name="check")
        self.assertIn("example-host", self.approval.call_args.args[0])
        self.approval.return_value = True
        result, = self.request("check", id=key, name="check")["checks"]
        self.assertEqual(result["status"], "passed")
        self.assertIn("old", result["output"])

    def test_cli_remote_patch_separate_invocations(self):
        (self.project / "patch").write_bytes(self.options["text"].encode())
        with running_provider([{"text": "Check file"}]) as provider:
            config = provider.write_config(self.root, access='[worker]\ntype="ssh"\nhost="example-host"\n')
            args = ["merge", "--worker", "--config", str(config), "--workspace", str(self.project)]
            self.assertEqual(main([*args, "--patch", "patch", "--target", "file"]), 0)
            self.assertEqual(main([*args, "--list"]), 0)
            self.assertIn("Check file", self.out.getvalue())
            self.assertIn("patch", self.out.getvalue())
            self.assertEqual(len(provider.requests), 1)
