#!/usr/bin/env python3
"""crucible: an independent, evidence-first reviewer for upstream open-source contributions.

  crucible review  [REPO] [--base REF] [--budget USD] [--force]   checks → scanners → review → verification
  crucible status  [REPO]                                         verdict + readiness for the current HEAD
  crucible answer  ID fixed|refuted|deferred|declined "note" [--repo R] [--any-branch]
  crucible learn   [REPO]                                         maintainer rules + house style from merged PRs
  crucible prep    [REPO]                                         likely maintainer questions → PREP.md
  crucible polish  [REPO]                                         PR_DRAFT.md → PR_DRAFT.polished.md in house style
  crucible reply   PR_URL [--repo R]                              draft answers to review comments → REPLIES.md
  crucible vote    ID up|down "reason" [--repo R]                 feedback; down-votes become memory proposals
  crucible remember PROJECT "lesson"                              curated repeat-mistakes memory
  crucible proposals PROJECT [--accept N]                         review proposed memory entries
  crucible doctor  [--live]                                       what's missing: CLI, login, git, gh
  crucible demo    [DIR]                                          a tiny sample repo with one change, to try review on
  crucible eval    [--cases ...] [--split S] [--no-tiers] [--label L] score the reviewer on fixtures (eval/)
  crucible routing-replay [--include-self]                        what cost-routing rules would lose, on stored reviews
  crucible anchor-replay --clones DIR [--per-class N] [--votes N] verifier with vs without the reviewer's argument
  crucible model-replay --clones DIR [--models opus sonnet] [--rounds N]  reviewer models on stored rounds, scored by answers
  crucible stats   [--project P] [--since T] [--until T] [--include-self] [--json]  real-PR precision, held up with its 95% interval

The CLI never pushes, comments, approves or posts. A human submits. (action.yml, the GitHub Action, posts
the report as a PR comment when a workflow uses it.)"""
import argparse, datetime as dt, fcntl, os, re, sys
from . import __version__
from . import util
from .util import Failed, HOME, MODELS, local_stamp, project_dir, project_key, read_json, write_json

# stop before any work when the Claude Code CLI is missing (a stored verdict is still readable with `crucible status`)
MODEL_CMDS = {"review", "learn", "prep", "polish", "reply", "eval", "anchor-replay", "model-replay"}


def _p(repo):
    return os.path.abspath(repo)


def cmd_review(a):
    from .review import run_review
    try:
        run_review(_p(a.repo), a.base, a.force, a.budget, a.author, a.draft, a.base_checks, a.offline, a.skip_checks,
                   full=a.full, fresh=a.fresh, no_tiers=a.no_tiers, route=a.route or None, no_exec=a.no_exec,
                   nits=a.nits or None, lens=getattr(a, "lens", False), small_tier=getattr(a, "small_tier", None))
    except Failed as e:
        sys.exit(f"crucible: {e}")
    if getattr(a, "lens", False):                      # a lens prints its findings file, not the readiness report
        from .review import load
        d = load(_p(a.repo))[2]
        p = os.path.join(d, "lens.json")
        print(p)
        lj = read_json(p) or {}
        sys.exit(0 if lj.get("status") == "done" else 3)
    return cmd_status(a)


def cmd_status(a):
    from .review import load, load_waivers, report, verdict, waiver_key
    project, sha, d, rev, ans = load(_p(a.repo))
    if not rev:
        print(f"NO REVIEW for HEAD {sha[:10]}. Run: crucible review {a.repo}")
        sys.exit(2)
    txt = report(rev, ans, load_waivers(project, waiver_key(_p(a.repo))))
    open(os.path.join(d, "report.md"), "w", encoding="utf-8").write(txt)
    print(txt)
    print(f"(report: {os.path.join(d, 'report.md')})")
    v = verdict(rev, ans)[0]
    sys.exit(0 if v == "GREEN" else 1)


