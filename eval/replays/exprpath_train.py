"""exprpath_train.py <run> : $0 replay of the EXPR_PATH kind bug (eval/NOTES 2026-11-29). EXPR_PATH fullmatches a bare
dotted name whose last part is 1-5 word chars (`req.body`, `branch.name`), so expr_sites treats such a quote as a path and
never sweeps it. For each kept finding of a stored run, expr_sites runs twice on the PR's diff.patch: as shipped, and
with the EXPR_PATH exclusion off. Every site gained only without it is tagged against the golden items at its file
within the item's span +-3 (HIGH-MISSED / high-covered / tp-missed / tp-covered / golden-fp / none), as in
mentions_train.py. Each finding is swept on its own (others = the other kept findings, a fresh seen set), not in
sweep_expr_sites' order, so a site two findings would share is counted for both. TRAIN only: refuses any key of the
sealed held-out 50 or FINAL 84. RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); the run's try-agent work
dir must hold out/<key>/review.json and pr/<key>/diff.patch."""
import collections, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from crucible import diff as D, review as R  # noqa: E402 (after the sys.path line)
B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench")); run = sys.argv[1]; work = f"{B}/.try-agent-{run}"
sealed = set(json.load(open(f"{B}/corpus/heldout50/SEAL.json"))["keys"]) | set(json.load(open(f"{B}/corpus/final84/SEAL.json"))["keys"])


class Never:
    """EXPR_PATH with the exclusion off: no quoted span is read as a path."""
    def fullmatch(self, s):
        return None


def sites(f, text, others, rx):
    R.EXPR_PATH = rx
    try:
        return set(R.expr_sites(f, text, others, set()).get("expr_sites") or [])
    finally:
        R.EXPR_PATH = SHIPPED


SHIPPED = R.EXPR_PATH
c = collections.Counter(); prs = findings = 0
for e in json.load(open(f"{B}/runs/{run}/scoring/results.details.json")):
    k = e["pr_key"]; assert k not in sealed
    rj = f"{work}/out/{k}/review.json"
    if not os.path.isfile(rj):
        c["no review.json"] += 1; continue
    prs += 1
    kept = json.load(open(rj)).get("findings") or []
    text = R.added_text(D.parse(open(f"{work}/pr/{k}/diff.patch", errors="replace").read()))
    g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
    cov = set()
    for x in e["candidate_findings"]:
        if x["status"].startswith("matched"):
            cov |= set(x.get("covered_golden_indices") or [])
    for f in kept:
        findings += 1
        if any(SHIPPED.fullmatch(s.strip()) and R.EXPR_CODE.search(s) for s in R._quoted(f)):
            c["findings quoting a span EXPR_PATH excludes"] += 1
        gained = sites(f, text, kept, Never()) - sites(f, text, kept, SHIPPED)
        if gained:
            c["findings gaining a site"] += 1
        for site in sorted(gained):
            p, _, no = site.rpartition(":"); no = int(no)
            hit = [(i, h) for i, h in enumerate(g) if h["file"] == p and int(h["start_line"]) - 3 <= no <= int(h["end_line"]) + 3]
            tag = ("HIGH-MISSED" if any(h["severity"] == "high" and h["tp_fp"] == "tp" and i not in cov for i, h in hit) else
                   "high-covered" if any(h["severity"] == "high" and h["tp_fp"] == "tp" for i, h in hit) else
                   "tp-missed" if any(h["tp_fp"] == "tp" and i not in cov for i, h in hit) else
                   "tp-covered" if any(h["tp_fp"] == "tp" for i, h in hit) else "golden-fp" if hit else "none")
            c[f"site:{tag}"] += 1
            print(f"{k[:34]} {f.get('severity')} {f.get('file')}:{f.get('line')} -> {site} [{tag}] "
                  f"{[s for s in R._quoted(f) if SHIPPED.fullmatch(s.strip())]}")
print("PRs", prs, "kept findings", findings)
for k_, v in sorted(c.items()):
    print(f"{k_:44} {v}")
