"""stage1.py <arm> <run> [--ref r8train] [--rerun <run>] : the pre-registered stage-1 bars of eval/NOTES (seat 11-25,
recall-first 11-26, mentions 11-27), applied to a stored ReviewBench run at $0, so the verdict is read off, not argued.
Written 2026-11-28, before any stage-1 run exists; every bar below is copied from its NOTES entry, none chosen after.
Amended 2026-11-29, still before any stage-1 run, from a placebo read (r8base, nearly r8train's code, scored as if it
were the seat/rf arm; eval/NOTES 11-29): seat/rf (a) and (b) count a loss only if a --rerun of that PR loses it
again (the mentions rule) and a gain only if the re-run credits it again, and their cost bar is the $3.00 target scaled by ref's mean on the 13 over its TRAIN mean. Each bar as
first written is still printed. Seat (c) reads "carried by the second seat alone" strictly: every crediting row is
seat-2-only; the looser count (any crediting row seat-2-only) is printed beside it.
Added 2026-11-30, printed only (no bar reads it): gained and lost items grouped by claim, the finding that credits them
(eval/NOTES 11-30: katana's 4 lost items were one claim), one round and, with --rerun, confirmed.

arm: seat | rf | mentions | check (check: every TRAIN PR in <run>, no bars; prints high micro P/R to compare with
results.json, which is how this file's counting was checked against the scorer). TRAIN only: refuses any key of the
sealed held-out 50 or FINAL 84 (only their SEAL key lists are read).

Counting follows ReviewBench's scorer (scripts/eval/scorer.ts filterBySeverity, eval.ts details): a high item is
credited when any candidate's covered_golden_indices holds it; the high view's precision counts candidates whose one
scored match (matched_golden_index) is a high golden item, true when that item is tp. A "high-view false positive" is
such a candidate matched to a high fp item. $ per PR is review.json's cost_usd. RB: the ReviewBench checkout."""
import json, math, os, sys

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
MISS10 = [7, 8, 13, 25, 29, 86, 90, 92, 151, 192]      # the 10 PRs holding TRAIN's 13 missed high items (11-24)
CLEAN3 = [2, 5, 19]                                     # the 3 lowest TRAIN indices with no golden high item
MENTIONS8_NWO = ["agent-orchestrator", "entebus", "catwalk", "burglekitt", "caasi", "swarmbase", "arolariu",
                 "tile-ai"]                             # the 8 PRs where the mentions note fires (11-27), by repo name
MENTIONS_TARGETS = [("agent-orchestrator", 4), ("agent-orchestrator", 17), ("entebus", 32)]
# The bars' numbers, named once: stage1_spend.py's stop rule imports these, so the two can't disagree on a threshold.
GAIN_MIN = 3          # seat/rf (a): high credited on the 10 >= ref + GAIN_MIN
LOST_MAX = 1          # (b): at most LOST_MAX of ref's credited high lost (confirmed)
SEAT2_ALONE_MIN = 2   # seat (c): gained items carried by seat 2 alone
HIGH_P_MIN = 90       # seat/rf: high micro P over the 13, in %
TARGETS_MIN = 2       # mentions (a): of MENTIONS_TARGETS credited
MENTIONS_SLACK = 0.15 # mentions (d): mean <= ref mean on the 8 + MENTIONS_SLACK
TARGET_MEAN = 3.00    # the $3.00/PR target; seat/rf's cost bar scales it from ref's TRAIN mean to the 13


def cost_cap(arm, rmean, r60_mean=None):
    """The cost bar's cap per PR: mentions ref + slack (r60_mean unused); seat/rf the $3.00 target scaled to these
    PRs from ref's TRAIN mean r60_mean."""
    return rmean + MENTIONS_SLACK if arm == "mentions" else rmean * TARGET_MEAN / r60_mean


def wilson(k, n, z=1.96):
    if not n:
        return float("nan"), float("nan")
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return 100 * (c - h) / d, 100 * (c + h) / d


def load_run(run, sealed):
    out = {}
    for p in json.load(open(f"{B}/runs/{run}/scoring/results.details.json")):
        if p["pr_key"] in sealed:
            sys.exit(f"refused: {p['pr_key']} is sealed")
        out[p["pr_key"]] = p["candidate_findings"]
    return out


