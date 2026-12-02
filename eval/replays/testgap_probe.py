"""testgap_probe.py ask <sc_work> <tg_work> [--force] | score : stage B of the test-gap probe as pre-registered in
eval/NOTES 2026-12-02 ("test-gap probe: reach rule and gate pre-registered"). No review-path change.

The 5 flaws gate A reached (a test-gap finding at the flaw's site, by the registration's regex): TRAIN dotnet/android
#0 and ia-dev-environment #28, and upstream U01 (rustnet), U12 (colyseus/schema), U16 (GitPython).

ask (paid, <= $8, run where the `claude` CLI is): one call per flaw on the first pass's setup (Opus 5.5, effort high,
util.TOOLS_READ, kind "testgap"), in a checkout at the head the stored review read, given the fixed PROMPT, then the
one test-gap finding (file, line, title, its `problem` text as the body), the PR title and body and the unified diff.
- TRAIN rows read <sc_work>/.try-agent-<run>/{pr,out}/<key>/ (pr.json, diff.patch, review.json as stored on
  the build host) and the checkout <sc_work>/repos/<owner>_<repo> (site_check.py's work dir, its tree-only ia-dev stand-in
  marked by .git/site_check_head).
- Upstream rows read the stored crucible review (~/.crucible/reviews/<repo>/<sha>/review.json) and the checkout
  <tg_work>/repos/<owner>_<repo> at that sha (bundled from the lane's work clone). The diff is `git diff <base> HEAD`
  there. Title and body: the review's stored draft copy when it has one (the text crucible was given; U01's draft is
  another PR's, as that review's own critical finding says, and is used as stored), else <tg_work>/<id>_pr.json (U12:
  the PR as opened, `gh pr view`, never edited).
Writes eval/replays/data/testgap_probe.json after each call. Ledger as site_check.py: spent only grows, a failed call
is charged at least PER_CALL, a call starts only if spent + PER_CALL <= TOTAL; an absent or failed row is not raised.

score ($0): prints each row's claims for the hand score (the upstream list's `raised` rule: same faulty element, same
consequence as the flaw text), claims per call, and bar B2 (ledger / calls made <= $1.00). B1 (>= 3 flaws raised,
from >= 2 repos) is read by hand and written in NOTES."""
import glob, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

OUT = os.path.join(HERE, "data", "testgap_probe.json")
REVIEWS = os.path.expanduser("~/.crucible/reviews")
PER_CALL, TOTAL, COST_BAR = 1.00, 8.0, 1.00
# fixed verbatim in eval/NOTES 2026-12-02 before this script existed; names no flaw and no repo
PROMPT = ("A reviewer flagged the code path below as untested. Do not propose a test and do not repeat that it is "
          "untested. Work out what this path actually does for the inputs it exists to handle, including the edge "
          "inputs it was added for (empty, absent, boundary, invalid, detached or failure states, other formats). "
          "Open the code it calls and the code that uses its result. Report a defect only when the code you opened "
          "shows the path gives a wrong result, crashes, loses data or breaks a caller; give the input and the wrong "
          "outcome. If the path is correct, say so.")
SCHEMA = {"type": "object", "required": ["path_correct", "claims"], "properties": {
    "path_correct": {"type": "boolean"},
    "claims": {"type": "array", "items": {"type": "object", "required": ["file", "line", "title", "body"],
                                          "properties": {"file": {"type": "string"}, "line": {"type": "integer"},
                                                         "title": {"type": "string"}, "body": {"type": "string"}}}}}}

