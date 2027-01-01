"""Exercise workspace selection and trust using local, disposable worker processes."""

import io
import json
import sys
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mundane.__main__ import main, parse_args
from mundane.config import load
from scratch import scratch_workspace


MODEL = '[model]\nname="test"\nbase_url="http://localhost/v1"\n'
SSH = '[worker]\ntype="ssh"\nhost="fixture"\nworkspace="/project"\n'
COMMAND = '[worker]\ntype="command"\nworkspace="/workspace"\n'


class WorkerConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        self.project = self.root / "host project"
        self.project.mkdir()
        self.config = self.root / "worker.toml"
        self.enterContext(chdir(self.project))
        self.enterContext(patch.object(Path, "home", return_value=self.root))

    def settings(self, text, *args):
        self.config.write_text(MODEL + text)
        return load(parse_args(["chat", "--worker", "--config", "../worker.toml", *args]))[1]

    def test_explicit_selection_for_all_modes(self):
        self.config.write_text(MODEL + SSH)
        for mode in (["chat"], ["review", "base", "head"], ["merge", "--list"], ["port"]):
            args = mode + ["--config", "../worker.toml"]
            with self.subTest(mode=mode):
                warnings = []
                settings = load(parse_args(args), warn=warnings.append)[1]
                self.assertIn("--worker", str(warnings))
                self.assertFalse(settings.worker_identity)
                remote = load(parse_args(args + ["--worker", "--workspace", "C:/my project"]))[1]
                self.assertEqual(remote.host, "fixture")
                self.assertEqual(remote.workspace, "C:/my project")
                self.assertEqual(remote.execution, {})

    def test_workspace_identity_and_policy(self):
        text = (COMMAND + 'command=["start", "{workspace}", "{id}"]\ncleanup=["stop", "{id}"]\n'
                '[worker.execution]\napproval="never"\n')
        worker = self.settings(text)
        self.assertEqual(worker.host_workspace, self.project)
        self.assertEqual(worker.workspace, "/workspace")
        self.assertIn(self.project.name, worker.display_host)
        self.assertEqual(worker.execution, dict(approval="never", timeout_seconds=120, output_limit=16000))
        self.assertEqual(worker.host, self.settings(text, "--workspace", ".").host)
        self.assertNotEqual(worker.host, self.settings(text.replace("start", "other")).host)
        (self.root / "another").mkdir()
        self.assertNotEqual(worker.host, self.settings(text, "--workspace", "../another").host)
        self.assertEqual(self.settings(SSH + '[worker.execution]\napproval="always"').execution["approval"], "always")

    def test_legacy_ssh_guidance(self):
        self.config.write_text(MODEL + '[ssh]\nhost="fixture"\n')
        warnings = []
        load(parse_args(["chat", "--config", "../worker.toml"]), warn=warnings.append)
        self.assertIn('set type = "ssh"', str(warnings))
        self.assertIn("--worker", str(warnings))

    def test_cleanup_requires_launch_specific_arguments(self):
        self.assertFalse(self.settings(COMMAND + 'command=["start"]').cleanup)
        for start, stop in (("fixed", "fixed"), ("run-{id}", "fixed"), ("fixed", "run-{id}")):
            text = COMMAND + f'command=["start", "{start}"]\ncleanup=["stop", "{stop}"]'
            with self.subTest(start=start, stop=stop), self.assertRaisesRegex(ValueError, "{id}"):
                self.settings(text)
        self.settings(COMMAND + 'command=["start", "--name=run-{id}"]\ncleanup=["stop", "run-{id}"]')

    def test_invalid_launch_settings(self):
        template = COMMAND + 'command=["start"]\n'
        for text in ("", '[worker]\n', COMMAND, COMMAND + 'command="oops"', COMMAND + "command=[]",
                     COMMAND + 'command=["{workspace}/launcher"]', template + 'cleanup=["{id}"]',
                     template + 'host="unexpected"', template + 'python="sh"', SSH + 'command=["start"]',
                     *[template + "[worker.execution]\n" + entry for entry in
                       ("timeout_seconds=true", "timeout_seconds=0", "output_limit=-1", "output_limit=1000001",
                        'permission="never"', 'approval="automatic"')]):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.settings(text)
        with self.assertRaisesRegex(ValueError, "trace"):
            self.settings(template, "--trace", "trace.log")

    def test_commands_cannot_be_enabled_by_project_config(self):
        path = self.project / ".mundane/config.toml"
        path.parent.mkdir()
        for text in (COMMAND + 'command=["start"]', SSH + '[worker.execution]\napproval="never"'):
            path.write_text(MODEL + text)
            with self.assertRaisesRegex(ValueError, "--config"):
                load(parse_args(["chat", "--worker"]))
        path.write_text(MODEL + COMMAND + 'command=["start"]')
        with self.assertRaisesRegex(ValueError, "outside"):
            load(parse_args(["chat", "--worker", "--config", str(path)]))
        trusted = self.settings(SSH)
        self.assertEqual(trusted.host, "fixture")
        self.assertFalse(trusted.execution)

    def test_doctor_and_workflows_use_selected_worker(self):
        # Forward stdin and stdout directly to the real bootstrap on this machine.
        command = [sys.executable, "-I", "-u", "-c", "import sys; exec(sys.argv[-1])"]
        worker = ('[access]\nreadable_dirs=["."]\n[worker]\ntype="command"\n'
                  f'workspace={json.dumps(str(self.project))}\ncommand={json.dumps(command)}\n')
        self.config.write_text(worker, encoding="utf-8")
        flags = ["--config", "../worker.toml"]
        (self.project / "src").mkdir()
        (self.project / "dst").mkdir()
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            with patch("mundane.remote_worker.open_channel") as launch:
                self.assertEqual(main(["doctor", "--all", *flags]), 1)
                self.assertIn("doctor --worker", output.getvalue())
                launch.assert_not_called()
            self.assertEqual(main(["doctor", "--worker", *flags]), 0, errors.getvalue())
            self.assertIn("OK Worker workspace", output.getvalue())
            self.assertIn("Read roots: 1", output.getvalue())
            self.assertEqual(main(["port", "--worker", *flags, "--setup", "--source", "src", "--target", "dst"]),
                             0, errors.getvalue())
            self.config.write_text(MODEL + worker, encoding="utf-8")
            self.assertEqual(main(["merge", "--worker", *flags, "--list"]), 0, errors.getvalue())
            options = ["--worker", *flags, "--workspace", str(self.project)]
            with patch("sys.stdin", io.StringIO("")):
                self.assertEqual(main(["port", *options, "--resume", "dst"]), 0, errors.getvalue())
            self.assertIn("--worker --resume NAME. Reuse the same --config and --workspace.", errors.getvalue())
