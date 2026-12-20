"""Check how trusted configuration becomes workspace permissions.

Temporary directories separate the config location from the launch
directory. Test missing grants, sibling paths and link escapes, then load
the example with dummy credentials so configuration drift fails offline.
"""

import os
import tempfile
import tomllib
import unittest
from contextlib import chdir
from dataclasses import fields
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import parse_args
from mundane.client import Client
from mundane.config import Model, load
from mundane.tools.remote import service_tools


EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"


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

    def load_example(self, text):
        self.config.write_text(text, encoding="utf-8")
        return load(parse_args(["chat", "--config", str(self.config), "--workspace", str(self.root)]))

    def test_example_config(self):
        model, access, services = self.load_example(EXAMPLE.read_text(encoding="utf-8"))
        self.assertIsNone(model.translator)
        self.assertIsNone(model.api_key_env)
        self.assertEqual(access.readable, (self.root,))
        self.assertFalse(access.writable)
        self.assertEqual(access.write_approval, "always")
        self.assertFalse(services)

    def test_example_config_with_integrations(self):
        # A single comment marker identifies an optional setting in the example.
        text = EXAMPLE.read_text(encoding="utf-8")
        full = "\n".join(line.removeprefix("# ") for line in text.splitlines())
        # Keyed models require HTTPS. Leave service URLs exactly as written.
        full = full.replace("http://127.0.0.1:11434/v1", "https://model.invalid/v1", 2)
        model, _, services = self.load_example(full)
        data = tomllib.loads(full)
        primary = {field.name for field in fields(Model)} - {"translator"}
        self.assertEqual(data["model"].keys(), primary)
        self.assertEqual(data["translator"].keys(), primary - {"max_rounds", "tokens_per_minute"})
        self.assertEqual(data["access"].keys(), {"readable_dirs", "writable_dirs", "write_approval"})
        self.assertEqual(services.keys(), {"gitlab", "bitbucket", "jira", "confluence", "sonarqube"})
        for service in services.values():
            self.assertEqual(service.keys(), {"base_url", "token_env"})

        credentials = {service["token_env"]: "dummy" for service in services.values()}
        credentials[model.api_key_env] = credentials[model.translator.api_key_env] = "dummy"
        with patch.dict(os.environ, credentials):
            client = Client(model)
            tools = service_tools(services, client.diagnostics)
        self.assertIsNotNone(client.translator)
        self.assertEqual({tool.client.name for tool in tools.values()}, services.keys())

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
