"""Serve a fixed set of assets and a small authenticated loopback API."""

import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from . import chat, migrations, reviews

STATIC = Path(__file__).with_name("static")
# The browser asks for each page, script, style sheet and image by URL. Map only known URLs
# to packaged files. The second value tells the browser how to interpret the bytes.
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/approval.js": ("approval.js", "text/javascript"),
    "/approval.css": ("approval.css", "text/css"),
    "/work.css": ("work.css", "text/css"),
    "/review.js": ("review.js", "text/javascript"),
    "/port-prompts.js": ("port-prompts.js", "text/javascript"),
    "/port.js": ("port.js", "text/javascript"),
    "/conversation.js": ("conversation.js", "text/javascript"),
    "/tools.js": ("tools.js", "text/javascript"),
    "/diff.js": ("diff.js", "text/javascript"),
    "/chat.css": ("chat.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/sessions.js": ("sessions.js", "text/javascript"),
    "/sessions.css": ("sessions.css", "text/css"),
    "/format.js": ("format.js", "text/javascript"),
    "/launch.svg": ("launch.svg", "image/svg+xml"),
    "/carrier.svg": ("carrier.svg", "image/svg+xml"),
    "/submarine.svg": ("submarine.svg", "image/svg+xml"),
    "/rescue.svg": ("rescue.svg", "image/svg+xml"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
}
MAX_BODY = 256 * 1024


class Server(ThreadingHTTPServer):
    def __init__(self, chat):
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
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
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
        auth = self.headers.get("Authorization", "")
        return secrets.compare_digest(auth.encode(), ("Bearer " + self.server.token).encode())

    # The standard library calls do_GET for reads. A question mark separates the route from
    # parameters such as the first transcript turn to return.
    def do_GET(self):
        if not self.allowed():
            return self.reply(403)
        if self.path in ASSETS:
            return self.reply(200, *self.server.assets[self.path])
        path, _, query = self.path.partition("?")
        if path == "/api/transcript" and not self.server.chat.port:
            try:
                params = parse_qs(query, max_num_fields=3, strict_parsing=True)
                if params.keys() - {"conversation", "count", "start"} or any(len(v) != 1 for v in params.values()):
                    raise ValueError
                start = int(params["start"][0]) if "start" in params else None
                if start is not None and start < 0:
                    raise ValueError
                turns = self.server.chat.transcript_page(int(params["conversation"][0]), int(params["count"][0]), start)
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
        state = self.server.chat.snapshot(after, seen)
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
        payload = self.rfile.read(min(MAX_BODY + 1, max(0, size)))
        if not self.allowed():
            return self.reply(403)
        if self.path not in ("/api/chat", "/api/cancel", "/api/action", "/api/approval", "/api/reply"):
            return self.reply(404)
        if self.headers.get_content_type() != "application/json":
            return self.reply(415)
        try:
            if not 0 < size <= MAX_BODY:
                return self.reply(413)
            if len(payload) != size:
                raise ValueError
            data = json.loads(payload.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            # New work goes on the queue. Replies, approvals and stops must reach the
            # running job directly because it may already be waiting for this tab.
            if self.path == "/api/reply":
                if (not self.server.chat.port or data.keys() != {"turn", "id", "answer"}
                        or type(data["turn"]) is not int or not isinstance(data["id"], str)
                        or not isinstance(data["answer"], str) or "\0" in data["answer"]):
                    raise ValueError
                data["answer"].encode("utf-8")
                accepted = self.server.chat.decide(data["turn"], data["id"], data["answer"])
            elif self.path == "/api/chat":
                if self.server.chat.port:
                    raise ValueError
                question = data.get("question")
                if (data.keys() != {"question", "revision"} or not isinstance(question, str) or not question.strip()
                        or type(data.get("revision")) is not int):
                    raise ValueError
                question.encode("utf-8")
                accepted = self.server.chat.enqueue(dict(data, action="chat"))
            elif self.path == "/api/approval":
                if (data.keys() != {"turn", "id", "approved"} or type(data["turn"]) is not int
                        or not isinstance(data["id"], str) or type(data["approved"]) is not bool):
                    raise ValueError
                accepted = self.server.chat.decide(data["turn"], data["id"], data["approved"])
            elif self.path == "/api/action":
                action = data.get("action")
                if not isinstance(action, str) or type(data.get("revision")) is not int:
                    raise ValueError
                if self.server.chat.port:
                    valid = action == "port" and migrations.valid_request(data)
                elif action in reviews.REVIEW_ACTIONS:
                    valid = reviews.valid_request(data)
                else:
                    valid = chat.valid_request(data, self.server.chat.services)
                if not valid:
                    raise ValueError
                for value in data.values():
                    if isinstance(value, str):
                        value.encode("utf-8")
                accepted = self.server.chat.enqueue(data)
            else:
                if type(data.get("id")) is not int:
                    raise ValueError
                accepted = self.server.chat.cancel(data["id"])
        except (ValueError, RecursionError):
            return self.reply(400)
        # 202 means accepted. The page polls for the outcome. A 409 means the request no
        # longer fits the current state, for example after another tab took action.
        return self.reply(202 if accepted else 409)


def serve(chat, *, launch=True):
    with Server(chat) as server:
        # Keep HTTP requests responsive on background threads while the main thread runs one
        # job at a time, even during a long model call or approval prompt.
        listener = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        listener.start()
        try:
            if chat.session and chat.session.history:
                print("History enabled. Saving plaintext chat and tool results on disk.")
            if chat.port:
                mode = "Migration dashboard. Command approval policy: " + chat.policy
            else:
                mode = {"disabled": "Read-only workspace", "always": "Approval required for each file",
                        "never": "Warning! Files can be written without approval"}[chat.info["policy"]]
            print(f"Open {server.url}\n{mode}. Press Ctrl+C to exit.", flush=True)
            if launch:
                webbrowser.open(server.url)
            while True:
                chat.run_next()
        finally:
            server.shutdown()
            listener.join()
            if chat.session:
                chat.session.reset()
            if chat.remote and not chat.port:
                chat.remote.close()
