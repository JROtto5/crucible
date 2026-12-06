"""id_collisions.py [store] : finding-id collisions across heads (eval/NOTES 2026-12-06, rule fixed before the count).

P1: every findings[]/dropped[] row of every review.json under the store, keyed (repo, id): keys whose rows span >= 2 heads, ids
repeated inside one review.json, and consecutive-round pairs flagged for a hand read (|dline| > 20 or problem-word Jaccard < 0.25).
P2: every answers.json entry with `carried_finding`, joined to the old round's finding and this round's; "id-only" when the ids
match and |dline| > 3, i.e. the text/line branch of review.carry_forward can't explain the carry. Then the shipped rule
replayed on every same-id carry: the old line mapped through the real diff (a local clone, vanish_split.CLONES) must land
within 3 lines of the new one, or the file is untracked at the new head. Secret-shaped strings are redacted in what it
prints (stored findings quote test fixtures). Read-only, $0."""
import glob, json, os, random, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from crucible import diff as D  # noqa: E402
from publish_claims import CUE, R, text  # noqa: E402
from vanish_split import CLONES  # noqa: E402

# Per-PR worktrees/clones beside vanish_split.CLONES: the first that holds both commits of a carry is used.
W = os.path.expanduser("~/dev/oss-grind/work")
MORE = {"gkjohnson__three-mesh-bvh": f"{W}/next/bvh-*", "supabase__supavisor": f"{W}/next/supavisor*",
        "gitpython-developers__GitPython": f"{W}/next/gitpython*", "tox-dev__tox": f"{W}/next/tox*",
        "lutris__lutris": f"{W}/next/lutris-*"}
WORD = re.compile(r"[a-z0-9_]+")


def red(s):
    return D.SECRET_RX.sub("<redacted>", str(s))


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
    groups, inside, repeats = {}, [], 0
    for d, r in revs.items():
        ids = []
        for k in ("findings", "dropped"):
            for f in r.get(k) or []:
                if not f.get("id"):
                    continue
                ids.append((f["id"], k, f.get("title", "")))
                groups.setdefault((r.get("repo"), f["id"]), []).append((r.get("finished") or "", r.get("sha"), k, f))
        seen = {}
        for fid, k, title in ids:
            seen.setdefault(fid, []).append(k)
        for fid, ks in seen.items():
            if len(ks) > 1:
                repeats += len(ks) - 1
                inside.append(f"  REPEAT {r.get('repo')} {str(r.get('sha'))[:10]} {fid} {'+'.join(ks)} "
                              f"{red(next(t for i, _, t in ids if i == fid))[:70]}")
    multi = {key: rows for key, rows in groups.items() if len({s for _, s, _, _ in rows}) >= 2}
    pairs = []
    for key, rows in multi.items():
        rows.sort(key=lambda x: x[0])
        for a, b in zip(rows, rows[1:]):
            if a[1] != b[1]:
                pairs.append((key, a, b))
    flagged = [p for p in pairs if dline(p[1][3], p[2][3]) > 20 or jaccard(p[1][3].get("problem"), p[2][3].get("problem")) < 0.25]
    out(f"P1: {len(revs)} reviews, {sum(len(v) for v in groups.values())} rows, {len(groups)} keys; "
        f"{len(multi)} keys span >= 2 heads ({sum(len(v) for v in multi.values())} rows); ids repeated inside one review.json: {repeats}")
    for x in inside:
        out(x)
    out(f"P1 pairs (consecutive rounds, different head): {len(pairs)}; flagged {len(flagged)}")
    fkeys = {p[0] for p in flagged}
    cue = {key for key, rows in groups.items() if any(CUE.search(text(f)) for _, _, _, f in rows)}
    out(f"P1 flagged keys {len(fkeys)}; in publish_claims cue hits ({len(cue)} keys) {sorted(fkeys & cue)}; "
        f"in its R rows ({len(R)}) {sorted(fkeys & set(R))}")
    sample = flagged if len(flagged) <= 40 else random.Random(0).sample(flagged, 40)
    for key, a, b in sorted(sample, key=lambda p: p[0]):
        out(f"  FLAG {key[0]} {key[1]} {a[3].get('file')} L{a[3].get('line')}->L{b[3].get('line')} "
            f"jac={jaccard(a[3].get('problem'), b[3].get('problem')):.2f} {a[2]}->{b[2]}\n"
            f"    title: {red(a[3].get('title', ''))[:110]}\n    A: {red(a[3].get('problem'))[:220]}\n    B: {red(b[3].get('problem'))[:220]}")
    return multi


