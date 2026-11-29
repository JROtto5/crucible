"""stage1_spend.py [--placebo r8base] | --live <seat|rf|mentions> <run> : tonight's stage-1 spend, pre-registered from stored runs at $0 (eval/NOTES
2026-11-29). Written before any stage-1 run exists. Prints, per arm (seat, rf, mentions), the PRs it runs, ref's
(r8train) review $ on them, the cost bar's cap, the hard ceiling (ReviewBench's $5 budget per PR), the re-run's
estimate and ceiling, and the stop rule. With --placebo, applies the stop rule to a stored run scored as the arm
(r8base, nearly r8train's code) and to the same pair swapped, and says whether the re-run would be bought.

The stop rule uses stage1.py's bar constants and cost_cap (imported, never re-typed), so a threshold can't drift:
- mid-run: the cost bar is mean <= cap over every PR, so once the arm's summed review $ passes cap x n the bar has
  failed whatever the rest cost: stop the run, verdict FAIL (no judge, no re-run).
- before the re-run: a re-run can only remove gains and confirm losses, so a bar that fails on one round fails after
  it. Buy the re-run only if (1) one-round gains on the 10 reach +3 (seat/rf (a) counts ref's credited, less confirmed
  losses, plus confirmed gains: at most had + one-round gains), (2) for the seat, at least 2 one-round gains are
  carried by seat 2 alone ((c) reads the confirmed subset), (3) every bar read off the arm's own run passes: high
  micro P >= 90, 0 high-view false positives on 2, 5, 19, the cost bar; for mentions (a), (c) and (d). Else FAIL with
  no re-run. Only PRs with a gain or a loss are re-run (mentions: a loss), all of them (stage1.py gives no verdict on
  a partial re-run).

--live <arm> <run> is the check the main session runs during tonight's arm: it reads only the finished PRs'
review.json cost_usd (no judge needed), prints the summed $ against cap x n and says STOP or CONTINUE. Once every PR
is judged it also applies rule 2 (BUY the re-run of the listed PRs, NO RE-RUN NEEDED, or STOP). The stop is checked
between PRs, so an arm can end past cap x n by the PRs still in flight (each held by the $5 budget). Every $ figure
but the hard ceilings is an estimate."""
import importlib.util, json, os, sys

_spec = importlib.util.spec_from_file_location("stage1", os.path.join(os.path.dirname(os.path.abspath(__file__)), "stage1.py"))
s1 = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(s1)
B, BUDGET, ARMS = s1.B, 5.00, ("seat", "rf", "mentions")  # ReviewBench's per-PR --budget (R8's harness); a PR can't bill past it, give or take one call


def setup():
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    man = json.load(open(f"{B}/corpus/manifest.json"))
    train = json.load(open(f"{B}/corpus/train60/SEAL.json"))
    return sealed, man, train, dict(zip(train["manifest_indices"], train["keys"]))


def arm_prs(arm, man, train):
    if arm == "mentions":
        return [i for i in train["manifest_indices"] if any(s in man[i]["nwo"] for s in s1.MENTIONS8_NWO)]
    return s1.MISS10 + s1.CLEAN3


def plan(arm, ref, sealed, man, train, key_of):
    R = s1.load_run(ref, sealed)
    idx = arm_prs(arm, man, train)
    cost = {i: s1.pr_stats(key_of[i], R[key_of[i]], ref)["cost"] for i in idx}
    if any(c is None for c in cost.values()):
        sys.exit(f"{ref} lacks review.json cost on {[i for i, c in cost.items() if c is None]}")
    r60 = [s1.pr_stats(key_of[i], R[key_of[i]], ref)["cost"] for i in train["manifest_indices"] if key_of[i] in R]
    r60 = [c for c in r60 if c is not None]
    rmean = sum(cost.values()) / len(idx)
    cap = s1.cost_cap(arm, rmean, sum(r60) / len(r60))
    return idx, cost, rmean, cap


