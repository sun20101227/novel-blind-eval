"""Serve synthetic browser motion checks without starting the application or its APIs."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROUTES = {"/": "tests/motion-browser.html", "/__motion-navigation": "tests/motion-navigation.html"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        relative = ROUTES.get(path, path.lstrip("/") if path.startswith("/static/") else "")
        target = (ROOT / relative).resolve()
        if not relative or not target.is_relative_to(ROOT) or not target.is_file():
            self.send_error(404)
            return
        content = target.read_bytes()
        kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}.get(target.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=13918)
    args = parser.parse_args()
    print(f"Open http://localhost:{args.port} and click Run checks.", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