def cmd_answer(a):
    from .review import load, verdict
    project, sha, d, rev, ans = load(_p(a.repo))
    via = None
    if not rev or rev.get("status") != "done" or a.id not in {f["id"] for f in rev["findings"]}:
        # the usual case is a fix committed before answering: the finding lives on a first-parent ancestor's review.
        # After a rebase or on another branch it lives on a commit off that line: then the project's newest stored
        # review that has it is used (21:00 ET check-in 12-03: a rebased PR's finding needed a hand-made worktree)
        head = (f"HEAD's review is {rev.get('status') or 'incomplete'}" if rev and rev.get("status") != "done"
                else f"HEAD's review has no finding {a.id}" if rev else "HEAD has no review")
        anc = _answer_ancestor(_p(a.repo), project, a.id)
        if anc:
            n, sha, d, rev = anc
            via = f"{sha[:10]} (HEAD~{n})"
        else:
            hit = _answer_stored(_p(a.repo), project, a.id, sha)
            if not hit:
                sys.exit(f"{head}, and no stored review of {project} has finding {a.id} "
                         "(a new commit needs a new review)")
            sha, d, rev, others, where = hit
            if where != "this branch" and not getattr(a, "any_branch", False):
                # ids are file + title, so a sibling branch's review can share one (self-review review171); a detached
                # HEAD can't tell its own rebased-away commit from another PR's head, so it asks too (review172)
                sys.exit(f"{head}. The newest stored review with {a.id} is {sha[:10]}, "
                         + ("which may be another PR's (detached HEAD: no branch history to check)" if where == "detached HEAD"
                            else "from another branch (in neither this branch's review history nor HEAD's ancestry)")
                         + ". Pass --any-branch to answer it there.")
            via = (f"{sha[:10]} ({where}: not on HEAD's last {ANSWER_ANCESTORS} first-parent commits"
                   + (f"; newest of {others + 1} stored reviews with it" if others else "") + ")")
        # carry_forward only reads the last reviewed commit and drops answers whose cited lines changed, so no promise
        print(f"{head}; answering on the review of {via}. HEAD still needs its own completed review; the answer "
              "reaches it only if that is the last reviewed commit and the cited lines are unchanged.")
    with open(os.path.join(d, ".lock"), "w") as lock:   # run_review's lock: its final write would race this rewrite
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(f"a review of {sha[:10]} is running; answer {a.id} after it finishes (nothing was written)")
        now = read_json(os.path.join(d, "review.json"))     # a review may have finished since it was read above
        if now != rev:
            if not now or a.id not in {f.get("id") for f in now.get("findings") or []}:
                sys.exit(f"the review of {sha[:10]} changed while answering and no longer has {a.id} "
                         "(nothing was written); run `crucible status` and answer again")
            rev = now
        ans = dict(read_json(os.path.join(d, "answers.json"), {}) or {})   # another answer may have written since
        ans[a.id] = {"disposition": a.disposition, "note": a.note, "at": dt.datetime.now().isoformat(timespec="seconds")}
        write_json(os.path.join(d, "answers.json"), ans)
        v = verdict(rev, ans)[0]
        if rev and rev.get("verdict") != v:   # review.json's stored verdict follows the answers (377bc85 set it at write only)
            rev["verdict"] = v
            write_json(os.path.join(d, "review.json"), rev)
    print(f"{a.id} → {a.disposition}. Verdict now {v}" + (f" for {via}, not HEAD" if via else ""))


ANSWER_ANCESTORS = 10


def _answer_ancestor(repo, project, fid):
    """(n, sha, dir, review) of the nearest first-parent ancestor whose completed review has finding fid."""
    from . import review as V
    from .util import git
    shas = git(repo, "rev-list", "--first-parent", "-n", str(ANSWER_ANCESTORS + 1), "HEAD", check=False).split()
    for n, sha in enumerate(shas[1:], 1):
        d = os.path.join(V.HOME, "reviews", project, sha)
        rev = read_json(os.path.join(d, "review.json"))
        if rev and rev.get("status") == "done" and fid in {f["id"] for f in rev["findings"]}:
            return n, sha, d, rev
    return None


