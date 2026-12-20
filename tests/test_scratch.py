"""Check that development runs clean up their own files and leave siblings alone."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mundane.access import Access
from mundane.tools.filesystem import in_git
from scratch import SCRATCH, scratch_workspace


class ScratchTests(unittest.TestCase):
    def test_child_uses_run_directory_for_temporary_files(self):
        with scratch_workspace() as root:
            output = subprocess.check_output(
                [sys.executable, "-I", "-c", "import tempfile; print(tempfile.gettempdir())"],
                text=True,
            )
            self.assertEqual(Path(output.strip()), root.parent)

    def test_cleanup_on_interrupt_preserves_another_run(self):
        previous = os.environ.get("TMPDIR")
        with scratch_workspace() as first:
            self.assertEqual(first.parent.parent, SCRATCH)
            marker = first / "keep"
            marker.touch()
            with self.assertRaises(KeyboardInterrupt):
                with scratch_workspace() as second:
                    self.assertNotEqual(first.parent, second.parent)
                    self.assertEqual(Path(tempfile.gettempdir()), second.parent)
                    (second / "discard").touch()
                    raise KeyboardInterrupt
            self.assertFalse(second.parent.exists())
            self.assertTrue(marker.exists())
            self.assertEqual(Path(tempfile.gettempdir()), first.parent)
        self.assertFalse(first.parent.exists())
        self.assertEqual(os.environ.get("TMPDIR"), previous)

    def test_git_discovery_stays_inside_the_run(self):
        with scratch_workspace() as root:
            (root.parent / ".git").mkdir()
            project = root / "project"
            project.mkdir()
            access = Access(project, (project,), (), None)
            self.assertFalse(in_git(access))
            (root / ".git").mkdir()
            self.assertTrue(in_git(access))