def p2(revs, out):
    by_repo_sha = {(r.get("repo"), (r.get("sha") or "")[:10]): r for r in revs.values()}
    n = idonly = 0
    rows, same_id = [], []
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
            if a["carried_finding"] == fid:
                same_id.append((r, a, old, new))
            if a["carried_finding"] == fid and dline(old, new) > 3:
                idonly += 1
                rows.append(("id-only", r.get("repo"), fid, a, old, new))
    out(f"P2: carried answers {n}; id-only (same id, |dline| > 3) {idonly}; unjoined {sum(1 for x in rows if x[0] == 'unjoined')}")
    for kind, repo, fid, a, old, new in rows:
        if kind == "id-only":
            out(f"  ID-ONLY {repo} {fid} disp={a.get('disposition')} from={a.get('carried_from')} "
                f"{old.get('file')} L{old.get('line')}->L{new.get('line')}\n    old: {red(old.get('title', ''))[:100]} | {red(old.get('problem'))[:200]}\n"
                f"    new: {red(new.get('title', ''))[:100]} | {red(new.get('problem'))[:200]}")
        else:
            out(f"  UNJOINED {repo} {fid} from={a.get('carried_from')} carried={a.get('carried_finding')} old={old is not None} new={new is not None}")
    replay(same_id, out)


def git(clone, *args):
    p = subprocess.run(["git", "-C", clone, *args], capture_output=True, text=True)
    return p.returncode, p.stdout


def replay(same_id, out):
    """The shipped rule on every same-id carry: kept when the mapped old line is within 3 of the new line, or the file is
    untracked at the new head; unmapped when there's no clone, a commit is missing, or the old line sits in a hunk."""
    kept = changed = unmapped = 0
    diffs = {}
    for r, a, old, new in same_id:
        sha, prev = r.get("sha"), str(a.get("carried_from") or "")
        cands = ([CLONES[r["repo"]]] if r.get("repo") in CLONES else []) + sorted(glob.glob(MORE.get(r.get("repo"), "") or "/nonexistent"))
        clone = next((c for c in cands if not git(c, "cat-file", "-e", f"{sha}^{{commit}}")[0]
                      and not git(c, "cat-file", "-e", f"{prev}^{{commit}}")[0]), None)
        if not clone:
            unmapped += 1
            out(f"  UNMAPPED {r.get('repo')} {new.get('id')} {prev[:10]}->{str(sha)[:10]} (no clone holds both commits)")
            continue
        if git(clone, "cat-file", "-e", f"{sha}:{new.get('file')}")[0]:
            kept += 1
            continue
        if (clone, prev, sha) not in diffs:
            diffs[(clone, prev, sha)] = D.hunks_old_new(git(clone, "diff", "-U0", "--no-color", f"{prev}..{sha}")[1])
        moved = D.map_line(diffs[(clone, prev, sha)].get(old.get("file"), []), int(old.get("line") or 0))
        if moved is None:
            unmapped += 1
        elif abs(moved - int(new.get("line") or 0)) <= 3:
            kept += 1
        else:
            changed += 1
            out(f"  CHANGED {r.get('repo')} {new.get('id')} {prev[:10]}->{str(sha)[:10]} {old.get('file')} "
                f"L{old.get('line')} maps to {moved}, new L{new.get('line')}")
    out(f"P2 replay of the shipped rule on {len(same_id)} same-id carries: kept {kept}, changed {changed}, unmapped {unmapped}")


def main(store):
    revs = load(store)
    p1(revs, print)
    p2(revs, print)


if __name__ == "__main__":
    main(os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/.crucible"))
