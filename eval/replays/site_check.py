"""site_check.py ask <work> <repos> [--force] | score : the site-revisit check as pre-registered in eval/NOTES
2026-12-01 ("where the 7 come-and-go flaws are lost, and a site-revisit check pre-registered"). TRAIN only, the 6
flaws whose stored run kept another claim at the flaw's line. No review-path change.

ask (paid, <= $9, run where the `claude` CLI is): for each of the 6 PRs, one call on the first pass's setup (Opus 5.5,
effort high, util.TOOLS_READ, kind "site") in <repos>/<owner>_<repo> checked out at the PR head, given the fixed
PROMPT, then the PR's title, body and unified diff (whole, no cut: the registration fixes none) and the stored run's
kept findings and nits as settled sites. Inputs come from <work>/.try-agent-<run>/{pr,out}/<key>/ (pr.json,
diff.patch, review.json as stored on the build host). Writes eval/replays/data/site_check.json after each call. A repo no
longer on GitHub (ia-dev-environment) is checked out as one commit of `git archive <head>` from the build host copy, its
tree hash checked equal to the head's, with the head SHA in .git/site_check_head; such a record is marked
`tree_only_checkout` (no history for git log/blame).

Sites (fixed in the registration): every kept finding and nit (its primary file:line; also_at sites are not split
out), grouped into one site per file and 10-line window. The window is the bin line // 10, a mechanical reading of
"10-line window". Sites are ordered by their highest severity (critical, important, high, medium, low, nit), then
diff order (the file's position in diff.patch, a file the diff doesn't touch such as PR_DRAFT.md last, then line),
and capped at 12.

Ledger as assume_check.py: `spent_usd` only grows (retries and --force add to it), a failed call is charged at least
PER_CALL, a call starts only if spent + PER_CALL <= TOTAL. A PR stored with an error, or absent, scores as not raised.

score ($0, anywhere): for each new claim, the pre-registered regex pair on title + body (case-insensitive); prints the
hits for confirmation by hand against the flaw (same defect, not the same words), whether the flaw's own golden span
made the 12 sites (printed, not a reason to re-run), new claims per PR and a mechanical count of claims that repeat a
settled one (same file, line within 5, half or more of the title words shared: a proxy, printed only). Bars: (a) >= 3
of 6 flaws raised (regex hits, confirmed by hand in NOTES), (b) ledger total / 6 <= $1.00."""
import json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

OUT = os.path.join(HERE, "data", "site_check.json")
PER_CALL, TOTAL, MAX_SITES, WINDOW, COST_BAR, FLAW_BAR = 1.50, 9.0, 12, 10, 1.00, 3
SEV = ["critical", "important", "high", "medium", "low", "nit"]
# fixed verbatim in eval/NOTES 2026-12-01 before this script existed; names no flaw and no repo
PROMPT = ("A reviewer has already reported the findings listed below. They are settled: do not repeat, restate or "
          "dispute them. Look again at the code at each listed site and report only *different* defects there. For "
          "each site, work out what the code assumes about code outside it, using these kinds: a callee's return or "
          "side effect, how other callers of the same API use it, what readers of a value it produces expect, a path "
          "or file it names, a property of a type it uses. Check each assumption by opening that code before you "
          "report. Report a defect only when the code you opened shows it.")
SCHEMA = {"type": "object", "required": ["claims"], "properties": {"claims": {
    "type": "array", "items": {"type": "object", "required": ["file", "line", "title", "body"],
                               "properties": {"file": {"type": "string"}, "line": {"type": "integer"},
                                              "title": {"type": "string"}, "body": {"type": "string"}}}}}}

# (pr key, run, flaw, golden span (file, start, end) from golden/<key>.json: TRAIN, printed only, regex pair). The
# regexes are the registration's, word for word.
GATE = [
    ("NestDevLab_nestjs-yalc_123-3ce6ba57", "r8train", "nestjs-yalc #0",
     [("examples/omnikernel-module/src/omni-external-ref.service.ts", 61, 91)],
     r"guid", r"(primary|generat|suppl|provided|missing|omit)"),
    ("dotnet_android_11084-ac02d09a", "r8train", "dotnet/android #0",
     [("src/Xamarin.Android.Build.Tasks/Tasks/PreTrimmingFixLegacyDesigner.cs", 62, 74)],
     r"designer", r"(return\w* false|silent|not (be )?rewritten|skip)"),
    ("obot-platform_obot_6351-343e5688", "r8train", "obot #0",
     [("pkg/api/handlers/mcpcatalogs.go", 200, 212)],
     r"credential", r"(exist|already|delete|duplicate|recreat|conflict)"),
    ("cjolivier01_hm-cupano_14-03aa0246", "r8train", "hm-cupano #0",
     [("bazel/ffmpeg_repo.bzl", 134, 134)],
     r"timeout", r"(600|default)"),
    ("dougborg_katana-openapi-client_309-dfc5d17b", "rf-s1", "katana [21,22,26,31]",
     [("katana_mcp_server/src/katana_mcp/tools/foundation/inventory.py", 62, 65),
      ("katana_mcp_server/src/katana_mcp/tools/foundation/inventory.py", 363, 366),
      ("katana_mcp_server/src/katana_mcp/tools/foundation/inventory.py", 535, 537),
      ("katana_mcp_server/src/katana_mcp/tools/foundation/items.py", 541, 543)],
     r"cache", r"(sync|stale|empty|not (loaded|populated)|miss)"),
    ("edercnj_ia-dev-environment_198-76a99258", "rf-s1", "ia-dev-environment #28",
     [("java/src/main/resources/targets/claude/skills/core/x-story-plan/SKILL.md", 1, 5)],
     r"golden", r"(fixture|GoldenFileTest|test)"),
]


