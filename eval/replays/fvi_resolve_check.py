"""fvi_resolve_check.py [--preflight JSON] [--all] ROOT [ROOT ...] : do the fvi heads still resolve locally?

COMMITMENTS:1141/1144 (eval/NOTES 12-26 fvi go/no-go). Read-only, $0, no fetch, no model calls. Re-runs the
resolvability half of eval/replays/data/fvi_1223_preflight.json before launch: for every head the preflight counts as
run (the 20 minus its `unresolved` list, i.e. the 12; `--all` checks all 20), both the head SHA and its stored base
must be a commit in some local git repo found at a ROOT (a ROOT that is itself a repo, or any repo directly under
it). ROOTs are arguments so the same check runs on ax1 (~/dev, ~/dev/upstream-card) and the build host (~/dragon/work).
Prints one line per head (the repo holding each SHA, or MISSING; `split` when no one repo holds both) and exits 1 if
any SHA is missing or any head is split, else 0. A split head fails: both objects are local, but a run checks out one
tree, so one repo must hold head and base (self-review of 161c8f7, CR-9d38dd33)."""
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
    """[(id, head repo or None, base repo or None)] for the heads to run, in preflight order. A repo holding both
    SHAs is preferred (a run needs one tree with head and base); else the first repo holding each."""
    skip = set() if all_heads else set(pre.get("unresolved", []))
    rs, out = repos(roots), []
    for h in pre["heads"]:
        if h["id"] in skip:
            continue
        hs, bs = [r for r in rs if has(r, h["id"].split("@", 1)[1])], [r for r in rs if has(r, h["base"])]
        both = next((r for r in hs if r in bs), None)
        out.append((h["id"], both or (hs or [None])[0], both or (bs or [None])[0]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--preflight", default=DEFAULT)
    ap.add_argument("--all", action="store_true", help="check all heads, not only those the preflight counts as run")
    a = ap.parse_args(argv)
    with open(a.preflight) as fh:
        res = check(json.load(fh), a.roots, a.all)
    miss = split = 0
    for hid, h, b in res:
        miss += (h is None) + (b is None)
        sp = h is not None and b is not None and h != b
        split += sp
        print(f"{hid}  head {h or 'MISSING'}  base {b or 'MISSING'}" + ("  split" if sp else ""))
    print(f"{len(res)} heads, {sum(h is not None and b is not None for _, h, b in res)} resolve "
          f"({split} split across repos), {miss} SHAs missing")
    return 1 if miss or split else 0


if __name__ == "__main__":
    sys.exit(main())
