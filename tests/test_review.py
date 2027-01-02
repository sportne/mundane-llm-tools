"""Exercise commit reviews and check the schemas exposed to models.

Script replies against a repository with conflicting uncommitted changes.
Inspect the evidence sent to the model and how an incomplete review ends.
The same fixture enables Git tools when checking registrations across
chat, review and the optional services.
"""

import io
import json
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from mundane.__main__ import main, parse_args
from mundane.chat import prepare_chat
from mundane.diagnostics import Diagnostics
from mundane.history import History
from mundane.tools import tool_map
from mundane.tools.git import git_environment
from mundane.tools.review import ReadFile, review_tools
from mundane.tools.snapshot import LocalRepository
from mundane.workspace import open_local_review, prepare
from test_client import call, response
from test_git import GitFixture
from test_services import SETTINGS, TOKENS


class ReviewTests(GitFixture):
    def test_schema_for_every_registered_tool(self):
        access = replace(self.access, writable=(self.root,), write_approval="never")
        diagnostics = Diagnostics()
        with patch.dict(os.environ, TOKENS):
            chat = prepare_chat(prepare(access), diagnostics, SETTINGS, History(diagnostics.secrets))
        self.assertIn("edit_file", chat)
        self.assertIn("git_status", chat)
        self.assertIn("search_jira", chat)
        self.assertIn("search_history", chat)
        review = review_tools()
        with self.assertRaisesRegex(ValueError, "Duplicate tool name: git_diff"):
            tool_map([chat["git_diff"], review["git_diff"]])
        for tools in (chat, review):
            for name, tool in tools.items():
                with self.subTest(tool=name):
                    self.assertRegex(name, r"^[a-z][a-z0-9_]*\Z")
                    schema = tool.schema()["function"]
                    self.assertEqual(schema["name"], name)
                    self.assertFalse(schema["parameters"]["additionalProperties"])

    def review(self, responses, root=".", head=None, rounds=10, window=32768, mode=None):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="http://localhost/v1"\n'
                          f'[access]\nreadable_dirs=["{root}"]\nwritable_dirs=["."]')
        comparison = ["--" + mode] if mode else [self.base, head or self.head]
        argv = ["review", *comparison, "--workspace", str(self.root),
                "--config", str(config), "--max-rounds", str(rounds), "--context-window", str(window)]
        out, err = io.StringIO(), io.StringIO()
        with patch("urllib.request.OpenerDirector.open", side_effect=responses) as send:
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
        self.requests = [json.loads(c.args[0].data) for c in send.call_args_list]
        self.log = err.getvalue()
        self.output = out.getvalue()
        return code

    @patch("mundane.client.time.sleep")
    def test_report(self, sleep):
        report = "head:src/file.txt:1 now returns new, breaking the caller's assertion."
        replies = [
            response(calls=[call("git_diff", {"path": "src/file.txt"})]),
            ConnectionResetError(),
            response(calls=[call("git_read_file", {"revision": "head", "path": "src/caller.py"})]),
            response(calls=[call("write_file", {"path": "src/file.txt", "content": "bad"})]),
            response(report),
        ]
        self.assertEqual(self.review(replies), 0, self.log)
        self.assertEqual(self.output, report + "\n")
        self.assertEqual(self.requests[1], self.requests[2])
        self.assertEqual(self.log.count("Running git_diff"), 1)
        self.assertIn("Retrying", self.log)
        self.assertIn("Review complete", self.log)
        self.assertIn("base guidance", str(self.requests[0]))
        self.assertNotIn("head guidance", str(self.requests[0]))
        self.assertNotIn("uncommitted", str(self.requests))
        for req in self.requests:
            self.assertEqual(req["tools"], self.requests[0]["tools"])
        history = self.requests[-1]["messages"]
        self.assertIn("+new", history[3]["content"])
        self.assertIn("assert read_text", history[5]["content"])
        self.assertIn("unavailable", history[7]["content"])
        self.assertEqual((self.root / "src/file.txt").read_text(), "uncommitted\n")

    def test_empty_review_without_credentials(self):
        config = self.root / "config.toml"
        config.write_text('[model]\nname="test"\nbase_url="https://model.invalid"\n'
                          'api_key_env="TEST_UNUSED_MODEL_KEY"\n[access]\nreadable_dirs=["src"]\n')
        out = io.StringIO()
        with (patch.dict(os.environ, TEST_UNUSED_MODEL_KEY=""), redirect_stdout(out),
              redirect_stderr(io.StringIO()), patch("mundane.__main__.Client") as client):
            code = main(["review", self.base, self.base, "--workspace", str(self.root), "--config", str(config)])
        client.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("restricted to src", out.getvalue())
        self.assertIn("No changes", out.getvalue())

    def test_empty_and_restricted(self):
        self.assertEqual(self.review([], root="src", head=self.base), 0)
        self.assertFalse(self.requests)
        self.assertIn("restricted to src", self.output)
        self.assertIn("No changes", self.output)
        self.assertEqual(self.review([response("Done")], root="src"), 0)
        self.assertNotIn("base guidance", str(self.requests))
        self.assertNotIn("outside.txt", str(self.requests))
        self.assertIn("restricted to src", self.output)

    def test_unusable_guidance_does_not_block_review_of_other_files(self):
        access = replace(self.access, readable=(self.root,))
        for contents, reason in ((b"\0binary", "Binary"), (b"a" * 4_000_001, "exceeds")):
            with self.subTest(reason=reason):
                (self.root / "AGENTS.md").write_bytes(contents)
                self.git("add", "AGENTS.md")
                self.git("commit", "-qm", "invalid guidance")
                workspace = prepare(access, "HEAD", self.base)
                self.assertIn("src/file.txt", workspace.changed)
                self.assertEqual(workspace.guidance, "")
                with self.assertRaisesRegex(ValueError, reason):
                    workspace.context.read("base", "AGENTS.md")

    def test_local_modes_use_one_version_for_diff_read_search_and_citations(self):
        target = self.root / "src/file.txt"
        # Keep the unchanged tail so the first patch page contains the regression
        # rather than 1,501 deletions before the first added line.
        tail = b"long content\n" * 1499
        target.write_bytes(b"regression\nstaged context\n" + tail)
        self.git("add", "src/file.txt")
        target.write_bytes(b"corrected\nworking context\n" + tail)
        (self.root / "AGENTS.md").write_bytes(b"not HEAD guidance\n")
        self.git("add", "AGENTS.md")
        index = self.root / ".git/index"
        before = index.read_bytes(), target.read_bytes()
        for mode, source, context in (("staged", "regression", "staged context"),
                                      ("uncommitted", "corrected", "working context")):
            with self.subTest(mode=mode):
                report = "Checked `head:src/file.txt:2`."
                replies = [response(calls=[
                    call("git_diff", {"path": "src/file.txt"}, "patch"),
                    call("git_read_file", {"revision": "head", "path": "src/file.txt"}, "source"),
                    call("git_search", {"revision": "head", "query": context, "path": "src"}, "search"),
                ]), response(report)]
                self.assertEqual(self.review(replies, mode=mode), 0, self.log)
                self.assertIn(report, self.output)
                task = self.requests[0]["messages"][-1]["content"]
                self.assertIn("Repository guidance from HEAD AGENTS.md:\nhead guidance", task)
                self.assertNotIn("not HEAD guidance", task)
                self.assertEqual({tool["function"]["name"] for tool in self.requests[0]["tools"]},
                                 {"git_diff", "git_changed_files", "git_read_file", "git_search"})
                results = {m["tool_call_id"]: m["content"] for m in self.requests[-1]["messages"]
                           if m["role"] == "tool"}
                self.assertIn("+" + source, results["patch"])
                self.assertIn("2: " + context, results["source"])
                self.assertIn("src/file.txt:2:" + context, results["search"])
                self.assertEqual((index.read_bytes(), target.read_bytes()), before)

    def test_local_additions_deletions_exclusions_and_empty_scope(self):
        target = self.root / "src/file.txt"
        self.git("restore", "--", "src/file.txt")
        self.git("update-index", "--skip-worktree", "src/link")
        (self.root / "src/untracked.txt").write_bytes(b"not part of either comparison\n")
        (self.root / "private.txt").write_bytes(b"outside readable roots\n")
        self.git("add", "private.txt")
        for mode in ("staged", "uncommitted"):
            self.assertEqual(self.review([], root="src", mode=mode), 0, self.log)
            self.assertFalse(self.requests)
            self.assertIn("No changes in the permitted scope", self.output)
        (self.root / "src/added.txt").write_bytes(b"staged addition\n")
        self.git("add", "src/added.txt")
        (self.root / "src/added.txt").write_bytes(b"edited addition\n")
        (self.root / "src/intent.txt").write_bytes(b"only intent to add\n")
        self.git("add", "-N", "src/intent.txt")
        target.unlink()
        for mode, statuses, new in (
            ("staged", {"A\tsrc/added.txt"}, "staged addition"),
            ("uncommitted", {"A\tsrc/added.txt", "D\tsrc/file.txt", "A\tsrc/intent.txt"}, "edited addition"),
        ):
            with self.subTest(mode=mode), open_local_review(self.access, mode) as workspace:
                repo = workspace.context
                self.assertEqual(set(workspace.changed.splitlines()), statuses)
                self.assertIn("+" + new, repo.diff("src/added.txt"))
                self.assertIn("1: " + new, repo.read("head", "src/added.txt"))
                for path in ("private.txt", "src/untracked.txt"):
                    with self.assertRaises((PermissionError, ValueError)):
                        repo.read("head", path)
                self.assertEqual(repo.search("head", "outside readable roots"), "(no lines)")
        self.git("add", "-u", "src/file.txt")
        with open_local_review(self.access, "staged") as workspace:
            self.assertIn("D\tsrc/file.txt", workspace.changed)
            self.assertIn("1: new", workspace.context.read("base", "src/file.txt"))

    def test_clean_autocrlf_checkout_and_head_attributes_without_filters(self):
        self.git("restore", "--", "src/file.txt")
        self.git("update-index", "--skip-worktree", "src/link")
        attrs = self.root / ".gitattributes"
        attrs.write_bytes(b"src/force.txt text eol=crlf\nsrc/raw.dat -text -diff\n")
        force, raw, legacy = (self.root / "src" / name for name in ("force.txt", "raw.dat", "legacy.txt"))
        force.write_bytes(b"one\ntwo\n")
        raw.write_bytes(b"\0one\r\ntwo\r\n")
        # Explicit bytes reproduce an existing CRLF index blob on every OS.
        legacy.write_bytes(b"already\r\ncommitted\r\n")
        self.git("add", ".gitattributes", "src/force.txt", "src/raw.dat", "src/legacy.txt")
        self.git("commit", "-qm", "Record HEAD attributes")
        self.git("config", "core.autocrlf", "true")
        # Force checkout to write the files again instead of using stat-cache matches.
        (self.root / "src/file.txt").unlink()
        force.unlink()
        self.git("restore", "--", "src/file.txt", "src/force.txt")
        self.assertIn(b"\r\n", (self.root / "src/file.txt").read_bytes())
        self.assertEqual(force.read_bytes(), b"one\r\ntwo\r\n")
        self.assertEqual(legacy.read_bytes(), b"already\r\ncommitted\r\n")
        self.assertEqual(self.git("diff", "HEAD", "--no-ext-diff", "--no-textconv", "--", "src"), "")
        self.assertEqual(self.review([], root="src", mode="uncommitted"), 0, self.log)
        self.assertFalse(self.requests)
        # Git for Windows often inherits autocrlf from outside the checkout.
        self.git("config", "--unset", "core.autocrlf")
        home = self.root / "fake-home"
        home.mkdir()
        (home / ".gitconfig").write_text("[core]\n  autocrlf = true\n")
        with patch.dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home)):
            self.assertEqual(self.review([], root="src", mode="uncommitted"), 0, self.log)
            self.assertFalse(self.requests)
        self.git("config", "core.autocrlf", "true")
        # Neither index nor working-tree attributes may replace HEAD's rules.
        attrs.write_bytes(b"src/force.txt -text -diff\nsrc/raw.dat text diff\n")
        self.git("add", ".gitattributes")
        attrs.write_bytes(b"* -text -diff\n")
        force.write_bytes(b"one\r\ncorrected\r\n")
        raw.write_bytes(b"\0one\ntwo\n")
        legacy.write_bytes(b"already\r\nedited\r\n")
        changed = {"M\tsrc/force.txt", "M\tsrc/raw.dat", "M\tsrc/legacy.txt"}
        for access, expected in ((self.access, changed), (replace(self.access, readable=(self.root,)),
                                                          changed | {"M\t.gitattributes"})):
            with self.subTest(roots=access.readable), open_local_review(access, "uncommitted") as workspace:
                repo = workspace.context
                self.assertEqual(set(workspace.changed.splitlines()), expected)
                self.assertIn(r"+edited\r", repo.diff("src/legacy.txt"))
                self.assertIn("+corrected", repo.diff("src/force.txt"))
                self.assertNotIn("\\r", repo.diff("src/force.txt"))
                self.assertIn("2: corrected", repo.read("head", "src/force.txt"))
                self.assertIn("Binary files", repo.diff("src/raw.dat"))
                with self.assertRaisesRegex(ValueError, "Binary"):
                    repo.read("head", "src/raw.dat")

    def test_working_tree_encoding_converts_bytes_that_match_index_blob(self):
        self.git("restore", "--", "src/file.txt")
        self.git("update-index", "--skip-worktree", "src/link")
        name = "src/encoded.txt"
        target = self.root / name
        target.write_bytes(b"AB")
        self.git("add", name)
        self.git("commit", "-qm", "Record raw bytes")
        (self.root / ".gitattributes").write_bytes(b"src/encoded.txt working-tree-encoding=UTF-16LE\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "Assign encoding without renormalizing")
        recorded = self.git("rev-parse", ":" + name)
        self.assertEqual(self.git("hash-object", "--no-filters", name), recorded)
        self.assertNotEqual(self.git("hash-object", "--path=" + name, name), recorded)

        index = self.root / ".git/index"
        before = index.read_bytes(), target.read_bytes()
        with open_local_review(self.access, "staged") as workspace:
            self.assertFalse(workspace.changed)
        with open_local_review(self.access, "uncommitted") as workspace:
            self.assertEqual(workspace.changed.strip(), "M\t" + name)
            self.assertIn("1: AB", workspace.context.read("base", name))
            self.assertIn("1: \u4241", workspace.context.read("head", name))
        self.assertEqual((index.read_bytes(), target.read_bytes()), before)

    def test_working_tree_refuses_external_filters_but_staged_reads_the_recorded_blob(self):
        attrs = self.root / ".gitattributes"
        attrs.write_bytes(b"src/file.txt filter=review-test\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "Assign an external filter")
        target = self.root / "src/file.txt"
        target.write_bytes(b"staged filtered content\n")
        self.git("add", "src/file.txt")  # No driver is configured yet.
        target.write_bytes(b"working bytes\n")
        index = self.root / ".git/index"
        before = index.read_bytes(), target.read_bytes()
        for configured in (False, True):
            if configured:
                self.git("config", "filter.review-test.clean", "exit 1")
                self.git("config", "filter.review-test.required", "true")
            with self.subTest(configured=configured):
                self.assertEqual(self.review([], root="src", mode="uncommitted"), 1)
                self.assertIn("external clean filter: src/file.txt", self.log)
                self.assertFalse(self.requests)
        with open_local_review(self.access, "staged") as workspace:
            self.assertIn("1: staged filtered content", workspace.context.read("head", "src/file.txt"))
        self.assertEqual((index.read_bytes(), target.read_bytes()), before)

    def test_working_tree_refuses_submodule_state_but_staged_shows_gitlinks(self):
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},src/module")
        self.git("commit", "-qm", "Record a gitlink")
        self.git("update-index", "--cacheinfo", f"160000,{self.head},src/module")
        with open_local_review(self.access, "staged") as workspace:
            self.assertIn("+Subproject commit " + self.head, workspace.context.diff("src/module"))
        self.assertEqual(self.review([], root="src", mode="uncommitted"), 1)
        self.assertIn("does not capture submodule state: src/module", self.log)
        self.assertFalse(self.requests)

    def test_working_capture_limits_stop_before_model_and_leave_staged_usable(self):
        target = self.root / "src/file.txt"
        target.write_bytes(b"small staged version\n")
        self.git("add", "src/file.txt")
        target.write_bytes(b"working version\n" * 25)
        for limit, message in (("MAX_CAPTURE_FILE", "file exceeds"), ("MAX_CAPTURE_COPY", "capture copy limit"),
                               ("MAX_CAPTURE_SCAN", "capture scan limit")):
            with self.subTest(limit=limit), patch("mundane.tools.snapshot." + limit, 256):
                self.assertEqual(self.review([], root="src", mode="uncommitted"), 1)
                self.assertIn(message, self.log)
                self.assertFalse(self.requests)
                with open_local_review(self.access, "staged") as workspace:
                    self.assertIn("1: small staged version", workspace.context.read("head", "src/file.txt"))

    def test_local_review_refuses_unsupported_names_only_in_scope(self):
        for folder in (self.root, self.root / "src"):
            filename = folder / "new\u00a0menu.py"
            filename.write_bytes(b"new file\n")
            self.git("add", filename.relative_to(self.root).as_posix())
            for mode in ("staged", "uncommitted"):
                if folder == self.root:
                    with open_local_review(self.access, mode) as workspace:
                        self.assertNotIn("menu.py", workspace.changed)
                else:
                    with self.assertRaisesRegex(ValueError, "cannot represent"):
                        with open_local_review(self.access, mode):
                            self.fail("unsupported path silently omitted")

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive checkout")
    def test_local_review_detects_stale_directory_spelling(self):
        self.git("add", "src/file.txt")
        (self.root / "src").rename(self.root / "Temp")
        (self.root / "Temp").rename(self.root / "SRC")
        access = replace(self.access, readable=(self.root / "SRC",))
        for mode in ("staged", "uncommitted"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "Path case differs"):
                with open_local_review(access, mode):
                    self.fail("case mismatch silently dropped tracked files")

    def test_head_attributes_can_change_an_exact_raw_match(self):
        self.git("config", "core.autocrlf", "false")
        (self.root / "src/alpha.txt").write_bytes(b"alpha\r\n")
        (self.root / "src/id.txt").write_bytes(b"$Id: expanded $\n")
        self.git("add", "src/alpha.txt", "src/id.txt")
        self.git("commit", "-qm", "Raw bytes")
        (self.root / ".gitattributes").write_bytes(
            b"src/alpha.txt text eol=lf\nsrc/id.txt ident\nsrc/file.txt -filter\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "Change conversion rules")
        with open_local_review(self.access, "uncommitted") as workspace:
            self.assertIn("M\tsrc/alpha.txt", workspace.changed)
            self.assertIn("M\tsrc/id.txt", workspace.changed)
            self.assertIn("1: $Id$", workspace.context.read("head", "src/id.txt"))

    def test_named_filter_distinct_from_boolean_attribute(self):
        (self.root / ".gitattributes").write_bytes(b"src/file.txt filter=set\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "Use a driver named set")
        with self.assertRaisesRegex(ValueError, "external clean filter"):
            with open_local_review(self.access, "uncommitted"):
                self.fail("filter name confused with boolean attribute")

    def test_working_review_of_windows_executable_extensions(self):
        target = self.root / "src/build.cmd"
        target.write_bytes(b"echo original\n")
        self.git("add", "src/build.cmd")
        self.git("commit", "-qm", "Add command file")
        with open_local_review(self.access, "uncommitted") as workspace:
            self.assertNotIn("build.cmd", workspace.changed)
        target.write_bytes(b"echo revised\n")
        with open_local_review(self.access, "uncommitted") as workspace:
            self.assertIn("M\tsrc/build.cmd", workspace.changed)
            self.assertIn("+echo revised", workspace.context.diff("src/build.cmd"))

    def test_windows_path_and_handle_ctime_can_disagree_but_handle_changes_abort(self):
        target = self.root / "src/file.txt"
        target.write_bytes(b"modified file\n")
        original = target.lstat()
        for changes in (False, True):
            calls = 0

            def fstat(fd):
                nonlocal calls
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != (original.st_dev, original.st_ino):
                    return info
                calls += 1
                fields = {k: getattr(info, k) for k in ("st_dev", "st_ino", "st_mode", "st_nlink",
                                                        "st_size", "st_mtime_ns")}
                return SimpleNamespace(**fields, st_ctime_ns=original.st_ctime_ns + 1 + (calls if changes else 0))

            windows = SimpleNamespace(**(vars(os) | {"name": "nt", "fstat": fstat}))
            with self.subTest(changes=changes), patch("mundane.tools.snapshot.os", windows):
                if changes:
                    with self.assertRaisesRegex(ValueError, "evidence changed"):
                        with open_local_review(self.access, "uncommitted"):
                            self.fail("a changed handle was accepted")
                else:
                    with open_local_review(self.access, "uncommitted") as workspace:
                        self.assertIn("1: modified file", workspace.context.read("head", "src/file.txt"))
                self.assertGreaterEqual(calls, 2)

    def test_changes_between_capture_passes_require_retry(self):
        original = LocalRepository.capture
        for mode in ("staged", "uncommitted"):
            with self.subTest(mode=mode):
                target = self.root / "src/file.txt"
                target.write_bytes(b"first pass\n")
                self.git("add", "src/file.txt")

                def capture(repo, selected):
                    result = original(repo, selected)
                    target.write_bytes(b"second pass\n")
                    if selected == "staged":
                        self.git("add", "src/file.txt")
                    return result

                with patch.object(LocalRepository, "capture", capture):
                    self.assertEqual(self.review([], mode=mode), 1)
                self.assertIn("evidence changed", self.log)
                self.assertFalse(self.requests)

    def test_local_flags_and_repository_errors(self):
        for args in ([], ["HEAD"], ["HEAD", "HEAD", "--staged"], ["--staged", "--uncommitted"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
                parse_args(["review", *args])
            self.assertEqual(exit.exception.code, 2)
        target = self.root / "src/file.txt"
        self.git("update-index", "--force-remove", "src/file.txt")
        oid = self.git("hash-object", "-w", str(target))
        # Install an unmerged stage without depending on merge strategy or branch names.
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.root, env=git_environment(),
                       input=f"100644 {oid} 2\tsrc/file.txt\n".encode(), check=True)
        for mode in ("staged", "uncommitted"):
            self.assertEqual(self.review([], mode=mode), 1)
            self.assertIn("Resolve and stage", self.log)
            self.assertFalse(self.requests)
        self.git("symbolic-ref", "HEAD", "refs/heads/empty-review-fixture")
        self.assertEqual(self.review([], mode="staged"), 1)
        self.assertIn("Make an initial commit", self.log)
        self.assertFalse(self.requests)

    def test_incomplete(self):
        def diff():
            return response(calls=[call("git_diff", {})])
        self.assertEqual(self.review([diff()], rounds=1), 1)
        self.assertIn("round limit", self.log)
        self.assertEqual(self.output, "")
        self.assertEqual(self.review([diff(), diff(), diff()]), 1)
        self.assertIn("without progress", self.log)
        self.assertIn("Repeated result", self.requests[-1]["messages"][-1]["content"])
        self.assertEqual(self.review([response("partial", finish="length")]), 1)
        self.assertEqual(self.output, "")

    def test_compact_one_review(self):
        replies = [
            response(calls=[call("git_diff", {"path": "src/file.txt"})]),
            response(calls=[call("git_read_file", {"revision": "head", "path": "src/file.txt"}, "two")]),
            response("Notes"), response("Final report"),
        ]
        self.assertEqual(self.review(replies, window=8700), 0, self.log)
        self.assertEqual(self.log.count("Running git_diff"), 1)
        self.assertEqual(self.log.count("Running git_read_file"), 1)
        self.assertNotIn("tools", self.requests[2])
        messages = self.requests[-1]["messages"]
        self.assertIn(self.base, messages[2]["content"])
        self.assertIn(self.head, messages[2]["content"])
        self.assertEqual(messages[-2]["tool_calls"][0]["id"], "two")
        self.assertEqual(messages[-1]["tool_call_id"], "two")


class SchemaTests(unittest.TestCase):
    def test_schema(self):
        reader = ReadFile()
        params = reader.schema()["function"]["parameters"]
        self.assertEqual(params["required"], ["revision", "path"])
        valid = {"revision": "head", "path": "src/file.txt"}
        self.assertEqual(reader.validate(valid).start, 1)
        for invalid in ({}, dict(valid, typo=3), dict(valid, start=True), dict(valid, path=3)):
            with self.assertRaises(ValueError):
                reader.validate(invalid)
