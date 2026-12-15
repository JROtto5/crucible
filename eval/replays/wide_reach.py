"""wide_reach.py <run> [--ref r8train] [--with fb-s1] [--cost X] : the pre-registered bars of a one-knob arm on the 47 TRAIN PRs
outside stage 1 (eval/NOTES 2026-12-04 "fb-w47 ... pre-registered"), read off a stored ReviewBench run at $0. TRAIN
only: refuses any key of the sealed held-out 50 or FINAL 84. Written and committed before the arm's run exists.

The 47 = corpus/train60 keys minus the 13 stage-1 keys (arm_reach.keys13). Reach, loss and the fallback rule are
arm_reach's: a flaw (eval/replays/data/flaws_train.tsv) is reached when a candidate covering one of its golden indices
joins (stage1.item_of) to a kept finding or nit of the arm's review.json; a PR whose review.json records a model
fallback, or that has no judged row, reaches and credits nothing and is charged $5.
Bars (numbers fixed in the NOTES entry, from the placebo reads printed there):
  L  of the flaws ref credits on the 47, the arm loses <= L_MAX     (placebo: r8base loses 0 of r8train's 6, r8train 1
                                                                    of r8base's 7)
  P  high-view micro precision over the 47 >= 90%          (stage1.HIGH_P_MIN)
  C  mean cost_usd over the 47 <= $3.00 x ref's mean on the 47 / ref's TRAIN-60 mean (stage1.cost_cap's rule); --cost X
     sets the cap to X instead (cp-med-w47, eval/NOTES 2026-12-15: $0.57 CLI)
  R  TRAIN-60 high micro R, the --with run (default fb-s1) on the 13 plus the arm on the 47, >= R60_MIN of 30 (the
     11-24 TRAIN-60 bar: r8train 18 + 3)
Printed only: G, reach on T47 = flaws on the 47 credited by neither r8base nor r8train (0 at registration, so n/a: the
47 cannot test reach); all-severity micro P (matched candidates whose golden item is tp) for arm and ref; TRAIN-60
high-view P and mean $ beside johnr's $3.00/PR; list $/PR (list_price.py's LIST table on review.json's tokens,
which differs from cost_usd for Fable on CLI 2.1.319) for the arm on the 47 and for TRAIN-60, with the count of PRs it
could not price (a PR with no result or a fallback is not priced: it is the n shown).
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench)."""
import json, os, sys

from stage1 import HIGH_P_MIN, pr_stats
from flaws_reach import flaws, where
from rounds_reach import covered, load, reach, review, targets
from arm_reach import fell_back, keys13
from list_price import LIST, merged, price

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
G_MIN, L_MAX, R60_MIN = 1, 1, 21


def keys47():
    train = json.load(open(f"{B}/corpus/train60/SEAL.json"))["keys"]
    k13 = set(keys13())
    out = sorted(k for k in train if k not in k13)
    if len(out) != 47:
        sys.exit(f"the 47 resolved to {len(out)} keys")
    return out


def all_p(keys, run, got):
    """All-severity micro P by the scorer's rule: candidates with a matched golden item, true when that item is tp."""
    tp = n = 0
    for k in keys:
        g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
        for c in got.get(k, []):
            m = c.get("matched_golden_index")
            if isinstance(m, int):
                n += 1
                tp += g[m].get("tp_fp") == "tp"
    return tp, n


def tally(keys, run, got):
    """(high credited, high total, high-view tp, high-view n, [cost per PR]) with the fallback and no-row rules."""
    hc = ht = tp = n = 0
    costs = []
    for k in keys:
        rev = review(run, k)
        ok = k in got and rev and not fell_back(rev)
        s = pr_stats(k, got.get(k, []) if ok else [], run)
        hc, ht = hc + len(s["credited"]), ht + len(s["high_tp"])
        tp, n = tp + s["hp_tp"], n + s["hp_n"]
        costs.append(s["cost"] if ok and s["cost"] is not None else 5.0)
    return hc, ht, tp, n, costs


def list_mean(keys, run, got):
    """(mean list $/PR, priced n) over the keys with a judged, non-fallback review whose tokens all price; None if none."""
    vals = []
    for k in keys:
        rev = review(run, k)
        if k in got and rev and not fell_back(rev):
            tok = merged(rev)
            v = price(tok, LIST) if tok else None
            if v is not None:
                vals.append(v)
    return (sum(vals) / len(vals) if vals else None), len(vals)


def cap_for(c_max, rcosts, r60costs):
    """The C cap: the registered --cost when given, else $3.00 x ref's mean on the 47 / ref's TRAIN-60 mean."""
    return c_max if c_max is not None else 3.00 * (sum(rcosts) / len(rcosts)) / (sum(r60costs) / len(r60costs))


def combine_list(la, l13):
    """TRAIN-60 list (mean, n) from the 47's and the 13's, weighted by priced n; (None, 0) unless both halves priced
    something, since a TRAIN-60 figure from one half alone would read as the whole set."""
    if la[0] is None or l13[0] is None:
        return None, 0
    return (la[0] * la[1] + l13[0] * l13[1]) / (la[1] + l13[1]), la[1] + l13[1]


def fmt_list(m):
    return "n/a (0 priced)" if m[0] is None else f"${m[0]:.2f} ({m[1]} priced)"


