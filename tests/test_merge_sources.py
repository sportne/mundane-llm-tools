"""Exercise change intake against real, disposable Git snapshots and raw diffs."""

import difflib
import json
import os
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import patch

from mundane.access import Access
from mundane.interaction import Cancelled
from mundane.merge import git_sources, sources
from mundane.merge.host import Files
from scratch import scratch_workspace


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.access = Access(self.root, (self.root,), (), None)

    def read(self, text):
        return sources.collect(self.access, dict(mode="text", text=text))[1]

    def test_complete_diffs(self):
        for before, after in (("a\nb\n", "a\nc\n"), ("a\nb\n", "a\n"), ("a\n", "a\nb\n")):
            for generate in (difflib.context_diff, difflib.unified_diff):
                with self.subTest(before=before, after=after, generate=generate):
                    raw = "".join(generate(before.splitlines(True), after.splitlines(True), "a/file", "b/file"))
                    item, = self.read(raw)
                    self.assertEqual(item["path"], "file")
                    self.assertEqual(item["edits"], [dict(old_text=before, new_text=after)])
        item, = self.read("3,4c3\n< old\n< older\n---\n> new\n")
        self.assertEqual(item["edits"], [dict(old_text="old\nolder\n", new_text="new\n")])
        self.assertNotIn("edits", self.read("0a1\n> x\n")[0])
        self.assertNotIn("edits", self.read("@@ -1,0 +2 @@\n+only\n")[0])

    def test_generated_diff_preserves_non_lf_characters_and_unterminated_lines(self):
        before = "one\rtwo\u2028three\r\nend"
        after = "one\rtwo\u2028three\r\nlast"
        item, = self.read(sources.difference("file", before, after))
        self.assertEqual(item["edits"], [dict(old_text=before, new_text=after)])

    def test_identical_large_files_are_review_only(self):
        for name in ("a", "b"):
            (self.root / name).write_bytes(b"same\n" * 5000)
        _, (item,) = sources.collect(self.access, dict(mode="files", before="a", after="b"))
        self.assertEqual((item["kind"], item["evidence"]), ("review", "Identical files."))

    def test_headers_boundaries_and_no_final_newline(self):
        raw = ("diff --git a/a b/a\nindex 3d..4f 100644\n--- a/a\n+++ b/a\n"
               "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n\\ No newline at end of file\n"
               "--- a/a b\n+++ b/a b\n@@ -1 +1 @@\n-α\r\n+β\r\n")
        first, second = self.read(raw)
        self.assertEqual(first["edits"], [dict(old_text="old", new_text="new")])
        self.assertEqual(second["path"], "a b")
        self.assertEqual(second["edits"], [dict(old_text="α\r\n", new_text="β\r\n")])
        self.assertNotIn("edits", self.read("@@ -1 +1 @@\n-a\n+b")[0])

    def test_more_hunks_after_end_of_file_cannot_offer_an_exact_transfer(self):
        text = ("@@ -1 +1 @@\n-end\n\\ No newline at end of file\n+END\n"
                "@@ -3 +3 @@\n-start\n+START\n")
        item, = self.read(text)
        self.assertEqual(item["kind"], "decision")
        self.assertIn(text, item["evidence"])
        self.assertNotIn("edits", item)

    def test_ordinary_labels_require_mapping_without_losing_the_edits(self):
        raw = ("--- old/limits.ini\t2026-01-01\n+++ new/limits.ini\t2026-01-02\n"
               "@@ -1 +1 @@\n-seconds=2\n+seconds=5\n")
        for prefix in ("", "diff -u old/limits.ini new/limits.ini\n"):
            item, = self.read(prefix + raw)
            self.assertEqual((item["kind"], item["path"]), ("transfer", ""))
            self.assertEqual(item["edits"], [dict(old_text="seconds=2\n", new_text="seconds=5\n")])
            self.assertIn("destination path", item["evidence"])

    def test_unsupported_git_sections_do_not_hide_later_files(self):
        unsupported = [
            "diff --cc conflict\n@@@ -1,2 -1,2 +1,2 @@@\n",
            "diff --combined conflict\n@@@ -1,2 -1,2 +1,2 @@@\n",
            "diff --git a/old b/new\nsimilarity index 100%\nrename from old\nrename to new\n",
            "diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+x\n",
            "diff --git a/x b/x\ndeleted file mode 100644\n--- a/x\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n",
            "diff --git a/run b/run\nold mode 100644\nnew mode 100755\n",
            "diff --git a/u b/u\n--- a/u\n+++ b/u\n@@ -1,2 +1 @@\n-unfinished\n",
        ]
        valid = "diff --git a/keep b/keep\n--- a/keep\n+++ b/keep\n@@ -1 +1 @@\n-x\n+y\n"
        first, *decisions, change = self.read(valid.replace("keep", "other") + "".join(unsupported) + valid)
        self.assertEqual((first["kind"], first["path"]), ("transfer", "other"))
        self.assertEqual(len(decisions), len(unsupported))
        for raw, item in zip(unsupported, decisions):
            self.assertEqual(item["kind"], "decision")
            self.assertTrue(item["evidence"].endswith(raw))
            self.assertNotIn("edits", item)
        self.assertEqual((change["kind"], change["path"]), ("transfer", "keep"))
        self.assertEqual(change["edits"], [dict(old_text="x\n", new_text="y\n")])

    def test_incomplete_unsafe_or_ambiguous_data_stays_visible(self):
        for raw in ("--- a/../x\n+++ b/../x\n", "--- ../x\n+++ src/a\n", "--- a/.git/c\n+++ b/.git/c\n",
                    "diff --git a/x b/y\n--- a/x\n+++ b/y\n",
                    "diff --git a/z b/z\n--- a/f\n+++ b/f\n", "--- /dev/null\n+++ b/file\n"):
            with self.subTest(raw=raw):
                item, = self.read(raw + "@@ -1 +1 @@\n-old\n+new\n")
                self.assertEqual(item["kind"], "decision")
                self.assertIn(raw, item["evidence"])
                self.assertNotIn("edits", item)
        for raw in ("@@ -2,3 +2 @@\n-old\n+new\n", "2c2\n< missing\n", "@@ -1 +1 @@\n-a\n+b\n+extra\n"):
            item, = self.read(raw)
            self.assertIn(raw, item["evidence"])
            self.assertNotIn("edits", item)
        item, = self.read("Change 2 seconds to 5 seconds.")
        self.assertEqual(item["kind"], "transfer")
        self.assertEqual(item["path"], "")

    def test_implicit_target_cannot_be_one_of_the_inputs(self):
        (self.root / "old").write_bytes(b"before")
        (self.root / "new").write_bytes(b"after")
        files = Files(self.access)
        options = dict(mode="files", before="old", after="new")
        item, = files.collect(options)["items"]
        self.assertEqual(item["target"], "")
        self.assertIn("separate", item["reason"])
        with self.assertRaisesRegex(ValueError, "separate"):
            files.collect(dict(options, target="new"))

    def test_files_and_patch_paths_follow_grants(self):
        (self.root / "a").write_bytes(b"before")
        (self.root / "b").write_bytes(b"after")
        (self.root / "patch").write_bytes(b"1c1\n< before\n---\n> after\n")
        _, (item,) = sources.collect(self.access, dict(mode="files", before="a", after="b"))
        self.assertEqual((item["before"], item["after"]), ("before", "after"))
        self.assertEqual(item["evidence"].count("No newline"), 2)
        _, (item,) = sources.collect(self.access, dict(mode="text", patch="patch"))
        self.assertIn("edits", item)
        with self.assertRaises(PermissionError):
            sources.collect(replace(self.access, readable=()), dict(mode="text", patch="patch"))


