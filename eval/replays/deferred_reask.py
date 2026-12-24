"""deferred_reask.py [--store DIR] : findings answered `deferred` that a later round of the same project raises again.

Our side of the peer reviewer's C3 (exchange 2026-12-23). Read-only, $0. Rule, fixed at the 15:00 ET check-in that first ran it:
over every done review.json under the store (reviews/<project>/<head>/), in order of the round's `started` stamp, take
each finding answered `deferred` in that round's answers.json. CR ids are per round (a re-raise gets a new id), so a
finding is keyed by project + file + title (title stripped and lower-cased). Each key is counted once, at its first
deferral. It is "re-raised" when any later round of the same project keeps a finding with the same key; every such
later finding is one re-ask, split by its answer there (deferred / fixed / refuted / declined / unanswered).
A copy is not a re-ask: an incremental round carries a finding (`carried_from` on the finding) and its earlier answer
(`carried_from` on the answer) forward without a reviewer raising it or a person answering it. Those go in their own
"carried" bucket, a key re-raised only by copies is not "re-raised", and only a fresh deferral seeds a key (self-review
of e23b5fa, CR-c5413ed0: 52 of the first 72 "deferred again" were copies). Rounds are ordered by `stats.when` (finished,
else started, in the reader's zone, dated by `_written` as stats does), not the raw text: the store mixes -05:00, +01:00 and naive stamps (CR-8c82d9f6).
Exact-title matching only, so a reworded re-raise is missed: both counts are lower bounds.
Prints rounds, deferred answers, keys, re-raised keys and re-asks deferred again, each with a Wilson 95% interval."""
import argparse, collections, glob, json, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from crucible.stats import QUOTE_N, _written, when  # noqa: E402


def rj(p, d=None):
    try:
        with open(p) as fh:
            return json.load(fh)
    except Exception:
        return d


def wilson(k, n, z=1.96):
    if not n:
        return (0.0, 0.0)
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, c - h), min(1.0, c + h))


def key(f):
    return (f.get("file"), (f.get("title") or "").strip().lower())


def copied(f, ans):
    return bool(f.get("carried_from") or ans.get("carried_from"))


def disp(f, ans):
    return "carried" if copied(f, ans) else ans.get("disposition", "unanswered")


def count(store):
    """{'rounds', 'deferred', 'carried_deferred', 'keys', 'reraised', 'reasks': Counter(answer or 'carried' -> n)}."""
    rounds = []
    for p in glob.glob(os.path.join(store, "*", "*", "review.json")):
        d = rj(p)
        if not isinstance(d, dict) or d.get("status") != "done":
            continue
        a = rj(os.path.join(os.path.dirname(p), "answers.json"), {}) or {}
        rounds.append((when(d, _written(p)) or "", p.split(os.sep)[-3], d.get("findings") or [], a))
    rounds.sort(key=lambda r: r[0])
    out = {"rounds": len(rounds), "deferred": 0, "carried_deferred": 0, "keys": 0, "reraised": 0,
           "reasks": collections.Counter()}
    seen = set()
    for st, proj, fs, a in rounds:
        for f in fs:
            ans = a.get(f.get("id")) or {}
            if ans.get("disposition") != "deferred":
                continue
            if copied(f, ans):
                out["carried_deferred"] += 1
                continue
            out["deferred"] += 1
            k = (proj,) + key(f)
            if k in seen:
                continue
            seen.add(k)
            hits = [disp(g, a2.get(g.get("id")) or {})
                    for s2, p2, fs2, a2 in rounds if p2 == proj and s2 > st
                    for g in fs2 if key(g) == k[1:]]
            out["reasks"].update(hits)
            if any(h != "carried" for h in hits):
                out["reraised"] += 1
    out["keys"] = len(seen)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--store", default=os.path.expanduser("~/.crucible/reviews"))
    c = count(ap.parse_args(argv).store)
    n, k = c["keys"], c["reraised"]
    m = sum(v for a, v in c["reasks"].items() if a != "carried"); dd = c["reasks"]["deferred"]
    print(f"rounds {c['rounds']}, fresh deferred answers {c['deferred']} (+{c['carried_deferred']} carried copies), "
          f"distinct project+file+title keys {n}")
    if n:
        lo, hi = wilson(k, n); print(f"re-raised later: {k}/{n} = {k/n:.1%} (Wilson 95% {lo:.1%}-{hi:.1%})")
    if m:
        lo, hi = wilson(dd, m)
        ci = f"Wilson 95% {lo:.1%}-{hi:.1%}" if m >= QUOTE_N else "too few to quote"
        print(f"fresh re-asks answered deferred again: {dd}/{m} = {dd/m:.1%} ({ci})")
    print("re-asks by answer (carried = copies, not re-asks):", dict(c["reasks"]))


if __name__ == "__main__":
    main()