def stop_check(arm, run, ref, sealed, man, key_of, idx, cap):
    """The stop rule on a stored run scored as the arm: returns (buy_rerun, reasons, PRs to re-run)."""
    A, R = s1.load_run(run, sealed), s1.load_run(ref, sealed)
    a = {i: s1.pr_stats(key_of[i], A[key_of[i]], run) for i in idx}
    r = {i: s1.pr_stats(key_of[i], R[key_of[i]], ref) for i in idx}
    spent = sum(a[i]["cost"] for i in idx)
    why = []
    if spent > cap * len(idx):
        why.append(f"mid-run stop: summed review ${spent:.2f} > cap x {len(idx)} = ${cap * len(idx):.2f}")
    if arm == "mentions":
        lost = sorted({i for i in idx if r[i]["credited"] - a[i]["credited"]})
        tg = sum(gi in a[next(i for i in idx if nwo in man[i]["nwo"])]["credited"] for nwo, gi in s1.MENTIONS_TARGETS)
        fp = sum(a[i]["hp_n"] - a[i]["hp_tp"] for i in idx)
        if tg < s1.TARGETS_MIN: why.append(f"(a) {tg} of 3 targets credited, needs {s1.TARGETS_MIN}")
        if fp: why.append(f"(c) {fp} high-view false positives")
        if spent / len(idx) > cap: why.append(f"(d) mean ${spent / len(idx):.2f} > cap ${cap:.2f}")
        return not why, why, lost
    on = s1.MISS10
    gained = [(i, g) for i in on for g in sorted(a[i]["credited"] - r[i]["credited"])]
    changed = sorted({i for i in on if a[i]["credited"] != r[i]["credited"]})
    if len(gained) < s1.GAIN_MIN:
        why.append(f"(a) one-round gains {len(gained)} < {s1.GAIN_MIN}, so the confirmed net can't reach +{s1.GAIN_MIN}")
    if arm == "seat":
        alone = sum(bool(by) and all(x == "seat2-only" for x in by) for i, gi in gained
                    for by in [[s1.seat_of(c, a[i]["review"]) for c in a[i]["cands"]
                                if gi in (c.get("covered_golden_indices") or [])]])
        if alone < s1.SEAT2_ALONE_MIN: why.append(f"(c) {alone} one-round gains carried by seat 2 alone, needs {s1.SEAT2_ALONE_MIN}")
    hp_tp, hp_n = sum(a[i]["hp_tp"] for i in idx), sum(a[i]["hp_n"] for i in idx)
    if hp_n and 100 * hp_tp / hp_n < s1.HIGH_P_MIN: why.append(f"high micro P {hp_tp}/{hp_n} < {s1.HIGH_P_MIN}")
    fp = sum(a[i]["hp_n"] - a[i]["hp_tp"] for i in s1.CLEAN3)
    if fp: why.append(f"{fp} high-view false positives on 2, 5, 19")
    if spent / len(idx) > cap: why.append(f"mean ${spent / len(idx):.2f} > cap ${cap:.2f}")
    return not why, why, changed


def live(arm, run, ref, sealed, man, train, key_of):
    idx, _, _, cap = plan(arm, ref, sealed, man, train, key_of)
    done = {}
    for i in idx:
        rj = f"{B}/.try-agent-{run}/out/{key_of[i]}/review.json"
        c = json.load(open(rj)).get("cost_usd") if os.path.isfile(rj) else None
        if c is not None:
            done[i] = c
    spent = sum(done.values())
    print(f"{arm} live: {run}, {len(done)} of {len(idx)} PRs finished, summed ${spent:.2f} vs stop at ${cap * len(idx):.2f}")
    if spent > cap * len(idx):
        print("STOP: the cost bar has failed whatever the rest cost; FAIL, no judge, no re-run")
        return 1
    details = f"{B}/runs/{run}/scoring/results.details.json"
    judged = set(s1.load_run(run, sealed)) if os.path.isfile(details) else set()
    if len(done) < len(idx) or any(key_of[i] not in judged for i in idx):
        print("CONTINUE: under the stop; rule 2 is read once every PR is finished and judged")
        return 0
    buy, why, ch = stop_check(arm, run, ref, sealed, man, key_of, idx, cap)
    if not buy:
        print(f"STOP: FAIL, no re-run: {'; '.join(why)}")
        return 1
    print(f"BUY re-run of {ch}" if ch else "NO RE-RUN NEEDED: no gain or loss to confirm; read stage1.py without --rerun")
    return 0


