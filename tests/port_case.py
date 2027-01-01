"""Build scripted replies and run offline port scenarios across CLI processes."""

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


def python(code):
    return [sys.executable, "-I", "-B", "-c", code]


def command(argv, *, permission="ask", writes=False, description="Run a project check."):
    return dict(argv=argv, permission=permission, writes=writes, description=description,
                timeout_seconds=180, output_limit=12000)


def baseline_config(name, argv):
    return (f'[port]\nbaseline=["{name}"]\n[commands.{name}]\n'
            f'port="ask"\ndescription="Run {name}."\nargv={json.dumps(argv)}\n')


def say(text):
    return {"text": text}


def component(name, *depends):
    return dict(id=name, description="Convert " + name, depends=depends,
                targets=["dst/" + name], sources=["src/x"])


def plan(*parts):
    return {"call": "submit_plan", "args": {"components": parts}}


def read(path):
    return {"call": "read_file", "args": {"path": path}}


def save(path, content, **args):
    return {"call": "save_target", "args": dict(path=path, content=content, **args)}


def done(summary):
    return {"call": "submit_conversion", "args": dict(status="done", summary=summary)}


def blocked(summary):
    return {"call": "submit_conversion", "args": dict(status="blocked", summary=summary)}


def passed(evidence):
    return {"call": "submit_review", "args": dict(evidence=evidence, findings=[])}


def fix(issue):
    return {"call": "submit_review", "args": dict(evidence="Inspected files", findings=[dict(issue=issue)])}


def tools(request):
    return {tool["function"]["name"] for tool in request.get("tools", [])}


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
