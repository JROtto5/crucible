"""list_price.py RUN [RUN ...] [--root DIR] : re-price stored ReviewBench runs' tokens at list prices ($0, read-only).

Why (eval/NOTES 2026-12-06, the cost probe): Claude Code 2.1.319, pinned in every bench image, doesn't know
claude-fable-5-2. Under OAuth (how the bench authenticates) it prices that model's tokens at Sonnet 5.5 rates, and under
an API key at Opus 5.5 rates. Every run's `cost_usd` is the CLI's figure, so each Fable call is logged at about a quarter
of its list price. 2.1.337 prices Fable 5.2 at list (bench/reviewbench/cost_probe).

For each review.json under ROOT/.try-agent-RUN/out/*/ it sums the per-model tokens of `tokens_review` and `tokens_verify`
and prices them twice. First at what 2.1.319 under OAuth charges (CLI table), which must reproduce the logged `cost_usd`
(the CHECK column; a PR off by more than $0.02 is counted, not hidden). Then at list prices (LIST table). Cache writes are
priced at the 1-hour TTL (2x input), which the stored figures match. A PR with an unmetered or cached call, or a model
outside the tables, is listed as missing, never 0. A sealed key (corpus/heldout50 or final84 SEAL.json) is priced into
the run's totals only: its name is never printed, a missing one is counted as "sealed". Runs converted by
cr_to_findings.py (the built-in) carry no per-model tokens before 12-06, so they print as missing here."""
import argparse
import glob
import json
import os
import sys

# $/Mtok: input, output, cache write (1-hour TTL = 2x input), cache read. LIST: the claude-api reference (cached 2026-11-03)
# and the 2.1.337 probe. CLI: 2.1.319 under OAuth, probed (Fable at Sonnet's rates). Haiku is for prompts <= 100k tokens.
LIST = {"claude-fable-5-2": (8.0, 40.0, 16.0, 0.20), "claude-opus-5-5": (4.0, 20.0, 8.0, 0.20),
        "claude-sonnet-5-5": (2.0, 10.0, 4.0, 0.10), "claude-haiku-5-5": (0.10, 0.50, 0.20, 0.01)}
CLI = {**LIST, "claude-fable-5-2": LIST["claude-sonnet-5-5"]}
FIELDS = ("input", "output", "cache_creation", "cache_read")
TOL = 0.02


def price(by_model, table):
    """$ for a {model: {input, output, cache_creation, cache_read}} map; None when a model isn't in the table."""
    total = 0.0
    for model, t in by_model.items():
        if model not in table:
            return None
        total += sum(t.get(f, 0) * r for f, r in zip(FIELDS, table[model])) / 1e6
    return total


def merged(d):
    """Per-model token sums over the review and verify blocks, or None when a call went unmetered or came from cache."""
    out = {}
    for key in ("tokens_review", "tokens_verify"):
        block = d.get(key) or {}
        if block.get("unmetered_calls") or block.get("cached_calls"):
            return None
        for model, t in (block.get("by_model") or {}).items():
            acc = out.setdefault(model, dict.fromkeys(FIELDS, 0))
            for f in FIELDS:
                acc[f] += t.get(f, 0)
    return out or None


def sealed_keys(root):
    keys = set()
    for name in ("heldout50", "final84"):
        f = os.path.join(root, "corpus", name, "SEAL.json")
        if os.path.exists(f):
            keys |= set(json.load(open(f))["keys"])
    return keys


def read_run(root, run, sealed=frozenset()):
    """Rows (pr, logged, at CLI rates, at list, fable share at list) and the PRs that can't be priced (a sealed one
    as the word "sealed", never its key)."""
    rows, missing = [], []
    for f in sorted(glob.glob(os.path.join(root, f".try-agent-{run}", "out", "*", "review.json"))):
        pr = os.path.basename(os.path.dirname(f))
        d = json.load(open(f))
        tok, logged = merged(d), d.get("cost_usd")
        cli = price(tok, CLI) if tok else None
        lst = price(tok, LIST) if tok else None
        if cli is None or lst is None or logged is None:
            missing.append("sealed" if pr in sealed else pr)
            continue
        fable = price({m: t for m, t in tok.items() if m == "claude-fable-5-2"}, LIST)
        rows.append((pr, logged, cli, lst, fable))
    return rows, missing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--root", default=os.path.expanduser("~/rb-work/ReviewBench"))
    a = ap.parse_args(argv)
    print("args: " + " ".join(argv if argv is not None else sys.argv[1:]))
    print(f"{'run':16s} {'n':>3s} {'logged $/PR':>11s} {'at CLI $/PR':>11s} {'CHECK off':>9s} {'list $/PR':>9s} "
          f"{'x logged':>8s} {'Fable at list':>13s} missing")
    sealed = sealed_keys(a.root)
    for run in a.runs:
        rows, missing = read_run(a.root, run, sealed)
        if not rows:
            print(f"{run:16s}   0 (nothing priceable) missing {len(missing)}")
            continue
        n = len(rows)
        logged, cli, lst, fab = (sum(r[i] for r in rows) / n for i in (1, 2, 3, 4))
        off = sum(1 for r in rows if abs(r[1] - r[2]) > TOL)
        print(f"{run:16s} {n:3d} {logged:11.2f} {cli:11.2f} {off:5d}/{n:<3d} {lst:9.2f} {lst / logged:8.2f} "
              f"{fab:13.2f} {len(missing)}{' ' + ','.join(missing) if missing else ''}")


if __name__ == "__main__":
    main()