def diff_files(diff):
    """-> file paths in diff.patch order (the b/ side)."""
    out = []
    for m in re.finditer(r"^diff --git a/\S+ b/(\S+)", diff, re.M):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def sites(review, diff):
    """-> up to MAX_SITES [{file, line, severity, items: [(severity, line, title)]}] from kept findings and nits."""
    order = {p: i for i, p in enumerate(diff_files(diff))}
    groups = {}
    for it in (review.get("findings") or []) + (review.get("nits") or []):
        f, ln = it.get("file") or "", int(it.get("line") or 0)
        sev = it.get("severity") or "nit"
        g = groups.setdefault((f, ln // WINDOW), {"file": f, "line": ln, "items": []})
        g["line"] = min(g["line"], ln)
        g["items"].append((sev, ln, it.get("title") or ""))
    rank = lambda s: SEV.index(s) if s in SEV else len(SEV)
    for g in groups.values():
        g["severity"] = min((s for s, _, _ in g["items"]), key=rank)
    out = sorted(groups.values(), key=lambda g: (rank(g["severity"]), order.get(g["file"], len(order)), g["line"]))
    return out[:MAX_SITES]


def build_input(pr, diff, ss):
    listed = "\n".join(f"- {s['file']}:{ln} [{sev}] {t}" for s in ss for sev, ln, t in sorted(s["items"],
                                                                                            key=lambda x: x[1]))
    return (f"{PROMPT}\n\nSettled findings, by site:\n{listed}\n\nPR title: {pr.get('title', '')}\n\n"
            f"PR body:\n{pr.get('body') or ''}\n\nUnified diff:\n{diff}")


def ask(work, repos, force=False):
    from crucible.util import MODELS, TOOLS_READ, Budget, Failed, claude
    model = MODELS["opus"]
    out = {"model": model, "effort": "high", "prs": {}}
    old = json.load(open(OUT)) if os.path.exists(OUT) else None
    spent = old.get("spent_usd", 0.0) if old else 0.0
    if old:
        out = old
    for k, run, flaw, *_ in GATE:
        if not force and k in out["prs"] and not out["prs"][k].get("error"):
            print(f"{flaw:24} kept from {os.path.basename(OUT)}")
            continue
        if spent + PER_CALL > TOTAL:
            sys.exit(f"stopped: ${spent:.2f} spent, the next call could pass the ${TOTAL:.2f} cap")
        base = os.path.join(work, f".try-agent-{run}")
        pr = json.load(open(os.path.join(base, "pr", k, "pr.json")))
        diff = open(os.path.join(base, "pr", k, "diff.patch"), errors="replace").read()
        ss = sites(json.load(open(os.path.join(base, "out", k, "review.json"))), diff)
        cwd = os.path.join(repos, pr["nwo"].replace("/", "_"))
        head = subprocess.run(["git", "-C", cwd, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        mark = os.path.join(cwd, ".git", "site_check_head")       # a tree-only stand-in (see the docstring)
        tree_only = head != pr["head"] and os.path.exists(mark) and open(mark).read().strip() == pr["head"]
        if head != pr["head"] and not tree_only:
            sys.exit(f"{cwd} is at {head[:12] or '?'}, not the PR head {pr['head'][:12]}")
        b = Budget(PER_CALL)
        try:
            res, _ = claude(build_input(pr, diff, ss), model, SCHEMA, cwd, b, tools=TOOLS_READ, effort="high",
                            timeout=1500, kind="site", fallback=False, label=flaw)
            err = None
        except Failed as e:
            res, err = None, str(e)[:300]
        cost = b.spent if not err else max(b.spent, PER_CALL)
        spent += cost
        tr = b.trace_snapshot()
        out["prs"][k] = {"flaw": flaw, "run": run, "cost_usd": round(cost, 4), "error": err,
                         **({"tree_only_checkout": True} if tree_only else {}),
                         **({"cost_estimated": True} if err else {}),
                         "sites": [{kk: s[kk] for kk in ("file", "line", "severity")} for s in ss],
                         "tool_calls": sum(t["n_calls"] for t in tr), "tool_trace": tr,
                         "claims": (res or {}).get("claims", [])}
        st = subprocess.run(["git", "-C", cwd, "status", "--porcelain"], capture_output=True, text=True).stdout
        if st.strip():
            out["prs"][k]["checkout_dirty"] = st[:500]
        print(f"{flaw:24} {len(out['prs'][k]['claims']):3} claims  {out['prs'][k]['tool_calls']:3} tool calls  "
              f"${cost:.2f}" + (f"  ERROR {err}" if err else ""), flush=True)
        out["spent_usd"] = round(spent, 4)
        json.dump(out, open(OUT, "w"), indent=1)
    print(f"spent over all runs ${spent:.2f} (failed calls charged >= ${PER_CALL:.2f}, cap ${TOTAL:.2f}) -> {OUT}")


def words(t):
    return {w for w in re.findall(r"[a-z0-9_]{3,}", t.lower())}


def repeats(claim, ss):
    """A proxy for 'repeats a settled claim': same file, line within 5, >= half the claim's title words shared."""
    cw = words(claim.get("title", ""))
    for s in ss:
        for _, ln, t in s.get("items", []):
            if s["file"] == claim.get("file") and abs(ln - int(claim.get("line") or 0)) <= 5 and cw \
                    and len(cw & words(t)) * 2 >= len(cw):
                return True
    return False


def regex_hit(claim, a, b):
    text = f"{claim.get('title', '')}\n{claim.get('body', '')}"
    return bool(re.search(a, text, re.I) and re.search(b, text, re.I))


def in_sites(spans, ss):
    """A site's 10-line window overlaps a golden span widened by 3 lines (flaws_reach's `near`)."""
    return any(s["file"] == f and (s["line"] // WINDOW) * WINDOW <= hi + 3 and lo - 3 <= (s["line"] // WINDOW) * WINDOW
               + WINDOW - 1 for f, lo, hi in spans for s in ss)


def score(data=None, work=None):
    """data: the stored file's dict (default OUT). work: the inputs root, to rebuild settled items for the repeat
    proxy; without it only the stored sites (no titles) are used and repeats print as '?'."""
    data = data if data is not None else json.load(open(OUT))
    spent = data.get("spent_usd", 0.0)
    print(f"model {data.get('model')} effort {data.get('effort')}, ${spent:.2f} spent over all runs")
    raised = []
    for k, run, flaw, spans, a, b in GATE:
        rec = data.get("prs", {}).get(k)
        if not rec or rec.get("error"):
            print(f"  {flaw:24} {'absent' if not rec else 'ERROR ' + rec['error'][:100]}: not raised")
            continue
        ss = rec.get("sites", [])
        if work:
            base = os.path.join(work, f".try-agent-{run}")
            ss = sites(json.load(open(os.path.join(base, "out", k, "review.json"))),
                       open(os.path.join(base, "pr", k, "diff.patch"), errors="replace").read())
        cl = rec.get("claims", [])
        hit = [i for i, c in enumerate(cl) if regex_hit(c, a, b)]
        rep = sum(1 for c in cl if repeats(c, ss)) if work else "?"
        if hit:
            raised.append(flaw)
        print(f"  {flaw:24} {'REGEX HIT' if hit else '-':9} {len(cl):2} claims, {rep} repeat a settled one, "
              f"flaw span in the 12 sites: {'yes' if in_sites(spans, ss) else 'no'}, ${rec.get('cost_usd', 0):.2f}, "
              f"{rec.get('tool_calls', '?')} tool calls")
        for i in hit:
            c = cl[i]
            print(f"      #{i + 1} {c.get('file')}:{c.get('line')} {c.get('title', '')[:110]}")
    mean = spent / len(GATE)
    print(f"bar (a): {len(raised)} of {len(GATE)} flaws with a regex hit (bar >= {FLAW_BAR}, hits to be confirmed by "
          f"hand); bar (b): ${mean:.2f} per PR (ledger / {len(GATE)}, bar <= ${COST_BAR:.2f}): "
          f"{'met' if mean <= COST_BAR else 'NOT met'}")
    return raised, mean


if __name__ == "__main__":
    a = sys.argv[1:]
    pos = [x for x in a if not x.startswith("--")]
    if pos[:1] == ["ask"] and len(pos) == 3:
        ask(pos[1], pos[2], "--force" in a)
    elif pos[:1] == ["score"]:
        score(work=pos[1] if len(pos) > 1 else None)
    else:
        sys.exit(__doc__)
