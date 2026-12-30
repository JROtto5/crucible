"""model_compare.py RUN [RUN ...] [--keys-of RUN] [--haiku-verify] [--heldout] : totals for a model comparison ($0, read-only).

Why (eval/NOTES 2026-12-30, mc-1230): one table, from stored ReviewBench runs, with the three numbers the model comparison
is decided on: the board's metric (HIGH-severity grounded F1, the macro of per-PR grounded P and R, as the scorer's
filterBySeverity computes them), the false-positive rate, and list $ per PR.

For each run it reads runs/RUN/scoring/results.details.json (the judge's per-candidate output) and golden/<key>.json:
  - high grounded P: per PR, matched candidates whose matched golden item is high, the share of them on a golden tp;
    macro mean over PRs with any. High grounded R: per PR, high golden tp items covered over high golden tp items; macro
    mean over PRs with any. F1 from the two macros (the board's arithmetic, score-match.py's).
  - micro high R and P with Wilson 95% intervals (counts, for the noise read).
  - FP rate (all severities): candidates the judge calls fp (matched_fp + novel_fp) over all candidates.
  - list $/PR: list_price.read_run at list rates (Fable at list, not the 2.1.319 CLI figure).
--keys-of RUN restricts every run to the PR keys RUN has (the 13 stage-1 TRAIN PRs for the cp-* arms).
--haiku-verify scores the "Haiku 5.5 verifies everything" counterfactual of each tiered run, as haiku_verify_replay.py
builds it (the stored first-tier Haiku verdict made final, the candidates that came from a finding it drops removed,
nothing re-judged; strong-verify $ removed). By default the nit verifier stays on Sonnet, so its $ is unchanged and the
cost needs no estimate; --hk-nits also prices nit verification at the run's measured Haiku/Sonnet per-call ratio (a
paper estimate). The same caveats hold: Haiku's own nit verdicts are not stored, so nits stay as they were. It also counts the
replay's blind spot: findings Haiku's first-tier verdict kept and the Sonnet tier then dropped, which Haiku alone would
have kept. They were never judged, so the worst-case FP rate charges every one of them as a false positive.
--heldout allows sealed keys (corpus/heldout50) and then prints totals only: no key, title, message or per-PR line is
ever printed, so a held-out read can't leak an item into tuning. Without it a sealed key stops the script. FINAL 84
is refused always."""
import argparse, glob, json, math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from haiku_verify_replay import haiku_drops, per_call  # noqa: E402
from list_price import LIST, merged, price  # noqa: E402
from stage1 import item_of  # noqa: E402

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))


def wilson(k, n, z=1.96):
    if not n:
        return (0.0, 0.0)
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d * 100, (c + h) / d * 100)


def f1(p, r):
    return 2 * p * r / (p + r) if p and r else 0.0


def seal(name):
    f = f"{B}/corpus/{name}/SEAL.json"
    return set(json.load(open(f))["keys"]) if os.path.exists(f) else set()


def review_of(run, key):
    p = f"{B}/.try-agent-{run}/out/{key}/review.json"
    return json.load(open(p)) if os.path.exists(p) else None


def hk_ratio(run, keys):
    """The run's Haiku/Sonnet verify cost per call (haiku_verify_replay's measure)."""
    cheap = [per_call(r, "verify_cheap") for r in (review_of(run, k) for k in keys) if r]
    strong = [per_call(r, "verify") for r in (review_of(run, k) for k in keys) if r]
    c = sum(x for x, _ in cheap) / max(1, sum(n for _, n in cheap))
    s = sum(x for x, _ in strong) / max(1, sum(n for _, n in strong))
    return c / s if s else 0.0


