"""audit_assumed.py [--rounds N] [--dry] : the CRUCIBLE_VERIFY_BATCH drop audit, run on stored verifier drops whose
reason leans on an intent, a precedent or a sign-off (eval/NOTES 2026-11-23 and 2026-11-29; COMMITMENTS 11-25).

The labelled set is eval/replays/data/assumed_intent_labels.tsv: 36 drops from our own and upstream reviews, found by
the regex below and read by hand. 3 rows (one three-mesh-bvh claim, dropped in three rounds) are labelled
assumed_intent = yes: the drop rests on a sign-off the verifier guessed at, and the maintainer later asked for exactly
what the claim said. The other 33 are right drops.

Each drop goes through review.audit_drops, the batched arm's real code path: the stored verdict's evidence stands in
as its counter_evidence, and `disproof` is "line" when that text cites a file:line, else "none". Drops are sent in
groups of review.VERIFY_BATCH, in label order, on the audit's default model (the review model, Opus). Every round is
fresh (no cache). Tool-less, so it reads no code: cwd is an empty temp dir.

Bar, fixed before the first run (2026-11-29): the audit "covers" the assumed-intent shape when, in every round, all 3
yes-rows are restored AND at most 16 of the 33 right drops are (an audit that restores most drops would pass the yes-rows
by restoring everything). Covered: no verifier wording change. Not covered: the wording change goes on the queue, to be
A/B'd on stored claims as the 11-23 entry says.

--variant adds VARIANT_TEXT to the audit prompt for this run only. Its bar, also fixed before its run (2026-11-29):
in every round all 3 yes-rows restored AND right drops restored <= 16 and <= the base run's count (no new false keeps).

--dry prints the rows and the cited/uncited split without any model call. Reads ~/.crucible/reviews (CRUCIBLE_HOME).
"""
import csv, glob, json, os, re, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from crucible import review  # noqa: E402
from crucible.util import MODELS, Budget  # noqa: E402

# the regex that found the set (11-23); the stored verdict picked for a (repo, id) is the first one it matches
RX = re.compile(r"(there is precedent|precedent|could not (check|verify|confirm)[^.]{0,60}(maintainer|intent|agree|"
                r"sign-?off|design)|maintainer'?s? (agreement|intent|decision)|(likely|presumably|probably) intentional|"
                r"by design)", re.I)
HERE = os.path.dirname(os.path.abspath(__file__))
ROUNDS = int(sys.argv[sys.argv.index("--rounds") + 1]) if "--rounds" in sys.argv else 2
DRY = "--dry" in sys.argv
VARIANT = "--variant" in sys.argv
# --variant: one candidate sentence added to the audit's doubt list (not in review.py; measured here first)
VARIANT_TEXT = ('An intent, a sign-off or a permission is a doubt too when it is inferred rather than shown for this '
                'code: an "unstable API" or "subject to change" note written for another section, a past breaking '
                'change or a precedent elsewhere, or the absence of a maintainer objection. ')
MAX_RIGHT_RESTORED = 16


def load():
    rows = list(csv.DictReader(open(os.path.join(HERE, "data", "assumed_intent_labels.tsv")), delimiter="\t"))
    want = {(r["repo"], r["id"]) for r in rows}
    found = {}
    root = os.path.expanduser(os.environ.get("CRUCIBLE_HOME", "~/.crucible"))
    for p in sorted(glob.glob(os.path.join(root, "reviews", "*", "*", "review.json"))):
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        if r.get("status") != "done":
            continue
        for f in r.get("dropped") or r.get("findings_dropped") or []:
            k = (r.get("repo"), f.get("id"))
            v = f.get("verification") or {}
            if k in want and k not in found and RX.search(" ".join(str(v.get(x, "")) for x in ("evidence", "method"))):
                found[k] = f
    missing = [k for k in sorted(want) if k not in found]
    if missing:
        sys.exit(f"stored drop not found for {missing}")
    items = []
    for r in rows:
        f = dict(found[(r["repo"], r["id"])])
        f.setdefault("wrong_if", "")
        v = f.get("verification") or {}
        ev = str(v.get("evidence") or "")
        verdict = {"disproof": "line" if review.CITED_LINE_RX.search(ev) else "none", "counter_evidence": ev,
                   "evidence": f"method {v.get('method')}, confidence {v.get('confidence')}"}
        items.append((r, f, verdict))
    return items


def variant_prompt(items, _orig=review.drop_audit_prompt):
    text = _orig(items)
    anchor = "restore = false when the cited code"
    assert anchor in text, "drop_audit_prompt changed; update the variant's anchor"
    return text.replace(anchor, VARIANT_TEXT + anchor, 1)


def main():
    if VARIANT:
        review.drop_audit_prompt = variant_prompt
    items = load()
    yes = [i for i, (r, _, _) in enumerate(items) if r["assumed_intent"] == "yes"]
    cited = sum(v["disproof"] == "line" for _, _, v in items)
    print(f"{len(items)} drops, {len(yes)} assumed-intent; stored evidence cites a file:line in {cited} "
          f"(yes-rows: {sum(items[i][2]['disproof'] == 'line' for i in yes)})")
    if DRY:
        for r, f, v in items:
            print(f"  {r['n']:>2} {r['assumed_intent']:3} {v['disproof']:4} {r['repo']} {f['title'][:70]}")
        return
    model = review.audit_model(MODELS["opus"], MODELS["sonnet"])
    budget, n = Budget(5.0), review.VERIFY_BATCH
    verdict_all = True
    with tempfile.TemporaryDirectory() as cwd:
        for rnd in range(1, ROUNDS + 1):
            restored = set()
            for s in range(0, len(items), n):
                group = items[s:s + n]
                back, err = review.audit_drops([(f, v) for _, f, v in group], cwd, budget, model, fresh=True)
                if err:
                    sys.exit(f"round {rnd}: audit call failed: {err}")
                restored |= {s + i for i in back}
            y = sum(i in restored for i in yes)
            right = len(restored) - y
            ok = y == len(yes) and right <= MAX_RIGHT_RESTORED
            verdict_all &= ok
            print(f"round {rnd}: yes-rows restored {y}/{len(yes)}, right drops restored {right}/{len(items) - len(yes)}"
                  f" (cited {sum(items[i][2]['disproof'] == 'line' for i in restored if i not in yes)}), "
                  f"{'covered' if ok else 'not covered'}; spent so far ${budget.spent:.2f}")
            print("  restored:", " ".join(items[i][0]["n"] for i in sorted(restored)))
    print(f"VERDICT{' (variant)' if VARIANT else ''}: {'covered' if verdict_all else 'not covered'} in {ROUNDS} round(s), ${budget.spent:.2f}, model {model}")


if __name__ == "__main__":
    main()
