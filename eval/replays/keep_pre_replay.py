"""keep_pre_replay.py [--clones DIR ...] [--cap USD] [--out FILE] : bars K1-K3 of the CRUCIBLE_KEEP_PRE registration
(eval/NOTES 2026-12-30 02:5x ET). PAID: two fresh per-finding verifier runs (knob on, knob off) of the 9 conceded
pre-existing drops pre_drops.py lists for 12-22..12-29 (7 "survived", 2 "refuted" by 028c14e's one-reader read).

Each id is taken from the earliest stored round that dropped it: its sha, base and verify tiers. The commit is checked
out into a temp repo that borrows a local clone's objects (anchoring.checkout; the clone is never touched), and the
verifier gets the same code region and change-scope line run_review builds. Differences from the stored call, on
purpose: every call is read-only (no_exec: a replay never runs a PR's code), fresh (no cache), and gets no PR draft
context (the stored round's draft text isn't kept for every round). The arms run one after another, so they never
share a cache entry. Stops before a call once the shared budget passes --cap."""
import argparse, glob, json, os, shutil, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from crucible import anchoring as A, diff as D, review as R  # noqa: E402
from crucible.util import Budget, Failed, git  # noqa: E402

sys.path.insert(0, HERE)
import pre_drops as P  # noqa: E402


def stored(store, ids):
    """id -> (repo, review record, dropped finding) from the earliest round (by `started`) that dropped it."""
    out = {}
    for p in sorted(glob.glob(os.path.join(store, "*", "*", "review.json"))):
        repo = p.split(os.sep)[-3]
        try:
            r = json.load(open(p))
        except (OSError, ValueError):
            continue
        for f in r.get("dropped") or []:
            if f.get("id") in ids and (f["id"] not in out or r.get("started", "") < out[f["id"]][1].get("started", "")):
                out[f["id"]] = (repo, r, f)
    return out


def run(store, clones, cap, ids=None):
    ids = ids or sorted(P.HAND)
    found, budget, rows = stored(store, set(ids)), Budget(cap), []
    for i in ids:
        if i not in found:
            rows.append({"id": i, "error": "not in store"}); continue
        repo, r, f = found[i]
        clone = A.locate(clones, r["sha"], r["base"])
        if not clone:
            rows.append({"id": i, "repo": repo, "error": "no local clone has the commits"}); continue
        tmp = tempfile.mkdtemp(prefix="keeppre-")
        try:
            co = A.checkout(clone, r["sha"], os.path.join(tmp, "repo"))
            files = D.parse(git(co, "diff", "--unified=5", "--no-color", f"{r['base']}..HEAD"))
            g = {k: v for k, v in f.items() if k != "verification"}
            code = R.region(co, r["sha"], g["file"], g["line"])
            scope = R.change_scope(r["base"], g, R.added_lines(files))
            row = {"id": i, "repo": repo, "sha": r["sha"][:10], "hand": P.HAND[i], "arms": {}}
            for arm, val in (("on", "1"), ("off", "0")):
                if budget.limit is not None and budget.spent >= cap:
                    row["arms"][arm] = {"error": f"cap ${cap} reached"}; continue
                os.environ["CRUCIBLE_KEEP_PRE"] = val
                before = budget.spent
                try:
                    v, trail = R.verify_tiered(g, code, co, budget, r.get("verify_tiers") or R.verify_tiers(R.MODELS["sonnet"]),
                                               fresh=True, no_exec=True, scope=scope)
                    row["arms"][arm] = {"keep": bool(v["keep"]), "confidence": v.get("confidence"),
                                        "tiers": [(t["model"], t["keep"], t.get("confidence")) for t in trail],
                                        "cost": round(budget.spent - before, 4), "evidence": (v.get("evidence") or "")[:400]}
                except Failed as e:
                    row["arms"][arm] = {"error": str(e)[:200]}
            rows.append(row)
        finally:
            os.environ.pop("CRUCIBLE_KEEP_PRE", None)
            shutil.rmtree(tmp, ignore_errors=True)
    return rows, budget.spent


def bars(rows):
    def kept(hand, arm):
        xs = [r["arms"].get(arm, {}).get("keep") for r in rows if r.get("hand") == hand]
        return sum(x is True for x in xs), sum(x is not None for x in xs)
    k1, k2, k3 = kept("survived", "on"), kept("refuted", "on"), kept("survived", "off")
    return {"K1_survived_kept_on": k1, "K1": k1[0] >= 5, "K2_refuted_kept_on": k2, "K2": k2[1] == 2 and k2[0] == 0,
            "K3_survived_dropped_off": (k3[1] - k3[0], k3[1]), "K3": k3[1] - k3[0] >= 5}


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument("--store", default=os.path.expanduser("~/.crucible/reviews"))
    a.add_argument("--clones", nargs="+", default=[os.path.expanduser("~/dev/oss-grind/work")])
    a.add_argument("--cap", type=float, default=3.0)
    a.add_argument("--out")
    o = a.parse_args(argv)
    rows, spent = run(o.store, A.find_clones(o.clones), o.cap)
    res = {"rows": rows, "spent_usd": round(spent, 4), "bars": bars(rows)}
    for r in rows:
        arms = " ".join(f'{k}={v.get("keep", v.get("error"))}' for k, v in r.get("arms", {}).items())
        print(f'{r["id"]}  {r.get("repo", "")}  hand={r.get("hand", "")}  {arms or r.get("error")}')
    print(json.dumps(res["bars"]), f"spent ${spent:.2f}")
    if o.out:
        json.dump(res, open(o.out, "w"), indent=1)
    return res


if __name__ == "__main__":
    main()
