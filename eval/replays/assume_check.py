"""assume_check.py ask <pr_dir> | score [<run>] : the assumption check as pre-registered in eval/NOTES 2026-12-01
("the assumption check: does a model name the reaching anchor?"). TRAIN only, the 6 gate PRs of anchors_train.py.
No review-path change.

ask (paid, <= $3, run where the `claude` CLI is): for each gate PR, one tool-less call on the first pass's model
(Opus, `--effort medium`, $0.50 budget per call) with the PR's title, body and unified diff (pr.json, diff.patch under
<pr_dir>/<key>/, as stored in .try-agent-r8train/pr/), the diff cut at 120k chars; the fixed prompt below asks for up
to 25 outside assumptions `{target, kind, why}`. Writes eval/replays/data/assume_check_r8train.json.

ask keeps PRs already stored without an error (--force asks again) and rewrites the file after each call.
score ($0, on the box with the ReviewBench checkout): resolves each (kind, target) with capped resolvers at the PR
head: callee and type -> R-def (the first 3 definitions, same directory first, 30 lines each; a type head's bases one
hop, again the first 3 each); peers -> R-peer (3 sites in distinct files, 15 before / 2 after); readers -> R-readers
(the first 5 lines holding the literal, +-2); path -> R-path (missing at HEAD is a fact), plus R-route for a `/a/b`
literal (the first 3 files under .../a/b/, whole). A flaw counts when an attached line is in its locus
(anchors_train.GATE; AO: a missing path ending in bin/ao.js). Bar: >= 3 of the 6 flaws reached, with <= 1,500
attached lines on each reaching PR. Targets are normalised mechanically (quotes, a trailing call, the last segment of
a dotted/::/-> chain for callee, peers and type); a target that doesn't appear in the diff is still resolved and is
counted apart.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); .try-agent-<run> must hold repos/."""
import json, os, re, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
import anchors_train as A  # noqa: E402
import slice_train as S  # noqa: E402

OUT = os.path.join(HERE, "data", "assume_check_r8train.json")
CUT, PER_CALL, TOTAL, MAX_ITEMS = 120_000, 0.50, 3.0, 25
N_DEF, N_PEER, N_READ, N_ROUTE, LINE_BAR, FLAW_BAR = 3, 3, 5, 3, 1500, 3
KINDS = ["callee", "peers", "readers", "path", "type"]
# fixed in eval/NOTES 2026-12-01 before any call; names no flaw
PROMPT = ("List what this change assumes about code outside its changed lines: a callee's return or side effect, "
          "how other callers of the same API use it, what readers of a value it produces expect, a path or file it "
          "names, a property of a type it uses. Up to 25, most load-bearing first. Each: "
          "`{target, kind: callee|peers|readers|path|type, why}` where target is one name or literal that appears "
          "in the diff.")
SCHEMA = {"type": "object", "required": ["assumptions"], "properties": {"assumptions": {
    "type": "array", "maxItems": MAX_ITEMS, "items": {"type": "object", "required": ["target", "kind", "why"],
                                                      "properties": {"target": {"type": "string"},
                                                                     "kind": {"type": "string", "enum": KINDS},
                                                                     "why": {"type": "string"}}}}}}


def build_input(pr, diff):
    """-> (prompt text, chars of diff cut)."""
    cut = max(0, len(diff) - CUT)
    return (f"{PROMPT}\n\nPR title: {pr.get('title', '')}\n\nPR body:\n{pr.get('body') or ''}\n\n"
            f"Unified diff:\n{diff[:CUT]}"), cut


