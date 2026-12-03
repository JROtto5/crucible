"""vanish_split.py [-v] [--shipped] : were the kept findings that vanish on a full re-review fixed by the commit between the
rounds, or lost? $0, store and git reads only. Rule and bar pre-registered in eval/NOTES (2026-12-02, "vanished on
a full re-review"), before this script existed.

Selection is crucible note 12-02 §7's: consecutive done reviews A, B of one branch (projects/*/branches.json order);
a finding A kept is *vanished* when B keeps nothing with its id or title, B's drops have neither, and no answers.json
of the branch through B answers its id. Only pairs where B is a full review (no incremental.from) are split here.

Per vanished finding:
  why  = base (B's merge-base differs from A's), incomplete (A's coverage incomplete or budget exhausted, so
         previous_review skips it), other (same base, A complete: --full, a knob or no-exec mismatch);
  code = untouched (the 5 lines line-2..line+2 of A's blob appear contiguous in B's blob, each line stripped),
         touched (file at B, window not found), gone (no file at B), unknown (no file/line, or a blob unreadable);
  absence = the title matches review.ABSENCE_RX (its fix lands elsewhere, so `code` says nothing about it).
Blobs come from a local clone that has the commit (CLONES below), else the GitHub contents API (gh), cached in
memory. Reviews: ~/.crucible (CRUCIBLE_HOME to override).
--shipped classifies with review.find_window, the rule CRUCIBLE_PRIOR_OPEN ships (the window must also appear once
and hold >= 2 non-blank lines): what the shipped gate would reopen, beside the registered count."""
import base64, glob, json, os, subprocess, sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from crucible.review import ABSENCE_RX, find_window  # noqa: E402

S = os.environ.get("CRUCIBLE_HOME", os.path.expanduser("~/.crucible"))
D = os.path.expanduser("~/dev")
CLONES = {"JROtto5__crucible": f"{D}/crucible", "JROtto5__upstream-card": f"{D}/upstream-card",
          "colyseus__schema": f"{D}/oss-grind/work/schema", "colyseus__colyseus": f"{D}/oss-grind/work/colyseus",
          "lutris__lutris": f"{D}/oss-grind/work/lutris", "flightlessmango__MangoHud": f"{D}/oss-grind/work/mangohud",
          "Open-Wine-Components__umu-launcher": f"{D}/oss-grind/work/umu", "mrdoob__three.js": f"{D}/oss-grind/work/three.js",
          "supabase__supabase-js": f"{D}/oss-grind/work/supabase-js",
          "Heroic-Games-Launcher__HeroicGamesLauncher": f"{D}/oss-grind/work/heroic",
          # the pathtracer branches are worktrees of one repo; its object store is pathtracer-aniso's
          "gkjohnson__three-gpu-pathtracer": f"{D}/oss-grind/work/next/pathtracer-aniso"}
WIN = 2


def load(p):
    try:
        with open(p) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def vanished(store=S):
    """[(project, A record, B record, finding)] for every finding that vanishes into a full review B."""
    out = []
    for bj in sorted(glob.glob(f"{store}/projects/*/branches.json")):
        proj = bj.split("/")[-2]
        for _br, shas in sorted((load(bj) or {}).items()):
            revs = []
            for sha in shas:
                d = f"{store}/reviews/{proj}/{sha}"
                r = load(f"{d}/review.json")
                if r and r.get("status") == "done":
                    revs.append((r, load(f"{d}/answers.json") or {}))
            for i in range(len(revs) - 1):
                (a, _), (b, _) = revs[i], revs[i + 1]
                if (b.get("incremental") or {}).get("from"):
                    continue
                answered = set().union(*(set(ans) for _, ans in revs[:i + 2]))
                kept, drop = b.get("findings") or [], b.get("dropped") or []
                seen = {f.get("id") for f in kept + drop} | {f.get("title") for f in kept + drop}
                for f in a.get("findings") or []:
                    if f.get("id") in seen or f.get("title") in seen or f.get("id") in answered:
                        continue
                    out.append((proj, a, b, f))
    return out


def why_full(a, b):
    if a.get("base") != b.get("base"):
        return "base"
    if not (a.get("coverage") or {}).get("complete") or a.get("budget_exhausted"):
        return "incomplete"
    return "other"