def opt(argv, name, default):
    """The value after name, default when name is absent, None when name has no value (a usage error)."""
    if name not in argv:
        return default
    k = argv.index(name)
    return argv[k + 1] if k + 1 < len(argv) and not argv[k + 1].startswith("--") else None


def main(argv):
    if "--live" in argv:
        k = argv.index("--live")
        if (len(argv) < k + 3 or argv[k + 1] not in ARMS or argv[k + 2].startswith("--") or "--placebo" in argv
                or opt(argv, "--ref", "r8train") is None):
            sys.exit(f"usage: stage1_spend.py --live <{'|'.join(ARMS)}> <run> [--ref r8train] (not with --placebo)")
        ref = opt(argv, "--ref", "r8train")
        sealed, man, train, key_of = setup()
        return live(argv[k + 1], argv[k + 2], ref, sealed, man, train, key_of)
    ref, placebo = opt(argv, "--ref", "r8train"), opt(argv, "--placebo", None)
    if ref is None or ("--placebo" in argv and placebo is None):
        sys.exit("usage: stage1_spend.py [--placebo <run>] [--ref r8train] | --live <arm> <run> [--ref r8train]")
    sealed, man, train, key_of = setup()
    night = night_worst = 0.0
    for arm in ARMS:
        idx, cost, rmean, cap = plan(arm, ref, sealed, man, train, key_of)
        on = [i for i in idx if arm == "mentions" or i in s1.MISS10]
        print(f"{arm}: {len(idx)} PRs {idx}")
        print(f"  ref {ref} review $ on them: sum {sum(cost.values()):.2f}, mean {rmean:.2f};"
              f" cost bar cap {cap:.2f}/PR -> mid-run stop at summed ${cap * len(idx):.2f}")
        print(f"  arm run: estimate up to ${cap * len(idx):.2f} (the stop), hard ceiling ${BUDGET * len(idx):.2f}"
              f" ({len(idx)} x ${BUDGET:.2f} budget; the stop is checked between PRs, so add the PRs in flight)")
        rr_worst = BUDGET * len(on)
        rr_exp = sorted((cost[i] * cap / rmean for i in on), reverse=True)
        print(f"  re-run (only if bought; PRs it may cover: {on}): ref-scaled $ if all change {sum(rr_exp):.2f},"
              f" hard ceiling ${rr_worst:.2f}")
        if placebo:
            for run, rf in ((placebo, ref), (ref, placebo)):
                _, _, rm2, cap2 = plan(arm, rf, sealed, man, train, key_of)
                buy, why, ch = stop_check(arm, run, rf, sealed, man, key_of, idx, cap2)
                RF = s1.load_run(rf, sealed)
                rr = sum(s1.pr_stats(key_of[i], RF[key_of[i]], rf)["cost"] for i in ch) * cap2 / rm2
                print(f"  placebo {run} as arm vs {rf}: {('BUY re-run of ' + str(ch) + f' (~${rr:.2f})' if ch else 'NO RE-RUN NEEDED') if buy else 'STOP, FAIL, no re-run'}"
                      + ("" if buy else f": {'; '.join(why)} (would have re-run {ch}, ~${rr:.2f})"))
        night += cap * len(idx) + sum(rr_exp); night_worst += BUDGET * len(idx) + rr_worst
    print(f"night, all three stage-1 arms, every re-run bought: estimate ${night:.2f} (not a bound),"
          f" hard ceiling ${night_worst:.2f} (the only bound); judges are billed as weekly account %, not $")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