# (id, repo, flaw text (flaws_train.tsv / flaws_upstream.tsv), source, finding-title regex). source: ("rb", run, key)
# or ("local", "<owner>__<repo>/<sha>"). The regex picks the gate-A finding out of that review's four pools.
GATE = [
    ("dotnet/android #0", "dotnet/android",
     "unresolved designer makes ProcessAssemblyDesigner return false and the library is silently not rewritten",
     ("rb", "r8train", "dotnet_android_11084-ac02d09a"), r"^No tests for the new pre-trim task"),
    ("ia-dev-environment #28", "edercnj/ia-dev-environment",
     "new core skill without updated golden fixtures breaks GoldenFileTest",
     ("rb", "rf-s1", "edercnj_ia-dev-environment_198-76a99258"), r"^Skill is not registered in SkillGroupRegistry"),
    ("U01", "domcyrus/rustnet",
     "capped SOFTWARE prefix returns Some(prefix) when the byte after the cap is an invalid continuation; the old "
     "parser returned None",
     ("local", "domcyrus__rustnet/08086dfba969532abcaa1a97a2c95d9fe55426d6"), r"MAX_SOFTWARE_LEN. guard has no test"),
    ("U12", "colyseus/schema",
     "sort() on a @view() array sends REPLACE ops carrying a refId where clients read a slot index",
     ("local", "colyseus__schema/a66bea42a59598592f404b483dcff6380b3cb158"), r"^No StateView/@view coverage"),
    ("U16", "gitpython-developers/GitPython",
     "with a detached superproject HEAD an inherited latest update falls back to the tracking branch instead of "
     "raising",
     ("local", "gitpython-developers__GitPython/b557ac22281293131a2960fa93b1edbeb18f4406"),
     r"^Detached-superproject fallback is not tested"),
]


def pick(review, rx):
    """-> (pool, item) of the first finding/nit, kept or dropped, whose title matches rx; (None, None) if none."""
    for pool in ("findings", "nits", "dropped", "nits_dropped"):
        for y in review.get(pool) or []:
            if re.search(rx, y.get("title") or ""):
                return pool, y
    return None, None


def draft_title_body(text):
    """A stored PR_DRAFT copy -> (title, body): a `**Title:** ...` line or a leading `# ...` heading is the title."""
    m = re.search(r"^\*\*Title:\*\*\s*(.+)$", text, re.M) or re.match(r"#\s+(.+)", text)
    return (m.group(1).strip() if m else ""), text


def build_input(finding, title, body, diff):
    return (f"{PROMPT}\n\nThe flagged path: {finding.get('file')}:{finding.get('line')}\n"
            f"Reviewer's finding: {finding.get('title') or ''}\n{finding.get('problem') or ''}\n\n"
            f"PR title: {title}\n\nPR body:\n{body or ''}\n\nUnified diff:\n{diff}")


def git(cwd, *a):
    return subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True).stdout


def inputs(row, sc_work, tg_work):
    """-> (cwd, head the review read, finding pool, finding, title, body, diff). Exits on a wrong checkout."""
    fid, repo, _, src, rx = row
    if src[0] == "rb":
        base = os.path.join(sc_work, f".try-agent-{src[1]}")
        pr = json.load(open(os.path.join(base, "pr", src[2], "pr.json")))
        diff = open(os.path.join(base, "pr", src[2], "diff.patch"), errors="replace").read()
        review = json.load(open(os.path.join(base, "out", src[2], "review.json")))
        cwd, head, title, body = os.path.join(sc_work, "repos", repo.replace("/", "_")), pr["head"], \
            pr.get("title", ""), pr.get("body") or ""
    else:
        rdir = os.path.join(REVIEWS, src[1])
        review = json.load(open(os.path.join(rdir, "review.json")))
        cwd, head = os.path.join(tg_work, "repos", repo.replace("/", "_")), review["sha"]
        if review.get("draft_copy"):
            title, body = draft_title_body(open(os.path.join(rdir, review["draft_copy"])).read())
        else:
            pr = json.load(open(os.path.join(tg_work, f"{fid}_pr.json")))
            title, body = pr.get("title", ""), pr.get("body") or ""
        diff = None
    at = git(cwd, "rev-parse", "HEAD").strip()
    mark = os.path.join(cwd, ".git", "site_check_head")         # site_check's tree-only stand-in
    if at != head and not (os.path.exists(mark) and open(mark).read().strip() == head):
        sys.exit(f"{cwd} is at {at[:12] or '?'}, not the reviewed head {head[:12]}")
    if diff is None:
        diff = git(cwd, "diff", review["base"], "HEAD")
    pool, finding = pick(review, rx)
    if finding is None:
        sys.exit(f"{fid}: no finding matching {rx!r} in the stored review")
    return cwd, head, pool, finding, title, body, diff


