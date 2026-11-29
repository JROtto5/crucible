"""exprpath_own.py <checkout>... : the own-reviews row of eval/NOTES 2026-11-28 (EXPR_PATH bare dotted names), $0.
Reads every stored review under ~/.crucible/reviews (CRUCIBLE_REVIEWS to override) except crucible's own, kept findings
unique by (repo, id), first seen. A quoted span is "bare dotted" when it holds one of . ( [ : =, EXPR_PATH fullmatches
it, it has no / or :, and its last part isn't in EXT (a hand list, so the count is a heuristic). For every finding
quoting one, expr_sites runs on `git diff --unified=5 base..sha` (from whichever <checkout> holds the commit; a
superset of an incremental review's own diff) as shipped and with the EXPR_PATH exclusion off, and the sites gained
only with it off are printed with every span EXPR_PATH excludes (a gain can come from a real path
the exclusion is right to skip), for a hand read. "only" lists the findings whose every code span is bare dotted."""
import glob, json, os, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from crucible import diff as D, review as R  # noqa: E402 (after the sys.path line)
EXT = set("py js ts tsx jsx mjs cjs json jsonc md rs go c h cc cpp hpp java kt rb php cs sh yml yaml toml ini cfg txt "
          "html css scss vue svelte lua sql xml lock gradle swift m mm proto conf env glsl wgsl zig nim ex exs erl hs ml "
          "dart scala pl r jl".split())
SHIPPED = R.EXPR_PATH
ENV = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}       # a partial clone would otherwise fetch every missing commit


class Never:
    """EXPR_PATH with the exclusion off: no quoted span is read as a path."""
    def fullmatch(self, s):
        return None


def bare(s):
    s = s.strip()
    return bool(R.EXPR_CODE.search(s) and SHIPPED.fullmatch(s) and "/" not in s and ":" not in s
                and s.rsplit(".", 1)[-1] not in EXT)


def sites(f, text, others, rx):
    R.EXPR_PATH = rx
    try:
        return set(R.expr_sites(f, text, others, set()).get("expr_sites") or [])
    finally:
        R.EXPR_PATH = SHIPPED


roots, where = sys.argv[1:], {}


def checkout(sha):
    if sha not in where:
        where[sha] = next((r for r in roots if subprocess.run(["git", "-C", r, "cat-file", "-e", sha + "^{commit}"],
                                                              capture_output=True, env=ENV).returncode == 0), None)
    return where[sha]


seen = {}
for p in sorted(glob.glob(os.path.join(os.path.expanduser(os.environ.get("CRUCIBLE_REVIEWS", "~/.crucible/reviews")),
                                       "*", "*", "review.json"))):
    d = json.load(open(p))
    if "crucible" in (d.get("repo") or "").lower():
        continue
    for f in d.get("findings") or []:
        seen.setdefault((d.get("repo"), f.get("id")), (d, f))
n = only = only_checked = only_near = only_elsewhere = no_checkout = gaining = 0
for (repo, fid), (d, f) in seen.items():
    code = [s for s in R._quoted(f) if R.EXPR_CODE.search(s)]
    if not any(bare(s) for s in code):
        continue
    n += 1; only += all(bare(s) for s in code)
    co = checkout(d["sha"])
    if not co:
        no_checkout += 1; continue
    patch = subprocess.run(["git", "-C", co, "diff", "--unified=5", "--no-color", f"{d['base']}..{d['sha']}"],
                           capture_output=True, text=True, env=ENV).stdout
    text = R.added_text(D.parse(patch)); others = [x for x in d["findings"] if x is not f]
    if all(bare(s) for s in code):
        only_checked += 1
        ol = f.get("line") or 0
        only_near += any(s in t for s in code for n_, t in text.get(f.get("file"), ()) if abs(n_ - ol) <= R.EXPR_WIN)
        only_elsewhere += any(path != f.get("file") and any(s in t for s in code for _, t in lines)
                              for path, lines in text.items())
    gained = sites(f, text, others, Never()) - sites(f, text, others, SHIPPED)
    if gained:
        gaining += 1
        print(repo, fid, f.get("severity"), f"{f.get('file')}:{f.get('line')}", sorted(gained),
              "only" if all(bare(s) for s in code) else "also quotes other code",
              "excluded spans (bare dotted or a real path):", [s for s in code if SHIPPED.fullmatch(s.strip())])
print(f"unique kept findings {len(seen)}; quoting a bare dotted span {n} (every code span bare: {only}); "
      f"no checkout {no_checkout}; every-span-bare with a checkout {only_checked}, of which a span on an added line "
      f"within EXPR_WIN of the finding's own line {only_near}, on an added line in another file {only_elsewhere}; "
      f"gaining a site with the exclusion off {gaining}")
