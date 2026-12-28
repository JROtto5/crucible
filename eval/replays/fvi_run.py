"""fvi_run.py KIT [--dry] : the full arm of the 12-23 fvi registration (eval/NOTES 2026-12-23, amendments 1-3).

Runs on the host holding the clones (the build host, ~/dragon/work). KIT is a directory made on ax1 at launch:
  KIT/crucible/          crucible main at launch (git archive), imported from here
  KIT/home/projects/     ax1 ~/.crucible/projects/<repo> for the run heads (learned rules + style, as at launch)
  KIT/heads.json         per run head: the stored round's repo, sha, base, inputs, review_model, draft copy name
  KIT/drafts/            the stored rounds' kept draft copies (drafts/<draft_sha>.md), by <repo>-<sha10>.md
  KIT/secret             "<slot> <token>" lines, read once and deleted at start (never argv, never logged)
Per head, in heads.json order: modelreplay.run_arm unchanged (review <tree> --base <stored base> --full --fresh --force
--no-exec --offline, --draft only while the kept copy still hashes), budget 1.50, model = the stored review_model.
Each finished arm's review.json goes to ~/.crucible-fvi/<repo>-<sha10>.json; KIT/out/results.json holds per head
cost, status, account slot, and the base..head file list and diff (for U/T and the blind label).
Stops: $12 cumulative (a head starts only while spent + 1.50 per head in flight + 1.50 <= 12); at most 4 heads at
once, fewer while other ~/dragon/jobs run; a head waits while MemAvailable < 8 GB + 3 GB. A usage-limit failure
moves to the next slot and re-runs that head; no other retry. --dry: checkout, project key and draft check only, $0.
"""
import concurrent.futures as cf, json, os, re, shutil, subprocess, sys, threading, time

KIT = os.path.abspath(sys.argv[1])
DRY = "--dry" in sys.argv
os.environ["CRUCIBLE_HOME"] = os.path.join(KIT, "home")
sys.path.insert(0, os.path.join(KIT, "crucible"))
from crucible import modelreplay  # noqa: E402
from crucible.util import Failed, project_key  # noqa: E402

CAP, BUDGET, MAX_JOBS, KEEP_FREE_GB, JOB_GB = 12.0, 1.50, 4, 8, 3
OUT_ARMS = os.path.expanduser("~/.crucible-fvi")
OUT = os.path.join(KIT, "out")
JOBNAME = os.environ.get("FVI_JOB", "")
LIMIT_RX = re.compile(r"usage limit|rate.?limit|limit reached|hit your limit|429|overloaded_error|5-hour|weekly limit", re.I)
lock = threading.Lock()
state = {"spent": 0.0, "inflight": 0, "acct": 0}


def log(*a):
    with lock:
        print(time.strftime("%H:%M:%S"), *a, flush=True)


def mem_gb():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) / 1048576
    return 0.0


def other_jobs():
    n, root = 0, os.path.expanduser("~/dragon/jobs")
    for d in os.listdir(root) if os.path.isdir(root) else []:
        p = os.path.join(root, d)
        if d == JOBNAME or os.path.exists(os.path.join(p, "done")) or not os.path.exists(os.path.join(p, "pid")):
            continue
        try:
            os.kill(int(open(os.path.join(p, "pid")).read().strip()), 0)
            n += 1
        except (ValueError, OSError):
            pass
    return n