def _answer_stored(repo, project, fid, head):
    """(sha, dir, review, others, where) of the project's newest completed review with finding fid; others = how many
    more stored reviews have it; where = "this branch" when it is in this branch's review history (branches.json)
    or HEAD's ancestry, which is preferred, else "ANOTHER BRANCH", or "detached HEAD" when HEAD is detached: every detached checkout is
    recorded under one key, and branch_history keeps only HEAD's ancestors there, so a rebased-away commit can't be
    told from another PR's head.
    Ids come from file + title, so a finding raised again on a rebased commit keeps its id, but the same id can also
    sit on another branch's review (self-review review170): this branch's newest wins over any other branch's. Newest
    is by `finished`, else `started`; a review with neither sorts oldest. None when no review has it."""
    from . import review as V
    root = os.path.join(V.HOME, "reviews", project)
    hist = set(V.branch_history(repo, project, head) or [])
    hits = []
    for sha in (os.listdir(root) if os.path.isdir(root) else []):
        d = os.path.join(root, sha)
        rev = read_json(os.path.join(d, "review.json"))
        if rev and rev.get("status") == "done" and fid in {f.get("id") for f in rev.get("findings") or []}:
            # this branch's own reviews, then HEAD's other ancestors (e.g. a merged PR's), then the rest (review172)
            hits.append((2 if sha in hist else 1 if V.is_ancestor(repo, sha, head) else 0, local_stamp(rev.get("finished") or rev.get("started") or ""), sha, d, rev))
    if not hits:
        return None
    hits.sort(key=lambda h: h[:3])
    mine, _, sha, d, rev = hits[-1]
    detached = V.git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False) == "HEAD"
    return sha, d, rev, len(hits) - 1, "this branch" if mine else "detached HEAD" if detached else "ANOTHER BRANCH"


def cmd_waive(a):
    from .review import load, waiver_key, waivers_path
    project, sha, d, rev, ans = load(_p(a.repo))
    if not rev or rev.get("status") != "done":
        sys.exit("no completed review for this HEAD")
    items = {i["item"] for i in rev["readiness"]["items"]}
    if a.item not in items:
        sys.exit(f"unknown readiness item {a.item!r}; one of: {sorted(items)}")
    if len(a.reason.strip()) < 20:
        sys.exit("give a real reason (20+ characters): it is printed in the report")
    key = waiver_key(_p(a.repo))
    allw = read_json(waivers_path(project), {}) or {}
    allw.setdefault(key, {})[a.item] = a.reason.strip()
    write_json(waivers_path(project), allw)
    print(f"waived {a.item!r} on detached commit {sha[:10]} (a new commit needs its own waiver)"
          if key.startswith("HEAD@") else f"waived {a.item!r} on branch {key}")


def cmd_learn(a):
    from .learn import run_learn
    try:
        run_learn(_p(a.repo), a.prs, style=not a.no_style)
    except Failed as e:
        sys.exit(f"crucible: {e}")


def cmd_prep(a):
    from .assist import run_prep
    run_prep(_p(a.repo))


def cmd_polish(a):
    from .style import polish
    polish(_p(a.repo), project_key(_p(a.repo)))


def cmd_reply(a):
    from .assist import run_reply
    run_reply(a.url, a.repo)


def cmd_vote(a):
    project = project_key(_p(a.repo))
    with open(os.path.join(HOME, "votes.jsonl"), "a") as fh:
        import json
        fh.write(json.dumps({"project": project, "id": a.id, "vote": a.vote, "reason": a.reason,
                             "at": dt.datetime.now().isoformat(timespec="seconds")}) + "\n")
    if a.vote == "down":                       # a proposal, not a rule: one bad vote must not silence a class forever
        with open(os.path.join(project_dir(project), "proposals.md"), "a", encoding="utf-8") as fh:
            fh.write(f"- {dt.date.today()} ({a.id}): do not flag: {a.reason}\n")
        print(f"recorded; proposed memory entry (accept with: crucible proposals {project} --accept N)")
    else:
        print("recorded")


def cmd_remember(a):
    with open(os.path.join(project_dir(a.project.replace("/", "__")), "memory.md"), "a", encoding="utf-8") as fh:
        fh.write(f"- {dt.date.today()}: {a.lesson}\n")
    print("remembered")


