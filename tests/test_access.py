"""Check how trusted configuration becomes workspace permissions.

Temporary directories separate the config location from the launch
directory. Test missing grants, sibling paths and link escapes, then load
the example with dummy credentials so configuration drift fails offline.
"""

import json
import os
import tomllib
import unittest
from contextlib import chdir
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import parse_args
from mundane.access import Access
from mundane.client import Client
from mundane.config import Model, load
from mundane.diagnostics import open_trace
from mundane.tools.filesystem import chat_tools
from mundane.tools.remote import service_tools
from scratch import scratch_workspace


EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"


def link_directory(target, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class LayeredConfigTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(scratch_workspace())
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

    def test_explicit_defaults_keep_launch_base_through_aliases(self):
        for config in (self.home, self.local):
            config.write_text(self.primary + '[access]\nreadable_dirs=["."]\nwritable_dirs=["."]')
            alias = config.parent / "../.mundane/config.toml"
            with self.subTest(config=config):
                _, access, _ = load(parse_args(["chat", "--config", str(alias)]))
                self.assertTrue(access.config.samefile(alias))
                self.assertEqual(access.readable, (self.project,))
                self.assertEqual(access.writable, (self.project,))

    def test_hard_linked_defaults_load_once(self):
        self.home.write_text(self.primary)
        os.link(self.home, self.local)
        _, access, _ = load(parse_args(["chat"]))
        self.assertEqual(access.config, self.home)

    def test_distinct_defaults_with_case_equivalent_names(self):
        home = self.project / "key"
        launch = self.project / "\u212aey"
        (home / ".mundane").mkdir(parents=True)
        (launch / ".mundane").mkdir(parents=True, exist_ok=True)
        if home.samefile(launch):
            self.skipTest("Filesystem treats these names as aliases")
        (home / ".mundane/config.toml").write_text(self.primary + '[access]\nwritable_dirs=["."]')
        (launch / ".mundane/config.toml").write_text('[access]\nwritable_dirs=[]')
        with patch.object(Path, "home", return_value=home), chdir(launch):
            _, access, _ = load(parse_args(["chat"]))
            self.assertFalse(access.writable)

    def test_cannot_create_override_through_link_target(self):
        self.home.write_text(self.primary + '[access]\nwritable_dirs=["settings"]')
        settings = self.project / "settings"
        settings.mkdir()
        self.local.parent.rmdir()
        link_directory(settings, self.local.parent)
        for flags in ([], ["--config", str(self.home)]):
            _, access, _ = load(parse_args(["chat", *flags]))
            with self.assertRaises(PermissionError):
                access.check_write("settings/config.toml")
            self.assertEqual(access.check_write("settings/other.toml"), settings / "other.toml")

    def test_switching_config_keeps_saved_sessions_private(self):
        self.home.write_text(self.primary + '[access]\nreadable_dirs=["."]\nwritable_dirs=["."]')
        self.local.touch()
        _, access, _ = load(parse_args(["chat"]))
        access.session_dir.mkdir()
        snapshot = access.session_dir / "saved.json"
        snapshot.write_text("private")
        link_directory(access.session_dir, self.project / "alias")
        _, access, _ = load(parse_args(["chat", "--config", str(self.home)]))
        for name in (snapshot.relative_to(self.project).as_posix(), "alias/saved.json"):
            for check in (access.check_read, access.check_write):
                with self.subTest(path=name), self.assertRaises(PermissionError):
                    check(name)
        find = chat_tools(access)["find_files"]
        self.assertNotIn("saved.json", find.execute(access, find.validate({"pattern": "*"})))

    def test_tool_paths_cannot_escape_mixed_grants(self):
        for name in ("read", "write", "private"):
            (self.project / name).mkdir()
            (self.project / name / "existing").write_text(name)
        write = self.project / "write"
        self.home.write_text(self.primary + '[access]\nreadable_dirs=["."]\n'
                             f'writable_dirs={json.dumps([str(write)], ensure_ascii=False)}\nwrite_approval="never"',
                             encoding="utf-8")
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

    def test_service_credentials_only_apply_to_chat(self):
        self.home.write_text(self.primary + """
            [services.jira]
            base_url = "https://home.invalid"
            token_env = "KEY"
        """)
        override = '[services.jira]\nbase_url="https://local.invalid"'
        self.local.write_text(override)
        for command in (["review", "base", "head"], ["doctor"], ["doctor", "--list"]):
            with self.subTest(command=command):
                self.assertEqual(load(parse_args(command))[2], {})
        with self.assertRaisesRegex(ValueError, "token_env"):
            load(parse_args(["chat"]))
        self.local.write_text(override + '\ntoken_env="NEW_KEY"')
        self.assertEqual(load(parse_args(["chat"]))[2]["jira"]["token_env"], "NEW_KEY")

    def test_discovery_ignores_translator_credentials(self):
        self.home.write_text(self.primary + """
            [translator]
            name = "tools"
            base_url = "https://home.invalid"
            api_key_env = "KEY"
        """)
        self.local.write_text('[translator]\nbase_url="https://local.invalid"')
        for flag in ("--list", "--probe-all"):
            model, _, _ = load(parse_args(["doctor", flag]))
            self.assertIsNone(model.translator)
        for command in (["doctor"], ["review", "base", "head"], ["chat"]):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "api_key_env"):
                load(parse_args(command))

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
        self.root = self.enterContext(scratch_workspace())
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

    def test_services_must_be_a_table_even_when_empty(self):
        with self.assertRaisesRegex(ValueError, r"\[services\]"):
            self.load_example("services=[]\n" + EXAMPLE.read_text(encoding="utf-8"))

    def test_model_output_and_compaction_settings(self):
        primary = '[model]\nbase_url="http://localhost/v1"\nname="primary"\n'
        translator = '[translator]\nbase_url="http://localhost/v1"\nname="translator"\n'
        model, _, _ = self.load_example(primary + "max_output_tokens=4096\ncompaction_buffer_percent=20\n"
                                        + translator + "max_output_tokens=256\n")
        self.assertEqual(model.compaction_buffer_percent, 20)
        self.assertEqual(model.max_output_tokens, 4096)
        self.assertEqual(model.translator.max_output_tokens, 256)
        args = parse_args(["doctor", "--config", str(self.config), "--compaction-buffer-percent", "10",
                           "--max-output-tokens", "0"])
        model, _, _ = load(args)
        self.assertEqual(model.compaction_buffer_percent, 10)
        self.assertEqual(model.max_output_tokens, 0)
        self.assertEqual(model.translator.max_output_tokens, 256)
        for invalid in ("compaction_buffer_percent=0", "compaction_buffer_percent=100",
                        "compaction_buffer_percent=true", "max_output_tokens=-1",
                        "max_output_tokens=1.5", translator + "compaction_buffer_percent=5",
                        translator + "max_output_tokens=false"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.load_example(primary + invalid)

    def test_example_config_with_integrations(self):
        # A single comment marker identifies an optional setting in the example.
        text = EXAMPLE.read_text(encoding="utf-8")
        full = "\n".join(line.removeprefix("# ") for line in text.splitlines())
        # Keyed models require HTTPS. Leave service URLs exactly as written.
        full = full.replace("http://127.0.0.1:11434/v1", "https://model.invalid/v1")
        model, _, services = self.load_example(full)
        data = tomllib.loads(full)
        primary = {field.name for field in fields(Model)} - {"translator"}
        self.assertEqual(data["model"].keys(), primary)
        primary_only = {"max_rounds", "tokens_per_minute", "compaction_buffer_percent", "stream", "display",
                        "local_stop_models"}
        self.assertEqual(data["translator"].keys(), primary - primary_only)
        self.assertEqual(model.chat_token_parameters["legacy"], "max_tokens")
        self.assertEqual(model.translator.chat_token_parameters["translator.v2"], "max_completion_tokens")
        self.assertEqual(model.local_stop_models, ("gpt-6-luna",))
        self.assertEqual(data["access"].keys(), {"readable_dirs", "writable_dirs", "write_approval"})
        self.assertEqual(data["worker"].keys(), {"type", "host", "workspace", "python"})
        self.assertEqual(data["worker"]["type"], "ssh")
        self.assertEqual(data["port"]["baseline"], ["compile_targets", "suite"])
        self.assertTrue(data["commands"]["format"]["writes"])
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

    def test_directory_errors_identify_setting_and_path(self):
        missing = self.root / "missing"
        for setting in ("readable_dirs", "writable_dirs", "--workspace"):
            with self.subTest(setting=setting), self.assertRaises(ValueError) as error:
                if setting == "--workspace":
                    self.settings("", setting, str(missing))
                else:
                    self.settings(f'{setting}=["missing"]')
            self.assertIn(setting, str(error.exception))
            self.assertIn(str(missing), str(error.exception))

    def test_access_typos_are_named(self):
        with self.assertRaisesRegex(ValueError, "write_aproval"):
            self.settings('writable_dirs=["write"]\nwrite_aproval="disabled"')
        with self.assertRaisesRegex(ValueError, "readble_dirs"):
            self.settings('readble_dirs=["read"]')

    def test_distinct_case_equivalent_directories_are_not_interchangeable(self):
        granted = self.root / "key"
        other = self.root / "\u212aey"
        granted.mkdir()
        other.mkdir(exist_ok=True)
        if granted.samefile(other):
            self.skipTest("Filesystem treats these names as aliases")
        (other / "file").write_text("private")
        access = Access(self.root, (granted,), (granted,), self.config)
        with self.assertRaises(PermissionError):
            access.check_read(other.name + "/file")
        with self.assertRaises(PermissionError):
            access.check_write(other.name + "/new")
        restricted = Access(other, (granted,), (other,), self.config)
        self.assertEqual(restricted.relative_roots(restricted.readable), [])
        with self.assertRaises(PermissionError):
            open_trace(restricted, granted / "trace.jsonl")

    def test_listing_a_name_grants_no_access_to_its_contents(self):
        _, access = self.settings('readable_dirs=["read"]\nwritable_dirs=["read"]')
        folder = self.root / "read"
        access = replace(access, trace=folder / "trace")
        for name in ("ordinary", "trace", "linked", ".mundane-llm-tools"):
            (folder / name).write_text("private marker" if name != "ordinary" else "ordinary")
        (folder / "alias").hardlink_to(folder / "linked")
        (folder / "sub").mkdir()
        (folder / ".git").mkdir()
        link_directory(self.root / "write", folder / "outside")
        (self.root / "write/secret").write_text("private marker")
        tools = chat_tools(access)

        def run(name, **args):
            tool = tools[name]
            return tool.execute(access, tool.validate(args))

        with patch.object(Access, "check_read", autospec=True, side_effect=Access.check_read) as read:
            listing = run("list_directory", path="read")
            read.assert_called_once_with(access, "read")
        self.assertEqual([line.rstrip("/") for line in listing.splitlines()],
                         ["alias", "linked", "ordinary", "outside", "sub", "trace"])
        self.assertEqual(run("find_files", pattern="*").splitlines(),
                         ["read/alias", "read/linked", "read/ordinary", "read/trace"])
        for name in ("alias", "linked", "trace", "outside/secret"):
            for check in (access.check_read, access.check_write):
                with self.subTest(name=name, check=check.__name__), self.assertRaises(PermissionError):
                    check("read/" + name)
        self.assertNotIn("private marker", run("search_text", query="marker"))
        self.assertIn("ordinary", run("search_text", query="ordinary"))

    def test_nested_grant_replaced_by_link_does_not_redirect_discovery(self):
        child = self.root / "read/sub"
        child.mkdir()
        _, access = self.settings('readable_dirs=[".", "read/sub"]')
        child.rmdir()
        link_directory(self.root / "write", child)
        (self.root / "write/other.txt").write_text("readable")
        tools = chat_tools(access)
        find = tools["find_files"]
        self.assertEqual(find.execute(access, find.validate({"path": "read", "pattern": "*.txt"})), "(no lines)")
        for path in ("read/sub", "read/sub/other.txt"):
            args = find.validate({"path": path, "pattern": "*.txt"})
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "direct path"):
                find.execute(access, args)
        search = tools["search_text"]
        args = search.validate({"path": "read/sub", "query": "readable"})
        with self.assertRaisesRegex(ValueError, "direct path"):
            search.execute(access, args)
        read = tools["read_file"]
        args = read.validate({"path": "read/sub/other.txt"})
        self.assertIn("1: readable", read.execute(access, args))

    def test_plain_find_checks_directories_but_not_each_match(self):
        _, access = self.settings('readable_dirs=["read"]')
        folder = self.root / "read"
        (folder / "sub").mkdir()
        (folder / "sub/keep.txt").touch()
        (folder / "sub/skip.py").touch()
        (folder / "ignored.txt").touch()
        find = chat_tools(access)["find_files"]
        with patch.object(Access, "check_read", autospec=True, side_effect=Access.check_read) as read:
            result = find.execute(access, find.validate({"pattern": "read/sub/*.txt"}))
        self.assertEqual(result, "read/sub/keep.txt")
        self.assertEqual([call.args[1] for call in read.call_args_list], ["read", "read/sub"])

    def test_resolved_git_metadata_is_protected(self):
        _, access = self.settings('readable_dirs=["read"]\nwritable_dirs=["read"]')
        metadata = self.root / "read/.git"
        metadata.mkdir()
        (metadata / "data").write_text("private")
        link_directory(metadata, self.root / "read/alias")
        for path in ("read/.git/data", "read/alias/data", "read/alias/new"):
            for check in (access.check_read, access.check_write):
                with self.subTest(path=path), self.assertRaises(PermissionError):
                    check(path)
        self.assertEqual(access.relative_roots((metadata,)), [])

    def test_link_escape(self):
        _, access = self.settings('readable_dirs=["read"]\nwritable_dirs=["read"]')
        link_directory(self.root / "write", self.root / "read/link")
        for check in (access.check_read, access.check_write):
            with self.assertRaises(PermissionError):
                check("read/link/new")
