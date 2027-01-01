"""Check deterministic drafts, private three-way comparisons and conflict boundaries."""

import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from mundane.access import Access
from mundane.merge import proposals, sources
from mundane.merge.changes import Proposal
from scratch import scratch_workspace


class Proposals(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.access = Access(self.root, (self.root,), (self.root,), None)
        self.item = dict(kind="transfer", before="a\nb\nc\n", after="A\nb\nc\n")

    def test_exact_unchanged_and_create_only_when_absent(self):
        with patch.object(proposals, "find_git", side_effect=AssertionError):
            for old, method in (("a\r\nb\r\nc\r\n", "exact"), ("A\r\nb\r\nc\r\n", "unchanged")):
                result = proposals.candidate(self.item, old, self.access)
                self.assertEqual(result[:2], (method, "A\r\nb\r\nc\r\n"))
            self.assertIsNone(proposals.candidate(self.item, None, self.access))
            create = dict(self.item, create=True, before=None)
            self.assertEqual(proposals.candidate(create, None, self.access)[:2], ("exact", self.item["after"]))
            self.assertIsNone(proposals.candidate(create, "other", self.access))
            self.assertIsNone(proposals.candidate(dict(self.item, kind="review"), "a\nb\nc\n", self.access))

    def test_real_git_three_way_and_conflict(self):
        scratch = self.root.parent
        initial = set(scratch.iterdir())
        work = self.root / "work"
        work.write_bytes(b"real file")
        with patch.dict(os.environ, GIT_DIR=str(self.root), GIT_INDEX_FILE=str(work)):
            result = proposals.candidate(self.item, "a\r\nb\r\nlocal\r\n", self.access)
            self.assertEqual(result[:2], ("three-way", "A\r\nb\r\nlocal\r\n"))
            self.assertIsNone(proposals.candidate(self.item, "conflict\nb\nc\n", self.access))
        self.assertEqual(set(scratch.iterdir()), initial)
        self.assertEqual(work.read_bytes(), b"real file")
        self.assertEqual(list(self.root.iterdir()), [work])

    def test_scratch_git_argv_environment_and_rejected_replies(self):
        def compare(command, **kwargs):
            self.assertTrue(Path(command[0]).is_absolute())
            self.assertEqual(command[1:], ["--no-pager", "merge-file", "-p", "--diff3", "work", "base", "incoming"])
            self.assertFalse(kwargs["shell"])
            self.assertNotIn("GIT_DIR", kwargs["env"])
            self.assertEqual(kwargs["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertEqual(kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertEqual((kwargs["cwd"] / "work").read_bytes(), b"target")
            return subprocess.CompletedProcess(command, 0, output)
        with patch("mundane.merge.proposals.subprocess.run", side_effect=compare):
            for output in (b"<<<<<<< label\ntest\n", b"bad\xff", b"x\0y", b"x" * 4_000_001):
                self.assertIsNone(proposals.candidate(self.item, "target", self.access))
        with patch.object(proposals, "find_git", side_effect=RuntimeError):
            self.assertIsNone(proposals.candidate(self.item, "target", self.access))

    def test_patch_whole_lines_only_and_no_partial_edits(self):
        def draft(raw, original):
            _, (item,) = sources.collect(self.access, dict(mode="text", text=raw))
            return proposals.candidate(item, original, self.access)
        raw = "@@ -1 +1 @@\n-a\n+A\n@@ -3 +3 @@\n-b\n+B\n"
        self.assertEqual(draft(raw, "a\r\nc\r\nb\r\n")[:2], ("exact", "A\r\nc\r\nB\r\n"))
        for original in ("a\nc\nA\n", "aa\nb\n", "a\na\nb\n"):
            self.assertIsNone(draft(raw, original))
        eof = "@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+A\n\\ No newline at end of file\n"
        self.assertIsNone(draft(eof, "abc"))
        self.assertEqual(draft(eof, "x\na")[:2], ("exact", "x\nA"))

    def test_hunks_cannot_join_the_next_line_after_crlf_conversion(self):
        def draft(old, new):
            return proposals.patch_text("a\r\nb\r\nc", [dict(old_text=old, new_text=new)])
        self.assertIsNone(draft("b\n", "B"))
        self.assertIsNone(draft("b", "B\n"))
        self.assertEqual(draft("b\n", ""), "a\r\nc")
        self.assertEqual(draft("b\nc", "B\r\nC"), "a\r\nB\r\nC")

    def test_resolution_compares_whole_source_lines_around_conflict(self):
        block = "<<<<<<< ours\r\nleft\r\n=======\r\nright\r\n>>>>>>> theirs\r\n"
        before, after = "prefix\u2028left", "right\u2028suffix"
        original = before + "\r\n" + block + after + "\r\n"
        proposal = Proposal(original, proposals.conflict_blocks(original))
        proposal.execute(self.access, dict(reason="Keep both", resolutions=["left\nright"]))
        self.assertEqual(proposal.result[1], before + "\r\nleft\r\nright\r\n" + after + "\r\n")
        for repeated in (before, after):
            with self.subTest(repeated=repeated), self.assertRaisesRegex(ValueError, "surrounding lines"):
                proposal.execute(self.access, dict(reason="Duplicate", resolutions=[repeated]))

    def test_conflicts_keep_final_newlines_and_reject_partial_markers(self):
        first = "<<<<<<< ours\r\n1\r\n||||||| base\r\n0\r\n=======\r\n2\r\n>>>>>>> theirs\r\n"
        last = "<<<<<<< ours\n=======\ntheirs\n>>>>>>> theirs"
        self.assertEqual(proposals.conflict_blocks("prefix\n" + first + "manual\n" + last), [first, last])
        self.assertEqual(proposals.conflict_blocks("user resolved\n"), [])
        for malformed in ("=======\n", "<<<<<<< ours\n", last.replace("=======\n", ""),
                          last.replace(">>>>>>>", ">>>>>>>>"), first + "<<<<<<< unfinished\n"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                proposals.conflict_blocks(malformed)