def cmd_doctor(a):
    from . import doctor
    rows = doctor.check()
    print(doctor.report(rows))
    failed = any(s == doctor.FAIL for s, _, _ in rows)
    if a.live and failed:
        print("(--live skipped: fix the problems above first)")
    elif a.live:
        live = doctor.live(doctor.default_models())
        print("\n" + doctor.report(live))
        failed = any(s == doctor.FAIL for s, _, _ in live)
    if failed:
        sys.exit(1)


def cmd_demo(a):
    from . import demo
    try:
        d = demo.make(a.dir)
    except (FileExistsError, OSError) as e:
        sys.exit(f"crucible: {e}")
    print(f"demo repo: {d} (branch {demo.BRANCH}, one commit on top of main, PR text in PR_DRAFT.md)\n\n"
          f"next:\n  crucible review {a.dir} --offline --budget 1\n\n"
          "--offline skips the GitHub lookups this local repo has no remote for; --budget caps the spend in USD.")


def cmd_eval(a):
    from .evalrun import run_eval
    run_eval(a)


def cmd_proposals(a):
    proj = a.project.replace("/", "__")
    p = os.path.join(project_dir(proj), "proposals.md")
    items = [l for l in (open(p, encoding="utf-8", errors="replace").read().split("\n") if os.path.exists(p) else []) if l.startswith("- ")]
    if a.accept:
        i = a.accept - 1
        if not 0 <= i < len(items):
            sys.exit("no such proposal")
        with open(os.path.join(project_dir(proj), "memory.md"), "a", encoding="utf-8") as fh:
            fh.write(items[i].replace(": do not flag:", ": DO NOT flag:", 1) + "\n")
        items.pop(i)
        open(p, "w", encoding="utf-8").write("\n".join(items) + ("\n" if items else ""))
        print("accepted into memory")
        return
    for n, l in enumerate(items, 1):
        print(f"{n}. {l[2:]}")
    if not items:
        print("no proposals")


def cmd_routing_replay(a):
    from . import routing
    print(routing.replay_report(routing.replay(os.path.join(HOME, "reviews"), include_self=a.include_self)))


def cmd_anchor_replay(a):
    from . import anchoring
    rows, skipped = anchoring.run(os.path.join(HOME, "reviews"), a.clones, a.per_class, a.jobs, a.budget,
                                  a.include_self, a.votes)
    print(anchoring.report(rows, skipped, a.votes))


def cmd_model_replay(a):
    from . import modelreplay
    models = [MODELS.get(m, m) for m in a.models]
    rows, skipped, spent = modelreplay.run(os.path.join(HOME, "reviews"), a.clones, models, a.rounds, a.budget, a.include_self,
                                    log=lambda m: print(m, file=sys.stderr), fresh=a.fresh, exclude=a.exclude)
    print(modelreplay.report(rows, skipped, models, spent))


def _sha_prefix(v):
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", v):
        raise argparse.ArgumentTypeError(f"not a commit prefix of 7 or more hex characters: {v!r}")
    return v.lower()


def _positive_int(v):
    """argparse type: an integer of at least 1."""
    try:
        n = int(v)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"expected a whole number of at least 1, got {v!r}")
    return n


