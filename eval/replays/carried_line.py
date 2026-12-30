"""carried_line.py [--store DIR] [--reverified] [--misses] : does a carried finding still point at the same code line?

COMMITMENTS:1120 (eval/NOTES 12-25/12-26). Read-only, $0, no fetch. An incremental round copies a finding forward
(`carried_from` = the earlier round's head) and maps its line with split_prev's offset. For each such finding in a
done review.json under the store (reviews/<project>/<head>/), find a local full clone (not partial) of the project
that holds both heads, take the finding's line in the earlier round (same CR id, else same file + title), and compare
the normalised text (whitespace collapsed) of that line at the earlier head with the text at the mapped line at the
new head: a hit at ±0 is the mapped line itself, a hit at ±3 is any line within 3 of it.
"Carried" means carried by THIS round: `carried_from` equals the round's `incremental.from` (routing.carried_here).
A finding carried once and re-verified in a later round keeps that older tag; it is counted as `stale_tag` and not
scored (all 7 misses of the 12-25 first cut were such). `--reverified` scores those re-verified findings instead
(`reverified_from` equals this round's `incremental.from`), against the same earlier round.
Excluded before scoring, each counted by name: no resolvable clone (not measurable), no unique earlier round or no
matching earlier finding, a file or line missing at either head, and a blank earlier line (nothing to match).
A miss at ±3 is labelled `moved` (the text is elsewhere in the new file), `edited` (it is nowhere), or `dup` (the text
occurs more than once in the earlier file, so a match would be ambiguous). The earlier round's directory is found by
prefix, so a short head resolves when exactly one stored head starts with it. Wilson 95% only from stats.QUOTE_N.
`--after-sha SHA` splits the score by the crucible build that ran each round (review.json `crucible_sha`): `after` =
the stamp descends from SHA (git merge-base --is-ancestor in --repo), `before` = it doesn't, `unstamped` = no stamp or
a stamp the repo can't resolve. Each side is printed as its own k/n (COMMITMENTS:1153, the 82c0b7a re-measure)."""
import argparse, collections, glob, json, os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from crucible.stats import QUOTE_N, wilson  # noqa: E402

ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0")


def rj(p, d=None):
    try:
        with open(p) as fh:
            return json.load(fh)
    except Exception:
        return d


def norm(x):
    return " ".join(x.split())


def carried(root, kind="carried", keep=None):
    """(project, finding, new head, earlier head) for every finding of `kind` in a done incremental round:
    "carried" = carried_from is this round's incremental.from, "reverified" = reverified_from is, "stale_tag" = a
    carried_from that isn't (an older round's tag on a finding re-verified since)."""
    out = []
    for p in sorted(glob.glob(os.path.join(root, "*", "*", "review.json"))):
        d = rj(p) or {}
        frm = (d.get("incremental") or {}).get("from") or ""
        if d.get("status") != "done" or not frm or (keep and not keep(d.get("crucible_sha"))):
            continue
        proj = p.split(os.sep)[-3]
        for f in d.get("findings") or []:
            here = {"carried": f.get("carried_from") == frm[:10], "reverified": f.get("reverified_from") == frm[:10],
                    "stale_tag": bool(f.get("carried_from")) and f.get("carried_from") != frm[:10]}
            if here[kind]:
                out.append((proj, f, d.get("sha") or p.split(os.sep)[-2], frm))
    return out


def has(clone, sha):
    return subprocess.run(["git", "-C", clone, "cat-file", "-e", sha + "^{commit}"], capture_output=True, env=ENV).returncode == 0


def lines(clone, sha, path):
    r = subprocess.run(["git", "-C", clone, "show", f"{sha}:{path}"], capture_output=True, env=ENV)
    return r.stdout.decode("utf8", "replace").splitlines() if r.returncode == 0 else None


def prior(root, proj, old, f):
    """The finding in the earlier round: same id, else same file + title. None when the round isn't unique."""
    ds = glob.glob(os.path.join(root, proj, glob.escape(old) + "*", "review.json"))
    if len(ds) != 1:
        return None
    fs = (rj(ds[0]) or {}).get("findings") or []
    return next((g for g in fs if g.get("id") == f.get("id")), None) or \
        next((g for g in fs if g.get("file") == f.get("file") and g.get("title") == f.get("title")), None)


def descends(repo, base):
    """sha -> True (descends from base), False (doesn't), None (no stamp, or git can't tell)."""
    memo = {}
    def f(sha):
        if not sha:
            return None
        if sha not in memo:
            r = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", base, sha], capture_output=True, env=ENV)
            memo[sha] = {0: True, 1: False}.get(r.returncode)
        return memo[sha]
    return f