def classify(old, new, line, shipped=False):
    """old/new: the file's text at A and at B (new None: absent at B; old None: unreadable). line: 1-based.
    shipped: untouched only where review.find_window places the line (unique window, >= 2 non-blank lines)."""
    if old is None or not line:
        return "unknown"
    if new is None:
        return "gone"
    if shipped:
        return "untouched" if find_window(old, new, line) is not None else "touched"
    o = [s.strip() for s in old.split("\n")]
    lo, hi = max(0, line - 1 - WIN), min(len(o), line + WIN)
    win = o[lo:hi]
    if not win or not any(win):
        return "unknown"
    n = [s.strip() for s in new.split("\n")]
    k = len(win)
    return "untouched" if any(n[i:i + k] == win for i in range(len(n) - k + 1)) else "touched"


_cache = {}
MISSING = object()


def blob(proj, sha, path):
    """The file's text at sha, None when the commit has no such file, MISSING when the commit can't be read."""
    key = (proj, sha, path)
    if key in _cache:
        return _cache[key]
    val = MISSING
    clone = CLONES.get(proj)
    if clone and os.path.isdir(clone) and not subprocess.run(
            ["git", "-C", clone, "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode:
        r = subprocess.run(["git", "-C", clone, "show", f"{sha}:{path}"], capture_output=True)
        val = r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    else:
        slug = proj.replace("__", "/", 1)
        r = subprocess.run(["gh", "api", f"repos/{slug}/contents/{path}?ref={sha}", "--jq", ".content"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            val = base64.b64decode(r.stdout.strip() or "").decode("utf-8", "replace")
        elif "Not Found" in r.stderr or "404" in r.stderr:
            # a 404 is the file *or* the commit; tell them apart by the commit
            c = subprocess.run(["gh", "api", f"repos/{slug}/commits/{sha}", "--jq", ".sha"], capture_output=True)
            val = None if c.returncode == 0 else MISSING
    _cache[key] = val
    return val


def split(rows, read=blob, shipped=False):
    out = []
    for proj, a, b, f in rows:
        path, line = f.get("file"), f.get("line")
        code = "unknown"
        if path and line:                          # an untracked draft label reads as None at A: unknown
            old, new = read(proj, a["sha"], path), read(proj, b["sha"], path)
            if old is not MISSING and new is not MISSING:
                code = classify(old, new, line, shipped)
        out.append(dict(proj=proj, a=a["sha"][:8], b=b["sha"][:8], why=why_full(a, b), code=code,
                        absence=bool(ABSENCE_RX.search(f.get("title") or "")), sev=f.get("severity"),
                        file=path, line=line, title=f.get("title")))
    return out


def report(rows, verbose=False):
    up = lambda r: not r["proj"].startswith("JROtto5__")
    print(f"vanished into a full review: {len(rows)} ({sum(map(up, rows))} upstream)")
    print("  why B ran full:", dict(Counter(r["why"] for r in rows)))
    print("  absence titles:", sum(r["absence"] for r in rows))
    na = [r for r in rows if not r["absence"]]
    print("  non-absence, cited code at B:", dict(Counter(r["code"] for r in na)))
    for name, sel in (("all", na), ("upstream", [r for r in na if up(r)])):
        cls = [r for r in sel if r["code"] != "unknown"]
        u = [r for r in cls if r["code"] == "untouched"]
        share = f"{len(u)}/{len(cls)} = {len(u) / len(cls):.0%}" if cls else "n/a"
        print(f"  {name}: untouched {share} of classifiable; by why: {dict(Counter(r['why'] for r in u))}; "
              f"by sev: {dict(Counter(r['sev'] for r in u))}")
    projs = sorted({r["proj"] for r in na if up(r) and r["code"] == "untouched"})
    print(f"  upstream projects with an untouched vanish: {len(projs)}: {', '.join(projs)}")
    if verbose:
        for r in rows:
            path = (r["file"] or "").replace(os.path.expanduser("~"), "~")   # a draft label can be an absolute path
            print("   ", r["proj"], r["a"], r["b"], r["why"], r["code"], "ABS" if r["absence"] else "-", r["sev"],
                  f"{path}:{r['line']}", (r["title"] or "")[:90])


if __name__ == "__main__":
    report(split(vanished(), shipped="--shipped" in sys.argv), "-v" in sys.argv)
