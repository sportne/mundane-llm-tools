"""Serve a fixed set of assets and a small authenticated loopback API."""

import json
import secrets
import sys
import threading
import webbrowser
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .. import images
from . import agents, chat, merges, migrations, reviews
from .registry import Registry

STATIC = Path(__file__).with_name("static")
# Only these packaged files are public, even if other files exist in STATIC.
PUBLIC_FILES = {
    "text/css": ("agents.css", "app.css", "approval.css", "chat.css", "merge.css", "sessions.css", "work.css"),
    "text/javascript": (
        "agents.js", "app.js", "approval.js", "chat-input.js", "chat-output.js", "conversation.js", "diff.js",
        "format.js", "images.js", "live.js", "merge.js", "port-prompts.js", "port.js", "review.js",
        "sessions.js", "tools.js",
    ),
    "image/svg+xml": (
        "carrier.svg", "charting.svg", "dry-dock.svg", "formation.svg", "inspection-leak.svg", "launch.svg",
        "lookout.svg", "mark.svg", "replenishment.svg", "rescue.svg", "submarine.svg", "sweep.svg",
    ),
}
ASSETS = {"/": ("index.html", "text/html")}
ASSETS.update({"/" + name: (name, mime) for mime, names in PUBLIC_FILES.items() for name in names})
MAX_BODY = 256 * 1024


