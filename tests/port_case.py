"""Run an offline port scenario across fresh CLI processes."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

from fake_provider import running_provider
from scratch import scratch_workspace


ROOT = Path(__file__).resolve().parents[1]
NEW = ["--source", "src", "--target", "dst"]
RESUME = ["--resume", "dst"]
AUTOMATIC = "Port\n\napprove\nautomatic\ndestination\nyes\n"


class PortCase(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(scratch_workspace())
        (self.root / "src").mkdir()
        (self.root / "src/x").write_text("legacy")
        self.destination = self.root / "dst"
        self.destination.mkdir()
        self.target = self.root / "dst/a"
        self.provider = self.enterContext(running_provider([]))
        self.access = 'writable_dirs=["dst"]\n'
        self.config = self.provider.write_config(self.root, access=self.access)

    def invoke(self, flags, answers, steps, *, code=0, entry=("-m", "mundane")):
        self.provider.steps.extend(steps)
        start = len(self.provider.requests)
        args = [sys.executable, "-B", "-X", "utf8", *entry, "port", "--config", str(self.config),
                "--workspace", str(self.root), *flags]
        result = subprocess.run(args, cwd=ROOT, input=answers, encoding="utf-8",
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return self.provider.requests[start:]

    def record(self, name="migration.json"):
        path, = (self.root / ".mundane-llm-tools/ports").glob("*/" + name)
        return path.read_text(encoding="utf-8")

    def state(self):
        return json.loads(self.record())["state"]
