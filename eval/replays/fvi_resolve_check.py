"""fvi_resolve_check.py [--preflight JSON] [--all] ROOT [ROOT ...] : do the fvi heads still resolve locally?

COMMITMENTS:1141/1144 (eval/NOTES 12-26 fvi go/no-go). Read-only, $0, no fetch, no model calls. Re-runs the
resolvability half of eval/replays/data/fvi_1223_preflight.json before launch: for every head the preflight counts as
run (the 20 minus its `unresolved` list, i.e. the 12; `--all` checks all 20), both the head SHA and its stored base
must be a commit in some local git repo found at a ROOT (a ROOT that is itself a repo, or any repo directly under
it). ROOTs are arguments so the same check runs on ax1 (~/dev, ~/dev/upstream-card) and the build host (~/dragon/work).
Prints one line per head (the repo holding each SHA, or MISSING) and exits 1 if any SHA is missing, else 0."""
import argparse, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT = os.path.join(HERE, "data", "fvi_1223_preflight.json")
ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")


def repos(roots):
    """Git repos at the ROOTs: the root itself if it is one, else each direct child that is one; sorted, deduped."""
    out = []
    for r in roots:
        r = os.path.expanduser(r)
        cands = [r] if os.path.exists(os.path.join(r, ".git")) else \
            [os.path.join(r, c) for c in sorted(os.listdir(r))] if os.path.isdir(r) else []
        out += [c for c in cands if os.path.exists(os.path.join(c, ".git")) and c not in out]
    return out


def has(repo, sha):
    """True when `sha` is a commit object in `repo`. GIT_NO_LAZY_FETCH stops a partial clone fetching it."""
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"], env=ENV,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def check(pre, roots, all_heads=False):
    """[(id, head repo or None, base repo or None)] for the heads to run, in preflight order."""
    skip = set() if all_heads else set(pre.get("unresolved", []))
    rs = repos(roots)
    find = lambda sha: next((r for r in rs if has(r, sha)), None)
    return [(h["id"], find(h["id"].split("@", 1)[1]), find(h["base"])) for h in pre["heads"] if h["id"] not in skip]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--preflight", default=DEFAULT)
    ap.add_argument("--all", action="store_true", help="check all heads, not only those the preflight counts as run")
    a = ap.parse_args(argv)
    with open(a.preflight) as fh:
        res = check(json.load(fh), a.roots, a.all)
    miss = 0
    for hid, h, b in res:
        miss += (h is None) + (b is None)
        print(f"{hid}  head {h or 'MISSING'}  base {b or 'MISSING'}")
    print(f"{len(res)} heads, {sum(h is not None and b is not None for _, h, b in res)} resolve, {miss} SHAs missing")
    return 1 if miss else 0


if __name__ == "__main__":
    sys.exit(main())
