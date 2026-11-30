"""slice_train.py [<run>] [--cap N] [--gate-only] : $0 replay of lever 1, a forward slice of calls on changed lines, on TRAIN (eval/NOTES
2026-11-30 "lever 1 ... pre-registered"). No review-path change and no model call. TRAIN only: refuses any key of the
sealed held-out 50 or FINAL 84.

Per PR, at the PR head: every `name(` on an added line (comments, keywords, names of <= 2 chars and names the PR itself
defines skipped), in diff order; for each, up to 3 definitions (the def line + 29 after) and up to 3 peer call sites
in other files (15 lines before through 2 after), same directory first, then path order; depth 1; 600 attached
lines per PR at most. A flaw is reached when one line of its pre-registered locus is attached. Prints the gate (the 6
never-credited flaws), reach on the 7 flaws that come and go (golden span as locus), and slice size per PR.
--cap N replaces the 600-line cap (0 = none) and --gate-only slices only the 6 gate PRs: the uncapped side check of
eval/NOTES 2026-11-30 is `--cap 0 --gate-only`. A gate PR the run lacks prints `absent`, not `-`.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); .try-agent-<run> must hold repos/ and pr/<key>/diff.patch."""
import json, os, re, shutil, statistics, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from crucible import diff as D  # noqa: E402 (after the sys.path line)

DEF_LINES, PEER_BEFORE, PEER_AFTER, MAX_DEFS, MAX_PEERS, CAP = 30, 15, 2, 3, 3, 600
KEYWORDS = set("""if for while switch return catch function typeof sizeof elif and or not in with assert super this
foreach using lock fixed nameof when match await yield new throw def func fn else do try case let var const void
delete of instanceof defer go select struct class interface enum sealed lambda print echo require import from
export default static public private protected internal override virtual abstract async readonly final""".split())
CALL = re.compile(r"(?<![\w$])(?:new\s+)?([A-Za-z_$][\w$]*)\s*(?:<[^<>()]*>)?\s*\(")
DEF_RX = [
    re.compile(r"\b(?:def|function|func|fn)\s*\*?\s+(?:\([^)]*\)\s*)?(?P<n>[A-Za-z_$][\w$]*)\s*[(<]"),
    re.compile(r"(?<![\w$.])(?P<n>[A-Za-z_$][\w$]*)\s*[:=]\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=;]+)?=>"
               r"|[A-Za-z_$][\w$]*\s*=>)"),
    re.compile(r"^\s*(?P<first>[\w$<>\[\],.?]+)\s+(?:[\w$<>\[\],.?]+\s+)*(?P<n>[A-Za-z_$][\w$]*)\s*(?:<[^>()]*>)?\s*\([^;]*$"),
    re.compile(r"^\s*(?:async\s+)?(?P<n>[A-Za-z_$][\w$]*)\s*(?:<[^>()]*>)?\s*\([^;]*\)\s*(?::\s*[^;{]+)?\{\s*$"),
]
STMT = {"return", "new", "await", "throw", "else", "if", "case", "yield", "var", "let", "const", "typeof", "delete",
        "go", "defer", "echo", "print", "assert", "raise", "not", "and", "or", "in", "is", "using", "lock", "while",
        "for", "foreach", "switch", "catch", "when", "elif", "with", "from", "import"}
SKIP_DIR = re.compile(r"(^|/)(node_modules|vendor|third_party|dist|build|\.git)/")
COMMENT = ("//", "#", "*", "/*", "<!--", "--")