def pr_stats(key, cands, run):
    g = json.load(open(f"{B}/golden/{key}.json"))["findings"]
    high_tp = {i for i, x in enumerate(g) if x.get("severity") == "high" and x.get("tp_fp") == "tp"}
    covered = set()
    for c in cands:
        covered |= set(c.get("covered_golden_indices") or [])
    hm = [c for c in cands if isinstance(c.get("matched_golden_index"), int)
          and g[c["matched_golden_index"]].get("severity") == "high"]
    rj = f"{B}/.try-agent-{run}/out/{key}/review.json"
    rev = json.load(open(rj)) if os.path.isfile(rj) else None
    return {"high_tp": high_tp, "credited": high_tp & covered, "hp_tp": sum(g[c["matched_golden_index"]]["tp_fp"] == "tp"
            for c in hm), "hp_n": len(hm), "cost": (rev or {}).get("cost_usd"), "review": rev, "cands": cands}


def item_of(msg, items):
    """The review.json item a candidate message came from (to_findings.py writes '[sev] title: problem', or '[sev]
    title (same flaw as ...)' for a site row), or None. A title that is a prefix of another's must not win, so the
    longest matching title does."""
    hits = [y for y in items if (y.get("title") or "").strip()
            and msg.startswith(f"[{y.get('severity', 'medium')}] {y['title'].strip()}")]
    return max(hits, key=lambda y: len(y["title"].strip())) if hits else None


def seat_of(cand, rev):
    """'seat2-only' when the candidate's item has seat 2 and no seats list, else 'seat1', or None when unmatched."""
    f = item_of(cand.get("message") or "", (rev or {}).get("findings", []) + (rev or {}).get("nits", []))
    if f is None:
        return None
    return "seat2-only" if f.get("seat") == 2 and not f.get("seats") else "seat1"


def claims(changes, stats):
    """Group (pr, golden index) changes into claims (eval/NOTES 11-30 seat addendum: one finding with also_at sites
    credited 4 of TRAIN's 30 high items, so one claim flipping decided (b)). A claim is the review.json item a crediting
    candidate came from (its message when unmatched); two items of one PR credited through a shared claim are one
    claim, transitively. stats: the run that credits these items (ref's for losses, the arm's for gains). Returns
    [(pr, [golden indices], claim title)], largest first."""
    groups = []  # [pr, set of golden indices, set of claim keys]
    for i, g in changes:
        rev = stats[i]["review"] or {}
        items = (rev.get("findings") or []) + (rev.get("nits") or [])
        keys = set()
        for c in stats[i]["cands"]:
            if g in (c.get("covered_golden_indices") or []):
                y = item_of(c.get("message") or "", items)
                keys.add(y["title"].strip() if y else (c.get("message") or "")[:80])
        keys = keys or {f"#{g}"}
        hit = [x for x in groups if x[0] == i and x[2] & keys]
        merged = [i, {g}, keys]
        for x in hit:
            merged[1] |= x[1]; merged[2] |= x[2]; groups.remove(x)
        groups.append(merged)
    out = [(i, sorted(gs), min(ks)) for i, gs, ks in groups]
    return sorted(out, key=lambda x: (-len(x[1]), x[0], x[1]))


def print_claims(label, changes, stats):
    """One line per claim, with the item count beside the claim count. Printed only, no bar reads it."""
    if not changes:
        return
    cs = claims(changes, stats)
    print(f"  {label}: {len(changes)} item(s) in {len(cs)} claim(s)")
    for i, gs, title in cs:
        print(f"    {i} {gs} {title[:90]}")


