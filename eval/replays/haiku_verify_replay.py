"""haiku_verify_replay.py <run> <out_root> : a $0 forecast of the "Haiku verifies everything" arm (CRUCIBLE_VERIFY_MODEL and
CRUCIBLE_NITS_VERIFY_MODEL set to Haiku; the cheap tier is Haiku too, so tiering collapses to one Haiku call; image crucible-rb:cphk)
from a stored tiered run (eval/NOTES 2026-12-05 cp-s1 read).

The tiered verifier asks Haiku first and escalates to Sonnet on any blocking keep or any verdict that isn't high
confidence (review.needs_escalation), so every verified finding's `verification.tiers[0]` is Haiku's own verdict. With
Haiku as the only tier, that verdict is final and run_review reads it as a last tier: a "no" at high or medium confidence
drops the finding, while a low-confidence "no" is kept as disputed and a salvaged (transcribed) "no" is kept as unverified
(review.py's verdict handling), whatever Sonnet then said. This
writes a synthetic ReviewBench tree under out_root (RB-shaped: runs/<run>-hk, .try-agent-<run>-hk, golden and corpus
and the reference runs symlinked) where:
  - review.json moves each finding Haiku's verdict drops (above) to `dropped`; findings with no tiers (scanner, style
    or unverified items) and Haiku's disputed or salvaged "no" stay (their severity cap is not replayed: the judge
    credits by golden severity);
  - the judge's candidates that came from a moved finding (stage1.item_of) are removed, so nothing is re-judged;
  - cost_usd is the run's cost minus the strong verifier's spend (kind "verify") and minus the nit verification's spend
    times (1 - NIT_RATIO): the nits on Haiku are priced at the measured cost ratio of a Haiku verify call to a Sonnet
    one in the same run (an estimate; printed).
Not replayable at $0, so left as they were: the nits (no Haiku nit verdict is stored; Haiku may keep or drop other
nits), and a finding Haiku kept but at another severity (the judge credits by golden severity, so reach and the high
view don't read ours). A candidate whose "[sev] title" prefix ties for the longest match on several items (stage1.item_of
picks the first) is counted as ambiguous, and those whose tied title is also a dropped finding's are printed: the forecast
hinges on them. Then read it with arm_reach.py / vs_reach.py under RB=out_root. TRAIN only: refuses sealed keys."""
import json, os, sys

from stage1 import item_of

B = os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench"))
REFS = ("r8base", "r8train", "seat-s1", "rf-s1", "fb-s1", "cr-fable")


def drops_as_last_tier(v):
    """run_review's rule for a last-tier verdict: a "no" drops the finding unless it is salvaged or of low confidence."""
    return v.get("keep") is False and not v.get("salvaged") and v.get("confidence") != "low"


def haiku_drops(rev):
    """The verified findings Haiku's own (first-tier) verdict would drop as the only tier."""
    return [f for f in rev.get("findings") or []
            if drops_as_last_tier(((f.get("verification") or {}).get("tiers") or [{}])[0])]


def ambiguous(msg, items):
    """True when the candidate's '[sev] title' prefix fits more than one item with the longest matching title."""
    hits = [y for y in items if (y.get("title") or "").strip()
            and msg.startswith(f"[{y.get('severity', 'medium')}] {y['title'].strip()}")]
    return len(hits) > 1 and sum(len(y["title"].strip()) == max(len(h["title"].strip()) for h in hits) for y in hits) > 1


def ties_dropped(msg, items, drops):
    """True when the candidate's join is ambiguous and the tied title is a dropped finding's: the forecast hinges on it."""
    if not ambiguous(msg, items):
        return False
    y = item_of(msg, items)
    return (y.get("severity", "medium"), y["title"].strip()) in {
        (d.get("severity", "medium"), (d.get("title") or "").strip()) for d in drops}


def per_call(rev, kind):
    t = (rev.get("tokens_by_kind") or {}).get(kind) or {}
    return t.get("cost_usd", 0), t.get("calls", 0)


def replay(run, out):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{B}/corpus/{name}/SEAL.json"))["keys"])
    new = run + "-hk"
    details = json.load(open(f"{B}/runs/{run}/scoring/results.details.json"))
    if any(p["pr_key"] in sealed for p in details):
        sys.exit("a sealed key is in the run: TRAIN only (nothing written)")
    os.makedirs(f"{out}/runs/{new}/scoring", exist_ok=True)
    for name in ("golden", "corpus"):
        if not os.path.exists(f"{out}/{name}"):
            os.symlink(f"{B}/{name}", f"{out}/{name}")
    for r in REFS + (run,):
        for d in (f"runs/{r}", f".try-agent-{r}"):
            if os.path.exists(f"{B}/{d}") and not os.path.exists(f"{out}/{d}"):
                os.symlink(f"{B}/{d}", f"{out}/{d}")
    # the Haiku/Sonnet per-call cost ratio, measured over the whole run's verifier calls
    hk = [per_call(json.load(open(f"{B}/.try-agent-{run}/out/{p['pr_key']}/review.json")), k)
          for p in details for k in ("verify_cheap", "verify")]
    cheap = [x for i, x in enumerate(hk) if i % 2 == 0]
    strong = [x for i, x in enumerate(hk) if i % 2 == 1]
    ratio = (sum(c for c, _ in cheap) / max(1, sum(n for _, n in cheap))) / (
        sum(c for c, _ in strong) / max(1, sum(n for _, n in strong)))
    print(f"Haiku/Sonnet verify cost per call: {ratio:.3f} (nit verification priced at this ratio)")
    moved_n, amb_n, amb_drop, cost0, cost1 = 0, 0, 0, 0.0, 0.0
    for p in details:
        key = p["pr_key"]
        rev = json.load(open(f"{B}/.try-agent-{run}/out/{key}/review.json"))
        drops = haiku_drops(rev)
        ids = {id(f) for f in drops}
        items = (rev.get("findings") or []) + (rev.get("nits") or [])
        amb = [c for c in p["candidate_findings"] if ambiguous(c.get("message") or "", items)]
        amb_n += len(amb)
        for c in amb:
            if ties_dropped(c.get("message") or "", items, drops):
                amb_drop += 1
                print(f"  ambiguous join to a dropped title {key[:34]:34} {(c.get('message') or '')[:90]}")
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
    print(f"{run} -> {new}: {moved_n} findings Haiku drops; {amb_n} ambiguous candidates ({amb_drop} tied to a dropped title); mean $/PR {cost0 / n:.2f} -> {cost1 / n:.2f} (forecast)")


if __name__ == "__main__":
    replay(sys.argv[1], os.path.abspath(sys.argv[2]))
