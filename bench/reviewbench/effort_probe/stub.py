"""A stand-in Messages API for effort_probe: prints the model, thinking, effort and max_tokens of every POST and answers
400, so the CLI under test never reaches a real API and nothing is spent. Port from argv[1] (default 18080)."""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

FIELDS = ("model", "thinking", "output_config", "max_tokens")
ERROR = b'{"type":"error","error":{"type":"invalid_request_error","message":"effort_probe stub"}}'


def record(path, raw):
    """The one line printed for a request: the fields that say what the CLI asked the model to do, and the path."""
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        body = {}
    rec = {k: body.get(k) for k in FIELDS if isinstance(body, dict) and k in body}
    rec["path"] = path
    return "REQ " + json.dumps(rec, sort_keys=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        print(record(self.path, self.rfile.read(n)), flush=True)
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(ERROR)))
        self.end_headers()
        self.wfile.write(ERROR)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 18080), Handler).serve_forever()
