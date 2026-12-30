"""Serve the browser regression page on a private, temporary loopback port."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..server import ASSETS, STATIC


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/frontend.js":
            body, mime = Path(__file__).with_suffix(".js").read_bytes(), "text/javascript"
        elif self.path in ASSETS:
            filename, mime = ASSETS[self.path]
            body = (STATIC / filename).read_bytes()
            if self.path == "/":
                # Load the real page with a test script as its entry point. That script
                # supplies sample API replies before it starts app.js, so no model or
                # workspace is needed.
                body = body.replace(b'src="/app.js"', b'src="/frontend.js"')
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        print(f"Open http://127.0.0.1:{server.server_port}/ to run the browser tests. Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