class Server(ThreadingHTTPServer):
    @property
    def chat(self):
        return self.registry.root

    @chat.setter
    def chat(self, owner):
        if hasattr(self, "registry"):
            self.registry.close()
        self.registry = Registry(owner, parallel=self.parallel)

    def shutdown(self):
        self.registry.stop()
        super().shutdown()

    def server_close(self):
        self.registry.close()
        super().server_close()

    def __init__(self, chat, *, parallel=False):
        self.parallel = parallel
        self.chat = chat
        # Editing this checkout must not replace the running approval UI.
        self.assets = {path: ((STATIC / name).read_bytes(), mime)
                       for path, (name, mime) in ASSETS.items()}
        self.token = secrets.token_urlsafe(32)
        # 127.0.0.1 accepts connections on this machine only. Port zero asks the OS to
        # choose an available port for this run.
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.host
        # Fragments stay out of HTTP requests, log lines and referrers.
        self.url = self.origin + "/#" + self.token


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    # Static assets already contain bytes. For API replies, JSON encodes Python lists and
    # dictionaries as text that JavaScript can read with response.json().
    def reply(self, status, body=b"", mime="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        # Ask the browser to load resources from this server, block embedding in other pages
        # and prevent ordinary form navigation. app.js submits forms through the API.
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    # Host identifies the destination. Origin identifies the page making the request and can
    # be absent on reads. The page needs to load before app.js can attach the secret token
    # to API calls.
    def allowed(self):
        if self.headers.get_all("Host") != [self.server.host]:
            return False
        origins = self.headers.get_all("Origin", [])
        if origins != [self.server.origin] and (origins or self.command == "POST"):
            return False
        if self.command == "GET" and self.path in ASSETS:
            return True
        auth = self.headers.get_all("Authorization", [])
        return len(auth) == 1 and secrets.compare_digest(auth[0].encode(), ("Bearer " + self.server.token).encode())

    def owner(self):
        keys = self.headers.get_all("X-Mundane-Chat", [])
        if len(keys) > 1:
            self.reply(400)
            return None
        owner = self.server.registry.lookup(keys[0] if keys else None)
        if not owner:
            self.reply(404)
        return owner

    # The standard library calls do_GET for reads. A question mark separates the route from
    # parameters such as the first transcript turn to return.
    def do_GET(self):
        if not self.allowed():
            return self.reply(403)
        if self.path in ASSETS:
            return self.reply(200, *self.server.assets[self.path])
        owner = self.owner()
        if not owner:
            return
        if self.path == "/api/chats":
            return self.reply(200, self.server.registry.directory())
        path, _, query = self.path.partition("?")
        if path == "/api/transcript" and not owner.port:
            try:
                params = parse_qs(query, max_num_fields=3, strict_parsing=True)
                if params.keys() - {"conversation", "count", "start"} or any(len(v) != 1 for v in params.values()):
                    raise ValueError
                start = int(params["start"][0]) if "start" in params else None
                if start is not None and start < 0:
                    raise ValueError
                turns = owner.transcript_page(int(params["conversation"][0]), int(params["count"][0]), start)
            except (ValueError, KeyError):
                return self.reply(400)
            return self.reply(409) if turns is None else self.reply(200, turns)
        if path != "/api/state":
            return self.reply(404)
        try:
            params = parse_qs(query, max_num_fields=2, strict_parsing=True)
            if params.keys() - {"after", "seen"} or any(len(v) != 1 for v in params.values()):
                raise ValueError
            # app.js sends the last revision it received and how many turns it has seen. A
            # 204 response means nothing changed, so the page can skip redrawing.
            after = int(params.get("after", [-1])[0])
            seen = int(params.get("seen", [0])[0])
            if seen < 0:
                raise ValueError
        except ValueError:
            return self.reply(400)
        state = owner.snapshot(after, seen)
        if state and state.get("withMerge"):
            state["maxActionBytes"] = MAX_BODY
        return self.reply(204) if state is None else self.reply(200, state)

    def do_POST(self):
        # Drain a bounded request before replying. Closing a socket with
        # unread data can discard even the error response on Windows.
        if "Transfer-Encoding" in self.headers:
            return self.reply(415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.reply(400)
        allowed = self.allowed()
        limit = MAX_BODY
        if allowed and self.path == "/api/chat" and not self.server.chat.port:
            limit += images.MAX_ENCODED
        payload = self.rfile.read(min(limit + 1, max(0, size)))
        if not allowed:
            return self.reply(403)
        owner = self.owner()
        if not owner:
            return
        if self.path not in ("/api/chat", "/api/cancel", "/api/action", "/api/approval", "/api/reply",
                             "/api/evidence", "/api/chats", "/api/input", "/api/agent-detail"):
            return self.reply(404)
        if self.headers.get_content_type() != "application/json":
            return self.reply(415)
        try:
            if not 0 < size <= limit:
                return self.reply(413)
            if len(payload) != size:
                raise ValueError
            if size > MAX_BODY and b'"images"' not in payload:
                return self.reply(413)
            data = json.loads(payload.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            if self.path == "/api/chats":
                return self.reply(*self.server.registry.change(owner, data))
            if self.path == "/api/agent-detail":
                if owner.port or not self.headers.get("X-Mundane-Chat"):
                    raise ValueError
                return self.reply(*agents.detail(owner, data))
            if self.path == "/api/input":
                if owner.port or not self.headers.get("X-Mundane-Chat"):
                    raise ValueError
                return self.reply(owner.inputs.request(data, MAX_BODY))
            if self.path == "/api/evidence":
                if owner.port or owner is not self.server.chat:
                    raise ValueError
                return self.reply(*reviews.read_evidence(owner, data))
            # New work goes on the queue. Replies, approvals and stops must reach the
            # running job directly because it may already be waiting for this tab.
            if self.path == "/api/reply":
                if (not (owner.host or owner.info.get("mergeCommands")) or data.keys() != {"turn", "id", "answer"}
                        or type(data["turn"]) is not int or not isinstance(data["id"], str)
                        or not isinstance(data["answer"], str) or "\0" in data["answer"]):
                    raise ValueError
                data["answer"].encode("utf-8")
                accepted = owner.decide(data["turn"], data["id"], data["answer"])
            elif self.path == "/api/chat":
                if owner.port:
                    raise ValueError
                question = data.get("question")
                if (not isinstance(question, str) or not question.strip()
                        or type(data.get("revision")) is not int):
                    raise ValueError
                question.encode("utf-8")
                if "targets" in data:
                    if not self.headers.get("X-Mundane-Chat"):
                        raise ValueError
                    data["targets"] = agents.parse_targets(data)
                elif data.keys() - {"images"} != {"question", "revision"}:
                    raise ValueError
                attachments = data.get("images", [])
                images.validate(attachments)
                if size - sum(map(len, attachments)) > MAX_BODY:
                    return self.reply(413)
                accepted = owner.enqueue(dict(data, action="chat", question=question + images.marker(attachments)))
                if accepted and "targets" in data:
                    return self.reply(202, {"id": accepted})
            elif self.path == "/api/approval":
                if (data.keys() != {"turn", "id", "approved"} or type(data["turn"]) is not int
                        or not isinstance(data["id"], str) or type(data["approved"]) is not bool):
                    raise ValueError
                accepted = owner.decide(data["turn"], data["id"], data["approved"])
            elif self.path == "/api/action":
                action = data.get("action")
                if not isinstance(action, str) or type(data.get("revision")) is not int:
                    raise ValueError
                if action == "port":
                    valid = owner.host is not None and migrations.valid_request(data)
                elif action == "merge":
                    valid = (owner is self.server.chat and owner.info.get("withMerge")
                             and merges.valid_request(data, owner.info.get("mergeCommands", [])))
                elif owner.port:
                    valid = False
                elif action in ("agents", "agentClose"):
                    valid = self.headers.get("X-Mundane-Chat") and agents.valid_action(data)
                elif action in reviews.REVIEW_ACTIONS:
                    valid = owner is self.server.chat and reviews.valid_request(data)
                else:
                    valid = chat.valid_request(data, owner.services, owner.tools.available)
                if not valid:
                    raise ValueError
                for value in data.values():
                    if isinstance(value, str):
                        value.encode("utf-8")
                accepted = owner.enqueue(data)
                if accepted:
                    return self.reply(202, {"id": accepted})
            else:
                if type(data.get("id")) is not int:
                    raise ValueError
                accepted = owner.cancel(data["id"])
        except images.ImageTooLarge:
            return self.reply(413)
        except (ValueError, RecursionError):
            return self.reply(400)
        # 202 means accepted. The page polls for the outcome. A 409 means the request no
        # longer fits the current state, for example after another tab took action.
        return self.reply(202 if accepted else 409)


def run_jobs(chat):
    """Give an idle terminal user one chance to save the current chat in the browser."""
    warned = None
    while not chat.registry or not chat.registry.stopping:
        try:
            chat.run_next()
        except KeyboardInterrupt:
            terminal = next((s for s in (sys.stderr, sys.stdout) if s and s.isatty()), None)
            if chat.port or not terminal or not sys.stdin or not sys.stdin.isatty():
                raise
            with chat.lock:
                # A poll can change worker connection status between interrupts.
                # Only a new job should reset the warning.
                chats = chat.registry.chats.values() if chat.registry else [chat]
                sequence = chat.registry.sequence if chat.registry else chat.sequence
                if any(owner.active for owner in chats) or not any(owner.info["dirty"] for owner in chats):
                    raise
                if warned == sequence:
                    raise
                warned = sequence
            hint = "Export it before leaving the demo." if chat.info.get("demo") else "Use Save in the browser."
            print(f"Unsaved chat. {hint} Press Ctrl+C again to exit without saving.", file=terminal, flush=True)


def access_summary(chat):
    lines = []
    if not chat.port:
        lines.append({"disabled": "File tools are read-only.", "always": "Approval required for each file.",
                      "never": "Warning! Files can be written without approval."}[chat.info["policy"]])
    if chat.host:
        lines.append("Migration dashboard.")
    commands = [f"Chat · {name} · {cmd['permission']}" for name, cmd in chat.info.get("chatCommands", {}).items()
                if name in chat.tools]
    commands.extend(f"Merge · {name} · {policy}" for name, policy in chat.info.get("mergeCommands", {}).items())
    commands.extend(f"Port · {name} · {cmd['permission']}" for name, cmd in chat.info.get("commands", {}).items())
    if commands:
        lines.append("Project commands can read and change files outside file grants. Output may reach the model.")
        lines.extend(commands)
    return "\n".join(lines)


def serve(chat, *, launch=True, parallel=False):
    with ExitStack() as stack:
        # The launcher owns the migration host. Release the chat worker even if loading
        # the browser assets or binding the listener fails.
        if chat.remote and not chat.port:
            stack.callback(chat.remote.close)
        if chat.session:
            stack.callback(chat.session.reset)
        server = stack.enter_context(Server(chat, parallel=parallel))
        # The main thread dispatches jobs while HTTP handlers deliver decisions and stops.
        listener = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        listener.start()
        try:
            if chat.session and chat.session.history:
                print("History enabled. Saving plaintext chat and tool results on disk.")
            print(f"Open {server.url}\n{access_summary(chat)}")
            if parallel:
                print("Additional chats are read-only. Writes, review and migration run exclusively.")
                if server.registry.parallel_limit == 1:
                    print("The shared token limit keeps all jobs in a single queue.")
            if chat.info.get("demo"):
                print("The demo workspace and its saved data are deleted on exit.")
            elif not chat.port:
                print("Use Save in the browser to keep your chat before stopping the server.")
            print("Press Ctrl+C to exit.", flush=True)
            if launch:
                webbrowser.open(server.url)
            run_jobs(chat)
        finally:
            server.shutdown()
            listener.join()
