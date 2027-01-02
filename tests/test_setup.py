"""Offline setup diagnostics exercise only explicitly selected targets."""

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import main, parse_args
from mundane.config import load, load_browser
from mundane.tools.git import git_environment
from mundane.worker_transport import LAUNCHER
from mundane.tools.remote import Service
from fake_provider import running_provider
from scratch import scratch_workspace


MODEL = '[model]\nname="example"\nbase_url="http://localhost/v1"\n'
JIRA = '[services.jira]\nbase_url="https://jira.invalid"\ntoken_env="SETUP_JIRA"\n'


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.config = self.root / "config.toml"
        self.enterContext(patch.dict(os.environ, SETUP_JIRA="fixture-secret", SETUP_GITLAB=""))

    def doctor(self, text, *args, expected=0):
        self.config.write_text(text, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["doctor", "--config", str(self.config), *args])
        result = out.getvalue() + err.getvalue()
        self.assertEqual(code, expected, result)
        self.assertNotIn("fixture-secret", result)
        self.assertNotIn("jira.invalid", result)
        return result

    def test_toml_location_and_suggestions_hide_source(self):
        result = self.doctor('[model]\nname = "fixture-secret" garbage\n', expected=1)
        self.assertIn("line 2, column", result)
        self.assertIn("config.toml", result)
        result = self.doctor(MODEL + 'max_rouds=3\n"fixture-secret"=true\n', expected=1)
        self.assertIn("max_rounds", result)
        result = self.doctor(MODEL + '[servics]\npassword="fixture-secret"', "--services")
        self.assertIn("Did you mean services?", result)

    def test_paths_cannot_inject_terminal_controls_or_status_lines(self):
        missing = self.root / "bad\x1b[2J\nOK fake.toml"
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["doctor", "--config", str(missing)]), 1)
        result = err.getvalue()
        self.assertIn(r"bad\x1b[2J\nOK fake.toml", result)
        self.assertNotIn("\x1b", result)
        result = self.doctor('[access]\nreadable_dirs=["bad\\u001b[2J\\nOK fake"]', "--all",
                             "--workspace", str(self.root), expected=1)
        self.assertIn(r"bad\x1b[2J\nOK fake", result)
        self.assertNotIn("\nOK fake", result)

    def test_doctor_workspace_requires_a_workspace_check(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
            parse_args(["doctor", "--services", "--workspace", str(self.root)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--workspace requires --worker or --all", err.getvalue())

    def test_doctor_help_explains_fixed_service_limits(self):
        with redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as raised:
            parse_args(["doctor", "--help"])
        self.assertEqual(raised.exception.code, 0)
        help_text = " ".join(out.getvalue().split())
        self.assertIn("--retries applies only to model checks", help_text)
        self.assertIn("Service checks always use", help_text)

    def test_startup_hints_are_local_and_safe(self):
        workspace = self.root / "project"
        workspace.mkdir()
        (self.root / "other").mkdir()
        self.config.write_text(MODEL + '[access]\nreadable_dirs=["other"]\nwritable_dirs=["project"]\n'
                               'write_approval="disabled"\n[worker]\ntype="ssh"\nhost="private"\nworkspace="/private"\n'
                               + JIRA.replace("jira.invalid", "jira.invalid/rest/api/2/"))
        warnings = []
        args = parse_args(["chat", "--config", str(self.config), "--workspace", str(workspace)])
        with patch("mundane.remote_worker.connect") as connect, patch.object(Service, "_request") as fetch:
            _, access, _ = load(args, warn=warnings.append)
            connect.assert_not_called()
            fetch.assert_not_called()
        self.assertFalse(access.worker_identity)
        for detail in ("--worker", "readable_dirs", "write_approval", "services.jira.base_url"):
            self.assertIn(detail, str(warnings))
        for private in ("private", "jira.invalid", "fixture-secret"):
            self.assertNotIn(private, str(warnings))
        warnings.clear()
        args = parse_args(["review", "a", "b", "--config", str(self.config), "--workspace", str(workspace)])
        load(args, warn=warnings.append)
        self.assertIn("--worker", str(warnings))
        self.assertIn("readable_dirs", str(warnings))
        self.assertNotIn("write_approval", str(warnings))

    def test_check_one_or_all_services_without_model_or_workspace(self):
        config = ('model=false\naccess=false\n[services.gitlab]\ntoken_env="SETUP_GITLAB"\n' + JIRA)
        with (patch.object(Service, "_request", return_value={"accountId": "fixture-secret"}) as fetch,
              patch("mundane.config.credential_values") as preload):
            result = self.doctor(config, "--service", "jira")
            self.assertIn("OK jira", result)
            self.assertNotIn("services.gitlab.token_env", result)
            result = self.doctor(config, "--services", expected=1)
            self.assertIn("OK jira", result)
            self.assertIn("services.gitlab.token_env", result)
            self.assertNotIn("SETUP_GITLAB", result)
            self.assertIn("[services.bitbucket]", self.doctor(config, "--service", "bitbucket", expected=1))
            self.doctor(config, "--service", "fixture-secret", expected=1)
            self.assertEqual(fetch.call_count, 2)
            preload.assert_not_called()

    def test_service_probe_cannot_inherit_token_across_endpoint_change(self):
        home = self.root / "home"
        for root, contents in ((home, JIRA), (self.root, '[services.jira]\nbase_url="https://other.invalid"')):
            (root / ".mundane").mkdir(parents=True)
            (root / ".mundane/config.toml").write_text(contents)
        with (chdir(self.root), patch.object(Path, "home", return_value=home),
              patch.object(Service, "_request") as fetch):
            for flags in (["--all"], ["--services"], ["--service", "jira"]):
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(["doctor", *flags]), 1)
                self.assertIn("token_env", err.getvalue())
            fetch.assert_not_called()

    def test_project_tables_cannot_hide_malformed_home_tables(self):
        home = self.root / "home"
        (home / ".mundane").mkdir(parents=True)
        (self.root / ".mundane").mkdir()
        (self.root / ".mundane/config.toml").write_text(MODEL + '[access]\nreadable_dirs=["."]\n' + JIRA)
        with (chdir(self.root), patch.object(Path, "home", return_value=home),
              patch.object(Service, "_request") as fetch, patch("mundane.checks.Client") as model):
            for field in ("access", "services"):
                (home / ".mundane/config.toml").write_text(field + "=false")
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(["doctor", "--all"]), 1)
                self.assertIn(f"Invalid [{field}] settings", err.getvalue())
            fetch.assert_not_called()
            model.assert_not_called()

    def test_doctor_all_checks_agent_settings_without_printing_models(self):
        with patch("mundane.checks.doctor", return_value="Ready"):
            config = MODEL + '[agents]\nallowed_models=["private-model"]\n'
            result = self.doctor(config, "--all")
            self.assertIn("OK Agents", result)
            self.assertNotIn("private-model", result)
            result = self.doctor(config + "max_agents=0", "--all", expected=1)
            self.assertIn("FAIL Agents", result)
            self.assertIn("agents.max_agents", result)
            self.assertIn("OK Model", result)
            self.assertNotIn("private-model", result)

    def test_doctor_all_validates_browser_switches(self):
        with patch("mundane.checks.doctor", return_value="Ready"):
            config = MODEL + '[browser]\nreview=true\ntheme="animals"\n'
            self.assertIn("OK Browser", self.doctor(config, "--all"))
            result = self.doctor(config + 'port="false"', "--all", expected=1)
            self.assertIn("FAIL Browser", result)
            self.assertIn("browser.port", result)
            self.assertIn("OK Model", result)
            result = self.doctor(MODEL + '[browser]\ntheme="unknown"', "--all", expected=1)
            self.assertIn("browser.theme", result)

    def test_browser_and_doctor_validate_the_overridden_table(self):
        home = self.root / "home"
        (home / ".mundane").mkdir(parents=True)
        (home / ".mundane/config.toml").write_text("browser=false\n" + MODEL)
        (self.root / ".mundane").mkdir()
        (self.root / ".mundane/config.toml").write_text("[browser]\nmerge=true\n")
        with (chdir(self.root), patch.object(Path, "home", return_value=home),
              patch("mundane.checks.doctor", return_value="Ready"), redirect_stdout(io.StringIO()) as out):
            self.assertEqual(main(["doctor", "--all"]), 0)
            self.assertIn("OK Browser", out.getvalue())
            _, _, _, port, browser = load_browser(parse_args(["chat"]))
        self.assertEqual(browser.enabled, {"merge"})
        self.assertIsNone(port)

    def test_invalid_history_does_not_skip_workspace(self):
        result = self.doctor("[history]\nretention_days=0", "--all", "--workspace", str(self.root), expected=1)
        self.assertIn("OK Local workspace", result)
        self.assertIn("FAIL History", result)
        self.assertIn("history.retention_days", result)
        self.assertIn("Failed checks: 2", result)  # History and missing model.

    def test_ssh_masks_host_and_workspace_on_success_and_failure(self):
        remote = self.root / "fixture-secret"
        remote.mkdir()
        config = '[worker]\ntype="ssh"\nhost="fixture-secret"\n' + JIRA
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with (patch("mundane.remote_worker.ssh_command", return_value=command),
              patch.object(Service, "_request", return_value={"accountId": "ok"}),
              patch("mundane.remote_worker.waiting") as waiting):
            for flag in ("--worker", "--all"):
                with self.subTest(flag=flag):
                    result = self.doctor(config, flag, "--workspace", str(remote), expected=int(flag == "--all"))
                    self.assertIn("SSH workspace on [redacted]", result)
                    self.assertIn("OK SSH workspace", result)
                    result = self.doctor(config, flag, "--workspace", str(remote / "missing"), expected=1)
                    self.assertIn("FAIL SSH workspace", result)
                    self.assertIn("[redacted]", result)
            self.assertIn("Connecting to [redacted]", str(waiting.call_args_list))
            self.assertNotIn("fixture-secret", str(waiting.call_args_list))

    def test_ssh_only_starts_worker_without_a_model_or_services(self):
        config = ('model=false\nservices=false\n[worker]\ntype="ssh"\nhost="example"\n'
                  '[access]\nreadable_dirs=["."]\nwritable_dirs=["."]\nwrite_approval="disabled"')
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with patch("mundane.remote_worker.ssh_command", return_value=command), patch("mundane.checks.Client") as client:
            result = self.doctor(config, "--worker", "--workspace", str(self.root))
            self.assertIn("OK SSH workspace", result)
            self.assertIn("Python 3.", result)
            self.assertIn("write_approval", result)
            self.assertIn("disables file editing tools", result)
            self.assertIn("Chat commands are disabled.", result)
            self.assertNotIn("Add --worker", result)
            client.assert_not_called()

    def test_command_policy_is_independent_of_file_grants(self):
        config = ('[access]\nwrite_approval="disabled"\n[worker]\ntype="ssh"\nhost="example"\n'
                  f'workspace={json.dumps(str(self.root), ensure_ascii=False)}\n'
                  '[commands.probe]\nargv=["unused"]\ndescription="Probe build"\n')
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with (patch("mundane.remote_worker.ssh_command", return_value=command),
              patch("mundane.remote_worker.Worker.run_command") as run):
            for policy, mode in (("allow", "Runs immediately"), ("ask", "Asks each time")):
                result = self.doctor(config + f'chat="{policy}"', "--worker")
                self.assertIn("File tools - Read roots: 0. Write roots: 0. Write approval: disabled", result)
                self.assertIn(f"Chat command probe - {mode}", result)
                self.assertIn("outside file grants", result)
            run.assert_not_called()

    def test_effective_grants_local_and_worker(self):
        workspace = self.root / "checkout"
        workspace.mkdir()
        (workspace / "part").mkdir()
        config_dir = self.root / "config-dir"
        config_dir.mkdir()
        self.config = config_dir / "config.toml"
        worker = '[worker]\ntype="ssh"\nhost="example"\n'
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with (patch("mundane.remote_worker.ssh_command", return_value=command),
              patch("mundane.checks.doctor", return_value="Ready")):
            for remote, grants, roots in ((False, [], 0), (False, ["."], 0),
                                          (False, [".", "../checkout/part"], 1),
                                          (False, ["../checkout"], 1),
                                          (True, [], 0), (True, [str(self.root / "outside")], 0),
                                          (True, ["part", str(self.root / "outside")], 1),
                                          (True, ["."], 1)):
                with self.subTest(remote=remote, grants=grants):
                    (self.root / "outside").mkdir(exist_ok=True)
                    text = MODEL + f'[access]\nreadable_dirs={json.dumps(grants)}\nwritable_dirs={json.dumps(grants)}\nwrite_approval="never"\n'
                    output = self.doctor(text + (worker if remote else ""), "--all", "--workspace", str(workspace))
                    self.assertIn("OK Model", output)
                    self.assertIn("Workspace connection:", output)
                    self.assertIn(f"Read roots: {roots}. Write roots: {roots}.", output)
                    self.assertEqual("read_file unavailable" in output, not roots)
                    self.assertEqual("write_file unavailable" in output, not roots)
                    if not grants:
                        self.assertIn("No directories configured in access.readable_dirs.", output)
                    elif (remote and grants != ["."]) or (not remote and "." in grants):
                        self.assertIn("does not grant access in workspace", output)
                        self.assertIn(str(self.root / "outside" if remote else config_dir), output)

    def test_edit_requires_overlapping_grants_on_each_host(self):
        for name in ("inputs", "outputs", "outputs/sub"):
            (self.root / name).mkdir()
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with (patch("mundane.remote_worker.ssh_command", return_value=command),
              patch("mundane.checks.doctor", return_value="Ready")):
            for host in ("", '[worker]\ntype="ssh"\nhost="example"\n'):
                for reads, editable in (([], False), (["inputs"], False), (["outputs/sub"], True), (["."], True)):
                    with self.subTest(worker=bool(host), reads=reads):
                        access = (f'[access]\nreadable_dirs={json.dumps(reads)}\n'
                                  'writable_dirs=["outputs"]\nwrite_approval="never"\n')
                        output = self.doctor(MODEL + host + access, "--all", "--workspace", str(self.root))
                        self.assertNotIn("write_file unavailable", output)
                        self.assertEqual("edit_file unavailable. Editing requires overlapping" in output, not editable)

    def test_git_check_runs_on_the_workspace_host(self):
        access = '[access]\nreadable_dirs=["."]\n'
        ssh = '[worker]\ntype="ssh"\nhost="example"\n'
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=git_environment(), check=True)
        args = ["--workspace", str(self.root)]
        with patch("mundane.checks.doctor", return_value="Ready"):
            self.assertIn("Git checkout accessible", self.doctor(MODEL + access, "--all", *args))
            env = dict(git_environment(), GIT_TEST_ASSUME_DIFFERENT_OWNER="1")
            with patch("mundane.tools.git.git_environment", return_value=env):
                result = self.doctor(MODEL + access, "--all", *args, expected=1)
                self.assertIn("OK Local workspace connection", result)
                self.assertIn("FAIL Local Git checkout", result)
                self.assertIn("project owner", result)
                self.assertNotIn("safe.directory", result)
        with patch("mundane.remote_worker.ssh_command", return_value=command):
            self.assertIn("Git checkout accessible", self.doctor(access + ssh, "--worker", *args))
            (self.root / ".git/config").write_text("[invalid")
            result = self.doctor(access + ssh, "--worker", *args, expected=1)
            self.assertIn("OK SSH workspace connection", result)
            self.assertIn("FAIL SSH Git checkout", result)
            self.assertIn("Git rev-parse failed", result)

    def test_all_reports_independent_failures_and_still_probes_model(self):
        steps = [{"call": "probe", "args": {"number": 42}}]
        with running_provider(steps) as provider, patch.object(Service, "_request", return_value={}):
            model = MODEL.replace("http://localhost/v1", provider.url)
            result = self.doctor(model + '[access]\nreadable_dirs=["missing"]\n' + JIRA,
                                 "--all", expected=1)
            self.assertIn("FAIL Local workspace", result)
            self.assertIn("FAIL jira", result)
            self.assertIn("OK Model", result)
            self.assertEqual(len(provider.requests), 1)

    def test_workspace_errors_do_not_echo_credentials_before_service_check(self):
        with patch.object(Service, "_request", return_value={"accountId": "ok"}):
            result = self.doctor('[access]\nreadable_dirs=["fixture-secret"]\n' + JIRA,
                                 "--all", expected=1)
        self.assertIn("[redacted]", result)
        self.assertIn("OK jira", result)

    def test_all_selects_configured_ssh_and_continues_if_model_missing(self):
        config = ('[worker]\ntype="ssh"\nhost="example"\n'
                  f'workspace={json.dumps(str(self.root), ensure_ascii=False)}\n' + JIRA)
        command = [sys.executable, "-I", "-u", "-c", LAUNCHER]
        with (patch("mundane.remote_worker.ssh_command", return_value=command),
              patch.object(Service, "_request", return_value={"accountId": "7"})):
            result = self.doctor(config, "--all", expected=1)
        self.assertIn("OK SSH workspace", result)
        self.assertIn("OK jira", result)
        self.assertIn("FAIL Model", result)
