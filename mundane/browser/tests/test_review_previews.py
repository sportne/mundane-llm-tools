"""Exercise browser diff limits against real Git and a scripted review provider."""

import os
import subprocess
import unittest

from test_browser import BrowserCase
from mundane.tools.git import git_environment


class ReviewPreviews(BrowserCase):
    workflows = ("review",)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "core.autocrlf=false", *args], cwd=self.root, env=git_environment(),
                       check=True, capture_output=True)

    def compare(self, before, after, *, staged=False):
        self.git("init", "-q", "--template=")
        self.file.write_bytes(before)
        self.git("add", "stock.py")
        self.git("commit", "-qm", "Before")
        self.git("branch", "before")
        self.file.write_bytes(after)
        self.git("add", "stock.py")
        if staged:
            state = self.action("compare", mode="staged")
        else:
            self.git("commit", "-qm", "After")
            state = self.action("compare", base="before", head="HEAD")
        self.assertNotIn("error", state["result"])
        self.assertFalse(self.provider.requests)
        self.comparison = state["comparison"]["id"]
        self.evidence = dict(comparison=self.comparison, kind="files", index=0)
        return state["result"]["evidence"]

    def test_small_change_in_twenty_mib_committed_file(self):
        prefix = (b"x" * 1023 + b"\n") * 20480
        preview = self.compare(prefix + b"old\n", prefix + b"new\n")
        self.assertLess(len(preview["text"]), 5000)
        self.assertIn("-old\n+new", preview["text"])
        self.assertNotIn("next", preview)
        self.assertFalse(preview.get("clipped"))

    @unittest.skipUnless(os.environ.get("MUNDANE_STRESS_PREVIEWS") == "1", "large Git stress test")
    def test_hundred_mib_rewrite_and_last_page(self):
        # Create the files in chunks so the test itself needn't hold a huge patch in memory.
        self.git("init", "-q", "--template=")
        for value in (b"a", b"b"):
            block = (value * 99 + b"\n") * 10000
            with self.file.open("wb") as stream:
                for _ in range(105):
                    stream.write(block)
                stream.write(value + b" tail")
            self.git("add", "stock.py")
            self.git("commit", "-qm", "Rewrite")
            if value == b"a":
                self.git("branch", "before")
        state = self.action("compare", base="before", head="HEAD")
        first = state["result"]["evidence"]
        self.assertLessEqual(len(first["text"].encode()), 500000)
        self.assertLess(first["next"], 5001)
        args = dict(comparison=state["comparison"]["id"], kind="files", index=0, start=2100000)
        last = self.request("/api/evidence", args, timeout=40)
        self.assertNotIn("next", last)
        self.assertIn("+b tail\n\\ No newline at end of file", last["text"])
        self.assertEqual(last["hunk"]["head"] + last["text"].count("\n+"), 1050001)

    def test_utf8_byte_budget_and_review_access_to_end_of_large_patch(self):
        row = "界" * 332
        # Over 11 MiB of additions. Counting characters would admit three times
        # as much text as the browser's byte budget allows.
        first = self.compare(b"", (row + "\n").encode() * 12000 + b"final change\n")
        size = len(first["text"].encode())
        self.assertGreater(size, 498000)
        self.assertLessEqual(size, 500000)
        self.assertFalse(first.get("clipped"))
        self.assertTrue(first["text"].endswith("+" + row))
        self.assertNotIn("final change", first["text"])
        second = self.request("/api/evidence", dict(self.evidence, start=first["next"]), timeout=20)
        self.assertTrue(second["text"].startswith("+" + row))
        self.assertLessEqual(len(second["text"].encode()), 500000)
        self.assertGreater(second["next"], first["next"])

        # The reviewer can request a late patch line without the user having to
        # load the intervening pages. Inspect the evidence reaching the model.
        self.provider.steps.extend([
            {"call": "git_diff", "args": {"path": "stock.py"}},
            {"call": "git_diff", "args": {"path": "stock.py", "start": 12000}},
            {"text": "Tail inspected."},
        ])
        state = self.action("review", comparison=self.comparison)
        self.assertEqual(state["comparison"]["report"], "Tail inspected.")
        first_result = self.provider.requests[1]["messages"][-1]["content"]
        self.assertIn("[More available: repeat with start=", first_result)
        self.assertLess(len(first_result), len(first["text"]))
        tool_result = self.provider.requests[-1]["messages"][-1]["content"]
        self.assertIn("+final change", tool_result)

    def test_staged_line_limit_and_hunk_continuation(self):
        old = [f"old {i}" for i in range(5100)]
        first = self.compare(("\n".join(old) + "\n").encode(), b"new\n", staged=True)
        lines = first["text"].split("\n")
        self.assertEqual(len(lines), 5000)
        self.assertEqual(first["next"], 5001)
        removed = [line for line in lines if line.startswith("-old ")]
        second = self.request("/api/evidence", dict(self.evidence, start=first["next"]), timeout=20)
        self.assertEqual(second["hunk"], dict(base=len(removed) + 1, head=1))
        self.assertEqual(removed + second["text"].split("\n"), ["-" + s for s in old] + ["+new"])
        self.assertNotIn("next", second)

        self.provider.steps.append({"text": "See head:stock.py:1"})
        self.action("review", comparison=self.comparison)
        reference = dict(self.evidence, kind="references")
        source = self.request("/api/evidence", reference, timeout=20)
        self.assertIn("1: new", source["text"])
        self.assertEqual(source["patch"], first["text"])
        self.assertEqual(source["next"], first["next"])
        self.request("/api/evidence", dict(reference, start=1), status=400)
        for value in (0, -1, True, "1", 1.5):
            with self.subTest(start=value):
                self.request("/api/evidence", dict(self.evidence, start=value), status=400)
        self.file.write_bytes(b"replacement\n")
        self.git("add", "stock.py")
        self.request("/api/evidence", dict(self.evidence, start=first["next"]), status=422, timeout=20)

    def test_oversized_line_cannot_hide_the_next_change(self):
        page = self.compare(b"", ("界" * 500000 + "\nafter giant line\n").encode())
        clipped = False
        for _ in range(3):  # Headers, clipped line and final change can each occupy a page.
            self.assertLessEqual(len(page["text"].encode()), 500000)
            self.assertNotIn("界", page["text"])
            self.assertNotIn("\ufffd", page["text"])
            if page.get("clipped"):
                self.assertFalse(clipped)
                self.assertIn("+[Line too long to preview]", page["text"])
                clipped = True
            if "next" not in page:
                break
            page = self.request("/api/evidence", dict(self.evidence, start=page["next"]), timeout=20)
        self.assertTrue(clipped)
        self.assertNotIn("next", page)
        self.assertTrue(page["text"].endswith("+after giant line"))

    def test_masking_cannot_expand_display_past_byte_budget(self):
        self.chat.credentials.append("demo")
        first = self.compare(b"", b"demo" * 120000 + b"\nafter\n")
        again = self.request("/api/evidence", self.evidence, timeout=20)
        self.assertEqual(again, first)
        self.assertTrue(first["clipped"])
        self.assertLessEqual(len(first["text"].encode()), 500000)
        self.assertTrue(first["text"].endswith("+[Line too long to preview]\n+after"))

    def test_masked_names_do_not_redirect_citation_paging(self):
        self.git("init", "-q", "--template=")
        self.git("commit", "--allow-empty", "-qm", "Before")
        names = ["one.py", "two.py"]
        self.chat.credentials.extend(["one.py", "two.py"])
        for i, name in enumerate(names):
            (self.root / name).write_bytes(b"row\n" * 5100 + f"tail {i}\n".encode())
        self.git("add", *names)
        pair = self.action("compare", mode="staged")["comparison"]
        self.assertEqual(pair["files"][0]["path"], pair["files"][1]["path"])
        self.provider.steps.append({"text": "See head:two.py:1"})
        review = self.action("review", comparison=pair["id"])["comparison"]
        args = dict(comparison=pair["id"], kind="references", index=0)
        cited = self.request("/api/evidence", args, timeout=20)
        self.assertEqual(review["referenceFiles"], [1])
        more = dict(args, kind="files", index=review["referenceFiles"][0], start=cited["next"])
        self.assertTrue(self.request("/api/evidence", more, timeout=20)["text"].endswith("+tail 1"))

    def test_crlf_expansion_and_later_page_redaction(self):
        # Both raw rows would fit one page, but showing literal backslashes
        # distinctly from escaped carriage returns doubles their size.
        row = b"\\" * 130000
        self.chat.credentials.append("fixture-token")
        first = self.compare(b"", row + b" first\r\n" + row + b" fixture-token\r\n")
        second = self.request("/api/evidence", dict(self.evidence, start=first["next"]), timeout=20)
        for page in (first, second):
            self.assertLessEqual(len(page["text"].encode()), 500000)
            self.assertEqual(page["text"].count("\\" * 260000), 1)
            self.assertNotIn("fixture-token", page["text"])
        self.assertTrue(first["text"].endswith(r" first\r"))
        self.assertTrue(second["text"].endswith(r" [redacted]\r"))
        self.assertNotIn("next", second)
        self.request("/api/evidence", dict(self.evidence, start=first["next"] + 1), status=422, timeout=20)
