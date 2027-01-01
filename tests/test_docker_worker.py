"""Check the published launcher offline. Opt in to a local, prebuilt Docker image."""

import csv
import json
import os
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from mundane import interaction, terminal
from mundane.__main__ import parse_args
from mundane.chat import prepare_chat
from mundane.config import Model, load
from mundane.diagnostics import Diagnostics
from mundane.remote_worker import Worker
from scratch import scratch_workspace
from test_ssh import execute


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/docker-worker"


class DockerExampleTests(unittest.TestCase):
    def setUp(self):
        self.project = self.enterContext(scratch_workspace()) / "project, one"
        self.project.mkdir()
        args = parse_args(["chat", "--worker", "--config", str(EXAMPLE / "config.toml"),
                           "--workspace", str(self.project)])
        self.settings = load(args)[1]

    def test_disposable_launcher(self):
        argv = self.settings.command
        self.assertIn("--rm", argv)
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        self.assertEqual(argv[argv.index("--name") + 1], self.settings.cleanup[-1])
        mount = argv[argv.index("--mount") + 1].replace("{workspace}", "/project, one")
        self.assertEqual(next(csv.reader([mount])), ["type=bind", "source=/project, one", "target=/workspace"])
        command = self.settings.commands["chat"]["python_version"]
        self.assertEqual(command["permission"], "ask")
        self.assertEqual(command["argv"], ["python3", "--version"])

    @unittest.skipUnless(os.getenv("MUNDANE_TEST_DOCKER") == "1", "requires local mundane-minimal image")
    def test_disposable_containers(self):
        # Create the repo as the host account so Git checks actual bind-mount ownership.
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True, timeout=15,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        scripts = dict(network="ls /sys/class/net", account="id -un",
                       packages="test ! -e /usr/bin/apt && test ! -e /usr/bin/apt-get && test ! -e /var/lib/apt",
                       share="touch /tmp/first && echo ok > shared", check="test ! -e /tmp/first && cat shared",
                       timeout="sleep 60", read="cat shared", stop="touch started && sleep 60", alive="echo alive")
        commands = {name: dict(argv=["/bin/sh", "-c", script], description=name, timeout_seconds=2,
                               permission="ask", output_limit=1000, writes=False) for name, script in scripts.items()}
        config = replace(self.settings, commands={"chat": commands})

        def start():
            worker = Worker(config, Model("http://localhost"), None, None, chat=True,
                            approve_command=lambda *_: True)
            self.addCleanup(worker.close)
            workspace = worker.start()
            workspace.tools = prepare_chat(workspace, Diagnostics(), {}, None)
            return workspace

        def run(workspace, command):
            result = json.loads(execute(workspace, command))
            self.assertEqual(result["returncode"], 0, result)
            return result["output"].strip()

        first = start()
        name = "mundane-" + first.remote.channel.run_id
        second = start()
        self.assertEqual(run(first, "network"), "lo")
        self.assertEqual(run(first, "account"), "mundane")
        run(first, "packages")
        run(first, "share")
        self.assertEqual((self.project / "shared").read_text().strip(), "ok")
        self.assertIn("?? shared", execute(second, "git_status", path="."))
        self.assertIn("shared", execute(second, "find_files", pattern="shared"))
        self.assertEqual(run(second, "check"), "ok")
        self.assertEqual(json.loads(execute(first, "timeout"))["status"], "timeout")

        def container_names():
            return subprocess.check_output(["docker", "ps", "-a", "--format", "{{.Names}}"],
                                           text=True, timeout=15).splitlines()

        self.assertNotIn(name, container_names())
        # Reconnect to the same mount, then cancel only this new launch mid-command.
        self.assertEqual(run(first, "read"), "ok")
        replacement = "mundane-" + first.remote.channel.run_id
        self.assertNotEqual(name, replacement)
        stop = Mock()
        stop.is_set.side_effect = (self.project / "started").exists
        with interaction.using(terminal, stop), self.assertRaises(interaction.Cancelled):
            execute(first, "stop")
        self.assertNotIn(replacement, container_names())
        self.assertEqual(run(second, "alive"), "alive")
