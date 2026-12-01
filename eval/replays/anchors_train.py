"""anchors_train.py [<run>] [--gate-only] : $0 upper bound of the assumption-anchor lever on TRAIN (eval/NOTES
2026-12-01 "the assumption-anchor upper bound ... pre-registered"; docs/research/2026-12-out-of-diff-evidence.md entry
4). No review-path change and no model call. TRAIN only: refuses any key of the sealed held-out 50 or FINAL 84.

Per PR, at the PR head, every anchor on an added non-comment line (A-call `name(`, A-ident identifiers of >= 3 chars,
A-string literal contents) goes through every resolver of its kind, uncapped: R-def (every definition or type head,
+29 lines), R-peer (every other call site, 15 before to 2 after), R-type (one hop through a type head's base list and
generic arguments), R-path (a path-like literal missing at HEAD is a fact), R-route (a `/a/b...` literal: every
tracked file under `.../a/b/`, whole), R-readers (every line holding a literal of >= 4 chars, +-2 lines). A flaw is
reached when an attached line is in its locus (AO: when R-path flags its path). Prints the gate (6 never-credited
flaws), per gate PR the anchors and lines, the reaching (anchor, resolver) pairs and the first reaching anchor's
position, the 7 flaws that come and go, and the bound's size over all PRs.
RB: the ReviewBench checkout (default ~/rb-work/ReviewBench); .try-agent-<run> must hold repos/ and pr/<key>/diff.patch."""
import json, os, re, shutil, statistics, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import slice_train as S  # noqa: E402  (lever 1: CALL, DEF_RX, KEYWORDS, COMMENT, SKIP_DIR, D.parse)

D = S.D
DEF_AFTER, PEER_BEFORE, PEER_AFTER, READER_CTX = 29, 15, 2, 2
IDENT = re.compile(r"(?<![\w$])[A-Za-z_$][\w$]{2,}")
STRING = re.compile(r"""(["'`])((?:\\.|(?!\1).)*)\1""")
TYPE_HEAD = re.compile(r"\b(?:class|interface|struct|enum|type|record|trait)\s+(?P<n>[A-Za-z_$][\w$]*)")
BASES = re.compile(r"(?:\bextends\b|\bimplements\b|:(?!:)|<)(?P<rest>.*)")
GAP = re.compile(r"\$\{[^}]*\}|\{[^}]*\}")
EXT = re.compile(r"\.[A-Za-z0-9]{1,6}$")

AO_PATH = "packages/agent-orchestrator/bin/ao.js"
# The pre-registered loci (eval/NOTES 2026-12-01): (pr_key, flaw, path test, line test). AO is a fact, not a line.
GATE = [g if g[0] != "Gibbs-Morris_mississippi_471-fdc4ff8d" else
        (g[0], "mississippi #20 (strict)",
         lambda p: not re.match(r"src/Inlet\.[^/]*Generators/", p) and not re.search(r"(^|/)docs/", p)
         and "sample" not in p.lower(),
         lambda n, t: "ManualOnly" in t)
        for g in S.GATE]


def anchors(files):
    """[(kind, value, path)] in diff order, unique by (kind, value). kind: call / ident / string."""
    out, seen, own = [], set(), set()
    for f in files:
        for h in f["hunks"]:
            for kind, text, _, _ in h["lines"]:
                if kind == "+":
                    d = S.defined_name(text)
                    if d:
                        own.add(d)
    for f in files:
        for h in f["hunks"]:
            for kind, text, _, _ in h["lines"]:
                if kind != "+" or text.strip().startswith(S.COMMENT):
                    continue
                strings = [m.group(2) for m in STRING.finditer(text)]
                code = STRING.sub(" ", text)
                found = [("call", m.group(1)) for m in S.CALL.finditer(code)
                         if len(m.group(1)) > 2 and m.group(1) not in S.KEYWORDS and m.group(1) not in own]
                found += [("ident", m.group(0)) for m in IDENT.finditer(code) if m.group(0) not in S.KEYWORDS]
                found += [("string", s) for s in strings if s.strip()]
                for k, v in found:
                    if (k, v) not in seen:
                        seen.add((k, v)); out.append((k, v, f["path"]))
    return out


def looks_like_path(s):
    s = s.strip()
    return ("/" in s and "://" not in s and not re.search(r"\s", s) and not s.startswith("/")
            and not GAP.search(s) and len(s) < 200)


