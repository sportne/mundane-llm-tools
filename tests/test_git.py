"""Check Git execution and scope using disposable repositories.

GitFixture creates two revisions, a rename across a read boundary and a
conflicting working copy for other tests to reuse. Inspect command arguments
and returned evidence to catch option parsing and revision mix-ups.
"""

import io
import os
import re
import subprocess
import unittest
from contextlib import chdir, redirect_stderr
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from mundane.access import Access
from mundane.diagnostics import open_trace
from mundane.interaction import Cancelled, using
from mundane.tools import page
from mundane.tools.filesystem import chat_tools
from mundane.tools.git import Repository, WorkingTree, find_git, git_environment, page_patch
from scratch import scratch_workspace
from test_access import link_directory


class DiscoveryTests(unittest.TestCase):
    def test_page_skips_early_lines_and_only_strips_cr_before_lf(self):
        text = "skip\n" * 100000 + "one\r\n\nthree\u2028four\rfive\r"
        self.assertEqual(page(text, 100001, numbered=True),
                         "100001: one\n100002: \n100003: three\u2028four\rfive\r")
        self.assertEqual(page(text, 100004), "(no lines)")
        self.assertEqual(page("a" * 1000000 + "\nnext", 1, limit=32),
                         "a" * 32 + " [long line truncated]\n[More available: repeat with start=2]")

    def test_patch_escaping_depends_on_carriage_returns_on_later_pages(self):
        text = "\\path\n" + "x" * 12000 + "\nend\r\n"
        self.assertTrue(page_patch(text, 1).endswith("\n\\\\path\n[More available: repeat with start=2]"))
        self.assertTrue(page_patch(text, 3).endswith("\nend\\r"))

    def test_git_environment_is_fresh_and_drops_untrusted_settings(self):
        with patch.dict(os.environ, GIT_DIR="other", GIT_ALLOW_PROTOCOL="file", API_TOKEN="secret"):
            first = git_environment()
            first.update(GIT_DIR="scratch", GIT_TERMINAL_PROMPT="1")
            second = git_environment()
        self.assertFalse(second.keys() & {"GIT_DIR", "GIT_ALLOW_PROTOCOL", "API_TOKEN"})
        self.assertEqual(second["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(second["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(second["GIT_NO_LAZY_FETCH"], "1")

    def test_absolute_entries_only_and_no_writable_candidates(self):
        root = self.enterContext(scratch_workspace())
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
        root = self.enterContext(scratch_workspace())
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
        self.root = self.enterContext(scratch_workspace())
        src = self.root / "src"
        src.mkdir()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.root / "outside.txt").write_text("private evidence\n", newline="\n")
        (self.root / "AGENTS.md").write_text("base guidance\n")
        (src / "file.txt").write_text("old\n", newline="\n")
        (src / "caller.py").write_text("assert read_text() == 'old'\n")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        self.base = self.git("rev-parse", "HEAD")
        self.git("mv", "outside.txt", "src/moved.txt")
        (self.root / "AGENTS.md").write_text("head guidance\n", newline="\n")
        (src / "file.txt").write_text("new\n" + "long content\n" * 1500, newline="\n")
        self.git("add", ".")
        oid = self.git("hash-object", "-w", "AGENTS.md")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},src/link")
        self.git("commit", "-qm", "rename outside.txt")
        self.head = self.git("rev-parse", "HEAD")
        (src / "file.txt").write_text("uncommitted\n")
        self.access = Access(self.root, (src,), (), self.root / "config.toml")


