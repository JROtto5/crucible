"""pre_drops.py [store] [--since T] [--until T] : verification-dropped findings that already conceded they were pre-existing.
(eval/NOTES 12-29 21:1x ET, COMMITMENTS:1176/1178.)

Lists each distinct dropped model finding (by id) with `caused_by_this_change: false` in reviews finished in the window, with
repo, file:line, the stored verifier status and method, and the one-reader verdict from 028c14e ("survived": the claim is true
at HEAD and it was dropped only for causation; "refuted": dropped on the facts; "unread": not in 028c14e's reading).
Default window: 028c14e's (reviews finished 12-22 18:00 to 12-29 18:00 ET), which re-prints 9: 7 survived, 2 refuted.
Times are the reader's zone, like stats. Read-only, $0.

--noise: bar N of the CRUCIBLE_KEEP_PRE registration (eval/NOTES 2026-12-30 02:5x ET): over the whole store (no window), unique
(repo, id) conceded drops per finished upstream review (JROtto5__crucible excluded). An upper bound on the notes the knob adds.

--kept: COMMITMENTS:1180/1186. Distinct kept findings (by id) with `caused_by_this_change: false` and verification status
`verified`, in reviews finished in the window; the default --since is 119f719 (CRUCIBLE_KEEP_PRE on, 2026-12-30 03:05 ET) and
the default --until is now. These are the notes the k/10 hand read scores.

--reasons: the peer reviewer's 01-01 technique 1 (eval/NOTES 2027-01-01 00:0x ET, 06ba8fdc). Distinct verifier-dropped model findings
(repo+id) per finish day of upstream reviews (crucible repo excluded), split by derived reason: "pre-existing"
(`caused_by_this_change: false`) or "refuted" (dropped on the facts), with the number of finished reviews that day. A finding dropped
on two days counts on both days; the total line also gives the window's distinct count. Description-length drops
(`verification.method: rule`) were never verified and are left out. The store has no reason code, so the split is derived.
Default window: 12-26 00:00 to 01-01 00:00 in the reader's zone (ET for the 06ba8fdc table)."""
import argparse, glob, json, os, sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from crucible import stats as S  # noqa: E402

# One reader, not blind: eval/NOTES 2026-12-29 21:1x ET (crucible 028c14e).
HAND = {**{i: "survived" for i in ("CR-e2809d42", "CR-4dd72ddf", "CR-d0f7483c", "CR-18564c1a", "CR-f003f48b",
                                   "CR-0f0e3319", "CR-12cd1d76")},
        "CR-288d7e23": "refuted", "CR-e01704a1": "refuted"}