def _iso_time(v):
    """argparse type: a local ISO date or date-time, normalized to the form stored reviews use (2026-11-07T05:15:00)."""
    try:
        t = dt.datetime.fromisoformat(v.replace(" ", "T"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date or date-time: {v!r} (use YYYY-MM-DD or YYYY-MM-DDTHH:MM)")
    if t.tzinfo:
        raise argparse.ArgumentTypeError("give a local time without a zone: stored stamps are converted to this box's zone")
    return t.isoformat(timespec="seconds")


def cmd_stats(a):
    from . import stats
    if a.since and a.until and a.until <= a.since:
        sys.exit(f"crucible stats: --until ({a.until}) must be after --since ({a.since})")
    s = stats.collect(os.path.join(HOME, "reviews"), include_self=a.include_self, project=a.project, since=a.since,
                      until=a.until)
    print(stats.to_json(s) if a.json else stats.report(s))


def main(argv=None):
    p = argparse.ArgumentParser(prog="crucible", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    s = p.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("review", help="checks, scanners, model review and per-finding verification of HEAD vs its base")
    r.add_argument("repo", nargs="?", default=".")
    r.add_argument("--base", help="branch or commit the PR targets (default: the upstream default branch)")
    r.add_argument("--force", action="store_true", help="review this commit again even if it was reviewed with the same "
                   "base and draft (cached results are reused; see --fresh)")
    r.add_argument("--budget", type=float, help="stop making model calls once this many USD are spent")
    r.add_argument("--author", help="model(s) that wrote the change, ids or opus/sonnet/fable/haiku, comma-separated "
                   "(added to what Co-Authored-By trailers say; pass it when the checkout has no PR history)")
    r.add_argument("--draft", help="path to the PR description draft (default PR_DRAFT.md in the repo)")
    r.add_argument("--base-checks", action="store_true", help="re-run failing checks on the base to spot pre-existing failures")
    r.add_argument("--skip-checks", action="store_true", help="don't run the project's lint/test commands (the "
                   "verifier may still run probes; see --no-exec)")
    r.add_argument("--no-exec", action="store_true", help="run nothing from the checkout: implies --skip-checks, and "
                   "the verifier only reads (no node/npm/python/pytest probes). For sandboxes and untrusted code "
                   "(also CRUCIBLE_NO_EXEC=1)")
    r.add_argument("--offline", action="store_true", help="no GitHub or remote calls (readiness skips the issue, "
                   "claim and open-PR checks, and the default base isn't checked against the remote's HEAD)")
    r.add_argument("--full", action="store_true", help="review the whole change, not just what changed since the last review")
    r.add_argument("--fresh", action="store_true", help="redo the review and bypass the review/verification cache (--force alone reuses it, so verdicts are stable)")
    r.add_argument("--no-tiers", action="store_true", help="verify with the verifier model alone, no cheap tier first (the default verifier, Haiku, is already alone; this matters with CRUCIBLE_VERIFY_MODEL set)")
    r.add_argument("--nits", action="store_true", help="also report verified non-blocking nits as a separate tier (they "
                   "never change the verdict; CRUCIBLE_NITS=1; their verification is capped by CRUCIBLE_NITS_MAX_USD, "
                   "default $0.75). With a --budget, a review that spent at most half of it also gets a nit-only "
                   "second look at each pass (CRUCIBLE_NITS_SWEEP=0 turns it off, =1 runs it without a budget; "
                   "capped by CRUCIBLE_NITS_SWEEP_USD, default $0.75), and, before verification, a second look for "
                   "blocking bugs the passes missed, whose findings are verified like the others (CRUCIBLE_BUG_SWEEP=0 "
                   "turns it off, =1 runs it without a budget; capped by CRUCIBLE_BUG_SWEEP_USD, default $0.60; off when "
                   "the second review seat ran (CRUCIBLE_SEATS=2), unless =1)")
    r.add_argument("--lens", action="store_true", help="run as one lens inside another reviewer: code findings only "
                   "(no PR-description, readiness or house-style items), each with a stable id, file:line and wrong_if, "
                   "written to lens.json (its path is printed; exit 3 if the review failed). Implies --offline and the "
                   "small tier")
    r.add_argument("--small-tier", dest="small_tier", action="store_true", default=None,
                   help="cap a change under 200 changed lines at $1 with no nit sweep (default: on with --lens; "
                        "CRUCIBLE_SMALL_TIER=1/0)")
    r.add_argument("--no-small-tier", dest="small_tier", action="store_false")
    r.add_argument("--route", action="store_true", help="route by change type: a docs/PR-text-only round gets one cheaper "
                   "pass (also CRUCIBLE_ROUTE=1); see `crucible routing-replay`")
    st = s.add_parser("status", help="print the stored report for HEAD (exit 0 when GREEN)")
    st.add_argument("repo", nargs="?", default=".")
    an = s.add_parser("answer", help="answer a finding on HEAD's review (else the nearest reviewed "
                                         "ancestor's, else the project's newest stored review with it); the verdict is recomputed")
    an.add_argument("id", help="finding id, e.g. CR-1a2b3c4d")
    an.add_argument("disposition", choices=["fixed", "refuted", "deferred", "declined"],
                    help="fixed: changed in a commit. refuted: the claim is false (wrong premise, doesn't apply here). "
                         "deferred: true, done later. declined: true, but you won't change it (a deliberate trade-off). "
                         "stats counts fixed/deferred/declined as held up, so a disputed finding is refuted, never declined")
    an.add_argument("note", help="the evidence: the fixing commit, or why the claim is wrong")
    an.add_argument("--any-branch", action="store_true",
                    help="when no review on this branch's line has the id, allow answering the newest stored review "
                         "that has it from another branch (or any, on a detached HEAD)")
    an.add_argument("--repo", default=".")
    wv = s.add_parser("waive", help="mark a readiness item as not applicable, with a reason shown in the report"); wv.add_argument("item"); wv.add_argument("reason"); wv.add_argument("--repo", default=".")
    le = s.add_parser("learn", help="learn maintainer rules and house style from the project's merged PRs")
    le.add_argument("repo", nargs="?", default=".")
    le.add_argument("--prs", type=int, default=25, help="merged PRs to read (default 25)")
    le.add_argument("--no-style", action="store_true", help="rules only, skip the house-style pass")
    pr = s.add_parser("prep", help="likely maintainer questions for this change, into PREP.md")
    pr.add_argument("repo", nargs="?", default=".")
    po = s.add_parser("polish", help="rewrite PR_DRAFT.md in the house style, into PR_DRAFT.polished.md")
    po.add_argument("repo", nargs="?", default=".")
    rp = s.add_parser("reply", help="draft answers to a PR's review comments, into REPLIES.md (never posts)")
    rp.add_argument("url", help="the pull request URL"); rp.add_argument("--repo")
    vo = s.add_parser("vote", help="thumbs up/down on a finding; a down-vote becomes a memory proposal")
    vo.add_argument("id"); vo.add_argument("vote", choices=["up", "down"]); vo.add_argument("reason")
    vo.add_argument("--repo", default=".")
    rm = s.add_parser("remember", help="add a lesson to a project's memory (read by every later review)")
    rm.add_argument("project", help="owner/name"); rm.add_argument("lesson")
    pp = s.add_parser("proposals", help="list memory proposals from down-votes, or accept one")
    pp.add_argument("project", help="owner/name"); pp.add_argument("--accept", type=int, help="accept proposal N")
    rr = s.add_parser("routing-replay", help="replay stored reviews offline: what each cost-routing rule would lose")
    rr.add_argument("--include-self", action="store_true", help="include crucible's reviews of itself")
    ar = s.add_parser("anchor-replay", help="re-verify answered findings with and without the reviewer's argument "
                      "(model calls: costs money)")
    ar.add_argument("--clones", nargs="+", required=True, help="directories holding local clones of the reviewed repos")
    ar.add_argument("--per-class", type=int, default=0, help="at most N refuted and N held-up findings (default: all)")
    ar.add_argument("--jobs", type=int, default=4); ar.add_argument("--budget", type=float, help="stop spending at USD")
    ar.add_argument("--include-self", action="store_true", help="include crucible's reviews of itself")
    ar.add_argument("--votes", type=_positive_int, default=1,
                    help="verifier calls per arm; kept only if every vote keeps it (default 1; each vote costs a call)")
    mr = s.add_parser("model-replay", help="re-review stored full rounds with each reviewer model and score them "
                      "against the author's answers (model calls: costs money)")
    mr.add_argument("--clones", nargs="+", required=True, help="directories holding local clones of the reviewed repos")
    mr.add_argument("--models", nargs="+", default=["opus", "sonnet"],
                    help="reviewer models, the first being the one the stored rounds used (opus|sonnet|fable|haiku or "
                    "an id; default: opus sonnet)")
    mr.add_argument("--rounds", type=_positive_int, default=5, help="stored rounds to replay (default 5)")
    mr.add_argument("--budget", type=float, help="USD cap for each arm's review of one round")
    mr.add_argument("--include-self", action="store_true", help="include crucible's reviews of itself")
    mr.add_argument("--fresh", action="store_true", help="re-run every arm instead of reusing arms an earlier run "
                    "kept (~/.crucible/replays/model-arms)")
    mr.add_argument("--exclude", nargs="+", default=[], metavar="SHA", type=_sha_prefix,
                    help="leave out stored rounds whose commit starts with one of these (at least 7 characters)")
    sa = s.add_parser("stats", help="real-PR precision log from stored reviews: unique kept/dropped/fixed/deferred/declined/refuted")
    sa.add_argument("--project", help="owner/name (default: every project)")
    sa.add_argument("--include-self", action="store_true", help="include crucible's reviews of itself")
    sa.add_argument("--since", type=_iso_time, help="only reviews finished at or after this local time (YYYY-MM-DD[THH:MM])")
    sa.add_argument("--until", type=_iso_time, help="only reviews finished before this local time (YYYY-MM-DD[THH:MM]); "
                    "--since D --until D+1 is exactly day D")
    sa.add_argument("--json", action="store_true", help='machine-readable ("answered": false when there is no data)')
    dr = s.add_parser("doctor", help="check what crucible needs: Python, git, the Claude Code CLI and its login, gh")
    dr.add_argument("--live", action="store_true", help="also make one tiny call per model a review uses (a few cents)")
    de = s.add_parser("demo", help="create a tiny sample repo with one change to try a review on")
    de.add_argument("dir", nargs="?", default="crucible-demo", help="where to create it (default ./crucible-demo)")
    ev = s.add_parser("eval", help="run the review on labelled fixture changes (eval/cases) and score it")
    ev.add_argument("--cases", nargs="*", help="substrings of case names to run (default: all)")
    ev.add_argument("--split", choices=("build", "holdout"), help="run only build or only held-out cases (default: both)")
    ev.add_argument("--review-model"); ev.add_argument("--verify-model"); ev.add_argument("--cheap-model")
    ev.add_argument("--no-tiers", action="store_true"); ev.add_argument("--budget", type=float, default=1.5)
    ev.add_argument("--nits", action="store_true", help="run the reviews with --nits (scored: nit count, cost, nits on clean cases)")
    ev.add_argument("--lens", action="store_true", help="run the reviews with --lens (code only; small tier on)")
    ev.add_argument("--jobs", type=int, default=4); ev.add_argument("--label")
    ev.add_argument("--cache", help="shared review/verification cache dir across cases and runs (default: none)")
    ev.add_argument("--no-write", action="store_true", help="don't update eval/RESULTS.md and history (eval/last-run.json is still written)")
    a = p.parse_args(argv)
    if a.cmd in MODEL_CMDS and not util.claude_cli_path():
        sys.exit(f"crucible: {util.CLI_MISSING} `crucible doctor` lists anything else that's missing.")
    util.SPEND_CTX["cmd"] = a.cmd                     # tags this process's lines in the spend ledger
    if a.cmd in MODEL_CMDS and isinstance(getattr(a, "repo", None), str) and os.path.isdir(a.repo):
        util.SPEND_CTX["project"] = project_key(_p(a.repo))
    {"review": cmd_review, "status": cmd_status, "answer": cmd_answer, "waive": cmd_waive, "learn": cmd_learn, "prep": cmd_prep,
     "polish": cmd_polish, "reply": cmd_reply, "vote": cmd_vote, "remember": cmd_remember, "proposals": cmd_proposals, "eval": cmd_eval,
     "demo": cmd_demo, "doctor": cmd_doctor, "routing-replay": cmd_routing_replay, "anchor-replay": cmd_anchor_replay, "stats": cmd_stats,
     "model-replay": cmd_model_replay}[a.cmd](a)


if __name__ == "__main__":
    main()
