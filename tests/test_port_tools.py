"""Exercise port planning tools against live, separately granted trees."""

import unittest
from dataclasses import replace

from mundane.access import Access
from mundane.port.tools import prepare, resolve_roots
from scratch import scratch_workspace
from test_access import link_directory


class PortToolsTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        for folder in (self.src, self.dst):
            (folder / "lib").mkdir(parents=True)
            (folder / "lib/code").write_text("marker")
        (self.root / "other").write_text("marker")
        self.access = Access(self.root, (self.root,), (self.root,), None, write_approval="never")

    def workspace(self, **settings):
        return prepare(replace(self.access, **settings), "src", self.dst, stage="planning")

    def test_explicit_stage_and_direct_reads(self):
        (self.root / ".git").mkdir()  # Never invoke Git, even if the workspace looks like a checkout.
        with self.assertRaisesRegex(ValueError, "stage"):
            prepare(self.access, "src", "dst", stage="chat")
        workspace = self.workspace()
        self.assertIs(workspace.context, workspace.access)
        self.assertEqual(set(workspace.tools), {"list_directory", "find_files", "get_file_info",
                                                "read_file", "search_text"})
        self.assertFalse(any(t.writes for t in workspace.tools.values()))
        tool = workspace.tools["read_file"]
        args = tool.validate({"path": "src/lib/code"})
        self.assertIn("marker", tool.execute(workspace.context, args))
        (self.src / "lib/code").write_text("changed")
        self.assertIn("changed", tool.execute(workspace.context, args))
        with self.assertRaises(PermissionError):
            tool.execute(workspace.context, tool.validate({"path": "other"}))
        self.assertEqual(workspace.access.readable, (self.src, self.dst))
        self.assertEqual(workspace.access.writable, (self.dst,))
        with self.assertRaises(PermissionError):
            workspace.access.check_write("src/new")
        self.assertEqual(self.access.writable, (self.root,))

    def test_narrow_grants_control_discovery_and_destination_writes(self):
        (self.src / "private").write_text("marker")
        workspace = self.workspace(readable=(self.src / "lib", self.dst),
                                   writable=(self.src, self.dst / "lib"))
        access = workspace.access
        self.assertEqual(access.writable, (self.dst / "lib",))
        for name, args in (("list_directory", {}), ("find_files", {"pattern": "*"}),
                           ("search_text", {"query": "marker"})):
            with self.subTest(tool=name):
                tool = workspace.tools[name]
                output = tool.execute(access, tool.validate(args))
                self.assertIn("src/lib/", output)
                self.assertIn("dst/", output)
                self.assertNotIn("private", output)
                self.assertNotIn("other", output)
        with self.assertRaises(PermissionError):
            access.check_read("src/private")
        self.assertFalse(self.workspace(writable=()).access.writable)
        for grants in ((self.src,), (self.dst,), ()):
            with self.subTest(grants=grants), self.assertRaises(PermissionError):
                self.workspace(readable=grants)

    def test_direct_search_describes_and_includes_git_ignored_files(self):
        (self.src / ".gitignore").write_text("*.generated")
        (self.src / "view.generated").write_text("dialog")
        workspace = self.workspace()
        for name, request in (("find_files", {"pattern": "*.generated"}),
                              ("search_text", {"query": "dialog"})):
            tool = workspace.tools[name]
            self.assertIn("Git", tool.description)
            self.assertIn("src/view.generated", tool.execute(workspace.context, tool.validate(request)))

    def test_overlapping_directories_including_aliases(self):
        link_directory(self.src, self.root / "alias")
        self.assertEqual(resolve_roots(self.access, "alias", self.dst), (self.src, self.dst))
        for src, dst in (("src", "src"), ("src/lib", "src"), ("src", "src/lib"),
                         ("alias", "src"), ("src", "alias/lib"), ("alias/lib", "src")):
            with self.subTest(src=src, dst=dst), self.assertRaisesRegex(ValueError, "overlap"):
                resolve_roots(self.access, src, dst)

    def test_missing_protected_and_outside_directories(self):
        for name in ("other", "missing"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "--target"):
                resolve_roots(self.access, "src", name)
        (self.root / ".git").mkdir()
        link_directory(self.root / ".git", self.root / "metadata")
        outside = self.root.parent / "outside"
        outside.mkdir()
        link_directory(outside, self.src / "escape")
        for path in (outside, ".git", "metadata", "src/escape"):
            with self.subTest(path=path), self.assertRaises(PermissionError):
                resolve_roots(self.access, path, "dst")
        with self.assertRaises(PermissionError):
            self.workspace().access.check_read("src/escape")