def _t(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00")) if isinstance(s, str) else s
    return t.astimezone() if t.tzinfo is None else t


def conceded(store, lo, hi, hand=HAND):
    seen = {}
    for p in sorted(glob.glob(os.path.join(store, "*", "*", "review.json"))):
        r = json.load(open(p)); t = S.when(r)
        if t is None or not (lo <= _t(t) < hi):
            continue
        repo = p.split(os.sep)[-3]
        for f in r.get("dropped") or []:
            if f.get("source") != "review" or not f.get("id") or f.get("caused_by_this_change") is not False:
                continue
            v = f.get("verification") or {}
            seen.setdefault(f["id"], {"id": f["id"], "repo": repo, "file": f.get("file"), "line": f.get("line"),
                                      "status": v.get("status"), "method": v.get("method"),
                                      "verdict": hand.get(f["id"], "unread")})
    return list(seen.values())


def kept(store, lo, hi):
    seen = {}
    for p in sorted(glob.glob(os.path.join(store, "*", "*", "review.json"))):
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        t = S.when(r)
        if t is None or not (lo <= _t(t) < hi):
            continue
        repo = p.split(os.sep)[-3]
        for f in r.get("findings") or []:
            if f.get("source") != "review" or not f.get("id") or f.get("caused_by_this_change") is not False:
                continue
            if (f.get("verification") or {}).get("status") != "verified":
                continue
            seen.setdefault(f["id"], {"id": f["id"], "repo": repo, "file": f.get("file"), "line": f.get("line"),
                                      "severity": f.get("severity")})
    return list(seen.values())


def reasons(store, lo, hi):
    """(per-day rows, distinct (repo, id) over the whole window). An id can be in both columns of a day (refuted in one round,
    conceded in another); `distinct` counts it once."""
    days = {}
    for p in sorted(glob.glob(os.path.join(store, "*", "*", "review.json"))):
        repo = p.split(os.sep)[-3]
        if repo.endswith("__crucible"):
            continue
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        t = S.when(r)
        if r.get("status") != "done" or t is None or not (lo <= _t(t) < hi):
            continue
        d = days.setdefault(f"{_t(t):%Y-%m-%d}", {"reviews": 0, "refuted": set(), "pre-existing": set()})
        d["reviews"] += 1
        for f in r.get("dropped") or []:
            if f.get("source") == "review" and f.get("id") and (f.get("verification") or {}).get("method") != "rule":
                d["pre-existing" if f.get("caused_by_this_change") is False else "refuted"].add((repo, f["id"]))
    rows = [{"day": k, "reviews": v["reviews"], "refuted": len(v["refuted"]), "pre-existing": len(v["pre-existing"]),
             "distinct": len(v["refuted"] | v["pre-existing"])} for k, v in sorted(days.items())]
    return rows, len(set().union(*(v["refuted"] | v["pre-existing"] for v in days.values())))


def noise(store):
    revs, seen = 0, set()
    for p in sorted(glob.glob(os.path.join(store, "*", "*", "review.json"))):
        repo = p.split(os.sep)[-3]
        if repo.endswith("__crucible"):
            continue
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        if r.get("status") != "done":
            continue
        revs += 1
        seen |= {(repo, f["id"]) for f in r.get("dropped") or []
                 if f.get("source") == "review" and f.get("id") and f.get("caused_by_this_change") is False}
    return {"reviews": revs, "unique": len(seen), "per_review": round(len(seen) / revs, 3) if revs else None}


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument("store", nargs="?", default=os.path.expanduser("~/.crucible/reviews"))
    a.add_argument("--since", default=None)
    a.add_argument("--until", default=None)
    a.add_argument("--noise", action="store_true")
    a.add_argument("--kept", action="store_true")
    a.add_argument("--reasons", action="store_true")
    o = a.parse_args(argv)
    if o.reasons:
        lo, hi = _t(o.since or "2026-12-26T00:00"), _t(o.until or "2027-01-01T00:00")
        rows, window = reasons(o.store, lo, hi)
        print("day         distinct  refuted  pre-existing  [reviews]")
        for r in rows:
            print(f'{r["day"]}  {r["distinct"]:8}  {r["refuted"]:7}  {r["pre-existing"]:12}  [{r["reviews"]}]')
        print(f"{sum(r['distinct'] for r in rows)} drop-days ({window} distinct over the window) in {sum(r['reviews'] for r in rows)} "
              f"upstream reviews finished {lo:%Y-%m-%d %H:%M} to {hi:%Y-%m-%d %H:%M}, reader's zone (reason derived; no reason code is stored)")
        return {"rows": rows, "distinct": window}
    if o.kept:
        lo = _t(o.since or "2026-12-30T03:05:49")
        hi = _t(o.until) if o.until else datetime.now().astimezone()
        rows = kept(o.store, lo, hi)
        for r in rows:
            print(f'{r["id"]}  {r["repo"]}  {r["file"]}:{r["line"]}  severity={r["severity"]}')
        print(f"{len(rows)} kept pre-existing notes (verified, caused_by_this_change false) since {lo:%Y-%m-%d %H:%M}")
        return {"n": len(rows), "rows": rows}
    o.since = o.since or "2026-12-22T18:00"
    o.until = o.until or "2026-12-29T18:00"
    if o.noise:
        n = noise(o.store)
        print(f'{n["unique"]} unique conceded drops over {n["reviews"]} upstream reviews = {n["per_review"]} per review (bar N: <= 0.2)')
        return n
    rows = conceded(o.store, _t(o.since), _t(o.until))
    tally = {}
    for r in rows:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
        print(f'{r["id"]}  {r["repo"]}  {r["file"]}:{r["line"]}  verifier={r["status"]}/{r["method"]}  hand={r["verdict"]}')
    print(f"{len(rows)} conceded pre-existing drops: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))
    return {"n": len(rows), "tally": tally, "rows": rows}


if __name__ == "__main__":
    main()
