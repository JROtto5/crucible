"""audit_assumed.py [--rounds N] [--dry] : the CRUCIBLE_VERIFY_BATCH drop audit, run on stored verifier drops whose
reason leans on an intent, a precedent or a sign-off (eval/NOTES 2026-11-23 and 2026-11-29; COMMITMENTS 11-25).

The labelled set is eval/replays/data/assumed_intent_labels.tsv: 36 drops from our own and upstream reviews, found by
the regex below and read by hand. 3 rows (one three-mesh-bvh claim, dropped in three rounds) are labelled
assumed_intent = yes: the drop rests on a sign-off the verifier guessed at, and the maintainer later asked for exactly
what the claim said. The other 33 are right drops.

The stored verdict's evidence stands in as its counter_evidence, and `disproof` is "line" when that text cites a
file:line, else "none". As in the arm (review.py, the `batched` split and the gate after it), a claim about the PR
description (file PR_DRAFT.md) keeps the per-claim verifier and never reaches the audit, and of the rest only a drop that
passes review.cited() is audited: an uncited one is kept as disputed at the gate. Both are reported apart. The cited drops go through review.audit_drops, the arm's real code path,
in groups of review.VERIFY_BATCH, in label order, on the audit's default model (the review model, Opus). Every round
is fresh (no cache). Tool-less, so it reads no code: cwd is an empty temp dir. --all audits every drop, the uncited
ones too (the first run's method; self-review review81 CR-1: the arm never audits those).
The 3 yes-rows are one claim read in three rounds, so the yes side of every bar is n = 1 claim.

Bar, fixed before the first run (2026-11-29): the audit "covers" the assumed-intent shape when, in every round, all 3
yes-rows are restored AND at most 16 of the 33 right drops are (an audit that restores most drops would pass the yes-rows
by restoring everything). Covered: no verifier wording change. Not covered: the wording change goes on the queue, to be
A/B'd on stored claims as the 11-23 entry says.

--variant adds VARIANT_TEXT to the audit prompt for this run only. Its bar, also fixed before its run (2026-11-29):
in every round all 3 yes-rows restored AND right drops restored <= 16 and <= the base run's count (no new false keeps).

Restores are counted over the drops audited. The cap of 16 was fixed before the first run, over 33 right drops; it is
kept as an absolute number, so over the 23 right drops audited now it is looser (70% against 48%), and the line also
prints the proportional cap (11 of 23) beside it. --variant needs --base-right A,B (the base run's right-drop restores
per round) and applies right <= min(16, base) per round, as its bar says.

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
ALL = "--all" in sys.argv
BASE_RIGHT = (sys.argv[sys.argv.index("--base-right") + 1].split(",") if "--base-right" in sys.argv else None)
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
    if VARIANT and not DRY and (BASE_RIGHT is None or len(BASE_RIGHT) < ROUNDS):
        sys.exit("--variant needs --base-right with one count per round (the base run's right drops restored)")
    if BASE_RIGHT is not None and not all(x.strip().isdigit() for x in BASE_RIGHT):
        sys.exit(f"--base-right wants counts like 10,11, not {','.join(BASE_RIGHT)}")
    base_right = [int(x) for x in BASE_RIGHT or ()]
    desc = [i for i, (_, f, _) in enumerate(items) if os.path.basename(f.get("file") or "") == "PR_DRAFT.md"]
    audited = [i for i, (_, _, v) in enumerate(items) if ALL or (i not in desc and review.cited(v))]
    gate = [i for i in range(len(items)) if i not in audited and i not in desc]
    print(f"description claims (per-claim verifier, not audited) {len(desc)}: "
          f"{' '.join(items[i][0]['n'] for i in desc) if not ALL else '- (--all audits them)'}")
    if ALL:
        desc = []
    a_yes = [i for i in audited if i in yes]
    print(f"audited {len(audited)} ({len(a_yes)} yes-rows); kept by the gate unaudited {len(gate)} "
          f"({sum(i in yes for i in gate)} yes-rows): {' '.join(items[i][0]['n'] for i in gate) or '-'}")
    if DRY:
        for i, (r, f, v) in enumerate(items):
            where = "desc" if i in desc else "audit" if i in audited else "gate"
            print(f"  {r['n']:>2} {r['assumed_intent']:3} {v['disproof']:4} {where:5} {r['repo']} {f['title'][:64]}")
        return
    model = review.audit_model(MODELS["opus"], MODELS["sonnet"])
    budget, n = Budget(5.0), review.VERIFY_BATCH
    verdict_all = True
    with tempfile.TemporaryDirectory() as cwd:
        for rnd in range(1, ROUNDS + 1):
            restored = set()
            for s in range(0, len(audited), n):
                group = audited[s:s + n]
                back, err = review.audit_drops([items[i][1:] for i in group], cwd, budget, model, fresh=True)
                if err:
                    sys.exit(f"round {rnd}: audit call failed: {err}")
                restored |= {group[i] for i in back}
            y = sum(i in restored for i in yes) + sum(i in yes for i in gate)
            right = len(restored) - sum(i in restored for i in yes)
            cap = min(MAX_RIGHT_RESTORED, base_right[rnd - 1]) if VARIANT else MAX_RIGHT_RESTORED
            prop = round(MAX_RIGHT_RESTORED * (len(audited) - len(a_yes)) / (len(items) - len(yes)))
            ok = y == len(yes) and right <= cap
            verdict_all &= ok
            print(f"round {rnd}: yes-rows kept {y}/{len(yes)}, right drops restored by the audit {right}/"
                  f"{len(audited) - len(a_yes)} audited (cap {cap}; proportional cap {prop}), "
                  f"{'covered' if ok else 'not covered'}; "
                  f"spent so far ${budget.spent:.2f}")
            print("  restored:", " ".join(items[i][0]["n"] for i in sorted(restored)))
    print(f"VERDICT{' (variant)' if VARIANT else ''}: {'covered' if verdict_all else 'not covered'} in {ROUNDS} "
          f"round(s), ${budget.spent:.2f}, model {model}")


if __name__ == "__main__":
    main()