def score(run, keys=None, haiku=False, heldout=False, hk_nits=False):
    details = json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))
    if keys is not None:
        details = [p for p in details if p["pr_key"] in keys]
    if any(p["pr_key"] in seal("final84") for p in details):
        sys.exit("refused: a FINAL 84 key is in the run")
    if not heldout and any(p["pr_key"] in seal("heldout50") for p in details):
        sys.exit("refused: a sealed held-out key is in the run (pass --heldout for a totals-only read)")
    ratio = hk_ratio(run, [p["pr_key"] for p in details]) if haiku else None
    Ps, Rs = [], []
    mtp = m = cov = gtp = fp = cands = 0
    usd, priced, removed, restored = 0.0, 0, 0, 0
    for p in details:
        key, cs = p["pr_key"], p["candidate_findings"]
        rev = review_of(run, key)
        if haiku and rev:
            drops = {id(f) for f in haiku_drops(rev)}
            items = (rev.get("findings") or []) + (rev.get("nits") or [])
            keep = [c for c in cs if id(item_of(c.get("message") or "", items) or {}) not in drops]
            removed += len(cs) - len(keep)
            cs = keep
            # the replay's blind spot: a finding Sonnet dropped after Haiku's own verdict kept it would stay kept with
            # Haiku as the only tier. It was never judged, so it is charged as a false positive (worst case).
            restored += sum(1 for f in rev.get("dropped") or []
                            if ((f.get("verification") or {}).get("tiers") or [{}])[0].get("keep") is True
                            and len((f.get("verification") or {}).get("tiers") or []) > 1)
        g = json.load(open(f"{B}/golden/{key}.json"))["findings"]
        tp = {i for i, x in enumerate(g) if x.get("severity") == "high" and x.get("tp_fp") == "tp"}
        matched = [c["matched_golden_index"] for c in cs if c.get("matched_to_ground_truth")
                   and c.get("matched_golden_index") is not None and g[c["matched_golden_index"]].get("severity") == "high"]
        k = sum(1 for i in matched if i in tp)
        covered = {i for c in cs for i in (c.get("covered_golden_indices") or [])} & tp
        if matched:
            Ps.append(k / len(matched))
        if tp:
            Rs.append(len(covered) / len(tp))
        mtp += k; m += len(matched); cov += len(covered); gtp += len(tp)
        fp += sum(1 for c in cs if c.get("status") in ("matched_fp", "novel_fp")); cands += len(cs)
        tok = merged(rev) if rev else None
        lst = price(tok, LIST) if tok else None
        if lst is not None:
            if haiku:
                lst -= per_call(rev, "verify")[0] + (per_call(rev, "verify_nits")[0] * (1 - ratio) if hk_nits else 0)
            usd += lst; priced += 1
    P = sum(Ps) / len(Ps) * 100 if Ps else 0.0
    R = sum(Rs) / len(Rs) * 100 if Rs else 0.0
    return {"run": run + ("+hk" if haiku else ""), "n": len(details), "P": P, "R": R, "F1": f1(P, R),
            "mR": (cov, gtp), "mP": (mtp, m), "fp": (fp, cands), "usd": usd / priced if priced else None,
            "priced": priced, "removed": removed, "restored": restored, "ratio": ratio}


def line(s):
    (c, g), (k, m), (f, n) = s["mR"], s["mP"], s["fp"]
    rlo, rhi = wilson(c, g); plo, phi = wilson(k, m)
    usd = f"{s['usd']:.2f}" if s["usd"] is not None else "n/a"
    extra = ""
    if s["ratio"] is not None:
        r = s["restored"]
        extra = (f"  (Haiku drops removed {s['removed']} candidates; {r} Sonnet-dropped findings Haiku kept, unjudged: "
                 f"worst-case FP {(f + r) / (n + r) * 100 if n + r else 0:.1f}%; nit ratio {s['ratio']:.3f})")
    return (f"{s['run']:16s} {s['n']:3d}  high P/R/F1 {s['P']:5.1f} / {s['R']:5.1f} / {s['F1']:5.1f}  "
            f"micro R {c}/{g} [{rlo:.1f}, {rhi:.1f}]  micro P {k}/{m} [{plo:.1f}, {phi:.1f}]  "
            f"FP {f}/{n} = {f / n * 100 if n else 0:.1f}%  list $/PR {usd} ({s['priced']} priced){extra}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--keys-of", metavar="RUN", help="restrict to the PR keys this run has")
    ap.add_argument("--haiku-verify", action="store_true", help="also score each run's Haiku-only-verifier counterfactual")
    ap.add_argument("--hk-nits", action="store_true", help="with --haiku-verify: nits on Haiku too (cost estimated)")
    ap.add_argument("--heldout", action="store_true", help="allow sealed held-out keys; totals only")
    a = ap.parse_args(argv)
    keys = None
    if a.keys_of:
        keys = {p["pr_key"] for p in json.load(open(f"{B}/runs/{a.keys_of}/scoring/results.details.json"))}
    print("args: " + " ".join(argv if argv is not None else sys.argv[1:]))
    for run in a.runs:
        print(line(score(run, keys, False, a.heldout)))
        if a.haiku_verify:
            print(line(score(run, keys, True, a.heldout, a.hk_nits)))


if __name__ == "__main__":
    main()