def main(arm, ref="r8train", with_run="fb-s1", c_max=None):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    prs = keys47()
    runs = {r: load(r) for r in dict.fromkeys(("r8base", "r8train", ref, arm, with_run))}
    for r, got in runs.items():
        for k in got:
            if k in sealed:
                sys.exit(f"refused: {k} is sealed ({r})")
    A = {k: v for k, v in runs[arm].items() if k in prs}
    fl = flaws()
    T = targets(fl, prs, runs)
    print(f"arm {arm} vs ref {ref}; 47 PRs ({sum(k in A for k in prs)} judged); "
          f"T47 (credited by neither r8 round): {len(T)} flaws")
    for k in prs:
        rev = review(arm, k)
        if k not in A or not rev or fell_back(rev):
            print(f"  {k[:55]:55} " + ("NO RESULT" if k not in A or not rev else
                                        "FALLBACK " + json.dumps(rev.get("model_fallbacks"))))
    reached = []
    for k, idx, text in T:
        rev = review(arm, k)
        hit, notes = reach(A.get(k, []), rev, idx) if rev and not fell_back(rev) else (False, [])
        if hit:
            reached.append((k, idx))
            cell = "REACHED"
        else:
            g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
            cell, near = where([g[i] for i in idx], rev) if rev else ("-", [])
            notes += list(dict.fromkeys(near))
        print(f"\n{k.split('_', 1)[1][:40]} {','.join(map(str, idx))}  {text[:80]}\n  {cell:8} "
              + ("\n  ".ljust(12).join(notes) if notes else ""))
    ref_cred = [(k, idx, text) for k, idx, text, _ in fl if k in prs and set(idx) & covered(runs[ref].get(k, []))]
    lost = [(k, idx, text) for k, idx, text in ref_cred
            if not (set(idx) & covered(A.get(k, []))) or fell_back(review(arm, k))]
    print(f"\n{ref} credits {len(ref_cred)} flaws on the 47; lost by {arm}: {len(lost)}")
    for k, idx, text in lost:
        print(f"  lost {k.split('_', 1)[1][:40]} {idx}  {text[:70]}")
    hc, ht, tp, n, costs = tally(prs, arm, A)
    rhc, _, rtp, rn, rcosts = tally(prs, ref, runs[ref])
    p = 100 * tp / n if n else 100.0
    mean = sum(costs) / len(costs)
    ap, an = all_p(prs, arm, A)
    rap, ran = all_p(prs, ref, runs[ref])
    print(f"\nhigh micro R {hc}/{ht} (ref {rhc}); high-view P {tp}/{n} (ref {rtp}/{rn}); all-severity micro P "
          f"{ap}/{an} = {100 * ap / max(an, 1):.1f}% (ref {rap}/{ran} = {100 * rap / max(ran, 1):.1f}%); "
          f"mean ${mean:.2f} (ref ${sum(rcosts) / len(rcosts):.2f})")
    k13 = keys13()
    S = {k: v for k, v in runs[with_run].items() if k in k13}
    shc, sht, stp, sn, scosts = tally(k13, with_run, S)
    r60 = tally(k13 + prs, ref, runs[ref])
    c60 = scosts + costs
    cap = cap_for(c_max, rcosts, r60[4])
    print(f"TRAIN-60 ({with_run} on the 13 + {arm} on the 47): high micro R {shc + hc}/{sht + ht} "
          f"(ref {r60[0]}/{r60[1]}); high-view P {stp + tp}/{sn + n}; mean ${sum(c60) / len(c60):.2f} "
          f"(ref ${sum(r60[4]) / len(r60[4]):.2f}; johnr's target $3.00)")
    la, l13 = list_mean(prs, arm, A), list_mean(k13, with_run, S)
    l60 = combine_list(la, l13)
    print(f"list $/PR: {arm} on the 47 {fmt_list(la)} (ref {fmt_list(list_mean(prs, ref, runs[ref]))}); "
          f"TRAIN-60 {fmt_list(l60)} beside johnr's $3.00")
    bars = [("G", f"reaches >= {G_MIN} of {len(T)} T47 flaws (printed only)", None if not T else len(reached) >= G_MIN,
             len(reached)),
            ("L", f"loses <= {L_MAX} of {len(ref_cred)} {ref} flaws", len(lost) <= L_MAX, len(lost)),
            ("P", f"high-view micro P >= {HIGH_P_MIN}%", p >= HIGH_P_MIN, f"{p:.1f} ({tp}/{n})"),
            ("C", f"mean cost_usd <= {cap:.2f}", mean <= cap, f"{mean:.2f}"),
            ("R", f"TRAIN-60 high micro R >= {R60_MIN}/{sht + ht}", shc + hc >= R60_MIN, shc + hc)]
    print()
    for name, what, ok, val in bars:
        print(f"{name} {what}: {'n/a' if ok is None else 'PASS' if ok else 'FAIL'} ({val})")
    print("reached: " + (", ".join(f"{k.split('_', 1)[1][:30]} {idx}" for k, idx in reached) or "none"))


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0].startswith("-"):
        sys.exit(__doc__)
    main(a[0], a[a.index("--ref") + 1] if "--ref" in a else "r8train",
         a[a.index("--with") + 1] if "--with" in a else "fb-s1",
         float(a[a.index("--cost") + 1]) if "--cost" in a else None)
