"""A scripted OpenAI-compatible server, so the LLM loop can be tested without a key or a network.

It answers from SCRIPT: each item is either text, a list of (tool, arguments), or an HTTP status to fail with.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT: list = []
SEEN: list[dict] = []           # request bodies, for assertions


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        SEEN.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        step = SCRIPT.pop(0) if SCRIPT else "ok"
        if isinstance(step, int):
            self.send_response(step)
            self.end_headers()
            self.wfile.write(b"no")
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if isinstance(step, str):
            deltas = [{"content": piece} for piece in (step[:5], step[5:])]
        else:                   # split the arguments in two, as real providers do
            deltas = []
            for i, (name, arguments) in enumerate(step):
                raw = json.dumps(arguments)
                deltas.append({"tool_calls": [{"index": i, "id": f"c{i}", "extra_content": {"sig": "keep-me"},
                                               "function": {"name": name, "arguments": raw[:3]}}]})
                deltas.append({"tool_calls": [{"index": i, "function": {"arguments": raw[3:]}}]})
        for delta in deltas:
            self._send({"choices": [{"delta": delta}]})
        self._send({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})
        self.wfile.write(b"data: [DONE]\n\n")

    def _send(self, chunk):
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

    def log_message(self, *args):
        pass


def start() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/v1"
