"""absence_fixed_reraise.py [--days N] [--until ISO] [--similar] [--all] [--store DIR] : fixed findings (absence by default, --all for every kind) that come back next round.

Rule (exchange 2026-12-21, fixed before this script was committed): over review.json files done within N days (mtime, default
30), in round order from projects/<p>/branches.json, take every kept model finding (`source == "review"`) for which
review.absence_anchor() is not None. Of those answered `fixed` in that round's answers.json, count how many come back in the
NEXT done round of the same branch. A fix is counted once: an answer carried forward from an earlier round
(`carried_from`, review.carry_forward) is not a new fix. A next-round finding the reviewer carried forward unchanged (finding
or answer has `carried_from` naming the fixed round) is reported apart as `carried`, not as a re-raise:
- default: the same finding id is kept there (a lower bound; the ids are content hashes, so a reworded re-raise is missed);
- --similar: also a kept finding in the same file whose title shares >= SIMILAR of its words (Jaccard). This is a
  reconstruction of the 11-18 count's "similar title in the same file" rule; that script was never saved, so the
  threshold is ours, not the original's.
--all: every kept model finding, not only absence findings (like-for-like with the peer reviewer's all-findings 12-21 13:00Z count).
--until ISO: end the window there instead of now (the peer reviewer 12-22 ask: 30 days to 2026-12-22 00:00Z). A round done after it
is invisible, as a fixed round and as a next round, so the rounds are the store's as of then. A round is dated by its own
`finished` stamp (stats.when, which reads a legacy naive stamp with stats._written), not review.json's mtime: `crucible
answer` rewrites review.json when an answer flips the verdict, hours after the round finished (self-review CR-6ce7e1c9).
An undated round falls back to its mtime. answers.json is read as it is now, so an answer given after the window counts.
Prints kept / fixed / back (re-raised, carried apart), a Wilson 95% interval on back/fixed, and each re-raise with its next-round answer. Read-only, $0."""
import argparse, datetime, json, math, os, re, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from crucible.review import absence_anchor  # noqa: E402
from crucible.stats import _written, when  # noqa: E402

SIMILAR = 0.5
WORD = re.compile(r"[a-z0-9_]+")


def rj(p, d=None):
    try:
        with open(p) as fh:
            return json.load(fh)
    except Exception:
        return d


def words(s):
    return set(WORD.findall(str(s or "").lower()))


def jaccard(a, b):
    a, b = words(a), words(b)
    return len(a & b) / len(a | b) if a | b else 1.0


def wilson(k, n, z=1.96):
    if not n:
        return (0.0, 0.0)
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, c - h), min(1.0, c + h))


def done_at(path, rev):
    """Epoch when the round finished: its `finished` (else `started`) stamp, read as stats.when reads it; the mtime
    when it has neither."""
    t = when(rev, _written(path))
    try:
        return datetime.datetime.fromisoformat(t).timestamp()    # naive local, as stats.when returns it
    except (TypeError, ValueError):
        return os.path.getmtime(path)


def match(f, kept_next, similar):
    """The next round's finding that re-raises f, or None. Same id first; with `similar`, same file and a close title."""
    for g in kept_next:
        if g.get("id") == f.get("id"):
            return g, "id"
    if similar:
        for g in kept_next:
            if g.get("file") == f.get("file") and jaccard(g.get("title"), f.get("title")) >= SIMILAR:
                return g, "title"
    return None


def count(store, projects, days=30, similar=False, now=None, all_findings=False, until=None):
    end = until if until is not None else (now or time.time())
    cutoff = end - days * 86400

    def visible(path, rev):
        return until is None or done_at(path, rev) <= until
    kept = fixed = 0
    backs = []
    for proj in sorted(os.listdir(store)) if os.path.isdir(store) else []:
        branches = rj(os.path.join(projects, proj, "branches.json"), {}) or {}
        for _branch, shas in sorted(branches.items()):
            for i, s in enumerate(shas):
                path = os.path.join(store, proj, s, "review.json")
                rv = rj(path)
                if not rv or rv.get("status") != "done" or os.path.getmtime(path) < cutoff or not visible(path, rv):
                    continue
                ans = rj(os.path.join(store, proj, s, "answers.json"), {}) or {}
                nxt = None
                for s2 in shas[i + 1:]:
                    p2 = os.path.join(store, proj, s2, "review.json")
                    r2 = rj(p2)
                    if r2 and r2.get("status") == "done" and visible(p2, r2):
                        nxt = (s2, r2)
                        break
                for f in rv.get("findings") or []:
                    if f.get("source") != "review" or (not all_findings and absence_anchor(f) is None):
                        continue
                    kept += 1
                    a = ans.get(f.get("id")) or {}
                    if a.get("disposition") != "fixed" or a.get("carried_from"):
                        continue
                    fixed += 1
                    if not nxt:
                        continue
                    s2, r2 = nxt
                    hit = match(f, [g for g in r2.get("findings") or [] if g.get("source") == "review"], similar)
                    if hit:
                        g, how = hit
                        a2 = rj(os.path.join(store, proj, s2, "answers.json"), {}) or {}
                        a2g = a2.get(g.get("id")) or {}
                        # carried from THIS round only: a finding re-verified after an earlier carry keeps that older
                        # `carried_from` (routing.carried_here), and is a real re-raise
                        if s[:10] in (g.get("carried_from"), a2g.get("carried_from")):
                            how = "carried"
                        backs.append((proj, s[:7], s2[:7], f.get("id"), how, a2g.get("disposition")))
    return kept, fixed, backs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--similar", action="store_true")
    ap.add_argument("--all", action="store_true", help="every kept model finding, not only absence findings")
    ap.add_argument("--until", help="end the window at this ISO time (e.g. 2026-12-22T00:00Z) instead of now")
    ap.add_argument("--store", default=os.path.expanduser("~/.crucible"))
    a = ap.parse_args(argv)
    until = None
    if a.until:
        try:
            dt = datetime.datetime.fromisoformat(a.until.replace("Z", "+00:00"))
        except ValueError:
            ap.error(f"--until {a.until!r} is not an ISO time (e.g. 2026-12-22T00:00Z)")
        if dt.tzinfo is None:
            ap.error("--until needs a zone (Z or +hh:mm)")
        until = dt.timestamp()
    kept, fixed, backs = count(os.path.join(a.store, "reviews"), os.path.join(a.store, "projects"), a.days, a.similar,
                                all_findings=a.all, until=until)
    carried = [b for b in backs if b[4] == "carried"]
    backs = [b for b in backs if b[4] != "carried"]
    lo, hi = wilson(len(backs), fixed)
    print(f"rule: {'id or same-file title Jaccard >= %.2f' % SIMILAR if a.similar else 'same id'}; window {a.days} d;"
          f" findings: {'all' if a.all else 'absence only'}" + (f"; ending {a.until}" if a.until else ""))
    print(f"kept {kept}  answered fixed {fixed}  back next round {len(backs)}"
          f" ({100 * len(backs) / fixed if fixed else 0:.1f}%, Wilson 95% {100 * lo:.1f}-{100 * hi:.1f}%, n={fixed});"
          f" carried forward unchanged (not counted) {len(carried)}")
    for b in backs + carried:
        print("  ", *b)


if __name__ == "__main__":
    main()
