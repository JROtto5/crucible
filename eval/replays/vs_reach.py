"""vs_reach.py <run A> <run B> [--non-t] : head-to-head of two stored ReviewBench runs on the 13 stage-1 TRAIN PRs (eval/NOTES
2026-12-04 "Claude Code /code-review as the reviewer ... pre-registered"), at $0. TRAIN only: refuses any key of the
sealed held-out 50 or FINAL 84. Written and committed before either /code-review run exists.

Unit: the flaws of eval/replays/data/flaws_train.tsv on the 13 (15 at registration: 8 in T, 6 r8train credits, 1 only
r8base credits). A run credits a flaw by the scorer's rule (any candidate covers one of its golden indices), as
flaws_reach and arm_reach's L. A PR with no judged row or a review.json model fallback credits nothing and is charged $5.
--non-t counts only the flaws outside T (7 at registration) for the verdict. It is a printed view of the Opus cell, not
its bar: r8train is 0 on T and 6 of 7 off T by construction, so neither view is unbiased (the Opus bar is r10-s1 vs
cr-opus on all 15). The 15-flaw counts are still printed.
Verdict (margin from the placebo reads in the NOTES entry; one round each, so a smaller gap is read as a tie):
  A beats B   A credits >= B + MARGIN flaws, and A's high-view micro P >= B's - 10 points
  B beats A   the same with A and B swapped
  tie         otherwise
Printed beside it: per-flaw credit for A and B with the matching candidate's message for a flaw only one of them credits
(what to borrow), T flaws credited, high-view P, all-severity micro P, mean cost_usd.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench)."""
import json, os, sys

from flaws_reach import flaws
from rounds_reach import load, review, targets
from arm_reach import fell_back, keys13
from wide_reach import all_p, tally

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
MARGIN, P_SLACK = 2, 10


def usable(run, k, got):
    rev = review(run, k)
    return k in got and bool(rev) and not fell_back(rev)


def main(a, b, non_t=False):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    prs = keys13()
    runs = {r: load(r) for r in dict.fromkeys(("r8base", "r8train", a, b))}
    for r, got in runs.items():
        for k in got:
            if k in sealed:
                sys.exit(f"refused: {k} is sealed ({r})")
    fl = [(k, idx, text) for k, idx, text, _ in flaws() if k in prs]
    T = {(k, tuple(idx)) for k, idx, _ in targets(flaws(), prs, runs)}
    cred = {r: set() for r in (a, b)}
    print(f"{a} vs {b}: {len(fl)} flaws on the 13 ({len(T)} in T)")
    for r in (a, b):
        bad = [k for k in prs if not usable(r, k, runs[r])]
        if bad:
            print(f"  {r}: no usable row (missing, no review.json or a model fallback) on {len(bad)}: "
                  + ", ".join(k[:40] for k in bad))
    for k, idx, text in fl:
        got = {}
        for r in (a, b):
            cands = runs[r].get(k, []) if usable(r, k, runs[r]) else []
            hit = [c for c in cands if set(c.get("covered_golden_indices") or []) & set(idx)]
            got[r] = hit
            if hit:
                cred[r].add((k, tuple(idx)))
        mark = lambda r: "C" if got[r] else "."
        print(f"  {mark(a)} {mark(b)} {'T' if (k, tuple(idx)) in T else ' '} {k.split('_', 1)[1][:36]:36} "
              f"{','.join(map(str, idx)):8} {text[:60]}")
        if bool(got[a]) != bool(got[b]):
            r = a if got[a] else b
            print(f"        only {r}: {(got[r][0].get('message') or '')[:160]}")
    res = {}
    for r in (a, b):
        hc, ht, tp, n, costs = tally(prs, r, {k: v for k, v in runs[r].items() if usable(r, k, runs[r])})
        ap, an = all_p(prs, r, {k: v for k, v in runs[r].items() if usable(r, k, runs[r])})
        p = 100 * tp / n if n else 100.0
        res[r] = (len(cred[r] - T) if non_t else len(cred[r]), p)
        print(f"{r}: flaws credited {len(cred[r])}/{len(fl)} (T {len(cred[r] & T)}/{len(T)}); high micro R {hc}/{ht}; "
              f"high-view P {p:.1f} ({tp}/{n}); all-severity micro P {100 * ap / max(an, 1):.1f} ({ap}/{an}); "
              f"mean ${sum(costs) / len(costs):.2f}")
    (fa, pa), (fb, pb) = res[a], res[b]
    if fa >= fb + MARGIN and pa >= pb - P_SLACK:
        verdict = f"{a} beats {b}"
    elif fb >= fa + MARGIN and pb >= pa - P_SLACK:
        verdict = f"{b} beats {a}"
    else:
        verdict = "tie"
    unit = f"the {len(fl) - len(T)} non-T flaws" if non_t else f"all {len(fl)} flaws"
    print(f"VERDICT on {unit} (margin {MARGIN} flaws, P within {P_SLACK} points): {verdict} ({fa} vs {fb} flaws)")


if __name__ == "__main__":
    a = sys.argv[1:]
    non_t = "--non-t" in a
    a = [x for x in a if x != "--non-t"]
    if len(a) != 2 or a[0].startswith("-"):
        sys.exit(__doc__)
    main(a[0], a[1], non_t)