def measure(root, clones, kind="carried", keep=None):
    """clones: project name (the part after `owner__`) -> candidate clone dirs. Returns (counts, per project, misses)."""
    res, per, misses = collections.Counter(), collections.defaultdict(collections.Counter), []
    res["stale_tag"] = len(carried(root, "stale_tag", keep))
    for proj, f, new, old in carried(root, kind, keep):
        res[kind] += 1
        name = proj.split("__", 1)[-1]
        c = next((c for c in clones.get(name, []) if has(c, old) and has(c, new)), None)
        if not c:
            res["not_measurable"] += 1
            continue
        res["measurable"] += 1
        pf = prior(root, proj, old, f)
        if not pf:
            res["no_prior_finding"] += 1
            continue
        ol, nl = pf.get("line"), f.get("line")
        A, B = lines(c, old, f.get("file") or ""), lines(c, new, f.get("file") or "")
        if not ol or not nl or A is None or B is None or ol > len(A):
            res["file_or_line_missing"] += 1
            continue
        t = norm(A[ol - 1])
        if not t:
            res["blank_old_line"] += 1
            continue
        k0 = nl <= len(B) and norm(B[nl - 1]) == t
        k3 = any(norm(B[i]) == t for i in range(max(0, nl - 4), min(len(B), nl + 3)))
        if not k3:
            occ = [i + 1 for i, x in enumerate(B) if norm(x) == t]
            cause = "dup" if sum(norm(x) == t for x in A) > 1 else ("moved" if occ else "edited")
            misses.append({"project": proj, "head": new, "id": f.get("id"), "file": f.get("file"), "line": nl, "old_line": ol,
                           "found_at": occ[:4], "cause": cause})
        res["scored"] += 1; res["hit0"] += k0; res["hit3"] += k3
        per[proj]["n"] += 1; per[proj]["hit0"] += k0; per[proj]["hit3"] += k3
    return res, per, misses


def partial(g):
    return bool(glob.glob(os.path.join(g, "objects", "pack", "*.promisor"))) or bool(subprocess.run(
        ["git", "-C", os.path.dirname(g), "config", "--get", "extensions.partialClone"], capture_output=True).stdout.strip())


def find_clones(names, bases):
    """Full local clones whose directory name contains a project name (case-insensitive); partial clones skipped.
    node_modules and any `*-work` directory (other teams' working trees on a shared host) are pruned, never entered."""
    out = collections.defaultdict(list)
    for base in bases:
        r = subprocess.run(["find", base, "-maxdepth", "5", "(", "-name", "node_modules", "-o", "-name", "*-work", ")",
                            "-prune", "-o", "-name", ".git", "-print"], capture_output=True, text=True)
        for g in r.stdout.split():
            b = os.path.basename(os.path.dirname(g)).lower()
            for n in names:
                if n.lower() in b and not partial(g):
                    out[n].append(os.path.dirname(g))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--store", default=os.path.expanduser("~/.crucible/reviews"))
    ap.add_argument("--search", nargs="*", default=[os.path.expanduser("~"), "/mnt"], help="where to look for clones")
    ap.add_argument("--reverified", action="store_true", help="score findings re-verified this round, not carried")
    ap.add_argument("--misses", action="store_true", help="print each ±3 miss")
    ap.add_argument("--after-sha", help="split by whether each round's crucible_sha descends from this commit")
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    help="crucible checkout used to resolve --after-sha (default: this one)")
    a = ap.parse_args(argv)
    kind = "reverified" if a.reverified else "carried"
    names = {p.split("__", 1)[-1] for p, _, _, _ in carried(a.store, kind)}
    clones = find_clones(names, [b for b in a.search if os.path.isdir(b)])
    if not a.after_sha:
        return report(*measure(a.store, clones, kind), a.misses)
    d = descends(a.repo, a.after_sha)
    for side, label in ((False, "before"), (True, "after"), (None, "unstamped")):
        print(f"== {label} {a.after_sha}")
        report(*measure(a.store, clones, kind, lambda s, side=side: d(s) is side), a.misses)


def report(res, per, misses, show_misses):
    print(dict(res))
    n = res["scored"]
    for k in ("hit0", "hit3") if n else ():
        lo, hi = wilson(res[k], n)
        print(f"{k} {res[k]}/{n} " + (f"Wilson95 {100 * lo:.1f}-{100 * hi:.1f}%" if n >= QUOTE_N else "too few to quote"))
    for p in sorted(per):
        print(p, dict(per[p]))
    for m in misses if show_misses else []:
        print("MISS", m["project"], m["head"][:10], f"{m['file']}:{m['line']}", "old", m["old_line"],
              "found_at", m["found_at"], m["cause"])


if __name__ == "__main__":
    main()