def route_segments(s):
    """'/company/dashboard?id=${x}' -> ['company', 'dashboard'] (>= 2 segments, else [])."""
    if not s.startswith("/") or "://" in s:
        return []
    s = re.split(r"[?#]|\$\{|\{", s)[0]
    segs = [x for x in s.split("/") if x]
    return segs if len(segs) >= 2 and all(re.fullmatch(r"[\w.-]+", x) for x in segs) else []


def tracked(root):
    ls = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True).stdout.decode(
        errors="replace").split("\0")
    return [p for p in ls if p]


def read_texts(root, paths):
    text = {}
    for p in paths:
        full = os.path.join(root, p)
        if S.SKIP_DIR.search(p) or ".min." in p or not os.path.isfile(full) or os.path.getsize(full) > 1 << 20:
            continue
        raw = open(full, "rb").read()
        if b"\0" in raw:
            continue
        text[p] = raw.decode(errors="replace").split("\n")
    return text


def def_heads(line):
    """Names a line defines: a function/method head (lever 1's rule) and/or a type head."""
    out = []
    d = S.defined_name(line)
    if d:
        out.append(d)
    m = TYPE_HEAD.search(line)
    if m and m.group("n") not in out:
        out.append(m.group("n"))
    return out


def bases_of(line):
    """Names in a type head's base list and generic arguments (one hop for R-type)."""
    m = TYPE_HEAD.search(line)
    if not m:
        return []
    b = BASES.search(line[m.end():])
    return [x.group(0) for x in IDENT.finditer(b.group("rest"))
            if x.group(0) not in S.KEYWORDS and x.group(0) not in ("extends", "implements", "where")] if b else []


def bound_pr(root, files):
    """-> (anchors, {(path, line_no): set of (anchor, resolver)}, [missing path literals], {path: lines})."""
    an = anchors(files)
    added = {(f["path"], n) for f in files for h in f["hunks"] for k, _, _, n in h["lines"] if k == "+"}
    paths = tracked(root)
    text = read_texts(root, paths)
    idents = {v for k, v, _ in an if k in ("call", "ident")}
    calls = {v for k, v, _ in an if k == "call"}
    strings = [(v, p) for k, v, p in an if k == "string"]
    got = {}

    def attach(p, a, b, why):
        for no in range(max(1, a), min(b, len(text[p])) + 1):
            got.setdefault((p, no), set()).add(why)

    def defs_pass(names, label):
        heads = []
        for p, lines in text.items():
            for no, ln in enumerate(lines, 1):
                for n in def_heads(ln) if ("(" in ln or TYPE_HEAD.search(ln)) else ():
                    if n in names:
                        attach(p, no, no + DEF_AFTER, (n, label))
                        if TYPE_HEAD.search(ln):
                            heads.append((n, ln))
        return heads

    heads = defs_pass(idents, "R-def")
    hop = {}
    for n, ln in heads:
        for b in bases_of(ln):
            if b not in S.KEYWORDS and b != n:
                hop.setdefault(b, n)
    if hop:
        defs_pass(set(hop) - idents, "R-type")
        for (p, no), why in got.items():                  # name the hop's origin on its lines
            for w in list(why):
                if w[1] == "R-type":
                    why.discard(w); why.add((f"{hop.get(w[0], '?')}->{w[0]}", "R-type"))

    readers = sorted({s for s, _ in strings for s in GAP.split(s) if len(s.strip()) >= 4}, key=len, reverse=True)
    rx = re.compile("|".join(re.escape(s) for s in readers)) if readers else None
    for p, lines in text.items():
        for no, ln in enumerate(lines, 1):
            if (p, no) in added:
                continue
            if "(" in ln and calls:
                if not S.defined_name(ln):
                    for m in S.CALL.finditer(ln):
                        if m.group(1) in calls:
                            attach(p, no - PEER_BEFORE, no + PEER_AFTER, (m.group(1), "R-peer"))
            if rx:
                for m in set(rx.findall(ln)):
                    attach(p, no - READER_CTX, no + READER_CTX, (m, "R-readers"))

    tracked_set = set(paths)
    alld = set()
    for d in {os.path.dirname(p) for p in paths}:
        while d:
            alld.add(d); d = os.path.dirname(d)
    top = {p.split("/", 1)[0] for p in paths}
    missing = []
    for s, src in strings:
        q = s.strip()
        if looks_like_path(q) and (EXT.search(q) or q.lstrip("./").split("/", 1)[0] in top):
            q2 = os.path.normpath(q)
            rel = os.path.normpath(os.path.join(os.path.dirname(src), q))
            if not any(x in tracked_set or x in alld for x in (q2, rel)):
                missing.append(q)
        segs = route_segments(q)
        if segs:
            needle = "/".join(segs) + "/"
            for p in text:
                if p.startswith(needle) or ("/" + needle) in p:
                    attach(p, 1, len(text[p]), (q, "R-route"))
    return an, got, missing, text


