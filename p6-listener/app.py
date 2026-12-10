import json, os, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HITS = []

class H(BaseHTTPRequestHandler):
    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        if u.path == "/__log":
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(json.dumps(HITS[-50:]).encode()); return
        HITS.append({"t": round(time.time(), 3), "method": self.command, "path": self.path, "headers": dict(self.headers), "body": body.decode("utf-8", "replace")[:2000]})
        if u.path == "/redir":
            to = parse_qs(u.query).get("to", ["/hit"])[0]
            self.send_response(302); self.send_header("Location", to); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "path": self.path}).encode())
    do_GET = _handle; do_POST = _handle; do_PUT = _handle; do_DELETE = _handle; do_PATCH = _handle
    def log_message(self, *a): pass

if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), H).serve_forever()