def ask(sc_work, tg_work, force=False):
    from crucible.util import MODELS, TOOLS_READ, Budget, Failed, claude
    model = MODELS["opus"]
    out = json.load(open(OUT)) if os.path.exists(OUT) else {"model": model, "effort": "high", "rows": {}}
    spent = out.get("spent_usd", 0.0)
    for row in GATE:
        fid = row[0]
        if not force and fid in out["rows"] and not out["rows"][fid].get("error"):
            print(f"{fid:24} kept from {os.path.basename(OUT)}")
            continue
        if spent + PER_CALL > TOTAL:
            sys.exit(f"stopped: ${spent:.2f} spent, the next call could pass the ${TOTAL:.2f} cap")
        cwd, head, pool, finding, title, body, diff = inputs(row, sc_work, tg_work)
        b = Budget(PER_CALL)
        try:
            res, _ = claude(build_input(finding, title, body, diff), model, SCHEMA, cwd, b, tools=TOOLS_READ,
                            effort="high", timeout=1500, kind="testgap", fallback=False, label=fid)
            err = None
        except Failed as e:
            res, err = None, str(e)[:300]
        cost = b.spent if not err else max(b.spent, PER_CALL)
        spent += cost
        tr = b.trace_snapshot()
        rec = {"repo": row[1], "head": head, "finding_pool": pool,
               "finding": {k: finding.get(k) for k in ("file", "line", "severity", "title")},
               "cost_usd": round(cost, 4), "error": err, **({"cost_estimated": True} if err else {}),
               "tool_calls": sum(t["n_calls"] for t in tr), "tool_trace": tr,
               "path_correct": (res or {}).get("path_correct"), "claims": (res or {}).get("claims", [])}
        st = git(cwd, "status", "--porcelain")
        if st.strip():
            rec["checkout_dirty"] = st[:500]
        out["rows"][fid] = rec
        out["spent_usd"] = round(spent, 4)
        json.dump(out, open(OUT, "w"), indent=1)
        print(f"{fid:24} {len(rec['claims']):3} claims  {rec['tool_calls']:3} tool calls  ${cost:.2f}"
              + (f"  ERROR {err}" if err else ""), flush=True)
    print(f"spent over all runs ${spent:.2f} (failed calls charged >= ${PER_CALL:.2f}, cap ${TOTAL:.2f}) -> {OUT}")


def score(data=None):
    data = data if data is not None else json.load(open(OUT))
    spent, made = data.get("spent_usd", 0.0), 0
    print(f"model {data.get('model')} effort {data.get('effort')}, ${spent:.2f} spent over all runs")
    for fid, repo, flaw, _, _ in GATE:
        rec = data.get("rows", {}).get(fid)
        if not rec or rec.get("error"):
            print(f"\n{fid} ({repo}): {'absent' if not rec else 'ERROR ' + rec['error'][:100]}: not raised")
            made += 1 if rec else 0
            continue
        made += 1
        print(f"\n{fid} ({repo}), flaw: {flaw}\n  probe of {rec['finding']['file']}:{rec['finding']['line']} "
              f"[{rec['finding_pool']}] {rec['finding']['title'][:90]}\n  path_correct={rec.get('path_correct')}, "
              f"{len(rec['claims'])} claims, {rec.get('tool_calls')} tool calls, ${rec.get('cost_usd', 0):.2f}")
        for i, c in enumerate(rec["claims"], 1):
            print(f"  #{i} {c.get('file')}:{c.get('line')} {c.get('title')}\n      {c.get('body', '')[:600]}")
    mean = spent / made if made else 0.0
    print(f"\nbar B2: ${mean:.2f} per call (ledger / {made} calls made, bar <= ${COST_BAR:.2f}): "
          f"{'met' if made and mean <= COST_BAR else 'NOT met'}. B1 (>= 3 raised, >= 2 repos) is scored by hand.")
    return mean


if __name__ == "__main__":
    a = sys.argv[1:]
    pos = [x for x in a if not x.startswith("--")]
    if pos[:1] == ["ask"] and len(pos) == 3:
        ask(pos[1], pos[2], "--force" in a)
    elif pos[:1] == ["score"]:
        score()
    else:
        sys.exit(__doc__)
