"""prior_open_log.py SINCE : what CRUCIBLE_PRIOR_OPEN did in the full rounds that started at or after SINCE
("YYYY-MM-DDTHH:MM", store local time). $0, store and git reads only (eval/NOTES, "First record").

For each done review in the window: its mode (incremental when it has incremental.from, else full) and, for a full
round, the prior as prior_open chose it *at run time*: walking the branch's branches.json order newest first, skipping
this sha, the first review that is done and finished before this round started (a review that finished later was not
done then; prior_open today would take it, so a replay must cut it). Then the count reopen_prior would reopen from
that prior, read from the local clone (vanish_split.CLONES). A round is *not replayed* (reopen=-, counted apart, never
as 0) when its project has no clone or the prior's or the round's commit is missing from the clone: an amend never pushed is in no
clone but was in the checkout the review ran in, so prior_open may have reopened its findings.
The stored `prior_open` key is written only when something was reopened: null agrees with a replayed 0 but can't
confirm it; a non-null value checks the replay. Reviews: ~/.crucible (CRUCIBLE_HOME to override)."""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from crucible.review import reopen_prior  # noqa: E402
from vanish_split import CLONES, S, load  # noqa: E402


def runtime_prior(hist, sha, started, recs):
    """The prior prior_open saw when `sha`'s round started: walking `hist` (branches.json, oldest first) newest first,
    skipping `sha`, the first done review that finished before `started`. Not cut at `sha`'s slot: a re-review of an
    older sha keeps its first slot, and prior_open skips only `sha` itself. None when there is none."""
    for prev in reversed(hist):
        if prev == sha:
            continue
        r = recs.get(prev)
        if r and r.get("status") == "done" and r.get("finished") and r["finished"] < started:
            return prev
    return None


def blob(repo, sha, path):
    p = subprocess.run(["git", "-C", repo, "show", f"{sha}:{path}"], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def in_clone(repo, sha):
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0


def rows(since, store=S, clones=CLONES):
    """[(project, branch, sha, mode, prior, n, note, stored)]: n None when not replayed (note says why)."""
    out = []
    for bj in sorted(os.listdir(os.path.join(store, "projects"))):
        branches = load(os.path.join(store, "projects", bj, "branches.json")) or {}
        rd = os.path.join(store, "reviews", bj)
        recs = {s: load(os.path.join(rd, s, "review.json")) for s in (os.listdir(rd) if os.path.isdir(rd) else [])}
        for branch, hist in branches.items():
            for sha in hist:
                r = recs.get(sha)
                if not r or r.get("status") != "done" or (r.get("started") or "") < since:
                    continue
                if (r.get("incremental") or {}).get("from"):
                    out.append((bj, branch, sha, "incremental", None, None, "", r.get("prior_open")))
                    continue
                prev = runtime_prior(hist, sha, r["started"], recs)
                repo, n, note = clones.get(bj), None, ""
                if not prev:
                    n = 0                       # nothing to reopen from
                elif not repo:
                    note = "no clone"
                elif not in_clone(repo, prev):
                    note = "prior not in clone"
                elif not in_clone(repo, sha):
                    note = "round not in clone"     # every new blob None would read as a replayed 0
                else:
                    answered = set(load(os.path.join(rd, prev, "answers.json")) or {})
                    n = len(reopen_prior(recs[prev].get("findings") or [], answered, prev,
                                         lambda p: blob(repo, prev, p), lambda p: blob(repo, sha, p)))
                out.append((bj, branch, sha, "full", prev, n, note, r.get("prior_open")))
    return out


def summary(rs, since):
    full = [r for r in rs if r[3] == "full"]
    return (f"done reviews since {since}: {len(rs)}; full {len(full)}, incremental {len(rs) - len(full)}; "
            f"reopened (replayed) {sum(r[5] for r in full if r[5] is not None)}; "
            f"full rounds not replayed (not counted) {sum(1 for r in full if r[5] is None)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    rs = rows(sys.argv[1])
    for bj, branch, sha, mode, prev, n, note, stored in rs:
        print(f"{bj}\t{branch}\t{sha[:10]}\t{mode}\tprior={prev[:10] if prev else '-'}\t"
              f"reopen={'-' if n is None else n}{f' ({note})' if note else ''}\tstored={json.dumps(stored)}")
    print(summary(rs, sys.argv[1]))
