"""id_collisions.py [store] : finding-id collisions across heads (eval/NOTES 2026-12-06, rule fixed before the count).

P1: every findings[]/dropped[] row of every review.json under the store, keyed (repo, id): keys whose rows span >= 2 heads, ids
repeated inside one review.json, and consecutive-round pairs flagged for a hand read (|dline| > 20 or problem-word Jaccard < 0.25).
P2: every answers.json entry with `carried_finding`, joined to the old round's finding and this round's; "id-only" when the ids
match and |dline| > 3, i.e. the text/line branch of review.carry_forward can't explain the carry. Read-only, $0."""
import glob, json, os, random, re, sys

WORD = re.compile(r"[a-z0-9_]+")


def words(s):
    return set(WORD.findall(str(s or "").lower()))


def jaccard(a, b):
    a, b = words(a), words(b)
    return len(a & b) / len(a | b) if a | b else 1.0


def dline(a, b):
    try:
        return abs(int(a.get("line") or 0) - int(b.get("line") or 0))
    except (TypeError, ValueError):
        return 0


def load(store):
    revs = {}
    for p in glob.glob(os.path.join(store, "reviews", "*", "*", "review.json")):
        try:
            with open(p) as fh:
                revs[os.path.dirname(p)] = json.load(fh)
        except (OSError, ValueError):
            continue
    return revs


def p1(revs, out):
    groups, inside = {}, 0
    for d, r in revs.items():
        ids = []
        for k in ("findings", "dropped"):
            for f in r.get(k) or []:
                if not f.get("id"):
                    continue
                ids.append(f["id"])
                groups.setdefault((r.get("repo"), f["id"]), []).append((r.get("finished") or "", r.get("sha"), k, f))
        inside += len(ids) - len(set(ids))
    multi = {key: rows for key, rows in groups.items() if len({s for _, s, _, _ in rows}) >= 2}
    pairs = []
    for key, rows in multi.items():
        rows.sort(key=lambda x: x[0])
        for a, b in zip(rows, rows[1:]):
            if a[1] != b[1]:
                pairs.append((key, a, b))
    flagged = [p for p in pairs if dline(p[1][3], p[2][3]) > 20 or jaccard(p[1][3].get("problem"), p[2][3].get("problem")) < 0.25]
    out(f"P1: {len(revs)} reviews, {sum(len(v) for v in groups.values())} rows, {len(groups)} keys; "
        f"{len(multi)} keys span >= 2 heads ({sum(len(v) for v in multi.values())} rows); ids repeated inside one review.json: {inside}")
    out(f"P1 pairs (consecutive rounds, different head): {len(pairs)}; flagged {len(flagged)}")
    sample = flagged if len(flagged) <= 40 else random.Random(0).sample(flagged, 40)
    for key, a, b in sorted(sample, key=lambda p: p[0]):
        out(f"  FLAG {key[0]} {key[1]} {a[3].get('file')} L{a[3].get('line')}->L{b[3].get('line')} "
            f"jac={jaccard(a[3].get('problem'), b[3].get('problem')):.2f} {a[2]}->{b[2]}\n"
            f"    title: {a[3].get('title', '')[:110]}\n    A: {str(a[3].get('problem'))[:220]}\n    B: {str(b[3].get('problem'))[:220]}")
    return multi


def p2(revs, out):
    by_repo_sha = {(r.get("repo"), (r.get("sha") or "")[:10]): r for r in revs.values()}
    n = idonly = 0
    rows = []
    for d, r in revs.items():
        try:
            with open(os.path.join(d, "answers.json")) as fh:
                ans = json.load(fh) or {}
        except (OSError, ValueError):
            continue
        cur = {f.get("id"): f for f in r.get("findings") or []}
        for fid, a in ans.items():
            if not isinstance(a, dict) or not a.get("carried_finding"):
                continue
            n += 1
            old_rev = by_repo_sha.get((r.get("repo"), str(a.get("carried_from") or "")[:10]))
            old = next((f for f in (old_rev or {}).get("findings") or [] if f.get("id") == a["carried_finding"]), None)
            new = cur.get(fid)
            if old is None or new is None:
                rows.append(("unjoined", r.get("repo"), fid, a, old, new))
                continue
            if a["carried_finding"] == fid and dline(old, new) > 3:
                idonly += 1
                rows.append(("id-only", r.get("repo"), fid, a, old, new))
    out(f"P2: carried answers {n}; id-only (same id, |dline| > 3) {idonly}; unjoined {sum(1 for x in rows if x[0] == 'unjoined')}")
    for kind, repo, fid, a, old, new in rows:
        if kind == "id-only":
            out(f"  ID-ONLY {repo} {fid} disp={a.get('disposition')} from={a.get('carried_from')} "
                f"{old.get('file')} L{old.get('line')}->L{new.get('line')}\n    old: {old.get('title', '')[:100]} | {str(old.get('problem'))[:200]}\n"
                f"    new: {new.get('title', '')[:100]} | {str(new.get('problem'))[:200]}")
        else:
            out(f"  UNJOINED {repo} {fid} from={a.get('carried_from')} carried={a.get('carried_finding')} old={old is not None} new={new is not None}")


def main(store):
    revs = load(store)
    p1(revs, print)
    p2(revs, print)


if __name__ == "__main__":
    main(os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/.crucible"))