class GitTests(GitFixture):
    def test_single_file_search_skips_git_even_for_ignored_files(self):
        tools = chat_tools(self.access)
        search = tools["search_text"]
        (self.root / ".gitignore").write_text("src/ignored.txt\n")
        for path in ("src/file.txt", "src/new.txt", "src/ignored.txt"):
            with self.subTest(path=path), patch.object(search.git, "_invoke", side_effect=AssertionError):
                file = self.root / path
                file.write_bytes(b"hit\r\nbetween\r\nhit\r\n")
                args = search.validate(dict(path=path, query="hit", context=1, start=2))
                self.assertTrue(search.execute(self.access, args).endswith(f"{path}\n  2: between\n> 3: hit"))
                file.write_text("hit changed\n")
                args = search.validate(dict(path=path, query="hit", view="files"))
                self.assertTrue(search.execute(self.access, args).endswith(f"{path} | 1 matching line | 1"))
        for scope in (".", "src"):
            results = search.execute(self.access, search.validate(dict(path=scope, query="changed")))
            self.assertIn("src/file.txt", results)
            self.assertIn("src/new.txt", results)
            self.assertNotIn("src/ignored.txt", results)
        find = tools["find_files"]
        args = find.validate(dict(path="src/ignored.txt", pattern="*.txt"))
        self.assertNotIn("ignored.txt", find.execute(self.access, args))

    def test_direct_search_skips_nontext_and_oversized_files_and_observes_stop(self):
        search = chat_tools(self.access)["search_text"]
        path = self.root / "src/file.txt"
        args = search.validate(dict(path="src/file.txt", query="hit"))
        with patch.object(search.git, "_invoke", side_effect=AssertionError):
            for content in (b"hit\n\x00", b"hit\n\xff", b"hit\n" + b"x" * 4_000_000):
                path.write_bytes(content)
                self.assertTrue(search.execute(self.access, args).endswith("(no lines)"))
            stop = Event()
            stop.set()
            with using(None, stop), self.assertRaises(Cancelled):
                search.execute(self.access, args)

    def test_single_file_search_enforces_current_grants_and_link_exclusions(self):
        src = self.root / "src"
        tool = chat_tools(self.access)["search_text"]
        args = tool.validate(dict(query="uncommitted", path="src/file.txt"))
        self.assertIn("uncommitted", tool.execute(self.access, args))
        for access in (replace(self.access, readable=()), replace(self.access, trace=src / "file.txt")):
            with self.assertRaises(PermissionError):
                tool.execute(access, args)
        (src / "alias.txt").hardlink_to(src / "file.txt")
        with self.assertRaises(PermissionError):
            tool.execute(self.access, args)
        folder = src / "real"
        folder.mkdir()
        (folder / "linked.txt").write_text("hit")
        link_directory(folder, src / "linkdir")
        with self.assertRaisesRegex(ValueError, "skips links"):
            tool.execute(self.access, tool.validate(dict(query="hit", path="src/linkdir/linked.txt")))

    @unittest.skipUnless(os.name == "nt", "Windows uses a separate index probe")
    def test_tracked_file_skips_untracked_scan_only_while_regular(self):
        tree = WorkingTree(self.access)
        name = "src/file.txt"
        with patch.object(tree, "_invoke", wraps=tree._invoke) as invoke:
            self.assertEqual(list(tree.working_files([name])), [name])
            self.assertEqual(invoke.call_count, 1)
            self.assertIn("--cached", invoke.call_args.args[0])
        path = self.root / name
        path.unlink()
        path.mkdir()
        (path / "new.txt").write_text("new")
        self.assertEqual(list(tree.working_files([name])), [name + "/new.txt"])
        self.assertEqual(list(tree.working_files([name + "/new.txt"])), [name + "/new.txt"])

    def test_ownership_hint_keeps_diagnostics_private_and_direct_reads_available(self):
        tools = chat_tools(self.access)
        failure = subprocess.CompletedProcess([], 128, stderr=b"fatal: detected dubious ownership in repository "
                                                             b"at 'private-path'\nsecret diagnostic")
        with patch("subprocess.run", return_value=failure):
            status = tools["git_status"]
            with self.assertRaisesRegex(ValueError, "ownership") as raised:
                status.execute(self.access, status.validate({}))
            self.assertNotIn("private-path", str(raised.exception))
            self.assertNotIn("secret diagnostic", str(raised.exception))
            read = tools["read_file"]
            self.assertIn("uncommitted", read.execute(self.access, read.validate({"path": "src/file.txt"})))

    def live_output(self, tree, operation):
        if operation == "files":
            return "\n".join(tree.working_files(tree.roots))
        if operation == "status":
            return tree.status(tree.roots)
        return tree.working_diff(tree.roots)

    def test_find_checks_directories_but_not_each_match(self):
        find = chat_tools(self.access)["find_files"]
        for pattern in ("caller.py", "src/*.py"):
            with self.subTest(pattern=pattern), patch.object(
                Access, "check_read", autospec=True, side_effect=Access.check_read
            ) as read:
                result = find.execute(self.access, find.validate({"pattern": pattern}))
                self.assertEqual(result, "src/caller.py")
                self.assertEqual({call.args[1] for call in read.call_args_list}, {"src"})

    def test_git_rechecks_directories_between_calls_and_reports_deletions(self):
        tree = WorkingTree(self.access)
        folder = self.root / "src/sub"
        folder.mkdir()
        for name in ("first", "second"):
            (folder / name).write_text("tracked")
        self.git("add", "src/sub")
        with patch.object(Access, "check_read", autospec=True, side_effect=Access.check_read) as read:
            visible = list(tree.working_files(tree.roots))
            self.assertIn("src/sub/first", visible)
            self.assertIn("src/sub/second", visible)
            self.assertEqual([call.args[1] for call in read.call_args_list].count("src/sub"), 1)
            (folder / "first").unlink()
            (self.root / "private-copy").hardlink_to(folder / "second")
            visible = list(tree.working_files(tree.roots))
            self.assertNotIn("src/sub/first", visible)
            self.assertIn("src/sub/second", visible)
            self.assertEqual([call.args[1] for call in read.call_args_list].count("src/sub"), 2)
            status = tree.status(tree.roots)
            self.assertIn("src/sub/first", status)
            self.assertIn("src/sub/second", status)
            self.assertNotIn("src/sub/second", [call.args[1] for call in read.call_args_list])

    def test_discovery_skips_replaced_directory_but_committed_reads_still_work(self):
        tracked = self.root / "src/tracked"
        tracked.mkdir()
        (tracked / "item.txt").write_text("committed")
        self.git("add", "src/tracked")
        self.git("commit", "-qm", "tracked directory")
        moved = self.root / "src/moved"
        tracked.rename(moved)
        (moved / "item.txt").write_text("live")
        link_directory(moved, tracked)
        find = chat_tools(self.access)["find_files"]
        args = find.validate({"path": "src/tracked", "pattern": "item.txt"})
        with self.assertRaisesRegex(ValueError, "direct path"):
            find.execute(self.access, args)
        if os.name != "nt":  # Windows refuses a broader Git scan with a junction.
            self.assertEqual(find.execute(self.access, find.validate({"pattern": "item.txt"})),
                             "src/moved/item.txt")
        repo = Repository(self.access, self.head, "HEAD")
        self.assertIn("1: committed", repo.read("head", "src/tracked/item.txt"))

    def test_status_checks_scope_and_diff_checks_each_changed_file(self):
        folder = self.root / "src/group"
        folder.mkdir()
        for name in ("unchanged", "changed", "hidden"):
            (folder / name).write_text("original")
        self.git("add", "src/group")
        self.git("commit", "-qm", "group")
        (folder / "changed").write_bytes(b"visible change\n")
        (folder / "hidden").write_bytes(b"private change\n")
        (self.root / "private").hardlink_to(folder / "hidden")
        (folder / "new file").touch()
        tree = WorkingTree(self.access)
        paths = ["src/group"]
        with (patch.object(Access, "check_read", autospec=True, side_effect=Access.check_read) as read,
              patch.object(tree, "_invoke", wraps=tree._invoke) as invoke):
            status = tree.status(paths)
            self.assertIn("?? src/group/new file", status)
            self.assertIn(" M src/group/changed", status)
            self.assertIn(" M src/group/hidden", status)
            read.assert_called_once_with(self.access, "src/group", deleted=True)
            diff = tree.working_diff(paths)
            self.assertIn("+visible change", diff)
            self.assertNotIn("private change", diff)
            self.assertNotIn("src/group/unchanged", [call.args[1] for call in read.call_args_list])
            commands = [call.args[0] for call in invoke.call_args_list]
            self.assertEqual([cmd[0] for cmd in commands], ["status", "diff", "diff"])
            self.assertIn("--name-only", commands[1])
            self.assertIn(":(literal)src/group/changed", commands[2])
            self.assertNotIn(":(literal)src/group", commands[2])
            self.assertNotIn(":(literal)src/group/hidden", commands[2])

    @unittest.skipIf(os.name == "nt", "Windows forbids newlines in filenames")
    def test_filename_cannot_add_a_fake_result_line(self):
        (self.root / "src/extra\n?? fabricated").touch()
        tools = chat_tools(self.access)
        for name, args in (("git_status", {}), ("find_files", {"pattern": "*"}),
                           ("list_directory", {"path": "src"})):
            with self.subTest(tool=name):
                tool = tools[name]
                output = tool.execute(self.access, tool.validate(args))
                self.assertIn("file.txt", output)
                self.assertNotIn("fabricated", output)

    @unittest.skipIf(os.name == "nt", "Windows forbids colons in filenames")
    def test_listing_treats_leading_colons_as_literal_names(self):
        (self.root / ".gitignore").write_text(":ignored\n")
        (self.root / ":ignored").touch()
        (self.root / ":(glob)*").touch()
        access = replace(self.access, readable=(self.root,))
        listing = chat_tools(access)["list_directory"]
        names = listing.execute(access, listing.validate({})).splitlines()
        self.assertIn("AGENTS.md", names)
        self.assertIn(":(glob)*", names)
        self.assertNotIn(":ignored", names)

    def test_no_permitted_change_never_requests_a_patch(self):
        folder = self.root / "src/group"
        folder.mkdir()
        file = folder / "only"
        file.write_text("original")
        self.git("add", "src/group")
        self.git("commit", "-qm", "one file")
        tree = WorkingTree(self.access)
        for hidden in (False, True):
            if hidden:
                file.write_bytes(b"private change\n")
                (self.root / "private").hardlink_to(file)
            with self.subTest(hidden=hidden), patch.object(tree, "_invoke", wraps=tree._invoke) as invoke:
                self.assertEqual(tree.working_diff(["src/group"]), "")
                invoke.assert_called_once()
                self.assertIn("--name-only", invoke.call_args.args[0])
            self.assertEqual(tree.status(["src/group"]), " M src/group/only" if hidden else "")

    def test_unstaged_diff_keeps_deletions_when_file_replaces_directory(self):
        folder = self.root / "src/replaced"
        folder.mkdir()
        child = folder / "child.txt"
        child.write_text("original child\n")
        self.git("add", "src/replaced")
        child.unlink()
        folder.rmdir()
        folder.write_text("untracked replacement\n")

        tree = WorkingTree(self.access)
        diff = tree.working_diff(["src/replaced"])
        self.assertIn("src/replaced/child.txt", diff)
        self.assertIn("-original child", diff)
        self.assertNotIn("untracked replacement", diff)

    def test_nested_workspace_keeps_deleted_paths_relative_and_scoped(self):
        src = self.root / "src"
        folder = src / "old files"
        folder.mkdir()
        removed = folder / "item [1].txt"
        removed.write_text("previous text")
        self.git("add", "src/old files")
        self.git("commit", "-qm", "nested")
        removed.unlink()
        folder.rmdir()
        (self.root / "AGENTS.md").write_text("outside change")
        access = replace(self.access, workspace=src)
        tree = WorkingTree(access)
        for result in (tree.status(tree.roots), tree.working_diff(tree.roots)):
            self.assertIn("old files/item [1].txt", result)
            self.assertNotIn("src/", result)
            self.assertNotIn("AGENTS.md", result)

        tools = chat_tools(access)
        path = "old files/item [1].txt"
        for name in ("git_status", "git_diff"):
            tool = tools[name]
            result = tool.execute(access, tool.validate({"path": path}))
            self.assertIn(path, result)
            if name == "git_diff":
                self.assertIn("-previous text", result)
            with self.assertRaises(PermissionError):
                tool.execute(access, tool.validate({"path": "../AGENTS.md"}))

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
        self.assertIn("tracked", tree.working_diff(tree.roots, staged=True))
        self.assertIn("uncommitted", tree.working_diff(["src/file.txt"]))

    def test_trace_name_is_visible_but_contents_are_excluded(self):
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
                    self.assertEqual(target.name in output, op != "unstaged")
                    self.assertNotIn("private trace", output)
                    self.assertIn("file.txt", output)
            self.assertIn("trace1.jsonl", tree.status(tree.roots))

    def test_hard_link_name_is_visible_but_only_snapshots_supply_contents(self):
        target = self.root / "src/file.txt"
        target.write_text(self.git("show", "HEAD:src/file.txt").replace("new", "staged text", 1) + "\n",
                          newline="\n")
        self.git("add", "src/file.txt")
        target.unlink()
        private = self.root / "outside.txt"
        private.write_text("hard-link-only marker")
        target.hardlink_to(private)
        (self.root / "src/caller.py").write_text("ordinary change\n")
        tree = WorkingTree(self.access)
        for op in ("files", "status", "unstaged"):
            with self.subTest(operation=op):
                result = self.live_output(tree, op)
                self.assertEqual("file.txt" in result, op != "unstaged")
                self.assertNotIn("hard-link-only marker", result)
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

    @unittest.skipUnless(os.name == "nt", "Case-insensitive Windows working tree")
    def test_discovery_handles_parent_case_without_widening_grants(self):
        access = replace(self.access, readable=(self.root,))
        tools = chat_tools(access)
        find = tools["find_files"]
        search = tools["search_text"]
        self.assertIn("src/file.txt", find.execute(access, find.validate({"path": "SRC", "pattern": "*.txt"})))
        with self.assertRaises(PermissionError):
            self.access.check_read("SRC")
        (self.root / "src").rename(self.root / "Src")
        self.assertIn("uncommitted", search.execute(access, search.validate({"query": "uncommitted"})))
        direct = search.validate({"path": "src/file.txt", "query": "uncommitted"})
        self.assertIn("Src/file.txt:1: uncommitted", search.execute(access, direct))
        with self.assertRaises(PermissionError):
            search.execute(self.access, direct)  # The original grant has stale spelling.
        for path in ("src", "Src"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Git index"):
                search.execute(access, search.validate({"path": path, "query": "uncommitted"}))
        narrowed = replace(access, readable=(self.root / "Src",))
        with self.assertRaisesRegex(ValueError, "Git index"):
            list(WorkingTree(narrowed).working_files(["Src"]))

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
                self.assertEqual("trace.jsonl" in output, op != "unstaged")
                self.assertEqual("p\u00fcblic.txt" in output, op != "unstaged")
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
        self.assertNotIn(name, tree.status(tree.roots))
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
                               ("merge-base", {"commits": ("--bad", self.head)}),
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
        with patch.object(WorkingTree, "run", side_effect=["", self.base, self.head, "--invalid\n"]):
            with self.assertRaisesRegex(ValueError, "object ID"):
                Repository(self.access, self.base, self.head, merge_base=True)

    def test_merge_base_pins_one_ancestor_for_all_review_tools(self):
        # Siblings with identical trees have no tip-to-tip changes.
        sibling = self.git("commit-tree", "HEAD^{tree}", "-p", self.base, "-m", "sibling")
        direct = Repository(self.access, sibling, "HEAD")
        self.assertEqual(direct.base, sibling)
        self.assertFalse(direct.diff(names=True))
        repo = Repository(self.access, sibling, "HEAD", merge_base=True)
        self.assertEqual((repo.base, repo.head), (self.base, self.head))
        self.assertIn("src/file.txt", repo.diff(names=True))
        self.assertNotIn("outside.txt", repo.diff(names=True))
        self.assertIn("-old", repo.diff("src/file.txt"))
        self.assertIn("1: old", repo.read("base", "src/file.txt"))
        self.assertIn(f"{self.base}:src/file.txt:1:old", repo.search("base", "old"))
        self.assertIn(self.head[:7], repo.history())

    def test_merge_base_requires_a_unique_common_ancestor(self):
        tree = "HEAD^{tree}"
        other = self.git("commit-tree", tree, "-m", "unrelated root")
        with self.assertRaisesRegex(ValueError, "No common ancestor.*Branch tips"):
            Repository(self.access, other, "HEAD", merge_base=True)
        self.assertEqual(Repository(self.access, other, "HEAD").base, other)
        # Two independent merges of the same parents have two best ancestors.
        first = self.git("commit-tree", tree, "-p", self.head, "-p", other, "-m", "first merge")
        second = self.git("commit-tree", tree, "-p", other, "-p", self.head, "-m", "second merge")
        with self.assertRaisesRegex(ValueError, "Multiple best common ancestors.*Branch tips"):
            Repository(self.access, first, second, merge_base=True)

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
                        prefix = ":(literal)"
                        if os.name == "nt" and "ls-files" in argv and "--cached" in argv:
                            self.assertNotIn("--others", argv)
                            prefix = ":(literal,icase)"
                        self.assertEqual(argv[argv.index("--") + 1], prefix + name)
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

    def test_numbered_reads_and_search_use_gits_lf_boundaries(self):
        name = "src/lines.txt"
        (self.root / name).write_bytes("one\ftwo\u2028three\rfour\r\nneedle\n".encode())
        self.git("add", name)
        self.git("commit", "-qm", "add unusual separators")
        repo = Repository(self.access, self.head, "HEAD")
        tools = chat_tools(self.access)
        read = tools["read_file"]
        search = tools["search_text"]
        expected = "1: one\ftwo\u2028three\rfour\n2: needle"
        self.assertTrue(repo.read("head", name).endswith(expected))
        self.assertTrue(read.execute(self.access, read.validate({"path": name})).endswith(expected))
        self.assertIn(name + ":2:needle", repo.search("head", "needle"))
        self.assertIn(name + ":2: needle", search.execute(self.access, search.validate({"query": "needle"})))

    def test_patches_distinguish_line_endings_and_literal_escapes(self):
        name = "src/lines.txt"
        path = self.root / name
        (self.root / ".gitattributes").write_text("*.txt -text\n")
        path.write_bytes(b"one\r\ntwo\\r\n")
        self.git("add", ".gitattributes", name)
        self.git("commit", "-qm", "add mixed line endings")
        path.write_bytes(b"one\ntwo\r\n")
        diff = chat_tools(self.access)["git_diff"]
        expected = "-one\\r\n-two\\\\r\n+one\n+two\\r"
        for staged in (False, True):
            if staged:
                self.git("add", name)
            args = diff.validate({"path": name, "staged": staged})
            self.assertIn(expected, diff.execute(self.access, args))
        self.git("commit", "-qm", "change line endings")
        repo = Repository(self.access, self.git("rev-parse", "HEAD^"), "HEAD")
        patch = repo.diff(name)
        self.assertIn(expected, patch)
        label, _, lines = patch.split("\n", 2)
        self.assertIn(r"\r", label)
        self.assertIn(r"\\", label)
        self.assertEqual(repo.diff(name, start=2), label + "\n" + lines)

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
            lines = "".join(f"{name} line {n}\n" for n in range(1200))
            (self.root / "src" / name).write_text(lines, newline="\n")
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
