"""pass_vs_builtin.py <crucible run> <code-review run> : a crucible single pass's tokens next to a `/code-review` run's, per
PR and as means (eval/NOTES 2026-12-06). $0, stored review.json only, no model call. TRAIN only: refuses sealed keys.

The question: the built-in costs ~$0.57/PR on Fable and crucible's single pass alone ~$1.00. Is the gap thinking (output),
a longer loop (tool calls, and the cache reads every turn re-reads), or reading (cache writes)? Effort cuts the
first; a reading or loop cap the others.
  - crucible: tokens_by_kind["review"] (the pass's one agentic call) and tool_trace's review entry (n_calls). A pass with
    an unmetered call (a timeout or unreadable output: calls counted, no tokens) or a cached one (tokens spent
    elsewhere) is listed as missing, as `crucible stats` leaves it out, rather than paired at a low count.
  - code-review: review.json "tokens" (bench/reviewbench/coderev/cr_to_findings.py since 2026-12-06): the whole run, one
    subagent task, no verifier; tool calls summed over the subagent transcript. A run converted before that has no
    "tokens" and is listed as missing, never as zero; so is a run the adapter marked failed (a limit, an error), one
    whose subagent transcript wasn't found (no turns, so its tool calls are unknown) and one with no token counts.
Loop length is read as tool calls on both sides: crucible records no turn count for its pass, so the built-in's
subagent_turns (in its review.json) isn't printed. Not a like-for-like bill: the built-in's figure includes its parent
turn; crucible's excludes its verifier and nits."""
import glob, json, os, sys

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
KINDS = ("output", "cache_read", "cache_creation", "input")


def crucible_row(d):
    t = (d.get("tokens_by_kind") or {}).get("review")
    if not t or t.get("unmetered_calls") or t.get("cached_calls"):
        return None
    calls = sum(e.get("n_calls") or 0 for e in d.get("tool_trace") or [] if e.get("kind") == "review")
    return {**{k: t.get(k) or 0 for k in KINDS}, "cost": t.get("cost_usd"), "tools": calls}


def builtin_row(d):
    t = d.get("tokens")
    if (not t or d.get("status") != "done" or not t.get("subagent_turns")
            or not any(t.get(k) for k in KINDS)):
        return None
    return {**{k: t.get(k) or 0 for k in KINDS}, "cost": d.get("cost_usd"), "tools": sum((t.get("tool_calls") or {}).values())}


def load(run, row):
    out = {}
    for p in sorted(glob.glob(f"{B}/.try-agent-{run}/out/*/review.json")):
        out[os.path.basename(os.path.dirname(p))] = row(json.load(open(p)))
    return out


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    a, b = load(argv[0], crucible_row), load(argv[1], builtin_row)
    keys = sorted(set(a) & set(b))
    if any(k in sealed for k in set(a) | set(b)):
        sys.exit("refused: a sealed key is in one of the runs")
    pair = [k for k in keys if a[k] and b[k]]
    print(f"{argv[0]} (pass) vs {argv[1]} (whole run): {len(pair)} paired of {len(keys)} common PRs")
    for k in keys:
        if not (a[k] and b[k]):
            print(f"  missing tokens: {k} ({argv[0] if not a[k] else argv[1]})")
    if not pair:
        return 1
    hdr = ["output k", "cache_read k", "cache_creation k", "tool calls", "$"]
    print(f"{'PR':<46}" + "".join(f"{h:>22}" for h in hdr))
    for k in pair:
        x, y = a[k], b[k]
        cells = [f"{x['output']/1e3:.1f} / {y['output']/1e3:.1f}", f"{x['cache_read']/1e3:.0f} / {y['cache_read']/1e3:.0f}",
                 f"{x['cache_creation']/1e3:.1f} / {y['cache_creation']/1e3:.1f}", f"{x['tools']} / {y['tools']}",
                 f"{x['cost'] or 0:.2f} / {y['cost'] or 0:.2f}"]
        print(f"{k[:45]:<46}" + "".join(f"{c:>22}" for c in cells))
    n = len(pair)
    mean = lambda side, f: sum(side[k][f] or 0 for k in pair) / n
    print(f"{'mean (crucible / built-in)':<46}" + "".join(f"{c:>22}" for c in (
        f"{mean(a, 'output')/1e3:.1f} / {mean(b, 'output')/1e3:.1f}",
        f"{mean(a, 'cache_read')/1e3:.0f} / {mean(b, 'cache_read')/1e3:.0f}",
        f"{mean(a, 'cache_creation')/1e3:.1f} / {mean(b, 'cache_creation')/1e3:.1f}",
        f"{mean(a, 'tools'):.1f} / {mean(b, 'tools'):.1f}", f"{mean(a, 'cost'):.2f} / {mean(b, 'cost'):.2f}")))
    for f in ("output", "cache_read", "cache_creation", "tools"):
        mb = mean(b, f)
        print(f"  ratio {f}: {mean(a, f) / mb:.2f}x" if mb else f"  ratio {f}: n/a (built-in 0)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
