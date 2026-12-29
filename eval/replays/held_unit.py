"""held_unit.py [store] [--since T] [--until T] : does `crucible stats` count a finding once when several stored rounds show it?
(eval/NOTES 12-28 21:1x ET, COMMITMENTS:1168/1169.)

Groups counted rows exactly as stats does (stats._Groups: same id, or same normalized title within the project), keeps the
groups with a kept row and an answer (the latest over the group's ids), and prints answered kept findings by disposition, then
how many of them were shown in more than one stored round, how many of those share a single id, and how many span >1 file.
Default window: c49676b's 7 days (reviews finished 12-19 19:00 to 12-26 19:00 ET), which re-prints 19 of 22. Read-only, $0.

--first-listed (the peer reviewer's unit, COMMITMENTS:1170): read every stored round, and keep the findings whose EARLIEST round
finished in the window (a finding counts on the day it is first listed, once), by their latest answer; it also
counts the answers given at or after --until. Times are the reader's zone, like stats (12-27 UTC = --since
2026-12-26T19:00 --until 2026-12-27T19:00 in ET).

--list DISPOSITION (COMMITMENTS:1172): after the default-window summary, print repo and id (the id whose answer is the
latest) of each answered kept finding with that disposition; `--list declined` re-prints the 3 DECLINED."""
import argparse, collections, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from crucible import stats as S  # noqa: E402
from crucible.cli import _iso_time  # noqa: E402


def counted(f):
    return f.get("source") == "review" and f.get("id") and (f.get("verification") or {}).get("method") != "rule"


def units(reviews, answers):
    """Answered kept findings as stats groups them: list of {repo, ids, rounds, files, answer}."""
    g, occ = S._Groups(), []
    for ri, (repo, rev) in enumerate(reviews):
        t = S.when(rev)
        for key, kept in (("findings", True), ("dropped", False)):
            for f in rev.get(key) or []:
                if not counted(f):
                    continue
                ik, tk = ("id", repo, f["id"]), ("title", repo, S._norm(f.get("title")))
                g.union(ik, tk)
                occ.append((repo, ik, kept, ri, f.get("file"), t))
    U = {}
    for repo, ik, kept, ri, fl, t in occ:
        u = U.setdefault(g.find(ik), {"repo": repo, "ids": set(), "kept": False, "rounds": set(), "files": set(),
                                      "first": None})
        u["ids"].add(ik[2]); u["rounds"].add(ri); u["files"].add(fl); u["kept"] |= kept
        if t and (u["first"] is None or t < u["first"]):
            u["first"] = t
    out = []
    for u in U.values():
        if not u["kept"]:
            continue
        latest = None
        for fid in u["ids"]:
            a = answers.get((u["repo"], fid))
            if a and (latest is None or (a.get("at") or "") >= (latest.get("at") or "")):
                latest, lid = a, fid
        if latest:
            u["answer"], u["answer_id"] = latest, lid
            out.append(u)
    return out


def summary(us):
    disp, multi = collections.Counter(), collections.Counter()
    byid = multifile = 0
    for u in us:
        disp[u["answer"]["disposition"]] += 1
        if len(u["rounds"]) > 1:
            multi[u["answer"]["disposition"]] += 1
            byid += len(u["ids"]) == 1
            multifile += len(u["files"]) > 1
    return {"n": len(us), "disp": dict(disp), "multi": sum(multi.values()), "multi_disp": dict(multi),
            "same_id": byid, "multi_file": multifile}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("store", nargs="?", default="~/.crucible/reviews")
    ap.add_argument("--since", default="2026-12-19T19:00")
    ap.add_argument("--until", default="2026-12-26T19:00")
    ap.add_argument("--first-listed", action="store_true")
    ap.add_argument("--list", metavar="DISPOSITION", help="also print repo and id of each answered kept finding whose "
                    "latest answer has this disposition (e.g. declined), one per line, sorted")
    a = ap.parse_args(argv)
    since, until = _iso_time(a.since), _iso_time(a.until)
    if a.first_listed:
        reviews, answers, _ = S._load(os.path.expanduser(a.store), False, None)
        us = [u for u in units(reviews, answers) if u["first"] and since <= u["first"] < until]
        s = summary(us)
        s["late"] = sum((u["answer"].get("at") or "") >= until for u in us)
        s["held"] = sum(u["answer"]["disposition"] in S.HELD for u in us)
        print(f"first listed in [{since}, {until}): answered kept {s['n']} {s['disp']}  held up {s['held']}/{s['n']}  "
              f"answered at/after {until}: {s['late']}  (n<60 is too few to quote a rate)")
        return s
    reviews, answers, _ = S._load(os.path.expanduser(a.store), False, None, since, until)
    us = units(reviews, answers)
    s = summary(us)
    print(f"reviews {len(reviews)}  answered kept {s['n']} {s['disp']}")
    print(f"in >1 stored round {s['multi']}/{s['n']} {s['multi_disp']}  same id {s['same_id']}  "
          f"spanning >1 file {s['multi_file']}  (each counted once; n<60 is too few to quote)")
    if a.list:
        s["listed"] = sorted((u["repo"], u["answer_id"]) for u in us if u["answer"]["disposition"] == a.list)
        print(f"{a.list}: {len(s['listed'])}")
        for repo, fid in s["listed"]:
            print(f"  {repo.replace('__', '/', 1)} {fid}")
    return s


if __name__ == "__main__":
    main()
