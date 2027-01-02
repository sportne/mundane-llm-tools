"""Check project commands before any worker launch or registration."""

import json
import os
import tomllib
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import parse_args
from mundane.config import load, load_browser
from mundane.project_commands import catalog
from scratch import scratch_workspace


MODEL = '[model]\nname="test"\nbase_url="http://localhost/v1"\n'
COMMAND = '[commands.suite]\ndescription="Run tests"\nargv=["tester"]\npermission="allow"\n'
BROWSER = '\n[browser]\nmerge=true\nport=true\n'


class ProjectCommands(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.enterContext(chdir(self.root))
        self.enterContext(patch.object(Path, "home", return_value=self.root.parent))
        self.path = self.root / "project.toml"
        self.warnings = []

    def settings(self, text, *options, mode="browser"):
        self.path.write_text(MODEL + text + (BROWSER if mode == "browser" else ""))
        if mode == "browser":
            args = parse_args(["chat", "--config", str(self.path), *options])
            return load_browser(args, warn=self.warnings.append)[1].commands
        args = parse_args([mode, "--config", str(self.path), *options])
        return load(args, warn=self.warnings.append)[1].commands

    def test_permissions_apply_per_workflow(self):
        commands = self.settings(COMMAND + """
chat="ask"
port="deny"
[commands.clean-up]
argv=["formatter"]
description="Apply formatting"
writes=true
port="ask"
merge="allow"
[commands.hidden]
argv=["check"]
description="Never exposed"
""")
        self.assertEqual(list(commands["chat"]), ["suite"])
        self.assertEqual(commands["chat"]["suite"],
                         dict(description="Run tests", argv=["tester"], permission="ask",
                              timeout_seconds=180, output_limit=12000, writes=False))
        self.assertEqual(list(commands["merge"]), ["suite"])
        self.assertEqual(commands["merge"]["suite"]["permission"], "allow")
        self.assertEqual(list(commands["port"]), ["clean-up"])

    def test_names_reserved_even_without_permissions_or_service_logins(self):
        command = dict(argv=["x"], description="Do something")
        for name in ("all", "read_file", "search_gitlab_code", "submit_plan", "spawn_agent",
                     "search_history", "Bad", "1check", "a" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                catalog({name: command}, [])
        for name in ("run_command", "run_check", "test", "a" * 64):
            self.assertIn(name, catalog({name: command}, []))

    def test_invalid_definition(self):
        for key, value in (("description", " "), ("description", "\nline"), ("argv", "x"), ("argv", []),
                           ("argv", ["x", False]), ("timeout_seconds", True), ("timeout_seconds", 86401),
                           ("output_limit", 0), ("output_limit", 1000001), ("writes", 1), ("shell", True),
                           ("permission", True), ("chat", "never"), ("port", "migration"), ("merge", "")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                catalog({"check": {"description": "Verify", "argv": ["x"], key: value}}, [])

    def test_credentials_never_reach_catalog_or_errors(self):
        with patch.dict(os.environ, MUNDANE_TEST_SECRET="known_secret"):
            for field in ("suite", "Run tests", "tester"):
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "credentials") as caught:
                    self.settings('api_key_env="MUNDANE_TEST_SECRET"\n' + COMMAND.replace(field, "known_secret"))
                self.assertNotIn("known_secret", str(caught.exception))

    def test_discovery_does_not_grant_permission(self):
        self.path = self.root / ".mundane/config.toml"
        self.path.parent.mkdir()
        self.path.write_text(MODEL + COMMAND)
        settings = load(parse_args(["chat"]), warn=self.warnings.append)[1]
        self.assertFalse(settings.commands)
        self.assertIn("--config", str(self.warnings))
        self.path.write_text(MODEL + '[port]\nbaseline=["suite"]\n' + COMMAND)
        for mode in (["port"], ["merge", "--open", "a" * 32, "--check", "suite"]):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "--config"):
                load(parse_args(mode))
        self.assertIn("suite", self.settings(COMMAND)["chat"])

    def test_allow_binds_to_original_local_and_ssh_targets(self):
        child = self.root / "other"
        child.mkdir()
        ssh = '[worker]\ntype="ssh"\nhost="fixture"\nworkspace="/project"\n'
        self.assertIn("suite", self.settings(ssh + COMMAND, "--worker")["chat"])
        for text, args in ((COMMAND, ["--workspace", str(child)]), (ssh + COMMAND, []),
                           (ssh + COMMAND, ["--worker", "--workspace", "/other"])):
            with self.subTest(args=args):
                commands = self.settings(text + 'port="ask"\n', *args)
                self.assertFalse(commands["chat"])
                self.assertFalse(commands["merge"])
                self.assertIn("suite", commands["port"])

    def test_identical_guest_paths_do_not_share_host_approval(self):
        worker = '[worker]\ntype="command"\nworkspace="/guest"\ncommand=["start","{workspace}"]\n'
        a, b = self.root / "a", self.root / "b"
        a.mkdir()
        b.mkdir()
        bound = worker + f"host_workspace={json.dumps(str(a))}\n"
        for config, project, enabled in ((worker, a, False), (bound, a, True), (bound, b, False)):
            with self.subTest(project=project, enabled=enabled):
                commands = self.settings(config + COMMAND, "--worker", "--workspace", str(project))
                for group in commands.values():
                    self.assertEqual("suite" in group, enabled)

    def test_invalid_baselines_rejected_before_port(self):
        for names, extra in (("suite", ""), ([True], ""), (["suite", "suite"], ""), (["other"], ""),
                             (["suite"], 'port="deny"'), (["suite"], "writes=true")):
            with self.subTest(names=names, extra=extra), self.assertRaisesRegex(ValueError, "baseline"):
                self.settings(f"[port]\nbaseline={json.dumps(names)}\n" + COMMAND + extra, mode="port")

    def test_browser_uses_one_snapshot(self):
        self.path.write_text(MODEL + COMMAND + 'chat="deny"\n[port]\nbaseline=["suite"]\n' + BROWSER)
        args = parse_args(["chat", "--config", str(self.path)])
        with patch("mundane.config.tomllib.load", wraps=tomllib.load) as read:
            _, settings, _, port, browser = load_browser(args)
            read.assert_called_once()
        self.assertEqual(browser.enabled, {"merge", "port"})
        self.assertEqual(browser.theme, "office")
        self.assertFalse(settings.commands["chat"])
        self.assertEqual(list(settings.commands["port"]), ["suite"])
        self.assertEqual(port, {"baseline": ["suite"]})

    def test_browser_defaults_to_chat_even_with_other_workflows_configured(self):
        self.path.write_text(MODEL + COMMAND + '[port]\nbaseline=["missing"]\n')
        args = parse_args(["chat", "--config", str(self.path)])
        _, settings, _, port, browser = load_browser(args, warn=self.warnings.append)
        self.assertFalse(browser.enabled)
        self.assertIsNone(port)
        self.assertEqual(list(settings.commands), ["chat"])
        self.assertIn("suite", settings.commands["chat"])
        self.assertFalse(self.warnings)

    def test_browser_switches_are_strict_and_do_not_affect_terminal_chat(self):
        args = parse_args(["chat", "--config", str(self.path)])
        for text in ("browser=true", "[browser]\nreviews=true", "[browser]\nmerge=1",
                     "[browser]\nport=[]", '[browser]\nreview="false"', '[browser]\ntheme="unknown"',
                     "[browser]\ntheme=true", "[browser]\ntheme=[]"):
            with self.subTest(text=text):
                self.path.write_text(text + "\n" + MODEL)
                with self.assertRaisesRegex(ValueError, "browser"):
                    load_browser(args)
                load(args, warn=self.warnings.append)
        self.assertFalse(self.warnings)

    def test_browser_project_overrides_apply_before_reviewer_validation(self):
        home = Path.home() / ".mundane/config.toml"
        project = self.root / ".mundane/config.toml"
        home.parent.mkdir()
        project.parent.mkdir()
        reviewer = '[port.review_model]\nbase_url="https://old"\napi_key_env="KEY"\n'
        home.write_text(MODEL + BROWSER + 'theme="tech"\n' + reviewer)
        override = '[port.review_model]\nbase_url="https://new"\n[browser]\nmerge=false\nreview=true\ntheme="nature"\n'
        project.write_text(override + "port=false\n")
        args = parse_args(["chat"])
        with patch("mundane.config.tomllib.load", wraps=tomllib.load) as read:
            _, settings, _, port, browser = load_browser(args, warn=self.warnings.append)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(browser.enabled, {"review"})
        self.assertEqual(browser.theme, "nature")
        self.assertIsNone(port)
        self.assertIn("KEY", settings.credentials)
        self.assertFalse(self.warnings)
        project.write_text(override + 'port="false"\n')
        with self.assertRaisesRegex(ValueError, r"browser\.port must be a boolean"):
            load_browser(args)
        project.write_text(override)
        with self.assertRaisesRegex(ValueError, "api_key_env"):
            load_browser(args)
        home.write_text(MODEL + "[browser]\nport=false\n" + reviewer)
        project.write_text(override + "port=true\n")
        with self.assertRaisesRegex(ValueError, "api_key_env"):
            load_browser(args)

    def test_legacy_settings_have_a_migration_hint(self):
        for table in ("[worker.execution]", "[port.commands]", '[port]\nexecution_approval="never"'):
            with self.subTest(table=table), self.assertRaisesRegex(ValueError, "commands.NAME"):
                self.settings(table)

    def test_browser_without_port_explains_unavailable_merge_checks(self):
        child = self.root / "other"
        child.mkdir()
        self.path.write_text(MODEL + COMMAND + 'chat="deny"\n[browser]\nmerge=true\n')
        args = parse_args(["chat", "--config", str(self.path), "--workspace", str(child)])
        _, settings, _, port, _ = load_browser(args, warn=self.warnings.append)
        self.assertIsNone(port)
        self.assertFalse(settings.commands["merge"])
        self.assertIn("merge command suite unavailable", str(self.warnings))
        self.assertNotIn("port command", str(self.warnings))

    def test_discovery_without_a_baseline_does_not_block_port(self):
        path = self.root / ".mundane/config.toml"
        path.parent.mkdir()
        path.write_text(MODEL + COMMAND.replace('permission="allow"', 'chat="ask"') + BROWSER)
        _, settings, _ = load(parse_args(["port"]), warn=self.warnings.append)
        self.assertFalse(settings.commands)
        args = parse_args(["chat"])
        _, settings, _, port, _ = load_browser(args, warn=self.warnings.append)
        self.assertFalse(settings.commands)
        self.assertEqual(port, {})
        self.assertEqual(len(self.warnings), 2)
        path.write_text(MODEL + '[port]\nbaseline=["suite"]\n' + COMMAND + BROWSER)
        with self.assertRaisesRegex(ValueError, "--config"):
            load_browser(args)

    def test_review_ignores_inapplicable_commands(self):
        self.path.write_text(MODEL + COMMAND.replace("suite", "read_file"))
        args = parse_args(["review", "base", "head", "--config", str(self.path)])
        self.assertFalse(load(args, warn=self.warnings.append)[1].commands)
        self.assertFalse(self.warnings)

    def test_missing_host_target_only_disables_automatic_commands(self):
        worker = '[worker]\ntype="command"\nworkspace="/guest"\ncommand=["start","{workspace}"]\n'
        root = self.root / "new"
        root.mkdir()
        options = ("--worker", "--workspace", str(root))
        config = worker + f'host_workspace={json.dumps(str(self.root / "gone"))}\n'
        ask = COMMAND.replace("suite", "manual").replace("allow", "ask")
        commands = self.settings(config + COMMAND + ask, *options)
        self.assertIn("configured workspace", str(self.warnings))
        for group in commands.values():
            self.assertEqual(list(group), ["manual"])
        self.warnings.clear()
        self.assertIn("manual", self.settings(config + ask, *options)["chat"])
        self.assertFalse(self.warnings)
        with self.assertRaisesRegex(ValueError, "absolute"):
            self.settings(worker + 'host_workspace="relative"\n' + ask, *options)
