"""ROADMAP L24 at $0: does a verifier probe reach the network? Runs crucible's own util.claude() with TOOLS_RUN (the
verifier's tools, its flags and its probe env) against stub.py, a scripted stand-in API on loopback, so the real
Claude Code CLI runs one `node -e fetch(...)` probe aimed at a canary listener and nothing reaches a real API.

    python3 bench/probe_net/check.py                          # default: probes keep the network -> REACHED
    CRUCIBLE_PROBE_NET=off python3 bench/probe_net/check.py   # -> ISOLATED

Prints REACHED (the canary saw the probe) or ISOLATED (it didn't, and the probe reported a failure), and exits 0 when
that is what CRUCIBLE_PROBE_NET asks for. --port P uses P for the stub and P+1 for the canary (default 9151, inside
ax1's Dragon range). Needs `claude` and `node` on PATH."""
import argparse, json, os, shutil, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from crucible import util  # noqa: E402

SCHEMA = {"type": "object", "properties": {"probe": {"type": "string"}}, "required": ["probe"]}


def canary(port, hits):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9151)
    a = ap.parse_args(argv)
    want = "ISOLATED" if util.probe_net_off() else "REACHED"
    probe = ('node -e "fetch(\\"http://127.0.0.1:%d/probe\\").then(r=>console.log(\\"NET-OK\\",r.status))'
             '.catch(e=>console.log(\\"NET-FAIL\\",(e.cause&&e.cause.code)||e.message))"' % (a.port + 1))
    tmp = tempfile.mkdtemp(prefix="crucible-probe-net-check-")
    seen = []
    srv = canary(a.port + 1, seen)
    log = open(os.path.join(tmp, "stub.log"), "w")
    stub = subprocess.Popen([sys.executable, os.path.join(HERE, "stub.py"), str(a.port), probe], stdout=log,
                            stderr=subprocess.STDOUT)
    saved = {k: os.environ.get(k) for k in ("HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
                                            "CLAUDE_CODE_OAUTH_TOKEN", "CRUCIBLE_CLAUDE_DIR", "DISABLE_TELEMETRY",
                                            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")}
    try:
        time.sleep(1)
        # no real login and no real API: a throwaway config dir and key, the stub as the API
        for k in ("CLAUDE_CODE_OAUTH_TOKEN", "CRUCIBLE_CLAUDE_DIR"):
            os.environ.pop(k, None)
        os.environ.update(HOME=os.path.join(tmp, "home"), CLAUDE_CONFIG_DIR=os.path.join(tmp, "cfg"),
                          ANTHROPIC_API_KEY="sk-probe-net-stub", ANTHROPIC_BASE_URL=f"http://127.0.0.1:{a.port}",
                          DISABLE_TELEMETRY="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        work = os.path.join(tmp, "work")
        for d in (os.environ["HOME"], os.environ["CLAUDE_CONFIG_DIR"], work):
            os.makedirs(d)
        subprocess.run(["git", "init", "-q", work], check=True)
        out = util.claude("Run the probe.", util.MODELS["haiku"], SCHEMA, work, tools=util.TOOLS_RUN, effort="low",
                          timeout=120, fallback=False)
        res = out[0] if isinstance(out, tuple) else out
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        stub.terminate(); stub.wait(); log.close()
        srv.shutdown(); srv.server_close()
    text = (res or {}).get("probe", "") if isinstance(res, dict) else str(res)
    got = "REACHED" if seen else ("ISOLATED" if "NET-FAIL" in text else "UNCLEAR")
    print(json.dumps({"CRUCIBLE_PROBE_NET": os.environ.get("CRUCIBLE_PROBE_NET", ""), "result": got,
                      "probe_output": text, "canary_hits": len(seen), "want": want}))
    shutil.rmtree(tmp, True)
    return 0 if got == want else 1


if __name__ == "__main__":
    sys.exit(main())
