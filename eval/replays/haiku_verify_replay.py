"""haiku_verify_replay.py <run> <out_root> : a $0 forecast of the "Haiku verifies everything" arm (CRUCIBLE_VERIFY_CHEAP=none,
CRUCIBLE_VERIFY_MODEL=<haiku>, CRUCIBLE_NITS_VERIFY_MODEL=<haiku>) from a stored tiered run (eval/NOTES 2026-12-05 cp-s1 read).

The tiered verifier asks Haiku first and escalates to Sonnet on any blocking keep or any verdict that isn't high
confidence (review.needs_escalation), so every verified finding's `verification.tiers[0]` is Haiku's own verdict. With
Haiku as the only tier, that verdict is final: a finding Haiku dropped is dropped, whatever Sonnet then said. This
writes a synthetic ReviewBench tree under out_root (RB-shaped: runs/<run>-hk, .try-agent-<run>-hk, golden and corpus
and the reference runs symlinked) where:
  - review.json moves each finding whose tiers[0].keep is false to `dropped` (findings with no tiers, i.e. scanner,
    style or unverified items, are left as they are);
  - the judge's candidates that came from a moved finding (stage1.item_of) are removed, so nothing is re-judged;
  - cost_usd is the run's cost minus the strong verifier's spend (kind "verify") and minus the nit verification's spend
    times (1 - NIT_RATIO): the nits on Haiku are priced at the measured cost ratio of a Haiku verify call to a Sonnet
    one in the same run (an estimate; printed).
Not replayable at $0, so left as they were: the nits (no Haiku nit verdict is stored; Haiku may keep or drop other
nits), and a finding Haiku kept but at another severity (the judge credits by golden severity, so reach and the high
view don't read ours). Then read it with arm_reach.py / vs_reach.py under RB=out_root. TRAIN only: refuses sealed keys."""
import json, os, sys

from stage1 import item_of

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
REFS = ("r8base", "r8train", "seat-s1", "rf-s1", "fb-s1", "cr-fable")


def haiku_drops(rev):
    """The verified findings Haiku's own (first-tier) verdict drops."""
    return [f for f in rev.get("findings") or []
            if ((f.get("verification") or {}).get("tiers") or [{}])[0].get("keep") is False]


def per_call(rev, kind):
    t = (rev.get("tokens_by_kind") or {}).get(kind) or {}
    return t.get("cost_usd", 0), t.get("calls", 0)


def replay(run, out):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    new = run + "-hk"
    os.makedirs(f"{out}/runs/{new}/scoring", exist_ok=True)
    for name in ("golden", "corpus"):
        if not os.path.exists(f"{out}/{name}"):
            os.symlink(f"{B}/{name}", f"{out}/{name}")
    for r in REFS + (run,):
        for d in (f"runs/{r}", f".try-agent-{r}"):
            if os.path.exists(f"{B}/{d}") and not os.path.exists(f"{out}/{d}"):
                os.symlink(f"{B}/{d}", f"{out}/{d}")
    details = json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))
    # the Haiku/Sonnet per-call cost ratio, measured over the whole run's verifier calls
    hk = [per_call(json.load(open(f"{B}/.try-agent-{run}/out/{p['pr_key']}/review.json")), k)
          for p in details for k in ("verify_cheap", "verify")]
    cheap = [x for i, x in enumerate(hk) if i % 2 == 0]
    strong = [x for i, x in enumerate(hk) if i % 2 == 1]
    ratio = (sum(c for c, _ in cheap) / max(1, sum(n for _, n in cheap))) / (
        sum(c for c, _ in strong) / max(1, sum(n for _, n in strong)))
    print(f"Haiku/Sonnet verify cost per call: {ratio:.3f} (nit verification priced at this ratio)")
    moved_n, cost0, cost1 = 0, 0.0, 0.0
    for p in details:
        key = p["pr_key"]
        if key in sealed:
            sys.exit(f"sealed key {key}: TRAIN only")
        rev = json.load(open(f"{B}/.try-agent-{run}/out/{key}/review.json"))
        drops = haiku_drops(rev)
        ids = {id(f) for f in drops}
        items = (rev.get("findings") or []) + (rev.get("nits") or [])
        p["candidate_findings"] = [c for c in p["candidate_findings"]
                                   if id(item_of(c.get("message") or "", items) or {}) not in ids]
        rev["findings"] = [f for f in rev["findings"] if id(f) not in ids]
        rev["dropped"] = (rev.get("dropped") or []) + drops
        strong_usd, _ = per_call(rev, "verify")
        nits_usd, _ = per_call(rev, "verify_nits")
        cost0 += rev["cost_usd"]
        rev["cost_usd"] = round(rev["cost_usd"] - strong_usd - nits_usd * (1 - ratio), 4)
        cost1 += rev["cost_usd"]
        moved_n += len(drops)
        os.makedirs(f"{out}/.try-agent-{new}/out/{key}", exist_ok=True)
        json.dump(rev, open(f"{out}/.try-agent-{new}/out/{key}/review.json", "w"))
        for d in drops:
            print(f"  drop {key[:34]:34} [{d.get('severity')}] {(d.get('title') or '')[:90]}")
    json.dump(details, open(f"{out}/runs/{new}/scoring/results.details.json", "w"))
    n = len(details)
    print(f"{run} -> {new}: {moved_n} findings Haiku drops; mean $/PR {cost0 / n:.2f} -> {cost1 / n:.2f} (forecast)")


if __name__ == "__main__":
    replay(sys.argv[1], os.path.abspath(sys.argv[2]))
