"""A stand-in for OpenRouter, for end-to-end tests without a real key.

Rewrites deterministically ("Put differently (vN), <text>") and misbehaves on
request, driven by marker words in the card text:

    FAILTOKEN  drops a locked token (output must fail validation)
    FAILHTTP   answers HTTP 500
    SLOWCALL   answers after 8 seconds (longer than the test's timeout)
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def start(log: list[dict], checks: list[str] | None = None) -> ThreadingHTTPServer:
    checks = [] if checks is None else checks

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _send(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def do_GET(self):
            self._send(200, {"data": {"label": "fake", "usage": 0.0, "limit": None}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if body["messages"][0]["content"].startswith("You check"):
                checks.append(body["messages"][1]["content"])
                return self._send(200, {"choices": [{"message": {"role": "assistant", "content": "OK"}}]})
            user = body["messages"][1]["content"]
            text, _, avoid = user.partition("\n\n---\n")
            version = avoid.count("\n- ") + 1
            retry = len(body["messages"]) > 2
            entry = {
                "auth": self.headers.get("Authorization", ""),
                "model": body.get("model"),
                "reasoning": body.get("reasoning"),
                "text": text,
                "version": version,
                "avoid": avoid,
                "retry": retry,
            }
            log.append(entry)
            if "FAILHTTP" in text:
                return self._send(500, {"error": {"message": "boom", "code": 500}})
            if "SLOWCALL" in text:
                time.sleep(8)
            out = f"Put differently (v{version}), {text}"
            if "FAILTOKEN" in text:
                out = out.replace("[[1:", "[[9:")
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": out}}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