# The pre-registered loci (eval/NOTES b366890): (pr_key, flaw, path test, line test). None = unreachable by construction.
GATE = [
    ("dotnet_android_11084-ac02d09a", "dotnet #0",
     lambda p: p == "src/Xamarin.Android.Build.Tasks/Linker/MonoDroid.Tuner/FixLegacyResourceDesignerStep.cs",
     lambda n, t: 87 <= n <= 90),
    ("obot-platform_obot_6351-343e5688", "obot #0 (tuned)", lambda p: p == "pkg/api/handlers/modelprovider.go",
     lambda n, t: 294 <= n <= 302),
    ("NestDevLab_nestjs-yalc_123-3ce6ba57", "nestjs #0",
     lambda p: p == "examples/omnikernel-module/src/base/omni-base.entity.ts", lambda n, t: 7 <= n <= 8),
    ("ComposioHQ_agent-orchestrator_1277-76652c7c", "AO [4,17]", None, None),
    ("Nixbug_entebus-web-executive_120-630b29d5", "entebus #32",
     lambda p: p.startswith("src/routes/company/dashboard/"), lambda n, t: True),
    ("Gibbs-Morris_mississippi_471-fdc4ff8d", "mississippi #20",
     lambda p: not re.match(r"src/Inlet\.[^/]*Generators/", p), lambda n, t: "ManualOnly" in t),
]
FLAKY = [("cjolivier01_hm-cupano_14-03aa0246", [0]), ("dotnet_android_11084-ac02d09a", [2]),
         ("swarmbase_swarmbase_161-46963834", [43]), ("CommunityToolkit_Maui_3181-1e8d2e2f", [3]),
         ("Gibbs-Morris_mississippi_471-fdc4ff8d", [16, 19]), ("dougborg_katana-openapi-client_309-dfc5d17b", [21, 22, 26, 31]),
         ("edercnj_ia-dev-environment_198-76a99258", [28])]


def defined_name(line):
    """The name a line defines, by the language-agnostic set, or None."""
    for i, rx in enumerate(DEF_RX):
        m = rx.search(line)
        if not m:
            continue
        if i == 2 and (m.group("first") in STMT or "=" in line[:m.start("n")]):
            continue
        if i == 3 and m.group("n") in KEYWORDS:
            continue
        return m.group("n")
    return None


def calls(files):
    """Callee names on added lines, unique, in diff order, with the file each was first seen in."""
    out, own = {}, set()
    for f in files:
        for h in f["hunks"]:
            for kind, text, _, _ in h["lines"]:
                if kind != "+":
                    continue
                s = text.strip()
                if s.startswith(COMMENT):
                    continue
                d = defined_name(text)
                if d:
                    own.add(d)
                for m in CALL.finditer(text):
                    n = m.group(1)
                    if len(n) > 2 and n not in KEYWORDS and n != d:
                        out.setdefault(n, f["path"])
    return {n: p for n, p in out.items() if n not in own}


def index(root, names, added):
    """One pass over tracked text files: {name: ([(path, line_no)] defs, [(path, line_no)] calls)}, plus the lines."""
    ls = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True).stdout.decode(
        errors="replace").split("\0")
    idx, text = {n: ([], []) for n in names}, {}
    for p in ls:
        full = os.path.join(root, p)
        if not p or SKIP_DIR.search(p) or ".min." in p or not os.path.isfile(full) or os.path.getsize(full) > 1 << 20:
            continue
        raw = open(full, "rb").read()
        if b"\0" in raw:
            continue
        lines = raw.decode(errors="replace").split("\n")
        hit = False
        for no, ln in enumerate(lines, 1):
            if "(" not in ln:
                continue
            d = defined_name(ln)
            if d in idx:
                idx[d][0].append((p, no)); hit = True
            elif (p, no) not in added:
                for m in CALL.finditer(ln):
                    if m.group(1) in idx:
                        idx[m.group(1)][1].append((p, no)); hit = True
        if hit:
            text[p] = lines
    return idx, text


def rank(sites, near, distinct=False):
    """Same directory as `near` first, then path order; distinct files only when asked."""
    d = os.path.dirname(near)
    out, seen = [], set()
    for p, no in sorted(sites, key=lambda s: (os.path.dirname(s[0]) != d, s[0], s[1])):
        if distinct and p in seen:
            continue
        seen.add(p); out.append((p, no))
    return out


