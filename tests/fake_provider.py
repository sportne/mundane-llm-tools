"""Serve scripted Models and Chat Completions responses on loopback.

CLI tests and manual demos use the same server to exercise real HTTP
requests without credentials or a running model. Each completion attempt
can return a message, delay, fail or disconnect. Captured request bodies
show which evidence reached each model and whether a retry repeated work.
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scratch import scratch_workspace


READ = {"call": "read_file", "args": {"path": "stock.py"}}
EDIT = {"call": "edit_file", "args": {
    "path": "stock.py", "old_text": "available > requested", "new_text": "available >= requested",
}}
STOCK = "def can_fulfill(available, requested):\n    return available > requested\n"
DEMO = [READ, {"text": "stock.py:2 uses >, so an exact match fails."},
        EDIT, {"echo": True}, EDIT, {"echo": True}, READ, {"echo": True}]


def example_steps(name):
    scripts = Path(__file__).resolve().parents[1] / "examples/fake-provider"
    return json.loads((scripts / f"{name}.json").read_text(encoding="utf-8"))


@contextmanager
def running_provider(steps, **options):
    """Serve a script for the duration of a test, including failed assertions."""
    with Provider(steps, **options) as provider:
        worker = threading.Thread(target=provider.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            yield provider
        finally:
            provider.shutdown()
            worker.join()


class Provider(ThreadingHTTPServer):
    def __init__(self, steps, *, port=0, delay=0, context_limit=None, record=None, models=None):
        self.steps = deque(steps)
        self.models = models
        self.requests = []
        self.delay = delay
        self.context_limit = context_limit
        self.record = record
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}/v1"

    def write_config(self, root, *, delegated=False, access=""):
        config = root / "config.toml"
        if self.models is None:
            self.models = [{"id": "reason"}]
            if delegated:
                self.models.append({"id": "translator"})
        settings = f'[model]\nname="reason"\nbase_url="{self.url}"\n'
        if delegated:
            settings += f'[translator]\nname="translator"\nbase_url="{self.url}"\n'
        config.write_text(settings + '[access]\nreadable_dirs=["."]\n' + access, encoding="utf-8")
        return config


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, value, retry_after=None):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/v1/models":
            return self.reply(404, {"error": "Unknown endpoint"})
        self.server.requests.append({"method": "GET", "path": self.path})
        self.reply(200, {"object": "list", "data": self.server.models})

    def do_POST(self):
        try:
            self.respond()
        except ConnectionError:
            pass  # A cancelled CLI can disconnect during a delay.

    def respond(self):
        if self.path != "/v1/chat/completions":
            return self.reply(404, {"error": "Unknown endpoint"})
        server = self.server
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            last = body["messages"][-1]
        except (ValueError, KeyError, TypeError, IndexError):
            return self.reply(400, {"error": "Expected chat messages"})
        server.requests.append(body)
        if server.record:
            print(json.dumps(body), file=server.record, flush=True)
        if server.context_limit and len(body["messages"]) > server.context_limit:
            return self.reply(400, {"error": {"code": "context_length_exceeded"}})
        if not server.steps:
            return self.reply(409, {"error": "Script exhausted"})
        step = server.steps.popleft()
        time.sleep(step.get("delay", server.delay))
        if step.get("drop"):
            self.close_connection = True
            return
        if "status" in step:
            return self.reply(step["status"], {"error": "scripted failure"}, step.get("retry_after"))
        if step.get("malformed"):
            return self.reply(200, b"{invalid JSON")
        message = {"role": "assistant", "content": last["content"] if step.get("echo") else step.get("text")}
        if "call" in step:
            message["tool_calls"] = [{
                "id": f"call_{len(server.requests)}", "type": "function",
                "function": {"name": step["call"], "arguments": json.dumps(step.get("args", {}))},
            }]
        if "message" in step:
            message = step["message"]
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        result = {"choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        if "usage" in step:
            result["usage"] = {"total_tokens": step["usage"]}
        self.reply(200, result)


def demo_workspace(root):
    (root / "stock.py").write_text(STOCK, encoding="utf-8")
    # A second terminal won't inherit the scratch directory's Git ceiling.
    git = shutil.which("git")
    if git:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run([git, "init", "-q"], cwd=root, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script", type=Path, help="JSON array, one step per completion attempt")
    parser.add_argument("--port", type=int, default=0, help="Default: choose a free port")
    parser.add_argument("--delay", type=float, default=0, help="Seconds per reply")
    parser.add_argument("--context-limit", type=int, help="Reject requests above this many messages")
    parser.add_argument("--record", type=Path, help="New JSONL file for request bodies")
    parser.add_argument("--delegated", action="store_true", help="Include a translator in the demo config")
    args = parser.parse_args()
    if args.delegated and not args.script:
        parser.error("Use a script with separate reasoning and translation steps for --delegated.")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be finite and nonnegative.")
    if args.context_limit is not None and args.context_limit < 1:
        parser.error("--context-limit must be positive.")
    try:
        steps = json.loads(args.script.read_text(encoding="utf-8-sig")) if args.script else DEMO
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        parser.error("Expected a JSON array of step objects.")
    with scratch_workspace() as root, Provider(
            steps, port=args.port, delay=args.delay, context_limit=args.context_limit) as server:
        demo_workspace(root)
        config = server.write_config(root, delegated=args.delegated, access='writable_dirs=["."]\n')
        if args.record:
            try:
                server.record = args.record.open("x", encoding="utf-8")
            except OSError as error:
                parser.error(str(error))
        print(f'Endpoint {server.url}\npython -m mundane chat --config "{config}" --workspace "{root}"')
        if not args.script:
            print("Ask about exact stock, request a fix (decline), ask again (approve), then ask to read stock.py.")
        print("Ctrl+C stops the provider and removes the disposable workspace.", flush=True)
        try:
            server.serve_forever(poll_interval=0.1)
        except KeyboardInterrupt:
            pass
        finally:
            if server.record:
                server.record.close()


if __name__ == "__main__":
    main()