def main(argv):
    arm, run = argv[0], argv[1]
    ref = argv[argv.index("--ref") + 1] if "--ref" in argv else "r8train"
    rerun = argv[argv.index("--rerun") + 1] if "--rerun" in argv else None
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    man = json.load(open(f"{B}/corpus/manifest.json"))
    train = json.load(open(f"{B}/corpus/train60/SEAL.json"))
    key_of = dict(zip(train["manifest_indices"], train["keys"]))
    A, R = load_run(run, sealed), load_run(ref, sealed)
    if arm == "check":
        idx = [i for i in train["manifest_indices"] if key_of[i] in A]
    elif arm == "mentions":
        idx = [i for i in train["manifest_indices"] if any(s in man[i]["nwo"] for s in MENTIONS8_NWO)]
        if len(idx) != 8:
            sys.exit(f"mentions set resolved to {len(idx)} PRs, not 8: {idx}")
    else:
        idx = MISS10 + CLEAN3
    missing = [i for i in idx if key_of[i] not in A]
    if missing:
        print(f"INCOMPLETE: {run} has no judged row for manifest indices {missing}; no verdict")
        return 2
    a = {i: pr_stats(key_of[i], A[key_of[i]], run) for i in idx}
    r = {i: pr_stats(key_of[i], R.get(key_of[i], []), ref) for i in idx}
    hp_tp, hp_n = sum(a[i]["hp_tp"] for i in idx), sum(a[i]["hp_n"] for i in idx)
    lo, hi = wilson(hp_tp, hp_n)
    costs = [a[i]["cost"] for i in idx if a[i]["cost"] is not None]
    rcosts = [r[i]["cost"] for i in idx if r[i]["cost"] is not None]
    mean = sum(costs) / len(costs) if costs else float("nan")
    rmean = sum(rcosts) / len(rcosts) if rcosts else float("nan")
    print(f"{arm}: {run} vs {ref} on manifest indices {idx}")
    for i in idx:
        gain, lost = a[i]["credited"] - r[i]["credited"], r[i]["credited"] - a[i]["credited"]
        print(f"  {i:>3} {key_of[i][:48]:48} high {len(a[i]['credited'])}/{len(a[i]['high_tp'])} (ref "
              f"{len(r[i]['credited'])}) gained {sorted(gain)} lost {sorted(lost)} highP {a[i]['hp_tp']}/{a[i]['hp_n']}"
              f" ${a[i]['cost'] if a[i]['cost'] is not None else float('nan'):.2f}")
    print(f"  high micro P {hp_tp}/{hp_n} [{lo:.1f}, {hi:.1f}]; $ mean {mean:.2f} over {len(costs)} (ref {rmean:.2f})")
    if arm == "check":
        hr = sum(len(a[i]["credited"]) for i in idx); hn = sum(len(a[i]["high_tp"]) for i in idx)
        print(f"  high micro R {hr}/{hn}; compare runs/{run}/scoring/results.json micro.by_severity.high")
        return 0
    def confirm(lost, gained=()):
        """With --rerun, a loss counts only if that PR's re-run loses it again, and a gain only if the re-run credits it
        again; without one, both lists come back as they are. None when the re-run lacks a PR with a change."""
        if not rerun:
            if lost or gained:
                print(f"  changes on {sorted({i for i, _ in [*lost, *gained]})} need one re-run of those PRs (--rerun)"
                      " before the bars that confirm them are read")
            return lost, list(gained)
        RR = load_run(rerun, sealed)
        unrun = sorted({i for i, _ in [*lost, *gained] if key_of[i] not in RR})
        if unrun:  # a change on a PR the re-run left out is unconfirmed, not cleared
            print(f"INCOMPLETE: --rerun {rerun} has no judged row for manifest indices {unrun}; no verdict")
            return None
        again = {i: pr_stats(key_of[i], RR[key_of[i]], rerun)["credited"] for i, _ in [*lost, *gained]}
        return [(i, g) for i, g in lost if g not in again[i]], [(i, g) for i, g in gained if g in again[i]]

    bars = []
    if arm in ("seat", "rf"):
        on = MISS10
        got = sum(len(a[i]["credited"]) for i in on); had = sum(len(r[i]["credited"]) for i in on)
        lost = [(i, g) for i in on for g in sorted(r[i]["credited"] - a[i]["credited"])]
        gained = [(i, g) for i in on for g in sorted(a[i]["credited"] - r[i]["credited"])]
        print(f"  as first written, (a) >= ref + 3 on one round: {'PASS' if got >= had + GAIN_MIN else 'FAIL'} ({got} vs {had});"
              f" (b) at most 1 lost with no re-run: {'PASS' if len(lost) <= LOST_MAX else 'FAIL'} ({len(lost)})")
        print_claims("one round, lost by claim (ref's crediting finding)", lost, r)
        print_claims("one round, gained by claim (the arm's crediting finding)", gained, a)
        both = confirm(lost, gained)
        if both is None:
            return 2
        lost, gained = both
        if rerun:
            print_claims("confirmed lost by claim", lost, r)
            print_claims("confirmed gained by claim", gained, a)
        net = had - len(lost) + len(gained)  # ref's credited, less confirmed losses, plus confirmed gains
        fp_clean = sum(a[i]["hp_n"] - a[i]["hp_tp"] for i in CLEAN3)
        bars += [("(a) high credited on the 10 >= ref + 3 (gains and losses confirmed by a re-run)",
                  bool(rerun or not (lost or gained)) and net >= had + GAIN_MIN,
                  f"{net} vs {had}, confirmed gains {gained}" + ("" if rerun or not (lost or gained) else " (unconfirmed: re-run first)")),
                 ("(b) at most 1 of ref's credited high lost (confirmed by a re-run)", len(lost) <= LOST_MAX and (rerun or not lost),
                  f"lost {lost}" + ("" if rerun or not lost else " (unconfirmed: re-run first)"))]
        if arm == "seat":
            alone = loose = 0
            for i, gi in gained:  # the confirmed gains with --rerun; without one, the one-round gains
                by = [seat_of(c, a[i]["review"]) for c in a[i]["cands"] if gi in (c.get("covered_golden_indices") or [])]
                alone += bool(by) and all(s == "seat2-only" for s in by)
                loose += "seat2-only" in by
                print(f"  gained {i}#{gi} credited by {by}")
            bars.append(("(c) >= 2 gained items carried by seat 2 alone (every crediting row seat-2-only)", alone >= SEAT2_ALONE_MIN,
                         f"{alone} (any crediting row seat-2-only: {loose})"))
        r60 = [pr_stats(key_of[i], R[key_of[i]], ref)["cost"] for i in train["manifest_indices"] if key_of[i] in R]
        r60 = [c for c in r60 if c is not None]
        cap = cost_cap(arm, rmean, sum(r60) / len(r60))  # the $3.00 target, scaled from ref's TRAIN mean to these 13 PRs
        print(f"  as first written, mean <= $3.00 over the 13: {'PASS' if mean <= 3.00 else 'FAIL'} (ref itself {rmean:.2f})")
        bars += [("high micro P >= 90 over the 13", hp_n == 0 or 100 * hp_tp / hp_n >= HIGH_P_MIN, f"{hp_tp}/{hp_n}"),
                 ("0 high-view false positives on PRs 2, 5, 19", fp_clean == 0, str(fp_clean)),
                 (f"mean <= ref mean on the 13 x 3.00 / ref TRAIN mean ({len(r60)} PRs)",
                  len(costs) == len(idx) and mean <= cap, f"{mean:.2f} vs {cap:.2f}")]
    else:
        tg = []
        for nwo, gi in MENTIONS_TARGETS:
            i = next(i for i in idx if nwo in man[i]["nwo"])
            tg.append((nwo, gi, gi in a[i]["credited"]))
        lost = [(i, g) for i in idx for g in sorted(r[i]["credited"] - a[i]["credited"])]
        print_claims("one round, lost by claim (ref's crediting finding)", lost, r)
        both = confirm(lost)
        if both is None:
            return 2
        lost = both[0]
        if rerun:
            print_claims("confirmed lost by claim", lost, r)
        fp = sum(a[i]["hp_n"] - a[i]["hp_tp"] for i in idx)
        bars += [("(a) >= 2 of AO #4, AO #17, entebus #32 credited", sum(t[2] for t in tg) >= TARGETS_MIN, str(tg)),
                 ("(b) at most 1 of ref's credited high lost (confirmed by a re-run)", len(lost) <= LOST_MAX and (rerun or not lost),
                  f"lost {lost}" + ("" if rerun or not lost else " (unconfirmed: re-run first)")),
                 ("(c) 0 high-view false positives on the 8", fp == 0, str(fp)),
                 ("(d) mean <= ref mean on the 8 + $0.15", len(costs) == len(idx) and mean <= cost_cap(arm, rmean),
                  f"{mean:.2f} vs {rmean:.2f} + 0.15")]
    for name, ok, why in bars:
        print(f"  {'PASS' if ok else 'FAIL'} {name}: {why}")
    verdict = all(ok for _, ok, _ in bars)
    print(f"STAGE 1 {arm}: {'PASS' if verdict else 'FAIL'}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
