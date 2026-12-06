"""stats_merge.py [store] : does `crucible stats`' id/title union merge the flagged keys' different claims? (eval/NOTES 2026-12-06,
rule fixed before the count; check-in 12:00 ET (c)).

Q1: of id_collisions.py's flagged keys, the ones with a row stats counts (source "review", not judged by rule), and every counted
flagged pair for a hand read. Q2: stats.collect as shipped, against the same with every row of a key named on the command line
(--split REPO:ID ...; each must name a key with a counted row) made its own unique finding per review round, over the rule's window
and, as context only, the whole store. Each split key's counted rows and rounds, in all and in the window, are printed (SPLIT lines),
then the answer the shipped union gives its group and every round's own answer with kept/dropped (ANSWER lines). Context: unique
findings whose rows span >= 2 distinct (file, normalised title). Read-only, $0."""
import argparse, collections, glob, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from crucible import stats as S  # noqa: E402
from id_collisions import dline, jaccard, load, red  # noqa: E402

SINCE = "2026-12-01"
FIELDS = ("unique", "kept", "dropped", "fixed", "deferred", "refuted", "unanswered")


def counted(f):
    return f.get("source") == "review" and f.get("id") and (f.get("verification") or {}).get("method") != "rule"


def flagged(revs):
    """id_collisions.p1's flag test, keyed (repo, id) -> flagged consecutive cross-head pairs."""
    groups = collections.defaultdict(list)
    for r in revs.values():
        for k in ("findings", "dropped"):
            for f in r.get(k) or []:
                if f.get("id"):
                    groups[(r.get("repo"), f["id"])].append((r.get("finished") or "", r.get("sha"), k, f))
    out = collections.defaultdict(list)
    for key, rows in groups.items():
        if len({s for _, s, _, _ in rows}) < 2:
            continue
        rows.sort(key=lambda x: x[0])
        for a, b in zip(rows, rows[1:]):
            if a[1] != b[1] and (dline(a[3], b[3]) > 20 or jaccard(a[3].get("problem"), b[3].get("problem")) < 0.25):
                out[key].append((a, b))
    return out


def collect_split(root, split, since=SINCE):
    """stats.collect with the rows of the (repo, id) keys in `split` made distinct per review round: their id and title get the
    round's sha appended, so neither union joins them, and each round keeps the answer stored beside its own review.json.
    Patches the loaded reviews, not the store."""
    real = S._load
    own = {}                                       # (repo, id@sha) -> that round's answer
    for p in glob.glob(os.path.join(root, "*", "*", "review.json")):
        rev = S.read_json(p) or {}
        tag = "@" + str(rev.get("sha"))[:10]
        for fid, ans in (S.read_json(os.path.join(os.path.dirname(p), "answers.json"), {}) or {}).items():
            if (rev.get("repo"), fid) in split and ans and ans.get("disposition") in S.DISPOSITIONS:
                own[(rev.get("repo"), fid + tag)] = ans

    def patched(*a, **k):
        reviews, answers, window = real(*a, **k)
        for repo, rev in reviews:
            tag = "@" + str(rev.get("sha"))[:10]
            for f in (rev.get("findings") or []) + (rev.get("dropped") or []):
                if (repo, f.get("id")) in split:
                    f["id"], f["title"] = f["id"] + tag, (f.get("title") or "") + tag
        for key in split:
            answers.pop(key, None)
        answers.update(own)
        return reviews, answers, window
    S._load = patched
    try:
        return S.collect(root, include_self=True, since=since)
    finally:
        S._load = real


def multi_title(root, since=SINCE):
    reviews, _, _ = S._load(root, True, None, since)
    g, rows = S._Groups(), []
    for repo, rev in reviews:
        for f in (rev.get("findings") or []) + (rev.get("dropped") or []):
            if counted(f):
                ik, tk = ("id", repo, f["id"]), ("title", repo, S._norm(f.get("title")))
                g.union(ik, tk)
                rows.append((ik, (f.get("file"), S._norm(f.get("title")))))
    spans = collections.defaultdict(set)
    for ik, ft in rows:
        spans[g.find(ik)].add(ft)
    return len(spans), sum(1 for v in spans.values() if len(v) >= 2)


