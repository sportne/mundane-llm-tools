"""Check match numbering and bounded context in working-tree chat searches."""

import re
import unittest
from threading import Event

from mundane.access import Access
from mundane.interaction import Cancelled, using
from mundane.port.tools import read_tools
from mundane.tools.filesystem import chat_tools
from scratch import scratch_workspace


class SearchTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
        self.folder = root / "src"
        self.folder.mkdir()
        self.file = self.folder / "one"
        self.access = Access(root, (self.folder,), (), None)
        self.tool = chat_tools(self.access)["search_text"]

    def search(self, **kwargs):
        args = self.tool.validate({"query": "hit", **kwargs})
        return self.tool.execute(self.access, args)

    def test_optional_for_chat_only(self):
        params = self.tool.schema()["function"]["parameters"]
        self.assertEqual(params["properties"]["context"], {"type": "integer"})
        self.assertEqual(params["required"], ["query"])
        for value in (-1, 6, True, 1.0, "2", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.tool.validate({"query": "hit", "context": value})
        for stage in ("planning", "conversion", "review", "repair", "baseline"):
            search = read_tools(stage)["search_text"]
            self.assertNotIn("context", search.schema()["function"]["parameters"]["properties"])
            with self.assertRaises(ValueError):
                search.validate({"query": "hit", "context": 1})

    def test_default_and_zero_keep_original_format(self):
        self.file.write_bytes(b"hit hit\nother\nhit\n")
        expected = "working tree\nsrc/one:1: hit hit\nsrc/one:3: hit"
        self.assertEqual(self.search(), expected)
        self.assertEqual(self.search(context=0), expected)
        self.assertEqual(self.search(context=0, start=2), "working tree\nsrc/one:3: hit")
        self.assertEqual(self.search(context=5, start=3), "working tree\n(no lines)")
        for args in ({"start": 0}, {"query": ""}):
            with self.assertRaises(ValueError):
                self.search(context=1, **args)

    def test_overlapping_windows_and_lf_boundaries(self):
        self.file.write_bytes("first\r\nhit 1\r\nhit 2\n\nfour\u2028five\rmore\nhit 3\nlast\n".encode())
        (self.folder / "two").write_bytes(b"hit\nend\n")
        self.assertEqual(self.search(context=2),
                         "working tree (> marks a match)\nsrc/one\n  1: first\n> 2: hit 1\n> 3: hit 2\n"
                         "  4: \n  5: four\u2028five\rmore\n> 6: hit 3\n  7: last\nsrc/two\n> 1: hit\n  2: end")
        self.assertEqual(self.search(context=5, start=3),
                         "working tree (> marks a match)\nsrc/one\n  4: \n  5: four\u2028five\rmore\n"
                         "> 6: hit 3\n  7: last\nsrc/two\n> 1: hit\n  2: end")

    def test_grants_file_cap_and_cancellation(self):
        (self.folder.parent / "secret").write_bytes(b"hit\nsecret\n")
        (self.folder / "large").write_bytes(b"hit\n" + b"x" * 4_000_000)
        (self.folder / "binary").write_bytes(b"hit\n\x00")
        self.file.write_bytes(b"outside\nbefore\nhit\nafter\noutside\n")
        self.assertEqual(self.search(context=1),
                         "working tree (> marks a match)\nsrc/one\n  2: before\n> 3: hit\n  4: after")
        with self.assertRaises(PermissionError):
            self.search(context=2, path="secret")
        stop = Event()
        stop.set()
        with using(None, stop), self.assertRaises(Cancelled):
            self.search(context=2)

    def test_page_cursor_counts_hits_without_skipping_or_repeating(self):
        self.file.write_bytes(b"before\nhit\nbetween\nhit\nafter\n" * 800)
        start = 1
        seen = []
        while True:
            page = self.search(context=2, start=start)
            self.assertLessEqual(len(page), 12_000)
            numbers = [int(n) for n in re.findall(r"^[> ] (\d+):", page, re.M)]
            self.assertEqual(numbers, sorted(set(numbers)))
            seen.extend(int(n) for n in re.findall(r"^> (\d+):", page, re.M))
            more = re.search(r"repeat with start=(\d+)", page)
            if not more:
                break
            self.assertGreater(int(more[1]), start)
            start = int(more[1])
            self.assertEqual(start, len(seen) + 1)
        self.assertGreater(start, 1)
        self.assertEqual(seen, [i for i in range(1, 4001) if i % 5 in (2, 4)])

    def test_huge_context_and_long_match(self):
        huge = b"x" * 20_000
        self.file.write_bytes(huge + b"\nhit 1\n" + huge + b"hit 2\nhit 3\n")
        first = self.search(context=1)
        self.assertIn("> 2: hit 1\n[context omitted]", first)
        self.assertIn("repeat with start=2", first)
        second = self.search(context=1, start=2)
        self.assertIn("> 3: ", second)
        self.assertIn("hit 2\n[long line truncated", second)
        self.assertIn("repeat with start=3", second)
        self.assertLessEqual(len(second), 12_000)
        self.assertTrue(self.search(context=1, start=3).endswith("> 4: hit 3"))
