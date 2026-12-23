"""Local mock upstream servers for the 20-second terminal recording demo.

Simulates:
- Port 19001: Google AI Studio official free tier (returns HTTP 429 rate-limit)
- Port 19002: Groq official free tier (succeeds on 1st call, returns 429 on 2nd call)
- Port 19003: Local Ollama fallback (always succeeds locally, zero cloud cost)
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _MockState:
    groq_calls = 0


def _make_handler(provider: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                req = {}
            model = req.get("model", "unknown")

            if provider == "google_ai_studio":
                self._send_json(429, {"error": {"message": "Official free tier RPM limit reached (429)"}})
                return

            if provider == "groq_free":
                _MockState.groq_calls += 1
                if _MockState.groq_calls >= 2:
                    self._send_json(429, {"error": {"message": "Groq free tier TPM limit reached (429)"}})
                    return
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-demo-groq",
                        "object": "chat.completion",
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "[groq_free] Fallback succeeded cleanly on official free tier.",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 38, "completion_tokens": 24, "total_tokens": 62},
                    },
                )
                return

            self._send_json(
                200,
                {
                    "id": "chatcmpl-demo-ollama",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "[ollama_local] Cloud free tiers busy; answered locally with $0 cloud spend.",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 38, "completion_tokens": 28, "total_tokens": 66},
                },
            )

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def main() -> None:
    servers = [
        ThreadingHTTPServer(("127.0.0.1", 19001), _make_handler("google_ai_studio")),
        ThreadingHTTPServer(("127.0.0.1", 19002), _make_handler("groq_free")),
        ThreadingHTTPServer(("127.0.0.1", 19003), _make_handler("ollama_local")),
    ]
    for srv in servers:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        for srv in servers:
            srv.shutdown()


if __name__ == "__main__":
    main()
