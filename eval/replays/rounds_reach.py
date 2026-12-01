"""rounds_reach.py : $0 read of the round-variance gate (eval/NOTES 2026-12-01 "round variance ... gate
pre-registered"): do more samples of the first pass reach the TRAIN high flaws two stored rounds miss? TRAIN only:
refuses any key of the sealed held-out 50 or FINAL 84.

T = the flaws (eval/replays/data/flaws_train.tsv) on the stage-1 PRs (those seat-s1 ran) that neither r8base nor
r8train credits (the scorer's rule: any candidate covers one of the flaw's golden indices). A sample reaches a flaw
when a candidate covering one of its indices joins (stage1.item_of) to a kept finding or nit of that sample:
  r8base, r8train, rf-s1   any item (a round is the unit; r8train's bug-sweep credits count)
  seat1 / seat2            seat-s1 items whose seat set (`seats`, else `seat`) holds 1 / 2
A covering candidate that joins to no item reaches nothing and is printed as unmatched.
Bars: G1 seat1 reaches >= 3 of T; G2 (printed) the five-sample union reaches >= 3 of T. Cost (C): r8base's mean
`cost_review_usd` over the PRs, printed beside the $0.44/PR bar (the NOTES entry says it will not pass).
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench)."""
import json, os, sys

from stage1 import item_of
from credit_source import seats_of, tag
from flaws_reach import flaws, where

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
SAMPLES = [("r8base", "r8base", None), ("r8train", "r8train", None), ("seat1", "seat-s1", 1),
           ("seat2", "seat-s1", 2), ("rf-s1", "rf-s1", None)]
BAR, COST_BAR = 3, 0.44


def covered(cands):
    """Every golden index any candidate covers (the scorer's credit rule)."""
    return {i for c in cands for i in c.get("covered_golden_indices") or []}


def reach(cands, rev, idx, seat=None):
    """(reached, notes) for one flaw (golden indices idx) in one sample. rev: the run's review.json (or {}); seat:
    1 or 2 to count only that seat's items, None for any. notes: '<tag>' per joined credit, 'unmatched' per covering
    candidate that joins to no item, 'other seat' per one that joins to the other seat's item."""
    items = [y for t in ("findings", "nits") for y in rev.get(t) or []]
    hit, notes = False, []
    for c in cands:
        if not set(c.get("covered_golden_indices") or []) & set(idx):
            continue
        y = item_of(c.get("message") or "", items)
        if y is None:
            notes.append("unmatched")
        elif seat is not None and seat not in seats_of(y):
            notes.append("other seat")
        else:
            hit = True
            notes.append(tag(y))
    return hit, sorted(set(notes))


def targets(fl, prs, runs):
    """T: [(key, idx, text)] of the flaws fl ((key, idx, text, conf) rows) on the PRs prs that neither r8base nor
    r8train credits, by the scorer's rule. runs: {run: {pr_key: candidates}}."""
    return [(k, idx, text) for k, idx, text, _ in fl if k in prs
            and not any(set(idx) & covered(runs[r].get(k, [])) for r in ("r8base", "r8train"))]


def budget_reclass(cell, files, rev, rev0):
    """A seat-1 miss is 'budget' (NOTES caveat: seat 1 shared its budget with seat 2) when its cell is none or file
    and one of the flaw's files is in seat-s1's coverage.missing but not in r8base's (rev0). Still not reached."""
    if cell not in ("none", "file"):
        return cell
    miss = lambda r: set((r.get("coverage") or {}).get("missing") or [])
    return "budget" if files & (miss(rev) - miss(rev0)) else cell


def tag_near(near, rev):
    """where()'s near notes ('<class>:<file>:<line> <title[:90]>') with ' seats=[..]' appended: the seat set of the
    review item whose title (cut to 90, as where() cuts it) matches; [] for an item no seat raised (nit pass or another
    step), '?' when no title matches or several items with different seat sets share the cut title."""
    by = {}
    for t in ("findings", "nits", "dropped", "nits_dropped"):
        for y in rev.get(t) or []:
            by.setdefault((y.get("title") or "")[:90], []).append(sorted(seats_of(y)))
    out = []
    for n in near:
        sets = by.get(n.split(" ", 1)[1] if " " in n else "", [])
        out.append(f"{n} seats={sets[0] if sets and all(x == sets[0] for x in sets) else '?'}")
    return out


def load(run):
    """{pr_key: candidates} of a stored run's judge output."""
    return {p["pr_key"]: p["candidate_findings"]
            for p in json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))}


def review(run, key):
    rj = f"{B}/.try-agent-{run}/out/{key}/review.json"
    return json.load(open(rj)) if os.path.isfile(rj) else {}


def main():
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    runs = {r: load(r) for r in dict.fromkeys(run for _, run, _ in SAMPLES)}
    for r, prs in runs.items():
        for k in prs:
            if k in sealed:
                sys.exit(f"refused: {k} is sealed ({r})")
    prs = sorted(runs["seat-s1"])
    T = targets(flaws(), prs, runs)
    print(f"stage-1 PRs: {len(prs)}; T (credited by neither r8 round): {len(T)} flaws")
    got = {name: set() for name, _, _ in SAMPLES}
    for k, idx, text in T:
        print(f"\n{k.split('_', 1)[1][:40]} {','.join(map(str, idx))}  {text[:80]}")
        g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
        for name, run, seat in SAMPLES:
            rev = review(run, k)
            hit, notes = reach(runs[run].get(k, []), rev, idx, seat)
            if hit:
                got[name].add((k, tuple(idx)))
                cell = "REACHED"
            else:
                cell, near = where([g[i] for i in idx], rev) if rev else ("-", [])
                if name == "seat1":
                    cell = budget_reclass(cell, {g[i]["file"] for i in idx}, rev, review("r8base", k))
                if name.startswith("seat"):     # where() reads the whole seat-s1 review: tag each near item's seat
                    near = tag_near(near, rev)
                notes += list(dict.fromkeys(near))
            print(f"  {name:8} {cell:8} {notes[0] if notes else ''}")
            for n in notes[1:]:
                print(f"  {'':17} {n}")
    union = set().union(*got.values())
    print("\nreached of T: " + ", ".join(f"{n} {len(s)}" for n, s in got.items()) + f"; union of all five {len(union)}")
    g1, g2 = len(got["seat1"]) >= BAR, len(union) >= BAR
    print(f"G1 seat1 >= {BAR} of {len(T)}: {'MET' if g1 else 'NOT MET'} ({len(got['seat1'])})")
    print(f"G2 union of five >= {BAR} of {len(T)}: {'MET' if g2 else 'NOT MET'} ({len(union)}), printed only")
    cr = [review("r8base", k).get("cost_review_usd") for k in prs]
    cu = [review("r8base", k).get("cost_usd") for k in prs]
    n = sum(x is not None for x in cr)
    if n:
        mean = sum(x for x in cr if x is not None) / n
        print(f"C: r8base mean cost_review_usd {mean:.2f} over {n} of {len(prs)} PRs (cost_usd "
              f"{sum(x for x in cu if x is not None) / max(1, sum(x is not None for x in cu)):.2f}); "
              f"bar <= {COST_BAR:.2f}: {'PASS' if mean <= COST_BAR else 'FAIL'} for a full-review sample")
    else:
        print("C: r8base review.json has no cost_review_usd")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(__doc__)
    main()