def git(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout


def wait_slot():
    """Block until this head may start; False when the cap leaves no room for it."""
    while True:
        with lock:
            if state["spent"] + BUDGET * (state["inflight"] + 1) > CAP:
                return False
            if state["inflight"] + other_jobs() < MAX_JOBS and mem_gb() >= KEEP_FREE_GB + JOB_GB:
                state["inflight"] += 1
                return True
        time.sleep(30)


def one(h, clone, accts):
    hid, r = h["id"], h["r"]
    rec = {"id": hid, "clone": clone, "model": h["model"]}
    rec["files"] = [f for f in git(clone, "diff", "--name-only", "--no-renames", f"{r['base']}..{r['sha']}").split("\n") if f]
    with open(os.path.join(OUT, f"{r['repo']}-{r['sha'][:10]}.diff"), "w") as fh:
        fh.write(git(clone, "diff", "--no-renames", f"{r['base']}..{r['sha']}"))
    if DRY:
        tree, _ = modelreplay._prepare(clone, r, os.path.join(KIT, "tmp-dry"), modelreplay.short(h["model"]))
        rec.update(status="dry-ok", project_key=project_key(tree), draft=bool(modelreplay.draft_still_matches(r)))
        return rec
    if not wait_slot():
        rec.update(status="not run (cap)")
        log(hid, "not run: $12 cap")
        return rec
    try:
        while True:
            with lock:
                i = state["acct"]
            if i >= len(accts):
                rec.update(status="not run (no slot left)")
                return rec
            slot, tok = accts[i]
            env_tok = {"CLAUDE_CODE_OAUTH_TOKEN": tok}
            t0 = time.time()
            log(hid, "start on slot", slot)
            try:
                with lock:
                    os.environ.update(env_tok)
                tmp = os.path.join(KIT, "tmp", f"{r['repo']}-{r['sha'][:10]}-{slot}")
                rev = modelreplay.run_arm(clone, r, h["model"], tmp, budget=BUDGET, log=log)
                cost = rev.get("cost_usd") or 0.0
                os.makedirs(OUT_ARMS, exist_ok=True)
                with open(os.path.join(OUT_ARMS, f"{r['repo']}-{r['sha'][:10]}.json"), "w") as fh:
                    json.dump(rev, fh, indent=1)
                bad = "budget" if rev.get("budget_exhausted") else None
                rec.update(status=f"not run ({bad})" if bad else "run", cost=cost, slot=slot,
                           secs=round(time.time() - t0), draft_passed=rev.get("_draft_passed"),
                           kept=len(rev.get("findings", [])), crucible_sha=rev.get("crucible_sha"))
            except Failed as ex:
                cost = getattr(ex, "cost", 0.0) or 0.0
                msg = str(ex)
                with lock:
                    state["spent"] += cost
                # a chunk that died on a usage limit leaves the round "incomplete" with the reason only in the arm's
                # own home (its review.json chunk errors / failures.jsonl), so read those too
                blob = msg
                for root, _, files in os.walk(tmp):
                    for fn in files:
                        if fn in ("review.json", "failures.jsonl", "spend.jsonl"):
                            blob += open(os.path.join(root, fn), errors="replace").read()
                if LIMIT_RX.search(blob):
                    log(hid, f"slot {slot} hit a usage limit (${cost:.2f} billed); next slot")
                    with lock:
                        if state["acct"] == i:
                            state["acct"] = i + 1
                    rec.setdefault("limit_failures", []).append({"slot": slot, "cost": cost})
                    continue
                st = "not run (coverage)" if "incomplete" in msg else "failed"
                rec.update(status=st, cost=cost, slot=slot, error=msg[-400:], secs=round(time.time() - t0))
                log(hid, st, f"${cost:.2f}", msg[-200:])
                return rec
            with lock:
                state["spent"] += cost
            log(hid, rec["status"], f"${cost:.2f}", f"{rec['secs']}s", f"spent ${state['spent']:.2f}")
            return rec
    finally:
        with lock:
            state["inflight"] -= 1


def main():
    sec = os.path.join(KIT, "secret")
    accts = []
    if os.path.exists(sec):
        accts = [tuple(l.split(None, 1)) for l in open(sec).read().split("\n") if l.strip()]
        os.unlink(sec)
    accts = [(s, t.strip()) for s, t in accts]
    if not DRY and not accts:
        sys.exit("no slots in KIT/secret")
    if not DRY and not shutil.which("claude"):     # a non-login dx shell may lack ~/.local/bin (12-28 first launch, $0)
        sys.exit("claude CLI not on PATH")
    os.environ.pop("ANTHROPIC_API_KEY", None)
    os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(KIT, "claude")       # throwaway CLI config, not ~/.claude
    os.makedirs(os.environ["CLAUDE_CONFIG_DIR"], exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    heads = json.load(open(os.path.join(KIT, "heads.json")))
    sys.path.insert(0, os.path.join(KIT, "crucible", "eval", "replays"))
    import fvi_resolve_check as frc
    pre = json.load(open(os.path.join(KIT, "crucible", "eval", "replays", "data", "fvi_1223_preflight.json")))
    where = {hid: hrepo for hid, hrepo, brepo in frc.check(pre, [os.path.expanduser("~/dragon/work")]) if hrepo == brepo}
    for h in heads:
        r = h["r"]
        if r.get("draft_copy"):
            r["draft_copy"] = os.path.join(KIT, "drafts", r["draft_copy"])
    missing = [h["id"] for h in heads if not where.get(h["id"])]
    if missing:
        sys.exit(f"unresolvable on this host: {missing}")
    log(f"{len(heads)} heads, slots {[s for s, _ in accts]}, dry={DRY}, mem {mem_gb():.1f} GB, other jobs {other_jobs()}")
    with cf.ThreadPoolExecutor(1 if DRY else MAX_JOBS) as ex:
        futs = [ex.submit(one, h, where[h["id"]], accts) for h in heads]
        res = []
        for f in futs:
            try:
                res.append(f.result())
            except Exception as e:      # an unexpected error is reported, never silently dropped
                res.append({"status": "failed", "error": f"{type(e).__name__}: {e}"[-400:]})
    out = {"spent": round(state["spent"], 4), "cap": CAP, "budget": BUDGET, "heads": res}
    with open(os.path.join(OUT, "dry.json" if DRY else "results.json"), "w") as fh:
        json.dump(out, fh, indent=1)
    log("done", json.dumps({k: v for k, v in out.items() if k != "heads"}),
        {s: sum(1 for x in res if x.get("status") == s) for s in set(x.get("status") for x in res)})


if __name__ == "__main__":
    main()
