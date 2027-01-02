"""Check line numbering, context and file summaries in working-tree chat searches."""

import re
import unittest
from threading import Event
from unittest.mock import patch

from mundane.access import Access
from mundane.interaction import Cancelled, using
from mundane.port.tools import read_tools
from mundane.tools.filesystem import chat_tools
from mundane.tools.review import review_tools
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
        self.assertEqual(params["properties"]["context"], {"type": "integer", "minimum": 0, "maximum": 5})
        self.assertEqual(params["properties"]["start"]["minimum"], 1)
        self.assertEqual(params["properties"]["view"], {"type": "string", "enum": ["lines", "files"]})
        self.assertEqual(params["required"], ["query"])
        for value in (-1, 6, True, 1.0, "2", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.tool.validate({"query": "hit", "context": value})
        stages = ("planning", "conversion", "review", "repair", "baseline")
        others = [read_tools(stage)["search_text"] for stage in stages]
        others.append(review_tools()["git_search"])
        for search in others:
            properties = search.schema()["function"]["parameters"]["properties"]
            self.assertTrue({"view", "context"}.isdisjoint(properties))
            for option in ({"context": 1}, {"view": "files"}):
                with self.assertRaisesRegex(ValueError, "Unknown tool argument"):
                    search.validate({"query": "hit", **option})

    def test_default_and_zero_keep_original_format(self):
        self.file.write_bytes(b"hit hit\nother\nhit\n")
        expected = "working tree\nsrc/one:1: hit hit\nsrc/one:3: hit"
        self.assertEqual(self.search(), expected)
        self.assertEqual(self.search(view="lines"), expected)
        self.assertEqual(self.search(context=0), expected)
        self.assertEqual(self.search(context=0, start=2), "working tree\nsrc/one:3: hit")
        self.assertEqual(self.search(context=5, start=3), "working tree\n(no lines)")
        for args in ({"start": 0}, {"query": ""}):
            with self.assertRaises(ValueError):
                self.search(context=1, **args)
            with self.assertRaises(ValueError):
                self.search(view="files", **args)

    def test_invalid_views_and_incompatible_context(self):
        for view in ("", "file", "FILES", False, None):
            with self.subTest(view=view), self.assertRaisesRegex(ValueError, "view"):
                self.tool.validate({"query": "hit", "view": view})
        with self.assertRaisesRegex(ValueError, "context must be 0"):
            self.tool.validate({"query": "hit", "view": "files", "context": 1})

    def test_misses_do_not_build_line_lists(self):
        self.file.write_bytes(b"other\r\n" * 10000)
        with patch("mundane.tools.filesystem.source_lines", side_effect=AssertionError):
            self.assertTrue(self.search().endswith("(no lines)"))
            self.assertTrue(self.search(view="files").endswith("(no files)"))

    def test_files_count_matching_lines_and_mark_incomplete_samples(self):
        self.file.write_bytes("hit hit\r\nHIT\r\né\u2028a\rhit\nhit\nhit\nskip\nhit\nhit".encode())
        (self.folder / "two").write_bytes(b"hit\n" * 5)
        (self.folder / "three").write_bytes(b"other\n")
        rows = self.search(view="files", context=0).splitlines()[1:]
        self.assertEqual(rows, ["src/one | 6 matching lines | first 5: 1,3,4,5,7",
                                "src/two | 5 matching lines | 1,2,3,4,5"])
        self.assertEqual(self.search(view="files", start=2).splitlines()[1:], rows[1:])
        self.assertTrue(self.search(view="files", start=3).endswith("(no files)"))
        self.assertTrue(self.search(view="files", path="src/one", query="h.t").endswith("(no files)"))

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
        (self.folder / "invalid").write_bytes(b"hit\n\xff")
        self.file.write_bytes(b"outside\nbefore\nhit\nafter\noutside\n")
        self.assertEqual(self.search(context=1),
                         "working tree (> marks a match)\nsrc/one\n  2: before\n> 3: hit\n  4: after")
        self.assertEqual(self.search(view="files").splitlines()[1:], ["src/one | 1 matching line | 3"])
        with self.assertRaises(PermissionError):
            self.search(context=2, path="secret")
        with self.assertRaises(PermissionError):
            self.search(view="files", path="secret")
        stop = Event()
        stop.set()
        with using(None, stop), self.assertRaises(Cancelled):
            self.search(context=2)
        with using(None, stop), self.assertRaises(Cancelled):
            self.search(view="files")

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

    def test_discovery_can_stop_even_without_a_matching_file(self):
        self.file.touch()
        tools = chat_tools(self.access)
        stop = Event()
        stop.set()
        for name, args in (("find_files", {"pattern": "*.missing"}), ("list_directory", {"path": "src"})):
            tool = tools[name]
            with self.subTest(name=name), using(None, stop), self.assertRaises(Cancelled):
                tool.execute(self.access, tool.validate(args))

    def test_file_pages_count_matching_files_and_keep_rows_whole(self):
        names = [f"part-{i:03d}" for i in range(15)]
        for name in names:
            (self.folder / name).write_bytes(b"hit\nhit\n")
        self.file.write_bytes(b"not a match")
        start = 1
        seen = []
        with patch("mundane.tools.filesystem.PAGE_LIMIT", 300):
            while True:
                page = self.search(path="src", view="files", start=start)
                self.assertLessEqual(len(page), 300)
                self.assertIn("start counts matching files", page)
                self.assertIn("query, path and view=files", page)
                seen.extend(re.findall(r"^src/(part-\d+) \| 2 matching lines \| 1,2$", page, re.M))
                more = re.search(r"repeat with start=(\d+)", page)
                if not more:
                    break
                self.assertGreater(int(more[1]), start)
                start = int(more[1])
                self.assertEqual(start, len(seen) + 1)
        self.assertGreater(start, 1)
        self.assertEqual(seen, names)

    def test_oversized_path_does_not_stall_file_pagination(self):
        files = [("x" * 12_000, ["hit"]), ("src/one", ["hit"])]
        with patch.object(self.tool, "files", return_value=files):
            page = self.search(view="files")
            self.assertLessEqual(len(page), 12_000)
            self.assertIn("Path omitted", page)
            if "repeat with start=2" in page:
                page = self.search(view="files", start=2)
            self.assertIn("src/one | 1 matching line | 1", page)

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