class GitSources(unittest.TestCase):
    def git(self, *args, conflict=False):
        result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                 "-c", "commit.gpgsign=false", *args], cwd=self.repo, capture_output=True,
                                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        self.assertEqual(result.returncode, 1 if conflict else 0, result.stderr)
        return result.stdout.decode().strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.repo = self.root / "project"
        self.src = self.repo / "src"
        self.src.mkdir(parents=True)
        self.path = self.src / "file"
        self.path.write_bytes(b"base\n")
        (self.repo / "private").write_bytes(b"hidden content")
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.autocrlf", "false")
        self.base = self.commit("base")
        self.access = Access(self.root, (self.src,), (self.src,), None)

    def collect(self, mode, **kwargs):
        return sources.collect(self.access, dict(mode=mode, source="project", **kwargs))

    def diverge(self):
        self.git("checkout", "-qb", "side")
        self.path.write_bytes(b"theirs\n")
        self.commit("side")
        self.git("checkout", "-q", "main")
        self.path.write_bytes(b"ours\n")
        self.commit("main")

    def test_scoped_root_commit_and_net_change(self):
        _, (item,) = self.collect("commit", head=self.base)
        self.assertEqual(item["path"], "src/file")
        self.assertIsNone(item["before"])
        self.assertTrue(item["create"])
        self.assertEqual(item["after"], "base\n")
        self.path.write_bytes(b"new\n")
        (self.repo / "private").write_bytes(b"hidden change\n")
        (self.src / "binary").write_bytes(b"a\0b")
        self.commit("changes")
        self.path.write_bytes(b"local only")
        title, items = self.collect("compare", base=self.base, head="HEAD")
        self.assertIn("Net comparison", title)
        self.assertNotIn("hidden", str(items))
        binary, change = items
        self.assertEqual(binary["kind"], "decision")
        self.assertEqual((change["before"], change["after"]), ("base\n", "new\n"))
        with self.assertRaises(ValueError):
            self.collect("commit", head="--config")
        self.access = replace(self.access, trace=self.path)
        with self.assertRaisesRegex(PermissionError, "trace"):
            self.collect("compare", base=self.base, head="HEAD")

    def test_comparison_batches_distinct_blobs_and_skips_oversized_content(self):
        for i in range(12):
            (self.src / f"sample{i}").write_bytes(f"before {i}\n".encode())
        base = self.commit("before")
        for i in range(12):
            (self.src / f"sample{i}").write_bytes(b"shared\r\n")
        self.path.unlink()
        (self.src / "bad").write_bytes(b"\xff\n")
        (self.src / "huge").write_bytes(b"a" * 4_000_001)
        self.commit("after")
        with patch("subprocess.run", wraps=subprocess.run) as run:
            _, items = self.collect("compare", base=base, head="HEAD")
        calls = [call for call in run.call_args_list if "cat-file" in call.args[0]]
        self.assertEqual(len(calls), 2)
        # 12 originals, one shared result, a deletion, invalid UTF-8 and an oversized blob.
        sizes, contents = (call.kwargs["input"].splitlines() for call in calls)
        self.assertEqual((len(sizes), len(contents)), (16, 15))
        by_path = {item["path"]: item for item in items}
        for name in ("bad", "huge", "file"):
            self.assertEqual(by_path["src/" + name]["kind"], "decision")
        for i in range(12):
            item = by_path[f"src/sample{i}"]
            self.assertEqual((item["before"], item["after"]), (f"before {i}\n", "shared\r\n"))

    def test_series_charges_reused_blobs_for_each_step_and_the_net_comparison(self):
        self.path.write_bytes(b"one\n")
        first = self.commit("one")
        self.path.write_bytes(b"two\n")
        self.commit("two")
        repo = git_sources.Source(self.access, "project")
        options = dict(base=first, head="HEAD")
        # base->one, one->two and base->two cost 9, 8 and 9 bytes.
        repo.remaining = 25
        with self.assertRaisesRegex(ValueError, "16 MB"):
            git_sources.series(repo, options)
        repo.remaining = 26
        _, (item,) = git_sources.series(repo, options)
        self.assertEqual(repo.remaining, 0)
        self.assertEqual((item["before"], item["after"]), ("base\n", "two\n"))
        self.assertIn("-one", item["evidence"])

    def test_branch_and_merged_review(self):
        self.diverge()
        title, (item,) = self.collect("branches", base="main", head="side")
        self.assertIn("Mergeability unknown", title)
        self.assertEqual(item["kind"], "review")
        self.assertIn("+ours", item["evidence"])
        self.assertIn("+theirs", item["evidence"])
        self.git("merge", "side", conflict=True)
        self.path.write_bytes(b"both\n")
        self.commit("resolve")
        _, (item,) = self.collect("merged", head="HEAD")
        self.assertIn("-ours", item["evidence"])
        self.assertIn("-theirs", item["evidence"])
        with self.assertRaisesRegex(ValueError, "parent"):
            self.collect("commit", head="HEAD")
        _, (item,) = self.collect("commit", head="HEAD", parent="2")
        self.assertEqual(item["before"], "theirs\n")

    def test_active_index_and_working_state_guard(self):
        self.diverge()
        self.git("merge", "side", conflict=True)
        index = self.repo / ".git" / "index"
        original = index.read_bytes()
        _, (item,) = self.collect("active")
        self.assertEqual(item["path"], "project/src/file")
        self.assertEqual(item["kind"], "conflict")
        self.assertEqual([item[k] for k in ("base", "ours", "theirs")], ["base\n", "ours\n", "theirs\n"])
        sources.check_active(self.access, json.loads(json.dumps(item)))
        sources.check_active(replace(self.access, writable=(), write_approval="disabled"), item)
        self.assertEqual(index.read_bytes(), original)
        self.path.write_bytes(b"<<<<<<< ours\nmanual\n>>>>>>> theirs\n")
        with self.assertRaises(ValueError):
            sources.check_active(self.access, item)
        self.assertEqual(self.collect("active")[1][0]["kind"], "decision")
        self.path.write_bytes(b"ours\n")
        self.git("add", "src/file")
        self.path.write_bytes(item["working"].encode())
        with self.assertRaises(ValueError):
            sources.check_active(self.access, item)
        reviewed, = self.collect("active")[1]
        self.assertEqual(reviewed["kind"], "review")
        self.assertIn("Incoming to staged", reviewed["evidence"])
        self.assertIn("+<<<<<<<", reviewed["evidence"])

    def test_ssh_git_inspection_and_change_of_index(self):
        from mundane.merge.remote import connect
        from test_ssh import LOCAL, MODEL, settings

        self.diverge()
        self.enterContext(patch("mundane.remote_worker.ssh_command", return_value=LOCAL))
        files = self.enterContext(connect(settings(self.root), MODEL))

        def collect(mode, **options):
            return files.collect(dict(mode=mode, source="project", **options))["items"]

        comparison = dict(base="main", head="side")
        original = self.git("rev-parse", "HEAD")
        for mode in ("branches", "simulate", "compare"):
            self.assertTrue(collect(mode, **comparison))
        series, = collect("series", base="side", head="side")
        self.assertEqual(series["after"], "theirs\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), original)
        self.assertFalse(self.git("status", "--porcelain"))
        self.git("merge", "side", conflict=True)
        item, = collect("active")
        self.assertEqual(files.read(item["path"], guard=item["guard"]), item["working"])
        self.git("add", "src/file")
        with self.assertRaisesRegex(ValueError, "Merge state"):
            files.read(item["path"], guard=item["guard"])

    def test_series_is_inclusive_preserves_steps_and_keeps_reversals_visible(self):
        self.path.write_bytes(b"first\n")
        first = self.commit("one")
        (self.src / "other").write_bytes(b"new\n")
        middle = self.commit("two")
        self.path.write_bytes(b"base\n")
        (self.src / "other").write_bytes(b"final\n")
        last = self.commit("three")
        _, (reversal, creation) = self.collect("series", base=first, head=last)
        self.assertEqual(reversal["kind"], "review")
        self.assertIn("No net change", reversal["evidence"])
        self.assertEqual(reversal["steps"], [dict(number=1, commit=first), dict(number=3, commit=last)])
        self.assertEqual(creation["after"], "final\n")
        self.assertTrue(creation["create"])
        self.assertIn(middle, creation["evidence"])
        self.assertIn("+new", creation["evidence"])
        self.assertIn("-new", creation["evidence"])
        _, (single,) = self.collect("series", base=first, head=first)
        self.assertEqual((single["before"], single["after"]), ("base\n", "first\n"))
        with self.assertRaises(ValueError):
            self.collect("series", base=last, head=first)

    def test_series_rejects_disparate_history_and_merge_commits(self):
        self.diverge()
        with self.assertRaises(ValueError):
            self.collect("series", base="side", head="main")
        self.git("merge", "side", conflict=True)
        self.path.write_bytes(b"both")
        self.commit("merge")
        with self.assertRaisesRegex(ValueError, "merge commit"):
            self.collect("series", base=self.base, head="HEAD")

    def test_simulation_is_explicit_isolated_and_ignores_drivers_overrides_and_replacements(self):
        self.access = replace(self.access, readable=(self.repo,))
        (self.repo / ".gitattributes").write_bytes(b"src/file merge=custom\n")
        self.commit("attributes")
        self.diverge()
        marker = self.repo / "ran-driver"
        self.git("config", "merge.custom.driver", f'echo ran > "{marker.as_posix()}"')
        metadata = self.repo / ".git"
        self.path.write_bytes(b"unstaged information")

        def snapshot():
            return ((metadata / "index").read_bytes(), self.path.read_bytes(), self.git("show-ref"),
                    set((metadata / "objects").rglob("*")), set(self.root.parent.iterdir()))

        before = snapshot()
        title, items = self.collect("simulate", base="main", head="side")
        self.assertIn("Conflicts reported", title)
        self.assertIn("Approximation", title)
        self.assertNotIn("unstaged information", str(items))
        self.assertTrue(all(item["kind"] == "review" for item in items))
        self.assertIn("<<<<<<<", str(items))
        self.assertFalse(marker.exists())
        self.assertEqual(before, snapshot())
        # A source-only union override and a replaced commit would hide this conflict.
        (metadata / "info" / "attributes").write_bytes(b"src/file merge=union\n")
        self.git("replace", "side", self.base)
        before = snapshot()
        with patch.dict(os.environ, GIT_DIR=str(self.root / "not-a-git-dir")):
            self.assertEqual(self.collect("simulate", base="main", head="side"), (title, items))
        self.assertEqual(before, snapshot())
        title, _ = self.collect("simulate", base=self.base, head="main")
        self.assertIn("No Git conflicts", title)

    def test_simulation_requires_full_scope_and_rejects_protected_names(self):
        with self.assertRaises(PermissionError):
            self.collect("simulate", base=self.base, head="main")
        self.access = replace(self.access, readable=(self.repo,))
        protected = self.repo / ".mundane-llm-tools"
        protected.mkdir()
        (protected / "private").write_bytes(b"secret")
        self.commit("reserved name")
        with self.assertRaises(PermissionError):
            self.collect("simulate", base=self.base, head="main")

    def test_simulation_cancellation_cleans_up_temporary_repository(self):
        self.access = replace(self.access, readable=(self.repo,))
        initial = set(self.root.parent.iterdir())
        with (patch("mundane.merge.simulation.check_cancelled", side_effect=[None, Cancelled]),
              self.assertRaises(Cancelled)):
            self.collect("simulate", base=self.base, head="HEAD")
        self.assertEqual(initial, set(self.root.parent.iterdir()))