def ask(pr_dir, force=False):
    """A PR already in OUT without an error is kept (no re-spend) unless force; OUT is rewritten after every call, so
    an interrupt loses at most the call in flight. A failed call is charged at PER_CALL (its cost is unknown,
    `cost_estimated`). `spent_usd` in OUT is a ledger of every charged call over all runs: it only grows (a retry and
    --force add to it, never replace), and the cap reads it, so all runs together stay under TOTAL (review120-122).
    A file from before the ledger starts it at the sum of its per-PR costs."""
    from crucible.util import MODELS, Budget, Failed, claude
    model = MODELS["opus"]
    out = {"model": model, "effort": "medium", "prs": {}}
    old = json.load(open(OUT)) if os.path.exists(OUT) else None
    spent = (old.get("spent_usd", sum(r.get("cost_usd", 0) for r in old["prs"].values())) if old else 0.0)
    if old:
        out = old                    # under --force too: each stored record stays until its PR is re-asked (review123)
    for k, flaw, _, _ in A.GATE:
        if not force and k in out["prs"] and not out["prs"][k].get("error"):
            print(f"{flaw:26} kept from {os.path.basename(OUT)}")
            continue
        if spent + PER_CALL > TOTAL:
            sys.exit(f"stopped: ${spent:.2f} spent, the next call could pass the ${TOTAL:.2f} cap")
        pr = json.load(open(os.path.join(pr_dir, k, "pr.json")))
        text, cut = build_input(pr, open(os.path.join(pr_dir, k, "diff.patch"), errors="replace").read())
        b, cwd = Budget(PER_CALL), tempfile.mkdtemp()
        try:
            res, _ = claude(text, model, SCHEMA, cwd, b, tools=None, effort="medium", timeout=900, kind="assume",
                            fallback=False)
            err = None
        except Failed as e:
            res, err = None, str(e)[:300]
        finally:
            shutil.rmtree(cwd, ignore_errors=True)
        cost = b.spent if not err else max(b.spent, PER_CALL)
        spent += cost
        out["prs"][k] = {"flaw": flaw, "cut_chars": cut, "cost_usd": round(cost, 4), "error": err,
                         **({"cost_estimated": True} if err else {}),
                         "assumptions": (res or {}).get("assumptions", [])}
        print(f"{flaw:26} {len(out['prs'][k]['assumptions']):3} assumptions  cut {cut:7}  ${cost:.2f}"
              + (f"  ERROR {err}" if err else ""), flush=True)
        out["total_usd"] = round(sum(r.get("cost_usd", 0) for r in out["prs"].values()), 4)
        out["spent_usd"] = round(spent, 4)
        json.dump(out, open(OUT, "w"), indent=1)
    print(f"spent over all runs ${spent:.2f} (failed calls charged ${PER_CALL:.2f}, cap ${TOTAL:.2f}) -> {OUT}")


def norm(target, kind):
    t = target.strip().strip("`'\"").strip()
    if kind in ("callee", "peers", "type"):
        t = re.sub(r"\(.*$", "", t).strip()
        t = re.split(r"\.|::|->", t)[-1].strip() if t else t
        m = re.match(r"[A-Za-z_$][\w$]*", re.sub(r"^new\s+", "", t))
        return m.group(0) if m else ""
    return t


def ordered(paths, near):
    """Same directory as one of `near` first, then path order (lever 1's order)."""
    dirs = {os.path.dirname(p) for p in near}
    return sorted(paths, key=lambda p: (os.path.dirname(p) not in dirs, p))


def resolve(root, files, items):
    """-> ({(path, line): set of item indexes}, {index: missing-path literal}, text)."""
    added = {(f["path"], n) for f in files for h in f["hunks"] for k, _, _, n in h["lines"] if k == "+"}
    changed = [f["path"] for f in files]
    paths = A.tracked(root)
    text = A.read_texts(root, paths)
    order = ordered(list(text), changed)
    got, facts = {}, {}

    def attach(i, p, a, b):
        for no in range(max(1, a), min(b, len(text[p])) + 1):
            got.setdefault((p, no), set()).add(i)

    def defs(name, n):
        found, heads = [], []
        for p in order:
            for no, ln in enumerate(text[p], 1):
                if ("(" in ln or A.TYPE_HEAD.search(ln)) and name in A.def_heads(ln):
                    found.append((p, no))
                    if A.TYPE_HEAD.search(ln):
                        heads.append(ln)
                    if len(found) >= n:
                        return found, heads
        return found, heads

    tracked_set, alld = set(paths), set()
    for d in {os.path.dirname(p) for p in paths}:
        while d:
            alld.add(d); d = os.path.dirname(d)
    for i, it in enumerate(items):
        kind, t = it["kind"], norm(it["target"], it["kind"])
        if not t:
            continue
        if kind in ("callee", "type"):
            found, heads = defs(t, N_DEF)
            for p, no in found:
                attach(i, p, no, no + A.DEF_AFTER)
            for ln in heads:
                for b in A.bases_of(ln):
                    if b != t and b not in S.KEYWORDS:
                        for p, no in defs(b, N_DEF)[0]:
                            attach(i, p, no, no + A.DEF_AFTER)
        elif kind == "peers":
            seen = set()
            for p in order:
                if len(seen) >= N_PEER:
                    break
                for no, ln in enumerate(text[p], 1):
                    if (p, no) in added or "(" not in ln or S.defined_name(ln):
                        continue
                    if any(m.group(1) == t for m in S.CALL.finditer(ln)):
                        attach(i, p, no - A.PEER_BEFORE, no + A.PEER_AFTER); seen.add(p)
                        break
        elif kind == "readers":
            parts = [s for s in A.GAP.split(t) if len(s.strip()) >= 4]
            n = 0
            for p in order:
                for no, ln in enumerate(text[p], 1):
                    if n < N_READ and (p, no) not in added and any(s in ln for s in parts):
                        attach(i, p, no - A.READER_CTX, no + A.READER_CTX); n += 1
        elif kind == "path":
            q = t
            if A.looks_like_path(q):              # missing from the root and from every changed file's directory
                cands = {os.path.normpath(q)} | {os.path.normpath(os.path.join(os.path.dirname(c), q)) for c in changed}
                if not any(x in tracked_set or x in alld for x in cands):
                    facts[i] = q
            segs = A.route_segments(q)
            if segs:
                needle, n = "/".join(segs) + "/", 0
                for p in sorted(text):
                    if n < N_ROUTE and (p.startswith(needle) or ("/" + needle) in p):
                        attach(i, p, 1, len(text[p])); n += 1
    return got, facts, text


