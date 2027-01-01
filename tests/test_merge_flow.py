"""Exercise saved Merge work through real agent turns and disposable workspaces."""

import io
import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from mundane import session_store
from mundane.__main__ import main
from mundane.access import Access
from mundane.client import Client
from mundane.config import Model
from mundane.interaction import Cancelled, NotDispatched
from mundane.merge import engine, store
from mundane.merge.host import Files
from fake_provider import running_provider
from port_case import command as definition
from scratch import scratch_workspace
from test_client import call


def reply(text):
    return {"role": "assistant", "content": text}


class MergeFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.src, self.dst = self.root / "src", self.root / "dst"
        self.src.mkdir()
        self.dst.mkdir()
        self.target = self.dst / "client.py"
        self.target.write_bytes(b"timeout_ms = 2000\r\n")
        (self.src / "before").write_bytes(b"timeout = 2\n")
        (self.src / "after").write_bytes(b"timeout = 5\n")
        self.files = dict(mode="files", before="src/before", after="src/after", target="dst/client.py")
        self.access = Access(self.root, (self.src, self.dst), (self.dst,), self.root / "config.toml",
                             approve=self.fail)
        self.client = Client(Model("http://localhost", "test"))
        self.complete = self.enterContext(patch.object(self.client, "complete", return_value=reply("Adapt units")))
        self.events = []
        self.enterContext(redirect_stderr(io.StringIO()))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))

    def request(self, action, *, access=None, **values):
        return engine.run(self.client, Files(access or self.access), dict(action=action, **values),
                          lambda record: self.events.append(deepcopy(record)))

    def test_plan_and_question_cannot_dispatch_edits_even_with_automatic_writes(self):
        access = replace(self.access, write_approval="never")
        forged = call("write_file", dict(path="dst/client.py", content="changed", overwrite=True))
        self.complete.side_effect = [dict(role="assistant", content=None, tool_calls=[forged]),
                                     reply("Adapt units"), reply("Use 5000 ms")]
        plan = self.request("plan", access=access, options=self.files)
        item, = plan["items"]
        self.assertEqual(item["analysis"], "Adapt units")
        self.assertEqual(item["target"], "dst/client.py")
        self.assertEqual(item["status"], "planned")
        prompts = str(self.complete.call_args_list[0].args[0])
        for text in ("timeout = 2", "timeout = 5", "timeout_ms = 2000"):
            self.assertIn(text, prompts)
        self.assertIn("Tool error", str(self.complete.call_args_list[1].args[0]))
        question = "How many milliseconds?"
        self.request("ask", id=plan["id"], index=0, question=question, access=access)
        self.assertIn(question, str(self.complete.call_args.args[0]))
        for request in self.complete.call_args_list:
            names = {tool["function"]["name"] for tool in request.args[1]}
            self.assertTrue(names.isdisjoint({"edit_file", "write_file", "save_target", "run_check"}))
        reopened = self.request("open", id=plan["id"])
        self.assertEqual(self.complete.call_count, 3)
        self.assertEqual(reopened["items"][0]["answer"], "Use 5000 ms")
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    def test_interrupted_plan_reopens_without_losing_completed_items(self):
        text = ("--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-A\n+AA\n"
                "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-B\n+BB\n")
        for name in ("a", "b"):
            (self.dst / f"{name}.txt").write_bytes((name.upper() + "\n").encode())
        self.complete.side_effect = [reply("First finding"), Cancelled(), reply("Second finding")]
        with self.assertRaises(Cancelled):
            self.request("plan", options=dict(mode="text", text=text, destination="dst"))
        entry, = engine.saved(self.access)
        self.assertTrue(self.events)
        self.assertEqual(entry["id"], self.events[-1]["id"])
        saved = self.request("open", id=entry["id"])
        self.assertEqual([i["status"] for i in saved["items"]], ["planned", "pending"])
        resumed = self.request("resume", id=entry["id"])
        self.assertEqual([i["analysis"] for i in resumed["items"]], ["First finding", "Second finding"])
        self.assertEqual(self.complete.call_count, 3)

    def test_unreadable_evidence_never_reaches_the_model_or_progress(self):
        path = self.root / "src-other"
        path.mkdir()
        (path / "input").write_bytes(b"private donor content")
        with self.assertRaises((ValueError, PermissionError)):
            self.request("plan", options=dict(self.files, before="src-other/input"))
        self.complete.assert_not_called()
        self.assertNotIn("private donor content", str(self.events))
        plan = self.request("plan", options=self.files)
        self.complete.reset_mock()
        self.events.clear()
        narrowed = replace(self.access, readable=(self.dst,))
        self.assertNotIn(plan["id"], str(engine.saved(narrowed)))
        for action in ("open", "resume", "ask"):
            extra = dict(index=0, question="Why?") if action == "ask" else {}
            with self.subTest(action=action), self.assertRaises((ValueError, PermissionError)):
                self.request(action, id=plan["id"], access=narrowed, **extra)
        self.assertNotIn("timeout = 5", str(self.events))
        self.complete.assert_not_called()

    def test_question_uses_pinned_source_and_excludes_concurrent_writers(self):
        key = self.request("plan", options=self.files)["id"]
        (self.src / "after").write_bytes(b"timeout = 999\n")
        for index in (-1, True, 1):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.request("ask", id=key, index=index, question="Why?")
        self.complete.assert_called_once()

        def inspect(messages, tools, **kwargs):
            if messages[-1]["role"] == "tool":
                return reply("Original donor")
            with self.assertRaises((ValueError, RuntimeError)):
                self.request("resume", id=key)
            read = call("read_change", dict(number=1, field="after"))
            return dict(role="assistant", content=None, tool_calls=[read])

        self.complete.side_effect = inspect
        self.request("ask", id=key, index=0, question="Show the original donor")
        evidence = self.complete.call_args.args[0][-1]["content"]
        self.assertIn("timeout = 5", evidence)
        self.assertNotIn("999", evidence)

    def test_cli_delegated_plan_and_offline_reopen(self):
        with running_provider([{"text": "ANSWER: Needs a target-specific check"}, {"text": "ANSWER"}]) as provider:
            config = provider.write_config(self.root, delegated=True)
            args = ["merge", "--config", str(config), "--workspace", str(self.root)]
            self.assertEqual(main([*args, "--text", "Convert timeout to milliseconds", "--target", "dst/client.py"]), 0)
            self.assertFalse(provider.steps)
            self.assertIn("Needs a target-specific check", self.out.getvalue())
        access = replace(self.access, readable=(self.root,), writable=())
        entry, = engine.saved(access)
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(main([*args, "--open", entry["id"]]), 0)
        self.assertIn("Needs a target-specific check", self.out.getvalue())

    def test_cli_explicit_target_for_unified_diff_with_distinct_labels(self):
        path = self.src / "change.diff"
        path.write_bytes(b"--- old/file\t2026-01-01\n+++ new/file\t2026-01-02\n"
                         b"@@ -1 +1 @@\n-timeout_ms = 2000\n+timeout_ms = 5000\n")
        with running_provider([{"text": "Check the timeout"}]) as provider:
            config = provider.write_config(self.root)
            args = ["merge", "--config", str(config), "--workspace", str(self.root)]
            self.assertEqual(main([*args, "--patch", "src/change.diff", "--target", "dst/client.py"]), 0)
            access = replace(self.access, readable=(self.root,), writable=())
            entry, = engine.saved(access)
            self.assertEqual(main([*args, "--open", entry["id"], "--item", "1", "--draft"]), 0)
        item, = self.request("open", access=access, id=entry["id"])["items"]
        self.assertEqual(item["method"], "exact")
        self.assertEqual(item["target"], "dst/client.py")
        self.assertIn("+timeout_ms = 5000", item["diff"])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    def test_unsupported_git_section_does_not_hide_a_later_transfer(self):
        first = ("diff --git a/icon b/icon\nindex 1111111..2222222 100644\n"
                 "Binary files a/icon and b/icon differ\n")
        next_file = ("diff --git a/client.py b/client.py\n--- a/client.py\n+++ b/client.py\n"
                     "@@ -1 +1 @@\n-timeout_ms = 2000\n+timeout_ms = 5000\n")
        plan = self.request("plan", options=dict(mode="text", text=first + next_file, destination="dst"))
        blocked, supported = plan["items"]
        self.assertIn("Binary files", blocked["evidence"])
        self.assertNotIn("client.py", blocked["evidence"])
        self.assertEqual(supported["target"], "dst/client.py")
        with self.assertRaises(ValueError):
            self.request("draft", id=plan["id"], index=0, target="dst/client.py")
        draft = self.request("draft", id=plan["id"], index=1)
        self.assertEqual(draft["items"][1]["method"], "exact")
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    def git(self, root, *args, code=0):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                 "-c", "core.autocrlf=false", *args], env=env, cwd=root, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout.strip()

    def conflict(self):
        # A linked worktree has a .git file. Metadata belongs to this worktree alone.
        name = "-plan [1].txt"
        self.git(self.src, "init", "-q")
        (self.src / name).write_bytes(b"base value\n")
        self.git(self.src, "add", "--", name)
        self.git(self.src, "commit", "-qm", "base")
        root = self.root / "linked"
        self.git(self.src, "worktree", "add", "-q", "--detach", str(root))
        (self.src / name).write_bytes(b"incoming value\n")
        self.git(self.src, "commit", "-qam", "incoming")
        incoming = self.git(self.src, "rev-parse", "HEAD").decode()
        (root / name).write_bytes(b"current value\n")
        self.git(root, "commit", "-qam", "current")
        self.git(root, "merge", incoming, code=1)
        self.access = replace(self.access, workspace=root, readable=(root,), writable=(root,))
        return root / name

    def test_branch_interaction_review_can_compare_files_without_merging(self):
        git = self.git
        git(self.src, "init", "-q")
        api = self.src / "api.py"
        api.write_bytes(b"def read(): return 'ok'\n")
        git(self.src, "add", "api.py")
        git(self.src, "commit", "-qm", "common")
        base = git(self.src, "rev-parse", "HEAD").decode()
        api.write_bytes(b"def read(): return {'result': 'ok'}\n")
        git(self.src, "commit", "-qam", "change API")
        ours = git(self.src, "rev-parse", "HEAD").decode()
        git(self.src, "checkout", "-q", "--detach", base)
        (self.src / "client.py").write_bytes(b"from api import read\nprint(read().upper())\n")
        git(self.src, "add", "client.py")
        git(self.src, "commit", "-qm", "new caller")
        api.write_bytes(b"uncommitted content\n")
        metadata = self.src / ".git"

        def snapshot():
            return (git(self.src, "rev-parse", "HEAD"), (metadata / "index").read_bytes(),
                    set((metadata / "objects").rglob("*")), api.read_bytes())

        before = snapshot()
        self.complete.side_effect = [
            dict(role="assistant", content=None, tool_calls=[call("read_change", {"number": 2})]),
            reply("The new caller expects a string"), reply("Add an interface test")]
        plan = self.request("plan", options=dict(mode="branches", source="src", base=ours, head="HEAD"))
        self.assertIn("unknown", plan["title"].lower())
        self.assertIn("read().upper()", self.complete.call_args_list[1].args[0][-1]["content"])
        self.assertNotIn("uncommitted content", str(self.complete.call_args_list))
        self.assertTrue(all(item["kind"] == "review" for item in plan["items"]))
        self.assertEqual(snapshot(), before)

    def exact(self):
        text = ("--- a/client.py\n+++ b/client.py\n@@ -1 +1 @@\n"
                "-timeout_ms = 2000\n+timeout_ms = 5000\n")
        plan = self.request("plan", options=dict(mode="text", text=text, destination="dst"))
        draft = self.request("draft", id=plan["id"], index=0)
        item, = draft["items"]
        self.assertEqual(item["status"], "proposed")
        self.assertEqual(item["method"], "exact")
        self.assertIn("+timeout_ms = 5000", item["diff"])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")
        return plan["id"]

    def test_exact_transfer_still_needs_explicit_approval_and_current_permissions(self):
        key = self.exact()
        with patch("builtins.input", side_effect=AssertionError):
            for access in (replace(self.access, writable=()), replace(self.access, write_approval="disabled"),
                           replace(self.access, approve=None, write_approval="never")):
                with self.subTest(access=access), self.assertRaises((PermissionError, ValueError)):
                    self.request("apply", id=key, index=0, access=access)
        proposals = []

        def approve(name, old, new):
            proposals.append((name, old, new))
            return True

        access = replace(self.access, approve=approve, write_approval="never")
        result = self.request("apply", id=key, index=0, access=access)
        self.assertEqual(result["items"][0]["status"], "saved")
        self.assertEqual(proposals, [("dst/client.py", "timeout_ms = 2000\r\n", "timeout_ms = 5000\r\n")])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 5000\r\n")
        with self.assertRaises((ValueError, PermissionError)):
            self.request("apply", id=key, index=0, access=access)
        self.assertEqual(len(proposals), 1)

    def test_plan_instructions_override_an_exact_match(self):
        options = dict(mode="text", text="1c1\n< timeout_ms = 2000\n---\n> timeout_ms = 5000\n",
                       target="dst/client.py", instructions="Cap this client at 3000 milliseconds.")
        key = self.request("plan", options=options)["id"]
        proposal = call("propose_change", dict(reason="Apply the client cap.", edits=[
            dict(old_text="timeout_ms = 2000", new_text="timeout_ms = 3000")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[proposal])
        item, = self.request("draft", id=key, index=0)["items"]
        self.assertIn(options["instructions"], str(self.complete.call_args.args[0]))
        self.assertIn("+timeout_ms = 3000", item["diff"])
        self.assertNotIn("+timeout_ms = 5000", item["diff"])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    def test_cli_refuses_conflicting_options_before_action_or_approval(self):
        key = self.exact()
        config = self.access.config
        config.write_text('[model]\nbase_url="http://localhost"\nname="test"\n'
                          '[access]\nreadable_dirs=["src", "dst"]\nwritable_dirs=["dst"]\n'
                          '[commands.test]\ndescription="Check"\nmerge="ask"\nargv=["unused"]\n', encoding="utf-8")
        args = ["merge", "--config", str(config), "--workspace", str(self.root), "--open", key]
        original = self.request("open", id=key)
        self.assertEqual(main([*args, "--item", "1"]), 0)
        with (patch("mundane.merge.cli.approve_check", side_effect=AssertionError),
              patch("mundane.merge.changes.confirm", side_effect=AssertionError),
              patch.object(Client, "complete", side_effect=AssertionError),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch.object(sys.stderr, "isatty", return_value=True)):
            for flags in (["--item", "999", "--check", "test"], ["--item", "999", "--replan"],
                          ["--item", "1", "--apply", "--target", "dst/other.py"],
                          ["--item", "1", "--apply", "--instructions", "Use different units"]):
                with self.subTest(flags=flags):
                    self.assertEqual(main([*args, *flags]), 1)
                    self.assertEqual(self.request("open", id=key), original)
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    def test_declined_and_stale_proposals_do_not_write(self):
        declined = replace(self.access, approve=lambda *a: False)
        result = self.request("apply", id=self.exact(), index=0, access=declined)
        self.assertEqual(result["items"][0]["status"], "rejected")
        self.assertNotIn("diff", result["items"][0])
        self.assertNotIn("method", self.request("open", id=result["id"])["items"][0])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")
        key = self.exact()

        def race(*args):
            self.target.write_bytes(b"local work")
            return True

        with self.assertRaises((ValueError, PermissionError)):
            self.request("apply", id=key, index=0, access=replace(self.access, approve=race))
        self.assertEqual(self.target.read_bytes(), b"local work")
        with self.assertRaises((ValueError, PermissionError)):
            self.request("apply", id=key, index=0)

    def test_preexisting_rejection_does_not_reopen_as_an_active_proposal(self):
        key = self.exact()
        with store.locked(self.access, key) as (record, save):
            record["items"][0]["status"] = "rejected"
            save()
        item, = self.request("open", id=key)["items"]
        self.assertEqual(item["status"], "rejected")
        self.assertNotIn("diff", item)
        self.assertNotIn("proposed", store.load(self.access, key)["items"][0])

    def test_changing_destination_or_contents_drops_stale_guidance_before_drafting(self):
        for retarget in (True, False):
            with self.subTest(retarget=retarget):
                self.complete.return_value = reply("Original-file analysis")
                key = self.request("plan", options=self.files)["id"]
                self.complete.return_value = reply("Original-file answer")
                self.request("ask", id=key, index=0, question="Original-file question")
                if retarget:
                    (self.dst / "other.py").write_bytes(self.target.read_bytes())
                else:
                    self.target.write_bytes(b"# manual update\r\ntimeout_ms = 2000\r\n")
                target = "dst/other.py" if retarget else "dst/client.py"
                change = call("propose_change", dict(reason="Use milliseconds.", edits=[
                    dict(old_text="timeout_ms = 2000", new_text="timeout_ms = 5000")]))
                self.complete.return_value = dict(role="assistant", content=None, tool_calls=[change])
                draft = self.request("draft", id=key, index=0, target=target)
                self.assertEqual(draft["items"][0]["status"], "proposed")
                self.assertNotIn("Original-file", str(self.complete.call_args.args[0]))
                self.assertNotIn("Original-file", str(self.request("open", id=key)))

    def test_two_items_remapped_to_one_target_require_a_fresh_preview(self):
        text = "".join(f"--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n"
                       f"-timeout_ms = 2000\n+timeout_ms = {value}\n"
                       for name, value in (("first", 3000), ("second", 4000)))
        plan = self.request("plan", options=dict(mode="text", text=text, destination="dst"))
        key = plan["id"]
        first = self.request("draft", id=key, index=0, target="dst/client.py")
        second = self.request("draft", id=key, index=1, target="dst/client.py")
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=0, updated=first["updated"])
        access = replace(self.access, approve=lambda *args: True)
        self.request("apply", id=key, index=0, access=access, updated=second["updated"])
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=1)
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 3000\r\n")

    def test_donor_cannot_be_selected_as_destination_even_if_writable(self):
        plan = self.request("plan", options=self.files)
        access = replace(self.access, writable=self.access.readable)
        for donor in ("src/before", "src/after"):
            with self.subTest(donor=donor), self.assertRaises((PermissionError, ValueError)):
                self.request("draft", id=plan["id"], index=0, target=donor, access=access)
        self.complete.assert_called_once()

    def test_donor_alias_cannot_point_to_the_write_target(self):
        alias = self.src / "alias"
        try:
            alias.symlink_to(self.target)
        except (OSError, NotImplementedError):
            self.skipTest("Creating links is unavailable")
        with self.assertRaises((PermissionError, ValueError)):
            plan = self.request("plan", options=dict(self.files, before="src/alias"))
            self.request("draft", id=plan["id"], index=0)
        alias.unlink()
        alias.write_bytes(self.target.read_bytes())
        key = self.request("plan", options=dict(self.files, before="src/alias"))["id"]
        self.request("draft", id=key, index=0)

        def redirect(*args):
            alias.unlink()
            alias.symlink_to(self.target)
            return True

        with self.assertRaises((PermissionError, ValueError)):
            self.request("apply", id=key, index=0, access=replace(self.access, approve=redirect))
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")

    @unittest.skipUnless(os.name == "nt", "Windows blocks replacement while readers hold a file")
    def test_reader_blocks_final_checkpoint_without_repeating_approved_edit(self):
        key = self.exact()
        approve = Mock(return_value=True)
        files = Files(replace(self.access, approve=approve))
        path = store.folder(self.access) / key / "plan.json"
        apply = files.apply
        reader = None

        def edit_and_open(*args):
            nonlocal reader
            apply(*args)
            reader = self.enterContext(path.open("rb"))

        def release_reader(delay):
            if reader and not reader.closed:
                reader.close()
            else:
                time.sleep(delay)

        with (patch.object(files, "apply", side_effect=edit_and_open) as edit,
              patch.object(session_store, "time", wraps=time) as clock):
            clock.sleep.side_effect = release_reader
            engine.run(self.client, files, dict(action="apply", id=key, index=0))
        approve.assert_called_once()
        edit.assert_called_once()
        self.complete.assert_called_once()
        self.assertTrue(reader.closed)
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 5000\r\n")
        self.assertEqual(store.load(self.access, key)["items"][0]["status"], "saved")

    def test_failed_checkpoint_after_edit_reports_recovery(self):
        key = self.exact()
        checkpoint = session_store.atomic_write
        denied = PermissionError("plan busy")

        def save(path, data):
            if json.loads(data)["items"][0]["status"] == "saved":
                raise denied
            checkpoint(path, data)

        access = replace(self.access, approve=lambda *args: True)
        with patch.object(session_store, "atomic_write", save):
            with self.assertRaisesRegex(RuntimeError, "file was saved.*Reopen the plan.*plan busy") as caught:
                self.request("apply", id=key, index=0, access=access)
        self.assertIs(caught.exception.__cause__, denied)
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 5000\r\n")
        self.assertEqual(self.request("open", id=key)["items"][0]["status"], "saved")

    def test_undispatched_save_preserves_the_draft_but_not_approval(self):
        key = self.exact()
        draft = self.events[-1]
        approve = Mock(return_value=True)
        access = replace(self.access, approve=approve)
        with patch.object(Files, "apply", side_effect=NotDispatched), self.assertRaises(NotDispatched):
            self.request("apply", id=key, index=0, access=access, updated=draft["updated"])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")
        reopened = self.request("open", id=key)
        self.assertEqual(reopened["items"], draft["items"])
        self.assertEqual(self.events[-1], reopened)
        approve.assert_called_once()

        saved = self.request("apply", id=key, index=0, access=access, updated=reopened["updated"])
        self.assertEqual(approve.call_count, 2)
        self.assertEqual(saved["items"][0]["status"], "saved")
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 5000\r\n")

    def test_interrupted_save_reconciles_disk_contents_without_retrying(self):
        checkpoint = session_store.atomic_write
        approvals = []
        access = replace(self.access, approve=lambda *args: approvals.append(args) or True)
        for after_write in (False, True):
            key = self.exact()

            def pause(path, data):
                state = json.loads(data)["items"][0]["status"]
                if state == "saved" and after_write:
                    raise Cancelled
                checkpoint(path, data)
                if state == "saving" and not after_write:
                    raise Cancelled

            with patch.object(session_store, "atomic_write", side_effect=pause), self.assertRaises(Cancelled):
                self.request("apply", id=key, index=0, access=access)
            expected = b"timeout_ms = 5000\r\n" if after_write else b"timeout_ms = 2000\r\n"
            self.assertEqual(self.target.read_bytes(), expected)
            with patch("mundane.tools.edits.write_change", side_effect=AssertionError):
                for action in ("open", "resume"):
                    recovered = self.request(action, id=key)
                    self.assertEqual(recovered["items"][0]["status"], "saved" if after_write else "blocked")
                with self.assertRaises(ValueError):
                    self.request("apply", id=key, index=0, access=access)
            self.assertEqual(self.target.read_bytes(), expected)
        self.assertEqual(len(approvals), 2)

    def test_three_way_draft_preserves_independent_target_settings(self):
        old = b"timeout = 2\nretry = True\nretries = 2\nhost = 'donor'\n"
        new = old.replace(b"timeout = 2", b"timeout = 5")
        current = old.replace(b"donor", b"local")
        (self.src / "before").write_bytes(old)
        (self.src / "after").write_bytes(new)
        self.target.write_bytes(current)
        plan = self.request("plan", options=self.files)
        draft = self.request("draft", id=plan["id"], index=0)
        self.assertEqual(draft["items"][0]["method"], "three-way")
        self.assertEqual(self.target.read_bytes(), current)
        self.request("apply", id=plan["id"], index=0, access=replace(self.access, approve=lambda *a: True))
        self.assertEqual(self.target.read_bytes(), new.replace(b"donor", b"local"))
        self.assertEqual((self.src / "after").read_bytes(), new)
        self.complete.assert_called_once()

    def test_proposals_can_change_only_the_selected_file(self):
        plan = self.request("plan", options=dict(mode="text", text="Increase the timeout", target="dst/client.py"))
        spec = dict(edits=[dict(old_text="timeout_ms = 2000", new_text="timeout_ms = 5000")],
                    reason="Milliseconds")
        self.complete.side_effect = [
            dict(role="assistant", content=None, tool_calls=[call("propose_change", dict(spec, path="src/before"))]),
            dict(role="assistant", content=None, tool_calls=[call("propose_change", spec)])]
        draft = self.request("draft", id=plan["id"], index=0)
        self.assertIn("Tool error", str(self.complete.call_args.args[0]))
        self.assertEqual(draft["items"][0]["method"], "adapt")
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")
        skipped = self.request("skip", id=plan["id"], index=0)
        self.assertEqual(skipped["items"][0]["status"], "skipped")
        with self.assertRaises((PermissionError, ValueError)):
            self.request("apply", id=plan["id"], index=0)
        self.assertEqual((self.src / "before").read_bytes(), b"timeout = 2\n")

    def resolution(self, *invalid):
        path = self.conflict()
        path.write_bytes(b"user change\n" + path.read_bytes())
        plan = self.request("plan", options=dict(mode="active"))
        self.complete.side_effect = [
            dict(role="assistant", content=None, tool_calls=[call("propose_change", dict(
                resolutions=[text], reason="Preserve both"))]) for text in (*invalid, "combined")]
        draft = self.request("draft", id=plan["id"], index=0)
        self.assertEqual(draft["items"][0]["method"], "resolve")
        return path, plan["id"]

    def test_conflict_resolution_preserves_manual_edits_and_leaves_index_unmerged(self):
        path, key = self.resolution("user change\ncombined", r"combined\r\n")
        self.assertEqual(self.complete.call_count, 4)
        self.assertIn("surrounding lines", str(self.complete.call_args.args[0]))
        self.assertIn("literal newline", str(self.complete.call_args.args[0]))
        stages = self.git(path.parent, "ls-files", "-u")
        self.assertTrue(stages)
        access = replace(self.access, approve=lambda *args: True)
        result = self.request("apply", id=key, index=0, access=access)
        self.assertEqual(result["items"][0]["status"], "saved")
        self.assertEqual(path.read_bytes(), b"user change\ncombined\n")
        self.assertEqual(self.git(path.parent, "ls-files", "-u"), stages)

    def test_conflict_drafts_need_read_access_but_saving_requires_writes(self):
        path = self.conflict()
        stages = self.git(path.parent, "ls-files", "-u")
        original = path.read_bytes()
        proposal = call("propose_change", dict(resolutions=["combined"], reason="Preserve both"))
        for access in (replace(self.access, writable=()), replace(self.access, write_approval="disabled")):
            with self.subTest(access=access):
                self.complete.side_effect = [reply("Review both sides"),
                                             dict(role="assistant", content=None, tool_calls=[proposal])]
                key = self.request("plan", access=access, options=dict(mode="active"))["id"]
                draft = self.request("draft", id=key, index=0, access=access)
                self.assertEqual(draft["items"][0]["method"], "resolve")
                self.assertIn("+combined", draft["items"][0]["diff"])
                with self.assertRaises(PermissionError):
                    self.request("apply", id=key, index=0, access=access)
                self.assertEqual(self.request("open", id=key, access=access)["items"][0]["status"], "proposed")
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(self.git(path.parent, "ls-files", "-u"), stages)

    def test_conflict_resolution_detects_staging_during_approval(self):
        path, key = self.resolution()
        current = path.read_bytes()

        def stage(name, before, after):
            self.assertEqual(after, "user change\ncombined\n")
            self.git(path.parent, "add", "--", path.name)
            return True

        with self.assertRaises((ValueError, PermissionError)):
            self.request("apply", id=key, index=0, access=replace(self.access, approve=stage))
        self.assertEqual(path.read_bytes(), current)
        self.assertEqual(self.git(path.parent, "ls-files", "-u"), b"")

    def test_conflict_resolution_rechecks_index_after_durable_checkpoint(self):
        path, key = self.resolution()
        current = path.read_bytes()
        checkpoint = session_store.atomic_write

        def stage(record_path, data):
            checkpoint(record_path, data)
            if json.loads(data)["items"][0]["status"] == "saving":
                self.git(path.parent, "add", "--", path.name)

        access = replace(self.access, approve=lambda *args: True)
        with patch.object(session_store, "atomic_write", side_effect=stage), self.assertRaises(ValueError):
            self.request("apply", id=key, index=0, access=access)
        self.assertEqual(path.read_bytes(), current)
        self.assertEqual(self.git(path.parent, "ls-files", "-u"), b"")

    def test_checks_require_approval_and_a_configured_nonwriting_command(self):
        key = self.exact()
        command = [sys.executable, "-I", "-B", "-c",
                   "import os; print(os.getcwd(), os.environ.get('MERGE_TOKEN')); "
                   "print('test-' + 'credential'); print('Authori' + 'zation: private')"]
        files = Files(replace(self.access, credentials=("MERGE_TOKEN",)), {
            "test": definition(command),
            "format": definition(command, writes=True),
            "masked": definition([*command[:-1], "print('Authorization: private')"], permission="allow"),
        })

        def run(name, confirm, **extra):
            return engine.run(self.client, files, dict(action="check", id=key, name=name, **extra),
                              confirm=confirm)

        with patch("subprocess.Popen", side_effect=AssertionError):
            for name in ("unknown", "format", "masked"):
                with self.subTest(name=name), self.assertRaises((ValueError, PermissionError)):
                    run(name, self.fail)
            with self.assertRaises((ValueError, PermissionError)):
                run("test", self.fail, argv=["arbitrary"])
            with self.assertRaisesRegex(ValueError, "changed during approval"):
                run("test", lambda prompt: files.commands["test"].update(timeout_seconds=60) or True)
        approvals = []
        with patch.dict(os.environ, MERGE_TOKEN="test-credential"):
            checked = run("test", lambda prompt: approvals.append(prompt) or True)
        self.assertEqual(len(approvals), 1)
        self.assertIn("test", approvals[0])
        result = checked["checks"][-1]
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["directory"], "dst")
        self.assertIn("MERGE_TOKEN", result["command"])
        self.assertTrue(result["started"])
        self.assertIn(str(self.dst), result["output"])
        self.assertIn("None", result["output"])
        self.assertNotIn("private", result["output"])
        self.assertNotIn("test-credential", result["output"])
        self.assertEqual(self.request("open", id=key)["checks"][-1]["output"], result["output"])
        saved = self.request("apply", id=key, index=0, access=replace(self.access, approve=lambda *a: True))
        self.assertTrue(saved["checks"][-1]["stale"])

    def test_replan_rechecks_saved_result_without_losing_its_reason(self):
        key = self.exact()
        approved = replace(self.access, approve=lambda *args: True)
        saved, = self.request("apply", id=key, index=0, access=approved)["items"]
        result = self.target.read_bytes()
        files = Files(self.access, {"test": definition([sys.executable, "-I", "-c", "pass"])})
        engine.run(self.client, files, dict(action="check", id=key, name="test"), confirm=lambda _: True)
        self.target.write_bytes(b"manual edit")
        changed = self.request("replan", id=key)
        self.assertTrue(changed["items"][0]["changedSinceSave"])
        self.assertTrue(changed["checks"][0]["stale"])
        self.target.write_bytes(result)
        restored = self.request("replan", id=key)
        self.assertNotIn("changedSinceSave", restored["items"][0])
        self.assertEqual(restored["items"][0]["reason"], saved["reason"])
        self.assertTrue(restored["checks"][0]["stale"])

    def series(self):
        def commit(message):
            self.git(self.src, "commit", "-qam", message)
            return self.git(self.src, "rev-parse", "HEAD").decode()

        self.git(self.src, "init", "-q")
        for name, content in (("api.py", b"def read(): return 1\n"),
                              ("client.py", b"print(read())\n"), ("flag", b"off\n")):
            for root in (self.src, self.dst):
                (root / name).write_bytes(content)
            self.git(self.src, "add", name)
        commit("before selection")
        (self.src / "api.py").write_bytes(b"def decode(): return 1\n")
        (self.src / "flag").write_bytes(b"on\n")
        first = commit("first included")
        (self.src / "api.py").write_bytes(b"def parse(): return 1\n")
        (self.src / "client.py").write_bytes(b"print(parse())\n")
        (self.src / "flag").write_bytes(b"off\n")
        last = commit("last included")
        return dict(mode="series", source="src", destination="dst", base=first, head=last)

    def test_consecutive_series_rejection_or_skip_requires_fresh_caller_review(self):
        options = self.series()
        with self.assertRaises(ValueError):
            self.request("plan", options=dict(options, commits=[options["base"], options["head"]]))
        self.complete.assert_not_called()

        def decline(*args):
            # Invalidation must be durable even when a sibling stops being text.
            self.target.write_bytes(b"\0binary")
            return False

        declined = replace(self.access, approve=decline)
        for action, status in (("apply", "rejected"), ("skip", "skipped")):
            with self.subTest(status=status):
                plan = self.request("plan", options=options)
                key = plan["id"]
                paths = [item["path"] for item in plan["items"]]
                api, caller, flag = map(paths.index, ("api.py", "client.py", "flag"))
                evidence = plan["items"][api]["evidence"]
                self.assertLess(evidence.index(options["base"]), evidence.index(options["head"]))
                self.assertIn("decode()", evidence)
                self.assertEqual(plan["items"][flag]["kind"], "review")
                with self.assertRaises(ValueError):
                    self.request("draft", id=key, index=flag)
                draft = self.request("draft", id=key, index=api)
                self.assertIn("+def parse(", draft["items"][api]["diff"])
                self.assertNotIn("decode()", draft["items"][api]["diff"])
                self.request("draft", id=key, index=caller)
                self.request(action, id=key, index=api, access=declined)
                changed = self.request("open", id=key)
                self.assertEqual(changed["items"][api]["status"], status)
                self.assertNotIn("diff", changed["items"][api])
                self.assertEqual(changed["items"][caller]["status"], "pending")
                self.assertNotIn("diff", changed["items"][caller])
                if action == "apply":
                    self.assertEqual(self.target.read_bytes(), b"\0binary")
                    self.target.write_bytes(b"print(read())\n")
                with self.assertRaises(ValueError):
                    self.request("apply", id=key, index=caller)
                self.complete.reset_mock()
                resumed = self.request("resume", id=key)
                self.assertEqual(resumed["items"][caller]["status"], "planned")
                self.assertIn(status, str(self.complete.call_args_list))
                abstain = call("propose_change", dict(reason="The caller needs the excluded API"))
                with patch.object(self.client, "complete", return_value=dict(
                        role="assistant", content=None, tool_calls=[abstain])):
                    blocked = self.request("draft", id=key, index=caller)
                self.assertEqual(blocked["items"][caller]["status"], "blocked")
                self.assertIn("excluded API", blocked["items"][caller]["reason"])
                self.assertEqual(self.target.read_bytes(), b"print(read())\n")
                self.assertEqual((self.dst / "api.py").read_bytes(), b"def read(): return 1\n")

    def test_cli_warns_before_declining_a_series_draft_and_can_cancel(self):
        plan = self.request("plan", options=self.series())
        indexes = [i for i, item in enumerate(plan["items"]) if item["kind"] == "transfer"]
        for index in indexes:
            self.request("draft", id=plan["id"], index=index)
        terminal = io.StringIO()
        terminal.isatty = lambda: True
        with (patch("sys.stdin", terminal), patch("sys.stderr", terminal),
              patch("mundane.terminal.discard_pending_input"), patch("builtins.input", side_effect=Cancelled)):
            with self.assertRaises(Cancelled):
                self.request("apply", id=plan["id"], index=indexes[0], access=replace(self.access, approve=None))
        output = terminal.getvalue()
        self.assertLess(output.index("Declining discards"), output.index("Enter to decline"))
        self.assertIn("Ctrl+C", output)
        reopened = self.request("open", id=plan["id"])
        for index in indexes:
            self.assertEqual(reopened["items"][index]["status"], "proposed")

    def test_series_checks_siblings_during_approval_and_replans_without_undo(self):
        plan = self.request("plan", options=self.series())
        key = plan["id"]
        paths = [item["path"] for item in plan["items"]]
        api, caller = map(paths.index, ("api.py", "client.py"))
        self.request("draft", id=key, index=api)
        self.request("draft", id=key, index=caller)
        access = replace(self.access, approve=lambda *args: True)
        self.request("apply", id=key, index=api, access=access)
        path = self.dst / "api.py"
        self.assertEqual(path.read_bytes(), b"def parse(): return 1\n")

        def race(*args):
            path.write_bytes(b"def parse(value): return value\n")
            return True

        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=caller, access=replace(access, approve=race))
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=caller)
        self.target.write_bytes(b"print(read())  # local\n")
        updated = self.request("replan", id=key)["items"]
        self.assertEqual(updated[api]["status"], "saved")
        self.assertIn("changed", updated[api]["reason"])
        self.assertEqual(updated[caller]["status"], "planned")
        self.assertIn("# local", updated[caller]["current"])
        self.assertNotIn("diff", updated[caller])
        self.assertEqual(path.read_bytes(), b"def parse(value): return value\n")
        self.assertEqual(self.target.read_bytes(), b"print(read())  # local\n")

    def test_series_failed_save_requires_fresh_caller_analysis(self):
        plan = self.request("plan", options=self.series())
        key = plan["id"]
        paths = [item["path"] for item in plan["items"]]
        api, caller = map(paths.index, ("api.py", "client.py"))
        self.request("draft", id=key, index=api)
        self.request("draft", id=key, index=caller)
        access = replace(self.access, approve=lambda *args: True)
        with patch("mundane.tools.edits.write_change", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.request("apply", id=key, index=api, access=access)
        items = self.request("open", id=key)["items"]
        self.assertEqual(items[api]["status"], "blocked")
        self.assertEqual(items[caller]["status"], "pending")
        self.assertNotIn("diff", items[caller])
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=caller, access=access)
        self.assertEqual(self.target.read_bytes(), b"print(read())\n")

    def test_series_unrelated_local_edits_do_not_require_repeated_analysis(self):
        self.git(self.src, "init", "-q")
        for name in ("one", "two"):
            data = b"port=1\nhost=local\nretry=5\nowner=source\n"
            (self.src / name).write_bytes(data)
            (self.dst / name).write_bytes(data.replace(b"source", b"destination"))
        self.git(self.src, "add", ".")
        self.git(self.src, "commit", "-qm", "initial")
        for name in ("one", "two"):
            (self.src / name).write_bytes(data.replace(b"port=1", b"port=2"))
        self.git(self.src, "commit", "-qam", "update ports")
        plan = self.request("plan", options=dict(mode="series", source="src", destination="dst",
                                                 base="HEAD", head="HEAD"))
        self.complete.reset_mock()
        for index in (0, 1):
            draft = self.request("draft", id=plan["id"], index=index)
            self.assertEqual(draft["items"][index]["method"], "three-way")
            self.request("apply", id=plan["id"], index=index, access=replace(self.access, approve=lambda *a: True))
        self.complete.assert_not_called()
        for name in ("one", "two"):
            self.assertEqual((self.dst / name).read_bytes(), b"port=2\nhost=local\nretry=5\nowner=destination\n")

        # A previous clean save must also stay compatible on a repeat transfer.
        (self.dst / "two").write_bytes(data.replace(b"source", b"destination"))
        repeat = self.request("plan", options=dict(mode="series", source="src", destination="dst",
                                                   base="HEAD", head="HEAD"))
        self.complete.reset_mock()
        self.assertIn("matches", repeat["items"][0]["previous"])
        again = self.request("draft", id=repeat["id"], index=1)
        self.assertEqual(again["items"][1]["method"], "three-way")
        self.complete.assert_not_called()

        # Only one of the two changes has already landed in a different destination.
        partial = self.dst / "partial"
        partial.mkdir()
        (partial / "one").write_bytes((self.dst / "one").read_bytes())
        (partial / "two").write_bytes(data.replace(b"source", b"destination"))
        plan = self.request("plan", options=dict(mode="series", source="src", destination="dst/partial",
                                                 base="HEAD", head="HEAD"))
        self.complete.reset_mock()
        self.request("draft", id=plan["id"], index=1)
        items = self.request("draft", id=plan["id"], index=0)["items"]
        self.assertEqual([item["status"] for item in items], ["unchanged", "proposed"])
        self.complete.assert_not_called()

        # Adapting a file again supersedes its earlier, clean receipt.
        edit = call("propose_change", dict(reason="New local convention.",
                                           edits=[dict(old_text="port=2", new_text="port=3")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[edit])
        self.request("draft", id=repeat["id"], index=0, instructions="Use port 3 instead.")
        self.complete.return_value = reply("Review all ports.")
        self.request("resume", id=repeat["id"])
        self.request("apply", id=repeat["id"], index=0, access=replace(self.access, approve=lambda *a: True))
        defer = call("propose_change", dict(reason="Check the other port first."))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[defer])
        revised = self.request("draft", id=repeat["id"], index=1)
        self.assertEqual(revised["items"][1]["status"], "blocked")

    def test_series_changing_an_api_draft_at_the_same_path_invalidates_its_caller(self):
        plan = self.request("plan", options=self.series())
        key = plan["id"]
        paths = [item["path"] for item in plan["items"]]
        api, caller = map(paths.index, ("api.py", "client.py"))
        self.request("draft", id=key, index=api)
        caller_draft = self.request("draft", id=key, index=caller)["items"][caller]
        self.assertIn("+print(parse())", caller_draft["diff"])
        proposal = call("propose_change", dict(reason="Preserve the local naming convention.", edits=[
            dict(old_text="def read()", new_text="def parse_value()")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[proposal])
        updated = self.request("draft", id=key, index=api, instructions="Call it parse_value.")["items"]
        self.assertIn("+def parse_value()", updated[api]["diff"])
        self.assertEqual(updated[caller]["status"], "pending")
        self.assertNotIn("diff", updated[caller])
        with self.assertRaises(ValueError):
            self.request("apply", id=key, index=caller)
        self.complete.return_value = reply("Review the revised API before using this caller.")
        self.request("resume", id=key)
        revised = call("propose_change", dict(reason="Use the revised API.", edits=[
            dict(old_text="print(read())", new_text="print(parse_value())")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[revised])
        item = self.request("draft", id=key, index=caller)["items"][caller]
        self.assertIn("+def parse_value()", str(self.complete.call_args.args[0]))
        self.assertIn("+print(parse_value())", item["diff"])
        self.complete.return_value = reply("The revised drafts agree.")
        reviewed = self.request("resume", id=key)["items"]
        self.assertEqual(reviewed[api]["status"], "proposed")
        self.assertIn("+def parse_value()", reviewed[api]["diff"])
        self.assertEqual(reviewed[caller]["status"], "proposed")
        self.assertIn("+print(parse_value())", reviewed[caller]["diff"])

    def test_series_unmapped_dependency_prevents_automatic_caller_transfer(self):
        options = self.series()
        (self.dst / "api.py").write_bytes(b"\0unavailable")
        plan = self.request("plan", options=options)
        paths = [item["path"] for item in plan["items"]]
        api, caller = map(paths.index, ("api.py", "client.py"))
        self.assertFalse(plan["items"][api]["target"])
        abstain = call("propose_change", dict(reason="Map the API first."))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[abstain])
        item = self.request("draft", id=plan["id"], index=caller)["items"][caller]
        self.assertEqual(item["status"], "blocked")
        self.assertIn("Map the API first", item["reason"])
        self.assertNotIn("diff", item)

    def test_series_blocked_api_survives_skipping_an_unrelated_reversal(self):
        plan = self.request("plan", options=self.series())
        key = plan["id"]
        paths = [item["path"] for item in plan["items"]]
        api, caller, flag = map(paths.index, ("api.py", "client.py", "flag"))
        abstain = call("propose_change", dict(reason="Cannot preserve the old API."))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[abstain])
        self.request("draft", id=key, index=api, instructions="Keep the old API available.")
        self.complete.return_value = reply("Review the caller.")
        self.request("resume", id=key)
        self.request("skip", id=key, index=flag)
        resumed = self.request("resume", id=key)["items"]
        self.assertEqual(resumed[api]["status"], "blocked")
        self.assertIn("Cannot preserve", resumed[api]["reason"])
        abstain = call("propose_change", dict(reason="The caller requires the blocked API."))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[abstain])
        item = self.request("draft", id=key, index=caller)["items"][caller]
        self.assertEqual(item["status"], "blocked")
        self.assertNotIn("diff", item)
        self.assertEqual(self.target.read_bytes(), b"print(read())\n")

    def test_series_checks_a_diverged_api_before_drafting_its_caller(self):
        options = self.series()
        path = self.dst / "api.py"
        path.write_bytes(b"def parse_value(): return 1\r\n")
        plan = self.request("plan", options=options)
        key = plan["id"]
        caller = [item["path"] for item in plan["items"]].index("client.py")
        revised = call("propose_change", dict(reason="Use the existing API.", edits=[
            dict(old_text="print(read())", new_text="print(parse_value())")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[revised])
        item = self.request("draft", id=key, index=caller)["items"][caller]
        self.assertIn("def parse_value()", str(self.complete.call_args.args[0]))
        self.assertEqual(item["method"], "adapt")
        self.assertIn("+print(parse_value())", item["diff"])

        # A checkout that differs only in line endings needs no adaptation.
        path.write_bytes(b"def read(): return 1\r\n")
        self.complete.return_value = reply("Review the restored API.")
        self.request("replan", id=key)
        self.complete.reset_mock()
        item = self.request("draft", id=key, index=caller)["items"][caller]
        self.assertEqual(item["method"], "exact")
        self.complete.assert_not_called()

    def test_repeat_transfer_checks_actual_destination_and_complete_donor(self):
        original = b"units = 'ms'\n" + b"# unchanged\n" * 5 + b"timeout = 2\n"
        changed = original.replace(b"timeout = 2", b"timeout = 5")
        (self.src / "before").write_bytes(original)
        (self.src / "after").write_bytes(changed)
        self.target.write_bytes(original)
        key = self.request("plan", options=self.files)["id"]
        self.request("draft", id=key, index=0)
        self.request("apply", id=key, index=0, access=replace(self.access, approve=lambda *a: True))
        self.assertEqual(self.target.read_bytes(), changed)
        repeat = self.request("plan", options=self.files)
        self.assertIn(key, repeat["items"][0]["previous"])
        unchanged = self.request("draft", id=repeat["id"], index=0)
        self.assertEqual(unchanged["items"][0]["status"], "unchanged")

        self.target.write_bytes(original)
        reverted = self.request("plan", options=self.files)
        self.assertIn("changed", reverted["items"][0]["previous"])
        retry = self.request("draft", id=reverted["id"], index=0)
        self.assertEqual(retry["items"][0]["status"], "proposed")
        self.assertEqual(self.target.read_bytes(), original)

        # The same textual delta can describe a different behavior outside hunk context.
        (self.src / "before").write_bytes(original.replace(b"'ms'", b"'seconds'"))
        (self.src / "after").write_bytes(changed.replace(b"'ms'", b"'seconds'"))
        self.target.write_bytes(changed)
        different = self.request("plan", options=self.files)
        self.assertEqual(different["items"][0]["evidence"], repeat["items"][0]["evidence"])
        self.assertNotIn("previous", different["items"][0])

    def test_reimplementation_requires_target_constraints_and_a_test(self):
        key = self.request("plan", options=self.files)["id"]
        request = dict(id=key, index=0, strategy="reimplement")
        with self.assertRaises(ValueError):
            self.request("draft", **request)
        self.complete.assert_called_once()
        edits = [dict(old_text="timeout_ms = 2000", new_text="timeout_ms = 5 * 1000")]
        spec = dict(reason="Convert donor seconds to local units", edits=edits)
        evidence = dict(behavior="Allow five seconds", dependencies="No external library",
                        preserve="Keep the public variable", test="Assert timeout_ms equals 5000")
        self.complete.side_effect = [
            dict(role="assistant", content=None, tool_calls=[call("propose_change", values)])
            for values in (spec, dict(spec, **evidence))]
        instructions = "Preserve the existing name and ms scale"
        draft = self.request("draft", instructions=instructions, **request)
        self.assertIn(instructions, str(self.complete.call_args.args[0]))
        self.assertIn("Tool error", str(self.complete.call_args.args[0]))
        item, = draft["items"]
        self.assertEqual(item["method"], "reimplement")
        for value in evidence.values():
            self.assertIn(value, item["reason"])
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 2000\r\n")
        self.request("apply", id=key, index=0, access=replace(self.access, approve=lambda *a: True))
        self.assertEqual(self.target.read_bytes(), b"timeout_ms = 5 * 1000\r\n")
        self.assertEqual((self.src / "after").read_bytes(), b"timeout = 5\n")

    def test_incomplete_receipt_cannot_invalidate_the_next_plan(self):
        key = self.request("plan", options=self.files)["id"]
        with store.locked(self.access, key) as (record, save):
            old, = record["items"]
            old.update(status="saved", custom_draft=False, receipt=old["snapshot"])
            save()
        repeat = self.request("plan", options=self.files)
        item, = self.request("open", id=repeat["id"])["items"]
        self.assertIn("Review again", item["previous"])
        self.assertNotIn("receipt_method", store.load(self.access, repeat["id"])["items"][0])

    def test_previous_custom_draft_does_not_override_the_next_transfer(self):
        key = self.request("plan", options=self.files)["id"]
        proposal = call("propose_change", dict(reason="Respect the temporary cap.",
                                               edits=[dict(old_text="2000", new_text="3000")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[proposal])
        self.request("draft", id=key, index=0, instructions="Cap at 3 seconds for now.")
        self.request("apply", id=key, index=0, access=replace(self.access, approve=lambda *a: True))
        self.complete.return_value = reply("Use the full five seconds.")
        repeat = self.request("plan", options=self.files)
        proposal = call("propose_change", dict(reason="Convert seconds to milliseconds.",
                                               edits=[dict(old_text="3000", new_text="5000")]))
        self.complete.return_value = dict(role="assistant", content=None, tool_calls=[proposal])
        item, = self.request("draft", id=repeat["id"], index=0)["items"]
        self.assertEqual(item["status"], "proposed")
        self.assertIn(key, item["previous"])
        self.assertIn("+timeout_ms = 5000", item["diff"])

    def test_linked_worktree_preserves_partial_resolution_and_git_state(self):
        path = self.conflict()
        path.write_bytes(b"user edited this one\n")
        root = path.parent
        metadata = Path(self.git(root, "rev-parse", "--absolute-git-dir").decode())

        def snapshot():
            return (path.read_bytes(), self.git(root, "rev-parse", "HEAD", "MERGE_HEAD"),
                    (metadata / "index").read_bytes())

        before = snapshot()
        record = self.request("plan", options=dict(mode="active"))
        item, = record["items"]
        self.assertEqual(item["path"], path.name)
        for value in ("base value", "current value", "incoming value", "user edited this one"):
            self.assertIn(value, str(item))
            self.assertIn(value, str(self.complete.call_args_list))
        self.assertEqual(snapshot(), before)
