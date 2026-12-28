"""fvi_score.py RESULTS ARMS [--labels LABELS] [--out OUT] : score the 12-23 fvi registration (eval/NOTES 2026-12-23,
amendments 1-3) from fvi_run.py's results.json and the arm review.json files, against the stored rounds in the store.

$0, no model calls. Without --labels it prints the candidates (to be labelled blind). With --labels (JSON: candidate key
-> {"label": "held_up"|"refuted", "reason": ...}) it gives the registered figures.
Per run head: T = the stored incremental round's `incremental.files`; U = the base..head files (from the run host's clone)
not in T. A candidate is a kept finding of the full arm with severity critical/important whose file is in U (control: in
T) and which matches, by modelreplay.score (same file/line/wording rule), no finding of the stored incremental round
(kept incl. carried, or dropped, or its prior_dropped) or of the round it was incremental `from` (kept or dropped).
h = heads with >= 1 held_up candidate in U, as k of 20 (the registered bands) and k of n_run, Wilson 95% on n = 20.
Floor (amendment 2): pooled held_up-in-T per T file; a U loss is claimed only if held_up-in-U per U file is above it.
A head that ended budget_exhausted, coverage incomplete, unresolvable or unrun counts as not run; n stays 20."""
import argparse, json, math, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from crucible.modelreplay import score  # noqa: E402

N_DRAW = 20
SEV = ("critical", "important")
STORE = os.path.expanduser(os.environ.get("CRUCIBLE_HOME", "~/.crucible"))


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - w), 3), round(min(1.0, c + w), 3)]


def load(repo, sha):
    with open(os.path.join(STORE, "reviews", repo, sha, "review.json")) as fh:
        return json.load(fh)


def candidates(head, arm):
    repo, sha = head["id"].split("@", 1)
    st = load(repo, sha)
    inc = st["incremental"]
    prev = load(repo, inc["from"])
    T = set(inc.get("files") or [])
    files = set(head["files"])
    U = files - T
    refs = st.get("findings", []) + st.get("dropped", []) + inc.get("prior_dropped", []) \
        + prev.get("findings", []) + prev.get("dropped", [])
    out = []
    for i, f in enumerate(arm.get("findings", [])):
        if f.get("severity") not in SEV:
            continue
        side = "U" if f.get("file") in U else "T" if f.get("file") in T else None
        if side is None or any(score(r, f) is not None for r in refs):
            continue
        out.append({"key": f"{repo}@{sha[:10]}#{f.get('id') or i}", "side": side, "id": f.get("id"),
                    "severity": f.get("severity"), "file": f.get("file"), "line": f.get("line"),
                    "title": f.get("title"), "problem": f.get("problem")})
    return {"U_files": len(U), "T_files": len(T), "files": len(files), "stored_coverage_files": st["coverage"]["files"],
            "kept_full": len(arm.get("findings", [])),
            "kept_crit_imp": sum(f.get("severity") in SEV for f in arm.get("findings", [])),
            "candidates": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("results")
    ap.add_argument("arms")
    ap.add_argument("--labels")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    res = json.load(open(a.results))
    labels = json.load(open(a.labels)) if a.labels else None
    rows, not_run = [], []
    for h in res["heads"]:
        repo, sha = h["id"].split("@", 1)
        if h.get("status") != "run":
            not_run.append({"id": h["id"], "why": h.get("status"), "cost": h.get("cost", 0.0)})
            continue
        arm = json.load(open(os.path.join(a.arms, f"{repo}-{sha[:10]}.json")))
        if arm.get("budget_exhausted") or not (arm.get("coverage") or {}).get("complete"):
            not_run.append({"id": h["id"], "why": "not run (budget/coverage)", "cost": h.get("cost", 0.0)})
            continue
        rows.append(dict(id=h["id"], cost=h.get("cost", 0.0), **candidates(h, arm)))
    pre = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "fvi_1223_preflight.json")))
    out = {"n_draw": N_DRAW, "n_run": len(rows), "spent": res.get("spent"), "not_run_listed": not_run,
           "not_run_unresolvable": pre["unresolved"], "heads": rows}
    if labels is not None:
        for r in rows:
            for c in r["candidates"]:
                lab = labels.get(c["key"])
                if not lab:
                    sys.exit(f"no label for {c['key']}")
                c["label"], c["reason"] = lab["label"], lab.get("reason")
        held = lambda r, side: sum(c["side"] == side and c["label"] == "held_up" for c in r["candidates"])  # noqa: E731
        k = sum(held(r, "U") >= 1 for r in rows)
        hu, ht = sum(held(r, "U") for r in rows), sum(held(r, "T") for r in rows)
        fu, ft = sum(r["U_files"] for r in rows), sum(r["T_files"] for r in rows)
        u_rate, t_rate = (hu / fu if fu else 0.0), (ht / ft if ft else 0.0)
        band = "lever" if k >= 4 else "none" if k <= 1 else "answer-only"
        out["result"] = {
            "h_k": k, "h_of_20": f"{k}/20", "h_of_n_run": f"{k}/{len(rows)}", "h_wilson95_n20": wilson(k, N_DRAW),
            "held_up_U": hu, "U_files": fu, "U_per_file": round(u_rate, 4),
            "held_up_T": ht, "T_files": ft, "T_floor_per_file": round(t_rate, 4),
            "U_beats_floor": u_rate > t_rate,
            "held_up_U_per_round": round(hu / len(rows), 4) if rows else None,
            "candidates_U": sum(c["side"] == "U" for r in rows for c in r["candidates"]),
            "candidates_T": sum(c["side"] == "T" for r in rows for c in r["candidates"]),
            "band": band,
            "outcome": ("register one lever arm" if band == "lever" and u_rate > t_rate else
                        "noise (U not above floor): NOTES line + the peer reviewer answer, no lever" if band == "lever" else
                        "NOTES line + the peer reviewer answer only, no lever" if band == "answer-only" else
                        "no incremental loss found on the resolvable heads; NOTES line + the peer reviewer count"),
            "mde_sign_test": f"{k}/{len(rows)} heads with a held-up U finding vs the 10/12 bar"}
    text = json.dumps(out, indent=1)
    if a.out:
        with open(a.out, "w") as fh:
            fh.write(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
