"""Minimal mock Ollama server for testing app.core.ollama_status.

Usage:
    python mock_ollama.py [port] [--fail-show]

Implements the two endpoints the ollama python client needs:
  POST /api/show  → 200 (model present) or 404 with --fail-show
  POST /api/chat  → 200 with a JSON message reply
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 11434
FAIL_SHOW = "--fail-show" in sys.argv


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"status": "mock ollama running"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if self.path == "/api/show":
            if FAIL_SHOW:
                self._send(404, {"error": "model 'phi4-mini:3.8b-q4_K_M' not found"})
            else:
                self._send(200, {"modelfile": "mock", "parameters": "",
                                 "template": "", "model_info": {},
                                 "details": {"family": "phi3"}})
        elif self.path == "/api/chat":
            self._send(200, {"model": "phi4-mini:3.8b-q4_K_M",
                             "created_at": "2026-01-01T00:00:00Z",
                             "message": {"role": "assistant",
                                         "content": "{\"ok\": true}"},
                             "done": True})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"mock ollama on 0.0.0.0:{PORT} (fail-show={FAIL_SHOW})", flush=True)
    server.serve_forever()
