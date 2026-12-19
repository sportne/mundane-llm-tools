import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path

from mundane.__main__ import parse_args
from mundane.config import load


class AccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("read", "read-sibling", "write"):
            (self.root / name).mkdir()
        self.config = self.root / "config.toml"

    def settings(self, rules="", *flags):
        self.config.write_text(
            '[model]\nbase_url="http://localhost/v1"\nname="test"\n[access]\n' + rules
        )
        return load(parse_args(["review", "a", "b", "--workspace", str(self.root),
                                "--config", str(self.config), *flags]))[:2]

    def test_separate_roots(self):
        with chdir(self.root / "write"):
            model, access = self.settings('readable_dirs=["read"]\nwritable_dirs=["write"]',
                                          "--model", "override", "--max-rounds", "5")
        self.assertEqual((model.name, model.max_rounds), ("override", 5))
        self.assertEqual(access.check_read("read"), self.root / "read")
        self.assertEqual(access.check_write("write/new"), self.root / "write/new")
        for name in ("write", "read-sibling", "read/../write", "/read", "C:/read"):
            with self.assertRaises(PermissionError):
                access.check_read(name)
        with self.assertRaises(PermissionError):
            access.check_write("read/new")

    def test_deny_by_default(self):
        _, access = self.settings()
        for check in (access.check_read, access.check_write):
            with self.assertRaises(PermissionError):
                check("read")
            with self.assertRaises(PermissionError):
                check("forbidden/missing/file")
        _, access = self.settings('writable_dirs=["."]')
        with self.assertRaises(PermissionError):
            access.check_write("config.toml")
        for invalid in ('""', '["missing"]', '[""]'):
            with self.assertRaises(ValueError):
                self.settings("readable_dirs=" + invalid)

    def test_approval_settings(self):
        self.assertEqual(self.settings()[1].write_approval, "always")
        for mode in ("always", "never", "disabled"):
            self.assertEqual(self.settings(f'write_approval="{mode}"')[1].write_approval, mode)
        for bad in ('"sometimes"', '""', 'true', '[]', '0'):
            with self.assertRaisesRegex(ValueError, "write_approval"):
                self.settings("write_approval=" + bad)

    def test_access_typos_are_named(self):
        with self.assertRaisesRegex(ValueError, "write_aproval"):
            self.settings('writable_dirs=["write"]\nwrite_aproval="disabled"')
        with self.assertRaisesRegex(ValueError, "readble_dirs"):
            self.settings('readble_dirs=["read"]')

    def test_link_escape(self):
        _, access = self.settings('readable_dirs=["read"]\nwritable_dirs=["read"]')
        link = self.root / "read/link"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root / "write"), str(link))
        else:
            link.symlink_to(self.root / "write", target_is_directory=True)
        for check in (access.check_read, access.check_write):
            with self.assertRaises(PermissionError):
                check("read/link/new")
