"""holds_not_caused.py [--before YYYY-MM-DDTHH:MM:SS] : the rule behind eval/NOTES' "292 of 1579 upstream drops are worded
on causation, 46 of them also say the claim holds, and 74 drops were self-declared pre-existing" (2026-12-02 upstream
miss list entry). $0, store read only.

The rule is the one first run at 2026-12-02 07:51Z, recovered from that session's command and kept as it was
(including its flaws, listed below), so the counts can be reproduced:
  unit     = one entry of a stored review's `dropped` list (~/.crucible/reviews/*/*/review.json; CRUCIBLE_HOME overrides);
  group    = self when the path holds JROtto5__crucible, else upstream;
  field    = verification.evidence of the drop (the verifier's prose; not the title, problem or actions);
  causal   = CAUSAL_RX matches the evidence;
  holds    = causal and HOLDS_RX matches the evidence;
  declared = causal and the drop's non_blocking == "not caused by this change".
--before keeps reviews whose `started` (naive local time, compared as a string) is <= the stamp; with
2026-12-02T02:51:13 it reproduces 1579 / 292 / 46 / 74.

Flaws of the rule as first run, reported beside it, not fixed in it:
  - entries, not findings: a drop carried or re-verified across incremental rounds is counted once per round;
    `unique` dedupes by (repo, id);
  - `declared` is gated on CAUSAL_RX; `declared_any` counts the non_blocking field alone;
  - HOLDS_RX's `is real` has no word boundary, so it also matches "is really"; `holds_wb` adds the boundary;
  - a conditional "even if the gap is real, ..." matches as if it said the claim holds; `holds_gated` is holds_wb
    with at least one match that has no "even if" earlier in its own sentence (sentence = text after the last
    . ; ! or ? followed by a space or the end, before the match). Its `unique` figure (deduped, word-bounded, not
    conditional) is the rate to quote and the one the peer reviewer agreed to run (exchange 2026-12-03)."""
import glob, json, os, re, sys
from collections import Counter

CAUSAL_RX = re.compile(r"pre-existing|not caused by|baseline (?:behaved|had|already)|same (?:way|behaviou?r) before|"
                       r"not a regression|predates", re.I)
HOLDS_RX = re.compile(r"claim (?:still )?holds|is real|the (?:first half|defect) holds|the drop is real|real but", re.I)
HOLDS_WB_RX = re.compile(r"claim (?:still )?holds|\bis real\b|the (?:first half|defect) holds|the drop is real|\breal but\b",
                         re.I)
EVEN_IF_RX = re.compile(r"\beven if\b", re.I)
NOT_CAUSED = "not caused by this change"


def unconditional_hold(ev):
    """True when some word-bounded holds match in `ev` has no "even if" earlier in its own sentence."""
    for mt in HOLDS_WB_RX.finditer(ev):
        head = ev[:mt.start()]
        sentence = re.split(r"[.;!?](?:\s|$)", head)[-1]   # a dot inside util.py or 1.5 doesn't end a sentence
        if not EVEN_IF_RX.search(sentence):
            return True
    return False


def count(home, before=None):
    """Counter keyed (group, measure) over the store at `home`; measures as in the module docstring."""
    c, seen = Counter(), set()
    for p in sorted(glob.glob(os.path.join(home, "reviews", "*", "*", "review.json"))):
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        if before and (r.get("started") or "9") > before:   # a record with no start can't be placed: left out
            continue
        grp = "self" if "JROtto5__crucible" in p else "upstream"
        repo = r.get("repo") or p.split(os.sep)[-3]
        for x in r.get("dropped") or []:
            ev = (x.get("verification") or {}).get("evidence") or ""
            causal = bool(CAUSAL_RX.search(ev))
            flags = {"dropped": True, "causal": causal, "holds": causal and bool(HOLDS_RX.search(ev)),
                     "holds_wb": causal and bool(HOLDS_WB_RX.search(ev)),
                     "holds_gated": causal and unconditional_hold(ev),
                     "declared": causal and x.get("non_blocking") == NOT_CAUSED,
                     "declared_any": x.get("non_blocking") == NOT_CAUSED}
            key = (repo, x.get("id"))
            for k, on in flags.items():
                if on:
                    c[grp, k] += 1
                    if (k, key) not in seen:
                        seen.add((k, key)); c[grp, k + " unique"] += 1
    return c


def main(argv):
    before = None
    if argv[1:2] == ["--before"] and len(argv) == 3:
        before = argv[2]
    elif len(argv) != 1:
        sys.exit("usage: holds_not_caused.py [--before YYYY-MM-DDTHH:MM:SS]")
    c = count(os.environ.get("CRUCIBLE_HOME", os.path.expanduser("~/.crucible")), before)
    print(f"store: reviews started <= {before or 'any time'} (naive local time)")
    for grp in ("upstream", "self"):
        g = lambda k: f"{c[grp, k]} ({c[grp, k + ' unique']} unique)"
        print(f"{grp}: drops {g('dropped')}; causation-worded {g('causal')}; of those, holds {g('holds')}"
              f" [word-bounded: {g('holds_wb')}; not after even-if: {g('holds_gated')}],"
              f" self-declared {g('declared')}; non_blocking '{NOT_CAUSED}' on any"
              f" drop {g('declared_any')}")


if __name__ == "__main__":
    main(sys.argv)
