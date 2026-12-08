import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from collector import url_checker


class H(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        code = 503 if self.path == "/down" else 200
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b"status: healthy")

    def log_message(self, *a):
        pass


def _server():
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_checks():
    srv = _server()
    base = f"http://127.0.0.1:{srv.server_port}"
    ok = asyncio.run(url_checker.check({"id": 1, "url": base + "/", "keyword": "healthy", "timeout_seconds": 2}))
    assert ok["ok"] and ok["status_code"] == 200 and ok["response_ms"] is not None
    bad_kw = asyncio.run(url_checker.check({"id": 1, "url": base + "/", "keyword": "nope", "timeout_seconds": 2}))
    assert not bad_kw["ok"] and "keyword" in bad_kw["error"]
    down = asyncio.run(url_checker.check({"id": 1, "url": base + "/down", "timeout_seconds": 2}))
    assert not down["ok"] and down["error"] == "HTTP 503 (expected 200)"
    srv.shutdown()
    refused = asyncio.run(url_checker.check({"id": 1, "url": base + "/", "timeout_seconds": 1}))
    assert not refused["ok"] and refused["error"].startswith(("connection failed", "timeout"))
