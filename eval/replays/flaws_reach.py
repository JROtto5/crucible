"""flaws_reach.py <run> [<run> ...] : $0 read of where each TRAIN high flaw (eval/replays/data/flaws_train.tsv, the
blind grouping of 11-30) is credited or lost in stored ReviewBench runs (FOCUS 11-30 b item 1). TRAIN only: refuses
any key of the sealed held-out 50 or FINAL 84.

A flaw is credited (C) in a run when any of its golden indices is covered (the scorer's rule, as stage1.py). Otherwise
the closest thing the run's review.json holds, best first:
  near     a kept finding or nit in a flaw item's file, its line (or an also_at site) within the item's span +-3
  dnear    the same, but only among dropped findings or nits (raised, then lost in verification)
  file     some item, kept or dropped, in a flaw item's file, none near
  budget   a flaw item's file is in coverage.missing (never reviewed)
  none     nothing in any flaw item's file
  -        the run has no result for the PR
Lines near the item are printed with the cell so "another claim" vs "same claim, unmatched" can be read by hand.
first_missed (after the cells): the earliest run, by run date, whose cell is neither C nor "-", printed run@date; "-" if
no run missed it. A run's date is the earliest `started` in its review.json files (else its results.details.json
mtime); ties go by run name. The footer lists each run's date.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); review.json is read from .try-agent-<run>."""
import datetime, glob, json, os, sys

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
HERE = os.path.dirname(os.path.abspath(__file__))
RANK = ["near", "dnear", "file", "budget", "none"]


def flaws(path=os.path.join(HERE, "data", "flaws_train.tsv")):
    out = []
    for ln in open(path):
        if ln.startswith("#") or ln.startswith("pr_key\t") or not ln.strip():
            continue
        key, idx, text, conf = ln.rstrip("\n").split("\t")
        out.append((key, [int(i) for i in idx.split(",")], text, conf))
    return out


def sites(y):
    yield y.get("file"), y.get("line")
    for s in y.get("also_at") or []:
        if isinstance(s, dict):
            yield s.get("file"), s.get("line")


def where(items, rev):
    """Best place class for one flaw's golden items in one review.json, and the near titles."""
    kept = (rev.get("findings") or []) + (rev.get("nits") or [])
    dropped = (rev.get("dropped") or []) + (rev.get("nits_dropped") or [])
    missing = set((rev.get("coverage") or {}).get("missing") or [])
    best, notes = "none", []
    for x in items:
        lo, hi = (x.get("start_line") or 0) - 3, (x.get("end_line") or x.get("start_line") or 0) + 3
        for pool, near_tag in ((kept, "near"), (dropped, "dnear")):
            for y in pool:
                for f, l in sites(y):
                    if f != x["file"]:
                        continue
                    cls = near_tag if isinstance(l, int) and lo <= l <= hi else "file"
                    if cls != "file":
                        notes.append(f"{near_tag}:{f.rsplit('/', 1)[-1]}:{l} {(y.get('title') or '')[:90]}")
                    if RANK.index(cls) < RANK.index(best):
                        best = cls
        if best == "none" and x["file"] in missing:
            best = "budget"
    return best, notes


def run_date(run):
    """Earliest review.json `started` of a run (ISO seconds), else its results.details.json mtime."""
    st = []
    for rj in glob.glob(f"{B}/.try-agent-{run}/out/*/review.json"):
        try:
            v = json.load(open(rj)).get("started")
        except (OSError, ValueError):
            continue
        if isinstance(v, str) and v:
            st.append(v[:19])
    if st:
        return min(st)
    t = os.path.getmtime(f"{B}/runs/{run}/scoring/results.details.json")
    return datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds")


def first_missed(cells, runs, dates):
    """run@date of the earliest-dated run whose cell is a miss (not C, not '-'), or '-'."""
    miss = [(dates[r], r) for r, c in zip(runs, cells) if c not in ("C", "-")]
    if not miss:
        return "-"
    d, r = min(miss)
    return f"{r}@{d[:10]}"


def main(runs):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    cov = {}
    for run in runs:
        cov[run] = {}
        for p in json.load(open(f"{B}/runs/{run}/scoring/results.details.json")):
            if p["pr_key"] in sealed:
                sys.exit(f"refused: {p['pr_key']} is sealed")
            s = cov[run].setdefault(p["pr_key"], set())
            for c in p["candidate_findings"]:
                s |= set(c.get("covered_golden_indices") or [])
    tally = {r: {} for r in runs}
    dates = {r: run_date(r) for r in runs}
    for key, idx, text, conf in flaws():
        assert key not in sealed, key
        g = json.load(open(f"{B}/golden/{key}.json"))["findings"]
        items = [g[i] for i in idx]
        cells, notes = [], []
        for run in runs:
            if key not in cov[run]:
                cell = "-"
            elif set(idx) & cov[run][key]:
                cell = "C"
            else:
                rj = f"{B}/.try-agent-{run}/out/{key}/review.json"
                cell, n = where(items, json.load(open(rj))) if os.path.isfile(rj) else ("-", [])
                notes += [f"{run} {t}" for t in n]
            cells.append(cell)
            tally[run][cell] = tally[run].get(cell, 0) + 1
        print(f"{key.split('_', 1)[1][:34]:34} {','.join(map(str, idx)):12} " + " ".join(f"{c:6}" for c in cells)
              + f" {first_missed(cells, runs, dates):20}  {text[:70]}")
        for n in dict.fromkeys(notes):
            print(f"{'':48}{n}")
    print("\nflaws per class: " + "; ".join(f"{r} " + ", ".join(f"{k} {v}" for k, v in sorted(t.items()))
                                            for r, t in tally.items()))
    print("run dates: " + "; ".join(f"{r} {dates[r]}" for r in runs))


if __name__ == "__main__":
    main(sys.argv[1:] or ["r8base", "r8train"])
