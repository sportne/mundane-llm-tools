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
from mundane.tools.filesystem import chat_tools
from mundane.tools.remote import service_tools


EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"


class LayeredConfigTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "home/.mundane/config.toml"
        self.project = root / "project"
        self.local = self.project / ".mundane/config.toml"
        self.home.parent.mkdir(parents=True)
        self.local.parent.mkdir(parents=True)
        self.enterContext(patch.object(Path, "home", return_value=self.home.parent.parent))
        self.enterContext(chdir(self.project))
        self.primary = '[model]\nname="home"\nbase_url="http://localhost/v1"\n'

    def test_home_local_and_flags_merge_per_field(self):
        self.home.write_text(self.primary + """
            [translator]
            name = "first"
            base_url = "https://translator.invalid"
            [services.jira]
            base_url = "https://jira.invalid"
            token_env = "HOME_TOKEN"
            [services.gitlab]
            base_url = "https://gitlab.invalid"
            token_env = "GITLAB_TOKEN"
            [access]
            readable_dirs = ["."]
            writable_dirs = ["."]
        """)
        self.local.write_text("""
            [model]
            name = "project"
            max_rounds = 3
            [translator]
            name = "second"
            [services.jira]
            token_env = "PROJECT_TOKEN"
            [access]
            writable_dirs = []
        """)
        model, access, services = load(parse_args(["chat", "--max-rounds", "7"]))
        self.assertEqual((model.name, model.base_url, model.max_rounds), ("project", "http://localhost/v1", 7))
        self.assertEqual(model.translator.name, "second")
        self.assertEqual(model.translator.base_url, "https://translator.invalid")
        self.assertEqual(services["jira"], {"base_url": "https://jira.invalid", "token_env": "PROJECT_TOKEN"})
        self.assertIn("gitlab", services)
        self.assertEqual(access.readable, (self.project,))
        self.assertFalse(access.writable)
        self.assertEqual(access.session_dir, self.local.parent / ".mundane-llm-tools")
        self.assertEqual(load(parse_args(["doctor"]))[0].max_rounds, 3)

    def test_launch_directory_controls_overrides_even_with_another_workspace(self):
        workspace = self.project / "src"
        (workspace / ".mundane").mkdir(parents=True)
        (workspace / ".mundane/config.toml").write_text("invalid TOML")
        self.local.write_text(self.primary + '[access]\nreadable_dirs=["."]\nwritable_dirs=["src"]')
        args = parse_args(["review", "base", "head", "--workspace", str(workspace)])
        _, access, _ = load(args)
        self.assertEqual(access.readable, (self.project,))
        self.assertEqual(access.writable, (workspace,))
        self.assertEqual(access.check_read("."), workspace)
        with self.assertRaises(PermissionError):
            access.check_read("../.mundane/config.toml")

    def test_global_relative_grants_follow_launch_directory(self):
        self.home.write_text(self.primary + '[access]\nreadable_dirs=["."]\nwritable_dirs=["src"]')
        for project in (self.project, self.project.parent / "other"):
            (project / "src").mkdir(parents=True)
            with chdir(project):
                _, access, _ = load(parse_args(["chat"]))
                self.assertEqual(access.readable, (project,))
                self.assertEqual(access.writable, (project / "src",))
                self.assertEqual(access.check_write("src/new"), project / "src/new")

    def test_tool_paths_cannot_escape_mixed_grants(self):
        for name in ("read", "write", "private"):
            (self.project / name).mkdir()
            (self.project / name / "existing").write_text(name)
        write = self.project / "write"
        self.home.write_text(self.primary + '[access]\nreadable_dirs=["."]\n'
                             f'writable_dirs=["{write.as_posix()}"]\nwrite_approval="never"')
        self.local.write_text('[access]\nreadable_dirs=["read"]')
        _, access, _ = load(parse_args(["chat"]))
        tools = chat_tools(access)
        reader, writer = tools["read_file"], tools["write_file"]
        self.assertIn("1: read", reader.execute(access, reader.validate({"path": "read/./existing"})))
        writer.execute(access, writer.validate({"path": "write/new", "content": "ok"}))
        self.assertEqual((write / "new").read_text(), "ok")

        for tool, root in ((reader, "read"), (writer, "write")):
            for path in ("private/existing", f"{root}/../private/existing",
                         f"{root}/./../../outside", rf"{root}\..\private\existing",
                         (self.project / "private/existing").as_posix()):
                values = {"path": path}
                if tool is writer:
                    values.update(content="blocked", overwrite=True)
                with self.subTest(tool=tool.name, path=path), self.assertRaises(PermissionError):
                    tool.execute(access, tool.validate(values))
        self.assertEqual((self.project / "private/existing").read_text(), "private")
        self.assertFalse((self.project.parent / "outside").exists())

    def test_missing_invalid_and_explicit_config(self):
        with self.assertRaisesRegex(ValueError, "--config"):
            load(parse_args(["chat"]))
        self.home.write_text(self.primary + '[access]\nreadable_dirs=["."]')
        _, access, _ = load(parse_args(["chat"]))
        self.assertEqual(access.readable, (self.project,))
        self.assertEqual(access.config, self.home)
        self.local.write_text("invalid TOML")
        with self.assertRaisesRegex(ValueError, "config.toml"):
            load(parse_args(["chat"]))
        explicit = self.project / "custom.toml"
        explicit.write_text(self.primary.replace("home", "custom"))
        model, access, _ = load(parse_args(["chat", "--config", str(explicit)]))
        self.assertEqual(model.name, "custom")
        self.assertFalse(access.readable)

    def test_endpoint_changes_cannot_silently_inherit_credentials(self):
        for section, key in (("model", "api_key_env"), ("translator", "api_key_env"),
                             ("services.jira", "token_env")):
            with self.subTest(section=section):
                prefix = "" if section == "model" else self.primary
                self.home.write_text(prefix + f'[{section}]\nbase_url="https://home.invalid"\n{key}="HOME_KEY"')
                self.local.write_text(f'[{section}]\nbase_url="https://local.invalid"')
                with self.assertRaisesRegex(ValueError, key):
                    load(parse_args(["chat"]))

    def test_tools_cannot_create_or_modify_project_overrides(self):
        self.home.write_text(self.primary + '[access]\nwritable_dirs=[".."]')
        _, access, _ = load(parse_args(["chat"]))
        with self.assertRaises(PermissionError):
            access.check_write(".mundane/config.toml")
        self.local.write_text('[access]\nreadable_dirs=["."]')
        _, access, _ = load(parse_args(["chat", "--workspace", str(self.project.parent)]))
        for path in ("project/.mundane/config.toml", "home/.mundane/config.toml"):
            with self.assertRaises(PermissionError):
                access.check_write(path)
        for config in (self.home, self.local):
            alias = self.project / config.parent.parent.name
            os.link(config, alias)
            with self.assertRaises(PermissionError):
                access.check_write("project/" + alias.name)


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