def reach(an, got, missing, text, path_ok, line_ok):
    """-> set of (anchor, resolver) pairs that reach one locus (empty: not reached)."""
    if path_ok is None:                                       # AO: R-path's fact
        return {(q, "R-path") for q in missing if q.endswith("bin/ao.js") or q == AO_PATH}
    why = set()
    for (p, no), w in got.items():
        if path_ok(p) and line_ok(no, text[p][no - 1]):
            why |= w
    return why


def main(run, gate_only=False):
    B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
    work = f"{B}/.try-agent-{run}"
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    man = {f"{m['nwo'].replace('/', '_')}_{m['pr_number']}-{m['head'][:8]}": m
           for m in json.load(open(f"{B}/corpus/manifest.json"))}
    keys = [e["pr_key"] for e in json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))]
    gate_keys = {g[0] for g in GATE}
    flaky_keys = {f[0] for f in S.FLAKY}
    if gate_only:
        keys = [k for k in keys if k in gate_keys]
    sizes, res, flaky = {}, {}, {}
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
            an, got, missing, text = bound_pr(tmp, files)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        sizes[k] = (len(an), len(got))
        for gk, flaw, path_ok, line_ok in GATE:
            if gk == k:
                res[k] = (an, len(got), reach(an, got, missing, text, path_ok, line_ok))
        for fk, idx in S.FLAKY:
            if fk == k:
                g = json.load(open(f"{B}/golden/{k}.json"))["findings"]
                flaky[k] = any(reach(an, got, missing, text, lambda p, f=g[i]["file"]: p == f,
                                     lambda no, t, x=g[i]: int(x["start_line"]) <= no <= int(x["end_line"]))
                               for i in idx)
        print(f"{k[:50]:50} {len(an):5} anchors {len(got):7} lines {len(missing):3} missing paths", flush=True)
    n = 0
    print("\ngate (pre-registered loci, eval/NOTES 2026-12-01):")
    for k, flaw, _, _ in GATE:
        if k not in res:
            print(f"  {flaw:26} absent"); continue
        an, nlines, why = res[k]
        n += bool(why)
        kinds = {kk: sum(1 for x in an if x[0] == kk) for kk in ("call", "ident", "string")}
        order = [v for _, v, _ in an]
        firsts = [order.index(w[0].split("->")[0]) + 1 for w in why if w[0].split("->")[0] in order]
        print(f"  {flaw:26} {'REACHED' if why else '-':8} anchors {kinds} lines {nlines}"
              + (f"; first reaching anchor #{min(firsts)} of {len(an)}" if firsts else ""))
        for w in sorted(why)[:12]:
            print(f"      via {w[1]:10} {w[0][:80]!r}")
        if len(why) > 12:
            print(f"      ... {len(why) - 12} more (anchor, resolver) pairs")
    print(f"gate: {n} of 6 reached (bar >= 3): {'MET' if n >= 3 else 'NOT MET'}")
    print("\nflaky flaws (golden span as locus, printed only):")
    for k, idx in S.FLAKY:
        r = flaky.get(k)
        print(f"  {k.split('_', 1)[1][:40]:40} {idx} {'absent' if r is None else 'REACHED' if r else '-'}")
    a = sorted(x[0] for x in sizes.values()) or [0]
    ln = sorted(x[1] for x in sizes.values()) or [0]
    print(f"\nbound size over {len(sizes)} PRs: anchors median {statistics.median(a)} max {a[-1]}; "
          f"attached lines median {statistics.median(ln)} max {ln[-1]}")


if __name__ == "__main__":
    a = sys.argv[1:]
    pos = [x for x in a if not x.startswith("--")]
    main(pos[0] if pos else "r8train", "--gate-only" in a)
