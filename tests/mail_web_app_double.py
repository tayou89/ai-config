"""A stand-in for the morning mail's Apps Script web app, shared by the decision mail and morning report tests."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import ModuleType
from typing import Any
from unittest import TestCase, mock

ENCODING = "utf-8"


class FakeWebApp:
    """A stand-in for the Apps Script web app: a POST is redirected to a one-time address that answers a GET, as
    Google's content service does; what it answers and where it redirects can be set per test."""

    def __init__(self) -> None:
        self.reply: Any = {"ok": True}
        self.redirect_host = "127.0.0.1"
        self.requests: list[dict[str, Any]] = []
        self.methods: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/macros/s/fake/exec"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                app.requests.append(json.loads(self.rfile.read(length).decode(ENCODING)))
                app.methods.append("POST")
                self.send_response(302)
                self.send_header("Location", f"http://{app.redirect_host}:{app.server.server_address[1]}/echo")
                self.end_headers()

            def do_GET(self) -> None:
                app.methods.append("GET")
                body = app.reply if isinstance(app.reply, bytes) else json.dumps(app.reply).encode(ENCODING)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *arguments: Any) -> None:
                pass

        return Handler


def allow_local_web_app(test: TestCase, decision_mail: ModuleType) -> None:
    """Lets the mail module reach the stand-in over plain http on this computer, as it reaches Google over https,
    until the test ends."""
    replacements: list[tuple[str, object]] = [
        ("_ALLOWED_SCHEME", "http"),
        ("_SCRIPT_HOST", "127.0.0.1"),
        ("_WEB_APP_PATTERN", re.compile(r"^http://127\.0\.0\.1:\d+/macros/s/fake/exec$")),
    ]

    for name, value in replacements:
        patcher = mock.patch.object(decision_mail, name, value)

        patcher.start()
        test.addCleanup(patcher.stop)