def slice_pr(root, files, cap=None):
    """{(path, line_no): text} attached for one PR, capped at `cap` lines (default CAP; 0 = no cap)."""
    cap = CAP if cap is None else cap
    added = {(f["path"], n) for f in files for h in f["hunks"] for k, _, _, n in h["lines"] if k == "+"}
    names = calls(files)
    idx, text = index(root, names, added)
    got = {}
    for name, near in names.items():
        defs, peers = idx[name]
        spans = [(p, no, no + DEF_LINES - 1) for p, no in rank(defs, near)[:MAX_DEFS]]
        spans += [(p, no - PEER_BEFORE, no + PEER_AFTER) for p, no in rank(peers, near, distinct=True)[:MAX_PEERS]]
        for p, a, b in spans:
            for no in range(max(1, a), min(b, len(text[p])) + 1):
                if cap and len(got) >= cap:
                    return got
                got.setdefault((p, no), text[p][no - 1])
    return got


def reached(got, path_ok, line_ok):
    return path_ok is not None and any(path_ok(p) and line_ok(n, t) for (p, n), t in got.items())


def main(run, cap=None, gate_only=False):
    B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
    work = f"{B}/.try-agent-{run}"
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    man = {f"{m['nwo'].replace('/', '_')}_{m['pr_number']}-{m['head'][:8]}": m
           for m in json.load(open(f"{B}/corpus/manifest.json"))}
    keys = [e["pr_key"] for e in json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))]
    if gate_only:
        keys = [k for k in keys if k in {g[0] for g in GATE}]
    sizes, slices = {}, {}
    for k in keys:
        if k in sealed:
            sys.exit(f"refused: {k} is sealed")
        m = man[k]
        files = D.parse(open(f"{work}/pr/{k}/diff.patch", errors="replace").read())
        tmp = tempfile.mkdtemp()
        try:
            subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout",
                            f"{work}/repos/{m['nwo'].replace('/', '_')}", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "checkout", "-q", "--detach", m["head"]], check=True)
            got = slice_pr(tmp, files, cap)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        sizes[k] = len(got)
        if k in {g[0] for g in GATE} | {f[0] for f in FLAKY}:
            slices[k] = got
        print(f"{k[:50]:50} {len(got):5} lines {len(calls(files)):4} callees", flush=True)
    n = 0
    print("\ngate (pre-registered loci, b366890):")
    for k, flaw, path_ok, line_ok in GATE:
        r = k in slices and reached(slices[k], path_ok, line_ok)
        n += r
        hits = sorted({p for (p, no), t in slices.get(k, {}).items() if path_ok and path_ok(p) and line_ok(no, t)})
        print(f"  {flaw:18} {'REACHED' if r else '-' if k in slices else 'absent':8} {', '.join(hits)[:120]}")
    print(f"gate: {n} of 6 reached (bar >= 3): {'MET' if n >= 3 else 'NOT MET'}")
    print("\nflaky flaws (golden span as locus, printed only):")
    for k, idx in FLAKY:
        g = json.load(open(f"{B}/golden/{k}.json"))["findings"] if k in slices else []
        r = k in slices and any(reached(slices[k], lambda p, f=g[i]["file"]: p == f,
                                        lambda no, t, x=g[i]: int(x["start_line"]) <= no <= int(x["end_line"]))
                                for i in idx)
        print(f"  {k.split('_', 1)[1][:40]:40} {idx} {'REACHED' if r else '-' if k in slices else 'absent'}")
    v = sorted(sizes.values()) or [0]
    c = CAP if cap is None else cap
    print(f"\nslice size over {len(v)} PRs: median {statistics.median(v)}, max {v[-1]}, at cap {sum(bool(c) and x >= c for x in v)}")


if __name__ == "__main__":
    a = sys.argv[1:]
    cap = int(a[a.index("--cap") + 1]) if "--cap" in a else None
    pos = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or a[i - 1] != "--cap")]
    main(pos[0] if pos else "r8train", cap, "--gate-only" in a)
