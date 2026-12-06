"""A stand-in Messages API for cost_probe: answers every POST /v1/messages with a short text reply whose usage block is
fixed by the probe, so the CLI under test prices a known token count and nothing reaches a real API ($0).
argv: port, then the usage to report for requests whose model is TARGET (env): input, output, cache_creation, cache_read.
Requests for any other model (the CLI's own side calls) report zero usage, so they add $0 to total_cost_usd."""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

USAGE = {}


def usage_for(model):
    if model != os.environ.get("TARGET"):
        return {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    return dict(USAGE)


def message(model, usage):
    return {"id": "msg_costprobe", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None, "usage": usage}


def sse(model, usage):
    start = message(model, {**usage, "output_tokens": 0})
    start["content"] = []
    events = [("message_start", {"type": "message_start", "message": start}),
              ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
              ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
              ("content_block_stop", {"type": "content_block_stop", "index": 0}),
              ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                 "usage": {"output_tokens": usage["output_tokens"]}}),
              ("message_stop", {"type": "message_stop"})]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        model = body.get("model", "")
        if "count_tokens" in self.path:
            out, ctype = json.dumps({"input_tokens": 1}).encode(), "application/json"
        elif body.get("stream"):
            out, ctype = sse(model, usage_for(model)), "text/event-stream"
        else:
            out, ctype = json.dumps(message(model, usage_for(model))).encode(), "application/json"
        print("REQ " + json.dumps({"model": model, "path": self.path, "stream": bool(body.get("stream"))}), flush=True)
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        # OAuth-mode side requests (profile, settings): an empty object, logged, so a probe sees what the CLI asked for
        print("GET " + self.path, flush=True)
        out = b"{}"
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18081
    i, o, cw, cr = (int(x) for x in (sys.argv[2:6] if len(sys.argv) >= 6 else (0, 0, 0, 0)))
    USAGE.update(input_tokens=i, output_tokens=o, cache_creation_input_tokens=cw, cache_read_input_tokens=cr)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