def group_answers(root, split):
    """For each split key: the answer the shipped union gives its group (the latest over the group's ids, as stats.collect picks it),
    and each round's own answer (answers.json beside that round's review.json), with whether the round kept the finding."""
    reviews, answers, _ = S._load(root, True, None, None)
    g = S._Groups()
    for repo, rev in reviews:
        for f in (rev.get("findings") or []) + (rev.get("dropped") or []):
            if counted(f):
                g.union(("id", repo, f["id"]), ("title", repo, S._norm(f.get("title"))))
    members = collections.defaultdict(set)
    for k in list(g.parent):
        if k[0] == "id":
            members[g.find(k)].add(k[2])
    for repo, fid in sorted(split):
        ids = members[g.find(("id", repo, fid))]
        got = [answers[(repo, i)] for i in ids if (repo, i) in answers]
        latest = max(got, key=lambda x: x.get("at") or "", default=None)
        print(f"  ANSWER {repo}:{fid} group ids {len(ids)}; the union's answer: {(latest or {}).get('disposition', 'none')}")
        for p in sorted(glob.glob(os.path.join(root, repo, "*", "review.json"))):
            rev = S.read_json(p) or {}
            if rev.get("status") != "done":
                continue
            own = (S.read_json(os.path.join(os.path.dirname(p), "answers.json"), {}) or {}).get(fid) or {}
            for b in ("findings", "dropped"):
                for f in rev.get(b) or []:
                    if f.get("id") == fid and counted(f):
                        print(f"    {str(rev.get('sha'))[:8]} {str(rev.get('finished'))[:10]} {'kept' if b == 'findings' else 'dropped'}"
                              f" own answer: {own.get('disposition', 'none')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("store", nargs="?", default="~/.crucible")
    ap.add_argument("--split", nargs="*", default=[], help="REPO:ID keys labelled 'different' by the hand read")
    a = ap.parse_args()
    print("args: " + " ".join(sys.argv[1:]))
    store = os.path.expanduser(a.store)
    revs = load(store)
    fl = flagged(revs)
    keys = sorted(fl)
    cnt = [k for k in keys if any(counted(f) for r in revs.values() if r.get("repo") == k[0]
                                  for f in (r.get("findings") or []) + (r.get("dropped") or []) if f.get("id") == k[1])]
    print(f"Q1: flagged keys {len(keys)}; with a row stats counts {len(cnt)}")
    for k in keys:
        srcs = collections.Counter(str(p[i][3].get("source")) + "/" + str((p[i][3].get("verification") or {}).get("method"))
                                   for p in fl[k] for i in (0, 1))
        print(f"  KEY {k[0]} {k[1]} counted={k in cnt} pairs={len(fl[k])} source/method={dict(srcs)}")
    for k in cnt:
        for x, y in fl[k]:
            if counted(x[3]) or counted(y[3]):
                print(f"  PAIR {k[0]} {k[1]} {x[3].get('file')} L{x[3].get('line')}->L{y[3].get('line')} {x[2]}->{y[2]} "
                      f"{str(x[1])[:8]}->{str(y[1])[:8]} jac={jaccard(x[3].get('problem'), y[3].get('problem')):.2f}\n"
                      f"    title: {red(x[3].get('title', ''))[:110]}\n    A: {red(x[3].get('problem'))[:260]}\n"
                      f"    B: {red(y[3].get('problem'))[:260]}")
    root = os.path.join(store, "reviews")
    split = set()
    for arg in a.split:
        repo, _, fid = arg.partition(":")
        rows = [(r.get("finished") or "", r.get("sha")) for r in revs.values() if r.get("repo") == repo
                for f in (r.get("findings") or []) + (r.get("dropped") or []) if f.get("id") == fid and counted(f)]
        if not (repo and fid and rows):
            sys.exit(f"--split {arg!r}: want REPO:ID naming a key with a counted row; it matches none")
        split.add((repo, fid))
        win = [x for x in rows if x[0] >= SINCE]
        print(f"  SPLIT {repo}:{fid} counted rows {len(rows)} in {len({s for _, s in rows})} rounds "
              f"(last {max(rows)[0][:10]}); since {SINCE}: rows {len(win)} in {len({s for _, s in win})} rounds")
    if split:
        group_answers(root, split)
    for since, what in ((SINCE, "the rule's window"), (None, "whole store, context only")):
        base = S.collect(root, include_self=True, since=since)["overall"]
        print(f"Q2 since {since or 'the first review'} ({what}), as shipped: " + ", ".join(f"{f} {base[f]}" for f in FIELDS))
        if split:
            alt = collect_split(root, split, since)["overall"]
            print(f"Q2 since {since or 'the first review'}, {len(split)} key(s) split per round: "
                  + ", ".join(f"{f} {alt[f]}" for f in FIELDS))
        n, m = multi_title(root, since)
        print(f"  context: unique findings {n}; holding >= 2 distinct (file, title) {m}")

if __name__ == "__main__":
    main()
