"""arm_reach.py <run> [--ref r8train] [--cost 1.20] : the pre-registered bars of a one-knob arm on the 13 stage-1 TRAIN PRs (eval/NOTES
2026-12-03 "Fable 5.2 as the reviewer ... pre-registered"), read off a stored ReviewBench run at $0. TRAIN only: refuses
any key of the sealed held-out 50 or FINAL 84. Written and committed before the arm's run exists.

T = the 8 flaws (eval/replays/data/flaws_train.tsv) on the 13 PRs that neither r8base nor r8train credits
(rounds_reach.targets). The arm reaches a flaw when a candidate covering one of its golden indices joins
(stage1.item_of) to a kept finding or nit of the arm's review.json (rounds_reach.reach, any item). A PR whose review.json
records a model fallback (`model_fallbacks`, a refused Fable call redone on Opus) or has no review.json reaches nothing.
Bars:
  G  the arm reaches >= 3 of T                         (the gate every lever since 11-30 was held to)
  L  of the flaws ref credits on the 13, the arm loses <= 2   (seat-s1 and rf-s1 each lost 2: round noise)
  P  high-view micro precision over the 13 >= 90%     (stage1.HIGH_P_MIN)
  C  mean cost_usd over the 13 <= 4.05                (the amended stage-1 cap, eval/NOTES 11-29); --cost sets another
     cap registered for the arm (cp-s1: 1.20, eval/NOTES 2026-12-04 "cheap-pass arm")
Printed only: each miss's where()-cell with the near titles, a miss whose file is in the arm's coverage.missing but
not ref's re-classed `budget` (still not reached), review_model per PR, and the gained/lost flaws.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench)."""
import json, os, sys

from stage1 import HIGH_P_MIN, pr_stats
from flaws_reach import flaws, where
from rounds_reach import covered, load, reach, review, targets

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
PRS13 = [7, 8, 13, 25, 29, 86, 90, 92, 151, 192, 2, 5, 19]   # stage1.MISS10 + CLEAN3, manifest indices
G_MIN, L_MAX, C_MAX = 3, 2, 4.05


def keys13():
    """The 13 stage-1 PR keys, read from seat-s1 (which ran exactly those PRs)."""
    return sorted(load("seat-s1"))


def fell_back(rev):
    return bool(rev.get("model_fallbacks"))


def budget_reclass(cell, files, rev, rev0):
    miss = lambda r: set((r.get("coverage") or {}).get("missing") or [])
    return "budget" if cell in ("none", "file") and files & (miss(rev) - miss(rev0)) else cell


def main(arm, ref="r8train", c_max=C_MAX):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    prs = keys13()
    runs = {r: load(r) for r in dict.fromkeys(("r8base", "r8train", ref, arm))}
    for r, got in runs.items():
        for k in got:
            if k in sealed:
                sys.exit(f"refused: {k} is sealed ({r})")
    fl = flaws()
    T = targets(fl, prs, runs)
    print(f"arm {arm} vs ref {ref}; 13 PRs; T (credited by neither r8 round): {len(T)} flaws")
    for k in prs:
        rev = review(arm, k)
        print(f"  {k[:55]:55} model {rev.get('review_model', '-'):18} ${rev.get('cost_usd') or 0:5.2f}"
              f"{'  FALLBACK ' + json.dumps(rev.get('model_fallbacks')) if fell_back(rev) else ''}"
              f"{'' if k in runs[arm] else '  NO RESULT'}")
    reached = []
    for k, idx, text in T:
        rev = review(arm, k)
        hit, notes = reach(runs[arm].get(k, []), rev, idx) if rev and not fell_back(rev) else (False, [])
        g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
        if hit:
            reached.append((k, idx))
            cell = "REACHED"
        else:
            cell, near = where([g[i] for i in idx], rev) if rev else ("-", [])
            cell = budget_reclass(cell, {g[i]["file"] for i in idx}, rev, review(ref, k))
            notes += list(dict.fromkeys(near))
        print(f"\n{k.split('_', 1)[1][:40]} {','.join(map(str, idx))}  {text[:80]}\n  {cell:8} "
              + ("\n  ".ljust(12).join(notes) if notes else ""))
    ref_cred = [(k, idx, text) for k, idx, text, _ in fl if k in prs and set(idx) & covered(runs[ref].get(k, []))]
    lost = [(k, idx, text) for k, idx, text in ref_cred
            if not (set(idx) & covered(runs[arm].get(k, []))) or fell_back(review(arm, k))]
    print(f"\n{ref} credits {len(ref_cred)} flaws on the 13; lost by {arm}: {len(lost)}")
    for k, idx, text in lost:
        print(f"  lost {k.split('_', 1)[1][:40]} {idx}  {text[:70]}")
    tp = n = 0
    costs = []
    for k in prs:
        s = pr_stats(k, runs[arm].get(k, []), arm)
        tp, n = tp + s["hp_tp"], n + s["hp_n"]
        costs.append(s["cost"] if s["cost"] is not None else 5.0)   # a PR with no review.json is charged the cap
    p = 100 * tp / n if n else 100.0
    mean = sum(costs) / len(costs)
    bars = [("G", f"reaches >= {G_MIN} of {len(T)} T flaws", len(reached) >= G_MIN, len(reached)),
            ("L", f"loses <= {L_MAX} of {len(ref_cred)} {ref} flaws", len(lost) <= L_MAX, len(lost)),
            ("P", f"high-view micro P >= {HIGH_P_MIN}%", p >= HIGH_P_MIN, f"{p:.1f} ({tp}/{n})"),
            ("C", f"mean cost_usd <= {c_max:.2f}", mean <= c_max, f"{mean:.2f}")]
    print()
    for name, what, ok, val in bars:
        print(f"{name} {what}: {'PASS' if ok else 'FAIL'} ({val})")
    print("reached: " + (", ".join(f"{k.split('_', 1)[1][:30]} {idx}" for k, idx in reached) or "none"))


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0].startswith("-"):
        sys.exit(__doc__)
    main(a[0], a[a.index("--ref") + 1] if "--ref" in a else "r8train",
         float(a[a.index("--cost") + 1]) if "--cost" in a else C_MAX)
