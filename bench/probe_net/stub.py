"""A scripted stand-in Messages API (SSE) for check.py, so the real Claude Code CLI runs one probe at $0.
Turn 1 answers with a Bash tool_use running the probe command; once a tool_result comes back it calls the
structured-output tool (when the request offers one) with {"probe": <the tool_result text>}, then ends the turn.
Each tool_result is printed as `TOOL_RESULT {...}`. argv: port, probe command."""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def sse(ev):
    return f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode()


def message(blocks, stop):
    out = [sse({"type": "message_start", "message": {
        "id": "msg_stub", "type": "message", "role": "assistant", "model": "stub", "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})]
    for i, b in enumerate(blocks):
        if b["type"] == "tool_use":
            out.append(sse({"type": "content_block_start", "index": i, "content_block": {**b, "input": {}}}))
            out.append(sse({"type": "content_block_delta", "index": i,
                            "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}}))
        else:
            out.append(sse({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}}))
            out.append(sse({"type": "content_block_delta", "index": i,
                            "delta": {"type": "text_delta", "text": b["text"]}}))
        out.append(sse({"type": "content_block_stop", "index": i}))
    out.append(sse({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": 1}}))
    out.append(sse({"type": "message_stop"}))
    return b"".join(out)


def text_of(result):
    c = result.get("content")
    return " ".join(x.get("text", "") for x in c if isinstance(x, dict)) if isinstance(c, list) else str(c or "")


class Handler(BaseHTTPRequestHandler):
    probe = ""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
            return self._send(b'{"input_tokens": 1}', "application/json")
        blocks = [c for m in body.get("messages", []) if isinstance(m.get("content"), list) for c in m["content"]]
        results = [c for c in blocks if c.get("type") == "tool_result"]
        tools = [t.get("name") for t in body.get("tools") or []]
        structured = next((t for t in tools if "structured" in (t or "").lower()), None)
        if not results:
            data = message([{"type": "tool_use", "id": "toolu_probe", "name": "Bash",
                             "input": {"command": self.probe, "description": "probe"}}], "tool_use")
        elif structured and not any(c.get("type") == "tool_use" and c.get("name") == structured for c in blocks):
            for r in results:
                print("TOOL_RESULT " + json.dumps({"is_error": r.get("is_error"), "text": text_of(r)[:500]}), flush=True)
            data = message([{"type": "tool_use", "id": "toolu_out", "name": structured,
                             "input": {"probe": text_of(results[0])[:500]}}], "tool_use")
        else:
            if not structured:
                for r in results:
                    print("TOOL_RESULT " + json.dumps({"is_error": r.get("is_error"), "text": text_of(r)[:500]}),
                          flush=True)
            data = message([{"type": "text", "text": "done"}], "end_turn")
        self._send(data, "text/event-stream")

    def _send(self, data, ctype):
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    Handler.probe = sys.argv[2]
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
