"""union_reach.py <run> <run> [<run> ...] : what the union of stored ReviewBench runs reaches on the 13 stage-1 TRAIN PRs,
at $0 (eval/NOTES 2026-12-10 "two cheap Opus reviewers, unioned", rule fixed before the count). TRAIN only: refuses
any key of the sealed held-out 50 or FINAL 84.

Unit and rules are vs_reach's: the flaws of eval/replays/data/flaws_train.tsv on the 13; a run credits a flaw when a usable
candidate covers one of its golden indices; a PR with no judged row or a model fallback gives that run nothing and is
charged $5. The union credits a flaw when any run does. High-view P pools every run's candidates matched to a high
golden item. Cost is the sum of the runs' mean cost_usd per PR (the runs' own logged $, so list only for Opus runs).
Gate (NOTES): U >= 11 of 15, high-view P >= 90%, C <= $3.00.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench)."""
import json, os, sys

from flaws_reach import flaws
from rounds_reach import load, targets
from arm_reach import keys13
from vs_reach import usable
from wide_reach import tally

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
GATE_U, GATE_P, GATE_C = 11, 90.0, 3.00


def main(names):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    prs = keys13()
    runs = {r: load(r) for r in dict.fromkeys(("r8base", "r8train", *names))}
    for r, got in runs.items():
        for k in got:
            if k in sealed:
                sys.exit(f"refused: {k} is sealed ({r})")
    ok = {r: {k: v for k, v in runs[r].items() if usable(r, k, runs[r])} for r in names}
    fl = [(k, idx, text) for k, idx, text, _ in flaws() if k in prs]
    T = {(k, tuple(idx)) for k, idx, _ in targets(flaws(), prs, runs)}
    print(f"union of {' + '.join(names)}: {len(fl)} flaws on the 13 ({len(T)} in T)")
    for r in names:
        bad = [k for k in prs if k not in ok[r]]
        if bad:
            print(f"  {r}: no usable row on {len(bad)}: " + ", ".join(k[:40] for k in bad))
    union = set()
    for k, idx, text in fl:
        by = [r for r in names if any(set(c.get("covered_golden_indices") or []) & set(idx) for c in ok[r].get(k, []))]
        if by:
            union.add((k, tuple(idx)))
        print(f"  {'C' if by else '.'} {'T' if (k, tuple(idx)) in T else ' '} {k.split('_', 1)[1][:36]:36} "
              f"{','.join(map(str, idx)):8} {','.join(by) or '-':22} {text[:50]}")
    tp = n = 0
    cost = 0.0
    for r in names:
        hc, ht, rtp, rn, costs = tally(prs, r, ok[r])
        tp, n, cost = tp + rtp, n + rn, cost + sum(costs) / len(costs)
        cr = sum(1 for k, idx, _ in fl if any(set(c.get("covered_golden_indices") or []) & set(idx) for c in ok[r].get(k, [])))
        print(f"{r}: flaws {cr}/{len(fl)}; high-view P {100 * rtp / rn if rn else 100.0:.1f} ({rtp}/{rn}); "
              f"mean ${sum(costs) / len(costs):.2f}")
    p = 100 * tp / n if n else 100.0
    u = len(union)
    print(f"UNION: flaws {u}/{len(fl)} (T {len(union & T)}/{len(T)}); high-view P {p:.1f} ({tp}/{n}); C ${cost:.2f}/PR (sum of means)")
    bars = [("U", u >= GATE_U, f"{u} >= {GATE_U}"), ("P", p >= GATE_P, f"{p:.1f} >= {GATE_P}"),
            ("C", cost <= GATE_C, f"${cost:.2f} <= ${GATE_C:.2f}")]
    for name, passed, why in bars:
        print(f"  {name} {'PASS' if passed else 'FAIL'}: {why}")
    print("GATE " + ("PASS" if all(b[1] for b in bars) else "FAIL"))


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2 or any(x.startswith("-") for x in a):
        sys.exit(__doc__)
    main(a)