def hits(path_ok, line_ok, got, facts, text):
    """-> item indexes that reach one locus (AO, path_ok None: a missing path ending in bin/ao.js)."""
    if path_ok is None:
        return {i for i, q in facts.items() if q.endswith("bin/ao.js") or q == A.AO_PATH}
    out = set()
    for (p, no), w in got.items():
        if path_ok(p) and line_ok(no, text[p][no - 1]):
            out |= w
    return out


def bar(rows):
    """rows: [(hit set, attached lines, error)] -> (reached count, errored count, verdict text)."""
    n = sum(1 for h, lines, err in rows if not err and h and lines <= LINE_BAR)
    bad = sum(1 for _, _, err in rows if err)
    if bad:
        return n, bad, f"INCOMPLETE: {bad} PR(s) failed or absent, re-run ask (no verdict on a partial set)"
    return n, 0, "MET" if n >= FLAW_BAR else "NOT MET"


def score(run):
    B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
    work = f"{B}/.try-agent-{run}"
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    for k, *_ in A.GATE:                                      # before anything is read or cloned
        if k in sealed:
            sys.exit(f"refused: {k} is sealed")
    man = {f"{m['nwo'].replace('/', '_')}_{m['pr_number']}-{m['head'][:8]}": m
           for m in json.load(open(f"{B}/corpus/manifest.json"))}
    data = json.load(open(OUT))
    print(f"model {data['model']} effort {data['effort']}, ${data.get('total_usd', 0):.2f} for the stored answers, "
          f"${data.get('spent_usd', data.get('total_usd', 0)):.2f} spent over all runs")
    rows = []
    for k, flaw, path_ok, line_ok in A.GATE:
        rec = data["prs"].get(k)
        if not rec:
            print(f"  {flaw:26} absent")
            rows.append((set(), 0, "absent")); continue                 # no verdict on a partial file (review121)
        if rec.get("error"):
            print(f"  {flaw:26} ERROR {rec['error'][:120]}")
            rows.append((set(), 0, rec["error"])); continue
        items, m = rec["assumptions"], man[k]
        diff = open(f"{work}/pr/{k}/diff.patch", errors="replace").read()
        files = S.D.parse(diff)
        tmp = tempfile.mkdtemp()
        try:
            subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout",
                            f"{work}/repos/{m['nwo'].replace('/', '_')}", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "checkout", "-q", "--detach", m["head"]], check=True)
            got, facts, text = resolve(tmp, files, items)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        hit, lines = hits(path_ok, line_ok, got, facts, text), len(got)
        rows.append((hit, lines, None))
        ok = bool(hit) and lines <= LINE_BAR
        off = sum(1 for it in items if norm(it["target"], it["kind"]) and norm(it["target"], it["kind"]) not in diff)
        kinds = {kk: sum(1 for it in items if it["kind"] == kk) for kk in KINDS}
        print(f"  {flaw:26} {'REACHED' if ok else 'reached, > bar lines' if hit else '-':20} "
              f"{len(items)} items {kinds}, {off} not in diff, {lines} lines attached, cut {rec['cut_chars']}"
              + (f"; first reaching item #{min(hit) + 1}" if hit else ""))
        for i in sorted(hit):
            it = items[i]
            print(f"      #{i + 1} {it['kind']:8} {it['target'][:70]!r}"
                  f"{'' if norm(it['target'], it['kind']) in diff else ' (not in diff)'}")
    n, _, verdict = bar(rows)
    print(f"bar: {n} of {len(A.GATE)} reached within {LINE_BAR} lines (bar >= {FLAW_BAR}): {verdict}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["ask"] and len([x for x in a if not x.startswith("--")]) == 2:
        ask([x for x in a if not x.startswith("--")][1], "--force" in a)
    elif a[:1] == ["score"]:
        score(a[1] if len(a) > 1 else "r8train")
    else:
        sys.exit(__doc__)
