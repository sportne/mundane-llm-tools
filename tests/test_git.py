"""Check Git execution and scope using disposable repositories.

GitFixture creates two revisions, a rename across a read boundary and a
conflicting working copy for other tests to reuse. Inspect command arguments
and returned evidence to catch option parsing and revision mix-ups.
"""

import io
import os
import re
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mundane.access import Access
from mundane.diagnostics import open_trace
from mundane.tools.filesystem import chat_tools
from mundane.tools.git import Repository, WorkingTree, find_git


class DiscoveryTests(unittest.TestCase):
    def test_absolute_entries_only_and_no_writable_candidates(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        writable = root / "writable"
        trusted = root / "trusted"
        name = "git.exe" if os.name == "nt" else "git"
        for folder in (writable, trusted):
            folder.mkdir()
            (folder / name).touch(mode=0o755)
        (root / "git.cmd").touch()
        with chdir(writable), patch.dict(os.environ, {"PATHEXT": ".CMD;.EXE"}):
            os.environ["PATH"] = os.pathsep.join(["", ".", "../trusted", str(root), str(writable)])
            with self.assertRaisesRegex(RuntimeError, "Git executable"):
                find_git([writable])
            os.environ["PATH"] += os.pathsep + str(trusted)
            self.assertEqual(find_git([writable]), str(trusted / name))

    def test_rejects_resolved_target_in_writable_root(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        folder = root / "writable"
        folder.mkdir()
        (folder / ("git.exe" if os.name == "nt" else "git")).touch(mode=0o755)
        alias = root / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(folder), str(alias))
        else:
            alias.symlink_to(folder, target_is_directory=True)
        with patch.dict(os.environ, {"PATH": str(alias)}):
            with self.assertRaises(RuntimeError):
                find_git([folder])


class GitFixture(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        src = self.root / "src"
        src.mkdir()
        self.git("init", "-q")
        (self.root / "outside.txt").write_text("private evidence\n")
        (self.root / "AGENTS.md").write_text("base guidance\n")
        (src / "file.txt").write_text("old\n")
        (src / "caller.py").write_text("assert read_text() == 'old'\n")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        self.base = self.git("rev-parse", "HEAD")
        self.git("mv", "outside.txt", "src/moved.txt")
        (self.root / "AGENTS.md").write_text("head guidance\n")
        (src / "file.txt").write_text("new\n" + "long content\n" * 1500)
        self.git("add", ".")
        oid = self.git("hash-object", "-w", "AGENTS.md")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},src/link")
        self.git("commit", "-qm", "rename outside.txt")
        self.head = self.git("rev-parse", "HEAD")
        (src / "file.txt").write_text("uncommitted\n")
        self.access = Access(self.root, (src,), (), self.root / "config.toml")


class GitTests(GitFixture):
    def live_output(self, tree, operation):
        if operation == "files":
            visible, _ = tree.working_files(tree.roots)
            return "\n".join(visible)
        return tree.run(operation, paths=tree.roots)

    @unittest.skipUnless(os.name == "nt", "Git for Windows follows junctions")
    def test_git_checks_junctions_before_inspecting_working_tree(self):
        import _winapi
        src = self.root / "src"
        folder = src / "library"
        folder.mkdir()
        (folder / "data").write_text("tracked")
        self.git("add", "src/library/data")
        tree = WorkingTree(self.access)
        folder.rename(self.root / "saved")
        private = self.root / "private"
        private.mkdir()
        (private / "data").write_text("restricted")
        _winapi.CreateJunction(str(private), str(folder))
        with patch("subprocess.run") as launch:
            for op in ("status", "unstaged", "files"):
                with self.subTest(operation=op), self.assertRaises(PermissionError):
                    self.live_output(tree, op)
            launch.assert_not_called()
        self.assertIn("tracked", tree.run("staged", paths=tree.roots))
        self.assertIn("uncommitted", tree.run("unstaged", paths=["src/file.txt"]))

    def test_active_trace_is_excluded_from_live_git_operations(self):
        target = self.root / "src/trace[1].jsonl"
        target.write_text("tracked")
        self.git("add", "--", "src/trace[1].jsonl")
        target.unlink()
        (target.parent / "trace1.jsonl").write_text("ordinary")
        access = replace(self.access, writable=self.access.readable)
        with redirect_stderr(io.StringIO()), open_trace(access, target) as trace:
            print("private trace", file=trace, flush=True)
            tree = WorkingTree(replace(access, trace=target))
            for op in ("files", "status", "unstaged"):
                with self.subTest(operation=op):
                    output = self.live_output(tree, op)
                    self.assertNotIn(target.name, output)
                    self.assertNotIn("private trace", output)
                    self.assertIn("file.txt", output)
            self.assertIn("trace1.jsonl", tree.run("status", paths=tree.roots))

    def test_hard_links_hidden_from_live_git_but_not_snapshots(self):
        target = self.root / "src/file.txt"
        target.write_text(self.git("show", "HEAD:src/file.txt").replace("new", "staged text", 1) + "\n")
        self.git("add", "src/file.txt")
        target.unlink()
        private = self.root / "outside.txt"
        private.write_text("private evidence")
        target.hardlink_to(private)
        (self.root / "src/caller.py").write_text("ordinary change\n")
        tree = WorkingTree(self.access)
        for op in ("files", "status", "unstaged"):
            with self.subTest(operation=op):
                result = self.live_output(tree, op)
                self.assertNotIn("file.txt", result)
                self.assertNotIn("private evidence", result)
                self.assertIn("caller.py", result)
        tool = chat_tools(self.access)["git_diff"]
        for path in (".", "src/file.txt"):
            args = tool.validate({"staged": True, "path": path})
            self.assertIn("staged text", tool.execute(self.access, args))
        for path in ("outside.txt", "src/../outside.txt", "src/.git/data"):
            with self.assertRaises(PermissionError):
                tool.execute(self.access, tool.validate({"staged": True, "path": path}))
        repo = Repository(self.access, self.base, self.head)
        self.assertIn("+new", repo.diff("src/file.txt"))
        self.assertIn("1: new", repo.read("head", "src/file.txt"))

    @unittest.skipUnless(os.name == "nt", "Windows index and disk names can differ in case")
    def test_exclusions_use_git_spelling_for_hard_links_and_trace(self):
        src = self.root / "src"
        for name in ("TRACE.jsonl", "P\u00dcBLIC.txt"):
            (src / name).write_text("tracked")
            self.git("add", "src/" + name)
            (src / name).unlink()
        private = self.root / "private"
        private.write_text("private marker")
        (src / "p\u00fcblic.txt").hardlink_to(private)
        trace = src / "trace.jsonl"
        trace.write_text("private marker")
        tree = WorkingTree(replace(self.access, trace=trace))
        for op in ("files", "status", "unstaged"):
            with self.subTest(operation=op):
                output = self.live_output(tree, op).lower()
                self.assertNotIn("trace.jsonl", output)
                self.assertNotIn("p\u00fcblic.txt", output)
                self.assertNotIn("private marker", output)
                self.assertIn("file.txt", output)

    def test_ignored_hard_links_do_not_fill_git_arguments(self):
        ignored = self.root / "src/build"
        ignored.mkdir()
        (self.root / ".gitignore").write_text("build/\n")
        (ignored / "original").write_text("ignored")
        (ignored / "copy").hardlink_to(ignored / "original")
        tree = WorkingTree(self.access)
        with patch("subprocess.run", wraps=subprocess.run) as launch:
            for op in ("files", "status", "unstaged"):
                self.assertIn("file.txt", self.live_output(tree, op))
            for call in launch.call_args_list:
                self.assertFalse(any("src/build/" in arg for arg in call.args[0]))

    def test_reserved_filename_is_excluded_from_live_and_historical_git(self):
        name = "src/.mundane-llm-tools"
        target = self.root / name
        target.write_text("session marker")
        tree = WorkingTree(self.access)
        self.assertNotIn(name, tree.run("status", paths=tree.roots))
        self.git("add", "--", name)
        self.git("commit", "-qm", "reserved name")
        repo = Repository(self.access, self.head, "HEAD")
        self.assertFalse(repo.diff(names=True))
        self.assertFalse(repo.diff())
        self.assertNotIn("session marker", repo.search("head", "marker"))
        self.assertNotIn(repo.head[:7], repo.history())

    def test_session_directories_excluded_from_git_tools(self):
        name = "src/.mundane-llm-tools/private.json"
        snapshot = self.root / name
        snapshot.parent.mkdir()
        snapshot.write_text("session contents")
        self.git("add", "--", name)
        self.git("commit", "-qm", "saved session")
        snapshot.write_text("changed session contents")
        repo = Repository(self.access, self.head, "HEAD")
        with self.assertRaises(PermissionError):
            repo.read("head", name)
        self.assertFalse(repo.diff())
        self.assertFalse(repo.diff(names=True))
        self.assertNotIn("private.json", repo.search("head", "session"))
        self.assertNotIn(repo.head[:7], repo.history())
        for operation in ("status", "unstaged", "files"):
            output = self.live_output(repo, operation)
            self.assertNotIn("private.json", output)
            self.assertIn("file.txt", output)

    def test_unrecognized_commands_and_untrusted_ids_never_launch(self):
        git = WorkingTree(self.access)
        with patch("subprocess.run") as launch:
            for op, kwargs in (("unknown", {}), ("--option", {}), ("resolve", {"ref": "-bad"}),
                               ("blob", {"oid": "--bad"}), ("size", {"oid": "a" * 39}),
                               ("status", {"paths": []}),
                               ("patch", {"paths": git.roots, "commits": (self.head, "-bad")}),
                               ("search", {"paths": git.roots, "oid": self.head, "query": "one\ntwo"})):
                with self.subTest(operation=op), self.assertRaises(ValueError):
                    git.run(op, **kwargs)
            with self.assertRaises(TypeError):
                git.run("status", "--extra")
            launch.assert_not_called()

    def test_invalid_git_output_is_never_reused_as_an_argument(self):
        repo = Repository(self.access, self.base, self.head)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, b"100644 blob --invalid\tsrc/file.txt\0")) as launch:
            with self.assertRaisesRegex(ValueError, "object ID"):
                repo.read("head", "src/file.txt")
            launch.assert_called_once()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, b"--invalid\n")) as launch:
            with self.assertRaisesRegex(ValueError, "object ID"):
                repo.resolve("HEAD")
            launch.assert_called_once()

    def test_literal_operands_and_fixed_executable(self):
        access = replace(self.access, readable=(self.root,))
        name = "--sample [ab].txt"
        query = "--sample-option"
        path = self.root / name
        path.write_text(query + "\n")
        self.git("add", "--", name)
        self.git("commit", "-qm", "test literal names")
        path.write_text("updated\n")
        expected = find_git(access.writable)
        with patch("mundane.tools.git.find_git", wraps=find_git) as resolve:
            tools = chat_tools(access)
            with patch.dict(os.environ, {"PATH": str(self.root), "GIT_TEST_UNUSED": "secret"}), \
                    patch("subprocess.run", wraps=subprocess.run) as launch:
                for tool_name in ("git_status", "git_diff", "find_files", "search_text", "list_directory"):
                    values = {"path": name}
                    if tool_name == "find_files":
                        values["pattern"] = "*.txt"
                    elif tool_name == "search_text":
                        values["query"] = "updated"
                    elif tool_name == "list_directory":
                        values = {}
                    tool = tools[tool_name]
                    self.assertIn(name, tool.execute(access, tool.validate(values)))
                resolve.assert_called_once()
                self.assertTrue(launch.called)
                for call in launch.call_args_list:
                    argv = call.args[0]
                    self.assertEqual(argv[0], expected)
                    self.assertFalse(call.kwargs["shell"])
                    self.assertNotIn("GIT_TEST_UNUSED", call.kwargs["env"])
                    if "check-ignore" in argv:
                        self.assertIn(name.encode() + b"\0", call.kwargs["input"])
                    else:
                        self.assertEqual(argv[argv.index("--") + 1], ":(literal)" + name)
                        self.assertIn(":(exclude,icase,glob)**/.mundane-llm-tools", argv)
                        self.assertIn(":(exclude,icase,glob)**/.mundane-llm-tools/**", argv)

        repo = Repository(access, self.head, "HEAD")
        with patch("subprocess.run", wraps=subprocess.run) as launch:
            self.assertIn(query, repo.search("head", query, name))
            argv = launch.call_args.args[0]
            start = argv.index("-e")
            self.assertEqual(argv[start:start + 5], ["-e", query, repo.head, "--", ":(literal)" + name])
            self.assertIn(query, repo.read("head", name))
            self.assertIn(query, repo.diff(name))
            self.assertIn("test literal names", repo.history(name))
        self.assertEqual(path.read_text(), "updated\n")

    def test_review_ignores_uncommitted_attributes_outside_scope(self):
        repo = Repository(self.access, self.base, self.head)
        (self.root / ".gitattributes").write_text("*.txt -diff\n")
        self.assertIn("+new", repo.diff("src/file.txt"))
        self.assertIn("1:old", repo.search("base", "old", "src/file.txt"))
        self.assertIn("1:new", repo.search("head", "new", "src/file.txt"))

    def test_review_uses_head_attributes_for_diff_and_searched_revision_for_grep(self):
        (self.root / ".gitattributes").write_text("*.txt -diff\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "treat text as binary")
        (self.root / ".gitattributes").write_text("*.txt diff\n")
        repo = Repository(self.access, self.base, "HEAD")
        self.assertIn("Binary files", repo.diff("src/file.txt"))
        self.assertIn("1:old", repo.search("base", "old", "src/file.txt"))
        self.assertNotIn("1:new", repo.search("head", "new", "src/file.txt"))

    def test_unsupported_attribute_pinning_stops_review(self):
        repo = Repository(self.access, self.base, self.head)
        failure = subprocess.CompletedProcess([], 129, b"", b"unknown option: --attr-source=")
        with patch("subprocess.run", return_value=failure) as launch:
            with self.assertRaisesRegex(ValueError, "Upgrade Git"):
                repo.diff(names=True)
            launch.assert_called_once()

    def test_revisions(self):
        repo = Repository(self.access, self.base[:12], "HEAD")
        self.assertEqual(repo.base, self.base)
        self.assertIn("1: old", repo.read("base", "src/file.txt"))
        self.assertIn("1501: long content", repo.read("head", "src/file.txt", 1501))
        self.assertIn(f"{self.head}:src/file.txt:1:new", repo.search("head", "new"))
        self.assertNotIn("uncommitted", repo.search("head", "uncommitted"))
        diff = repo.diff("src/file.txt")
        self.assertIn("+new", diff)
        self.assertIn("repeat with start=", diff)
        self.assertIn("+long content", repo.diff("src/file.txt", 1000))
        self.assertNotIn("outside.txt", repo.diff(names=True))
        self.assertNotIn("outside.txt", repo.history())
        self.assertIn(self.head[:7], repo.history())

    def test_following_diff_page_markers_reconstructs_the_scoped_patch(self):
        for name in ("a.txt", "z.txt"):
            (self.root / "src" / name).write_text("".join(f"{name} line {n}\n" for n in range(1200)))
        self.git("add", "src/a.txt", "src/z.txt")
        self.git("commit", "-qm", "add distinct lines around the original change")
        repo = Repository(self.access, self.base, "HEAD")
        expected = self.git("diff", "--no-renames", self.base, "HEAD", "--", "src").splitlines()
        lines = []
        start = 1
        while True:
            page = repo.diff(start=start).splitlines()
            marker = re.fullmatch(r"\[More available: repeat with start=(\d+)\]", page[-1])
            if not marker:
                lines.extend(page)
                break
            lines.extend(page[:-1])
            next_start = int(marker[1])
            self.assertGreater(next_start, start)
            self.assertLessEqual(next_start, len(expected))
            self.assertEqual(next_start, len(lines) + 1)
            start = next_start
        self.assertGreater(start, 1)
        self.assertEqual(lines, expected)

    def test_forbidden(self):
        repo = Repository(self.access, self.base, self.head)
        for path in ("outside.txt", "src/../outside.txt", ":/outside.txt", "SRC/file.txt"):
            with self.assertRaises(PermissionError):
                repo.diff(path)
        for ref in ("badref", "--help", "HEAD~1"):
            with self.assertRaises(ValueError):
                repo.resolve(ref)
        with self.assertRaises(ValueError):
            repo.read("head", "src/link")
        with self.assertRaises(ValueError):
            repo.read("other", "src/file.txt")
        self.assertNotIn("private", repo.search("base", "private"))
