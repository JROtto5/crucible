"""keep_confirmed.py upstream | train RUN... : the $0 reach replay of "keep a drop whose verifier confirmed the mechanism"
(eval/NOTES 2026-12-03, pre-registered before this file existed). Store read only.

Rule, as registered: the unit is one entry of a review's `dropped` list (findings only; `nits_dropped` is not read),
deduped by (repo, id) upstream and by (PR, id) on TRAIN. The field is `verification.evidence`. A drop is *confirmed*
when CONFIRM_RX matches with at least one match that has no "even if" earlier in its own sentence. CONFIRM_RX is
holds_not_caused.py's word-bounded holds pattern plus the mechanism/claim wording below. Any drop reason counts.

  upstream     ~/.crucible/reviews (CRUCIBLE_HOME overrides), JROtto5__crucible left out; rate per stored review.
  train RUN..  ReviewBench .try-agent-RUN/out/*/review.json (RB overrides ~/rb-work/ReviewBench); refuses any key of
               the sealed held-out 50 or FINAL 84; rate per PR-run. A drop in the file of a high golden item that the
               run's judge output left uncovered is tagged `missed-file #i`; that tag only points the hand read, it is
               not a reach credit.
Each confirmed drop prints in a fixed order (store path, then id), so the hand read of the first 20 is not chosen."""
import glob, json, os, re, sys

HOLDS_WB = (r"claim (?:still )?holds|\bis real\b|the (?:first half|defect) holds|the drop is real|\breal but\b")
MECH = (r"\bmechanism (?:is )?(?:accurate|correct|real|confirmed)\b|\bmechanism holds\b|"
        r"\b(?:claim|defect) is (?:accurate|confirmed)\b")
CONFIRM_RX = re.compile(HOLDS_WB + "|" + MECH, re.I)
EVEN_IF_RX = re.compile(r"\beven if\b", re.I)


def first_confirming(ev):
    """The first CONFIRM_RX match in `ev` with no "even if" earlier in its own sentence, or None."""
    for mt in CONFIRM_RX.finditer(ev or ""):
        sentence = re.split(r"[.;!?](?:\s|$)", ev[:mt.start()])[-1]   # util.py or 1.5 doesn't end a sentence
        if not EVEN_IF_RX.search(sentence):
            return mt
    return None


def confirmed(ev):
    """True when some CONFIRM_RX match in `ev` passes the even-if gate."""
    return first_confirming(ev) is not None


def reason(x):
    """The drop's stated reason: its non_blocking field, else the evidence from the first confirming match on."""
    if x.get("non_blocking"):
        return str(x["non_blocking"])
    ev = (x.get("verification") or {}).get("evidence") or ""
    mt = first_confirming(ev)
    return re.sub(r"\s+", " ", ev[mt.start() if mt else 0:])[:160]


def scan(paths, key_of, tags_of=lambda p, x: ""):
    """(reviews read, rows) over review.json `paths`; one row per unique confirmed drop, in path then id order."""
    rows, seen, n = [], set(), 0
    for p in sorted(paths):
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        n += 1
        for x in sorted(r.get("dropped") or [], key=lambda x: str(x.get("id"))):
            k = (key_of(p, r), x.get("id"))
            if k in seen or not confirmed((x.get("verification") or {}).get("evidence")):
                continue
            seen.add(k)
            rows.append({"key": k[0], "id": x.get("id"), "started": r.get("started"), "sev": x.get("severity"),
                         "at": f"{x.get('file')}:{x.get('line')}", "title": (x.get("title") or "")[:110],
                         "why": reason(x), "tag": tags_of(p, x)})
    return n, rows


def upstream(home):
    paths = [p for p in glob.glob(os.path.join(home, "reviews", "*", "*", "review.json")) if "JROtto5__crucible" not in p]
    return scan(paths, lambda p, r: r.get("repo") or p.split(os.sep)[-3])


def train(rb, runs):
    sealed = set()
    for name in ("heldout50", "final84"):
        sealed |= set(json.load(open(f"{rb}/corpus/{name}/SEAL.json"))["keys"])
    n, rows = 0, []
    for run in runs:
        missed = {}   # pr_key -> {file: [golden index]} for high tp items the run's judge left uncovered
        for p in json.load(open(f"{rb}/runs/{run}/scoring/results.details.json")):
            assert p["pr_key"] not in sealed, p["pr_key"]
            cov = {i for c in p["candidate_findings"] for i in (c.get("covered_golden_indices") or [])}
            g = json.load(open(f"{rb}/golden/{p['pr_key']}.json"))["findings"]
            for i, x in enumerate(g):
                if x.get("tp_fp") == "tp" and str(x.get("severity", "")).lower() == "high" and i not in cov:
                    missed.setdefault(p["pr_key"], {}).setdefault(x.get("file"), []).append(i)
        paths = glob.glob(f"{rb}/.try-agent-{run}/out/*/review.json")
        for p in paths:
            assert p.split(os.sep)[-2] not in sealed, p
        pk = lambda p: p.split(os.sep)[-2]
        tag = lambda p, x: " ".join(f"missed-file #{i}" for i in missed.get(pk(p), {}).get(x.get("file"), []))
        k, r = scan(paths, lambda p, _r: f"{run}/{pk(p)}", tag)
        n += k; rows += r
    return n, rows


def report(n, rows, unit):
    for x in rows:
        print(f"{x['key']} {x['id']} {x['sev']} {x['at']} {x['title']}" + (f"  [{x['tag']}]" if x["tag"] else ""))
        print(f"    why: {x['why']}")
    rate = len(rows) / n if n else 0.0
    print(f"\n{unit}s read {n}; unique confirmed drops {len(rows)}; per {unit} {rate:.2f} (G3 bar <= 0.50)")


def main(argv):
    if argv[1:2] == ["upstream"] and len(argv) == 2:
        report(*upstream(os.environ.get("CRUCIBLE_HOME", os.path.expanduser("~/.crucible"))), "review")
    elif argv[1:2] == ["train"] and len(argv) > 2:
        report(*train(os.path.expanduser(os.environ.get("RB", "~/rb-work/ReviewBench")), argv[2:]), "PR-run")
    else:
        sys.exit("usage: keep_confirmed.py upstream | keep_confirmed.py train RUN...")


if __name__ == "__main__":
    main(sys.argv)
