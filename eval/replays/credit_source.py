"""credit_source.py <run> [<run> ...] : $0 read of which crucible producer carried each credited high golden item in a
stored ReviewBench run (eval/NOTES 2026-11-30, seat stage-1 addendum). TRAIN only: refuses any key of the sealed
held-out 50 or FINAL 84 (only their SEAL key lists are read).

A high item is credited when a candidate's covered_golden_indices holds it (the scorer's rule, as stage1.py). Each
crediting candidate is joined to its review.json item (findings or nits) by the item's title, which the harness puts
in the candidate message, with stage1.py's rule: the message starts with "[sev] title", and the longest such title
wins. Each crediting candidate is tagged by producer: its `stage`/`stages` when review.json has them (runs since
11-30, see tag()); else "sweep" (bug_sweep set), "both" (a `seats` list of 1 and 2:
dedupe merged one seat's raise into the other's), "seat1" / "seat2" (the item's seat, from CRUCIBLE_SEATS=2 runs),
"nit" (source nit: the nit pass or nit sweep), else "review". An item whose crediting rows all carry one tag is counted
under it; several tags count as "mixed"; a row with no matching item is "unmatched".
Also prints, per seat, the findings it raised (kept + dropped, a merged claim counting for every seat in its `seats`)
and the kept ones, when the run has seats.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); review.json is read from .try-agent-<run>."""
import json, os, sys
from collections import Counter

from stage1 import item_of  # one title rule for both scripts

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))


def seats_of(y):
    """Every seat that raised this item: its `seats` list when dedupe merged a claim both seats raised, else its seat."""
    return set(y.get("seats") or ([y["seat"]] if y.get("seat") else []))




def tag(y):
    """A review.json written since 11-30 carries `stage` (and `stages` when dedupe merged another step's raise into
    it): the tag is those stages joined, kept item's own first ("first+sweep": the first pass raised it and the bug
    sweep restated it). Older runs fall back to the flags below, which can't see a merged raise."""
    if y.get("stage"):
        return "+".join(y.get("stages") or [y["stage"]])
    if y.get("bug_sweep"):
        return "sweep"
    if len(seats_of(y)) > 1:
        return "both"
    if y.get("seat"):
        return f"seat{y['seat']}"
    return "nit" if y.get("source") == "nit" else "review"


def main(runs):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    for run in runs:
        totals, rows, seats = Counter(), [], Counter()
        for p in json.load(open(f"{B}/runs/{run}/scoring/results.details.json")):
            k = p["pr_key"]
            if k in sealed:
                sys.exit(f"refused: {k} is sealed")
            g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
            high = {i for i, x in enumerate(g) if x.get("severity") == "high" and x.get("tp_fp") == "tp"}
            rj = f"{B}/.try-agent-{run}/out/{k}/review.json"
            d = json.load(open(rj)) if os.path.isfile(rj) else {}
            items = [y for t in ("findings", "nits") for y in d.get(t) or []]
            for y in d.get("findings") or []:
                for s in seats_of(y):
                    seats[(s, "kept")] += 1
            for y in (d.get("findings") or []) + (d.get("dropped") or []):
                for s in seats_of(y):
                    seats[(s, "raised")] += 1
            by = {}
            for c in p["candidate_findings"]:
                msg = c.get("message") or ""
                for i in set(c.get("covered_golden_indices") or []) & high:
                    y = item_of(msg, items)
                    by.setdefault(i, set()).add(tag(y) if y else "unmatched")
            for i, tags in sorted(by.items()):
                t = next(iter(tags)) if len(tags) == 1 else "mixed"
                totals[t] += 1
                rows.append(f"  {k[:50]} #{i} {t}" + ("" if len(tags) == 1 else f" {sorted(tags)}"))
        print(f"{run}: credited high {sum(totals.values())} | " + " | ".join(f"{t} {n}" for t, n in sorted(totals.items())))
        if seats:
            print("  per seat, findings raised (kept + dropped) / kept: " +
                  ", ".join(f"seat {s} {seats[(s, 'raised')]} / {seats[(s, 'kept')]}" for s in sorted({s for s, _ in seats})))
        print("\n".join(rows))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
