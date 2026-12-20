"""`crucible stats`: the real-PR precision log, from the stored reviews, offline (no model calls).

Counts model findings only (scanner and style findings are recomputed every round and are not the reviewer's
precision). One finding shown in several rounds counts once: findings are the same when they share an id (carried
by an incremental round) or, within one project, a normalized title (a full re-review of an amended commit gives
the same finding a new id). Two different findings with one title in one project therefore count once; that
undercounts, it never inflates.

A unique finding is "kept" if verification kept it in any round, "dropped" if it was always dropped. Its answer is
the latest one given to any of its ids (answers are carried by id, so a fixed finding stays fixed).

`since` keeps the reviews that finished at or after it and `until` those that finished before it, so back-to-back
days (`--since D --until D+1`) never share a review (a finding counts in the window if a round in the window showed
it; its answer may come from any round, and one finding shown on two days counts on each). An undated review is
outside every window. Every report says what it read and how new the newest review is,
and a window with no reviews prints "no data", never a row of zeros: a store that stopped being written looks
exactly like a quiet day otherwise.

Tokens: a review is metered when it stored `tokens_review` and `tokens_verify` and every model call in it reported
its usage, with no result served from the cache (the review that paid for a cached result may be overwritten by
a --force re-run, failed, or outside the window). Other reviews are "not recorded", never 0. Tokens per held-up finding is computed on the metered
reviews alone (their tokens over the findings that held up among them), so both halves of the ratio cover the same
reviews. A failed review's tokens are not counted, as its cost isn't.

A "done" review whose review passes all failed (a limit, a refused model, the budget) reviewed nothing. Its empty
findings are not a clean change, so the report counts it on its own line ("done with no model work") and leaves it
out of the token figures, where its near-zero tokens would pull the per-review mean down."""
import collections, datetime as dt, fcntl, glob, json, math, os, re

from .review import budget_cut
from .util import FAILURES, LIMIT_RX, SEV, SPEND, TOKEN_KINDS, local_stamp, no_review_pass, read_json

DISPOSITIONS = ("fixed", "deferred", "declined", "refuted")
HELD = ("fixed", "deferred", "declined")     # the finding is true; only "refuted" says it is false
_BAD = object()     # read_json's default: the file is there but could not be parsed


def _norm(title):
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


class _Groups:
    """Union-find over finding keys."""
    def __init__(self):
        self.parent = {}

    def find(self, k):
        self.parent.setdefault(k, k)
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


QUOTE_N = 60      # answered findings before a held-up share is worth quoting (Wilson half-width ~9 pp at 83%)


def when(rev, written=None):
    """When a stored review finished (else started), as a naive ISO string in the reader's zone (`local_stamp`); None
    for an undated legacy record. `written`, review.json's mtime, dates a legacy naive `finished` stamp; it never
    dates `started`, which is written a whole review earlier."""
    t = rev.get("finished") or rev.get("started") or None
    return t and local_stamp(t, written if rev.get("finished") else None)


def _written(review_path):
    """review.json's mtime when it dates the review's own write, else None. `crucible answer` rewrites review.json
    right after answers.json when an answer flips the stored verdict (cli.py), so a review.json written within
    REWRITE_S after answers.json may be that rewrite, hours after the review finished."""
    try:
        m = os.path.getmtime(review_path)
    except OSError:
        return None
    try:
        a = os.path.getmtime(os.path.join(os.path.dirname(review_path), "answers.json"))
    except OSError:
        return m
    return None if 0 <= m - a < REWRITE_S else m


REWRITE_S = 120


def wilson(k, n, z=1.96):
    """95% Wilson score interval for k successes of n, as (lo, hi); None when n is 0."""
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def metered(rev):
    """True when a stored review has complete token counts (see the module note)."""
    tr, tv = rev.get("tokens_review"), rev.get("tokens_verify")
    return (bool(tr and tv) and not any(t.get(k) for t in (tr, tv) for k in ("unmetered_calls", "cached_calls"))
            and not no_review_pass(rev))


def no_work_reason(rev):
    """Why a "done" review made no review pass, as "budget" or the first failed pass's reason; None if a pass ran."""
    if not no_review_pass(rev):
        return None
    why = next((c.get("reason") for c in rev["coverage"]["chunks"] if c.get("reason")), None)
    return "budget" if budget_cut(why) else (why or "no reason recorded")


def partial_input(rev):
    """The changed files a review never read (`coverage.missing`: a failed or held pass, a hunk too big to fit), or
    None when it read them all. A done review with no review pass at all is None here: it has its own line
    (`no_work_line`), so the two counts never overlap. `complete` false with no files listed is never written by
    crucible (review.py sets complete = not missing); a hand-edited record like that counts, with [] files."""
    cov = rev.get("coverage") or {}
    if no_review_pass(rev):
        return None
    if cov.get("missing"):
        return list(cov["missing"])
    return [] if cov.get("complete") is False else None


def _load(root, include_self, project, since=None, until=None):
    reviews, answers, seen, bad, hidden_self = [], {}, [], [], 0
    for p in sorted(glob.glob(os.path.join(root, "*", "*", "review.json"))):
        rev, folder = read_json(p, _BAD), os.path.basename(os.path.dirname(os.path.dirname(p)))
        if not isinstance(rev, dict):              # cut short, not JSON, or not an object: a logged skip, never a stop
            if not _out_of_scope(folder, include_self, project):    # its folder names the project it belongs to
                bad.append(os.path.relpath(p, root))
            continue
        if rev.get("status") != "done":
            continue
        repo = str(rev.get("repo") or folder)
        if _out_of_scope(repo, True, project):         # another project: neither counted nor hidden
            continue
        t = when(rev, _written(p))
        in_win = not (since or until) or bool(t and (not since or t >= since) and (not until or t < until))
        if _out_of_scope(repo, include_self, project):  # a self-review that --include-self would count
            hidden_self += in_win
            continue
        seen.append(t)
        if in_win:
            reviews.append((repo, rev))
        ap = os.path.join(os.path.dirname(p), "answers.json")
        ans = read_json(ap, _BAD) if os.path.exists(ap) else {}
        if not isinstance(ans, dict):
            bad.append(os.path.relpath(ap, root))
            ans = {}
        for fid, a in ans.items():
            if isinstance(a, dict) and a.get("disposition") in DISPOSITIONS:
                prev = answers.get((repo, fid))
                if prev is None or (a.get("at") or "") >= (prev.get("at") or ""):
                    answers[(repo, fid)] = a
    dated = [t for t in seen if t]
    window = {"since": since, "until": until, "project": project, "stored": len(seen), "undated": len(seen) - len(dated),
              "newest": max(dated) if dated else None, "in_window": len(reviews),
              "builds": dict(collections.Counter(rev.get("crucible_sha") or "unstamped" for _, rev in reviews)),
              "verdicts": dict(collections.Counter(_stored_verdict(rev) for _, rev in reviews)),
              "no_work": [r for r in (no_work_reason(rev) for _, rev in reviews) if r],
              "partial": [p for p in (partial_input(rev) for _, rev in reviews) if p is not None],
              "unreadable": bad, "hidden_self": hidden_self}
    window["failed"] = _failures(os.path.join(root, FAILURES), include_self, project, since, until)
    window["unfinished"] = _unfinished(root, include_self, project, since, until)
    window["spend"] = _spend(os.path.join(root, SPEND), include_self, project, since, until)
    if since or until:
        window["clocks"] = dict(CLOCKS)
    return reviews, answers, window


def _unfinished(root, include_self, project, since, until):
    """Review dirs holding a `.lock` but no review.json: a run that died before it wrote anything (21325fd's 12:06 ET
    run). A failed run writes review.json before its failure line, so it is never here. A lock still held is a review
    running now, not counted. Dated by the lock's mtime. A lock that vanishes mid-scan is gone, so it is skipped. A lock
    that can't be opened or locked (permissions, a filesystem without flock) is no sign of a running review, so it is
    counted, as a dead run would be. Never a crash."""
    out = []
    for lk in sorted(glob.glob(os.path.join(root, "*", "*", ".lock"))):
        d = os.path.dirname(lk)
        repo, sha = os.path.basename(os.path.dirname(d)), os.path.basename(d)
        if os.path.exists(os.path.join(d, "review.json")) or _out_of_scope(repo, include_self, project):
            continue
        try:
            t = dt.datetime.fromtimestamp(os.path.getmtime(lk)).isoformat(timespec="seconds")
        except OSError:                                             # vanished mid-scan
            continue
        if (since and t < since) or (until and t >= until):
            continue
        try:
            with open(lk) as fh:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)      # released on close; held = still running
        except (BlockingIOError, FileNotFoundError):                # held (a review running now), or gone
            continue
        except OSError:                                             # unreadable or unlockable: no sign it runs
            pass
        out.append(f"{repo.replace('__', '/', 1)} @ {sha[:10]} ({t.replace('T', ' ')[:16]})")
    return out


def unfinished_line(w):
    """Runs that started but never wrote review.json (a failed run always writes it before its failure line), so
    "Failed: 0" can't hide a dead run."""
    u = w.get("unfinished") or []
    return f"Started, not finished: {len(u)}" + (f" (e.g. {u[0]})." if u else " (no review dir holds only a stale lock).")


def _out_of_scope(repo, include_self, project):
    return (not include_self and repo.endswith("__crucible")) or bool(project and repo != project.replace("/", "__"))


def _failures(path, include_self, project, since, until):
    """-> {"started": first time the record covers or None, "rows": failures in the window, "unreadable": lines that
    aren't an object, "usage_limit": rows whose reason matches LIMIT_RX}. Read from the
    append-only failures.jsonl, since review.json keeps only the last round on a commit."""
    started, rows, bad = None, [], 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:     # a bad byte spoils its line, not the read
            for ln in fh:
                try:
                    x = json.loads(ln)
                except ValueError:
                    x = None
                if not isinstance(x, dict):
                    bad += ln.strip() != ""
                    continue
                if "started" in x:
                    started = started or local_stamp(str(x["started"]))
                    continue
                repo, t = str(x.get("repo") or ""), local_stamp(str(x.get("time") or ""))
                if _out_of_scope(repo, include_self, project):
                    continue
                if (not since or t >= since) and (not until or t < until):
                    rows.append(x)
    except OSError:
        pass
    # A run stopped by a spend/usage limit never reached a verdict: a capacity failure, not a review failure, so it
    # is counted apart (lesson from the peer reviewer, 2026-12-18) and never read against precision or recall.
    cap = sum(bool(LIMIT_RX.search(str(r.get("reason") or ""))) for r in rows)
    return {"started": started, "rows": rows, "unreadable": bad, "usage_limit": cap}


# When the spend ledger started tagging a fallback retry's line with fallback_from (80f8e89). Before it, a fallback
# left no mark in the ledger, so its count there is not recorded, not 0 (the peer reviewer lesson, 2026-12-20).
FALLBACK_TAGGED = "2026-12-20T02:34:40-05:00"


def _spend(path, include_self, project, since, until):
    """-> {"started": first time the ledger covers or None, "calls", "unknown": calls with no $ figure, "cost",
    "unreadable": lines that aren't an object, "by_cmd": {cmd: {"calls", "cost", "unknown"}}, costliest first,
    "fallbacks": {"calls": retries on a fallback model, "answered": those that returned an answer (both None when
    the window ends before FALLBACK_TAGGED: not recorded), "counted_since": FALLBACK_TAGGED in local time}} for
    the model calls in the window, from the append-only spend.jsonl (every command, not only reviews). This dict is
    `--json`'s `window.spend`. Unreadable lines are counted, never guessed. Same scope rules as the reviews: crucible's self-reviews are left out
    unless include_self, and --project keeps only its own lines (a line with no project is out of a project's scope)."""
    started, calls, unknown, cost, by, bad, fb = None, 0, 0, 0.0, {}, 0, {"calls": 0, "answered": 0}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                try:
                    x = json.loads(ln)
                except ValueError:
                    x = None
                if not isinstance(x, dict):
                    bad += ln.strip() != ""
                    continue
                if "started" in x:
                    started = started or local_stamp(str(x["started"]))
                    continue
                if _out_of_scope(str(x.get("project") or ""), include_self, project):
                    continue
                t = local_stamp(str(x.get("time") or ""))
                if (since and t < since) or (until and t >= until):
                    continue
                c = x.get("cost_usd")
                c = float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else None
                b = by.setdefault(str(x.get("cmd") or "other"), {"calls": 0, "cost": 0.0, "unknown": 0})
                calls += 1; b["calls"] += 1
                if x.get("fallback_from"):           # count what the safety net did, not that it fired
                    fb["calls"] += 1; fb["answered"] += x.get("ok") is True
                if c is None:
                    unknown += 1; b["unknown"] += 1
                else:
                    cost += c; b["cost"] += c
    except OSError:
        pass
    fb["counted_since"] = local_stamp(FALLBACK_TAGGED)
    if until and until <= fb["counted_since"]:
        fb["calls"] = fb["answered"] = None
    return {"started": started, "calls": calls, "unknown": unknown, "cost": round(cost, 4), "unreadable": bad,
            "by_cmd": {k: dict(v, cost=round(v["cost"], 4)) for k, v in sorted(by.items(), key=lambda kv: -kv[1]["cost"])},
            "fallbacks": fb}


def spend_line(w):
    """All model spend in the window, by command, from the spend ledger. The table's $ counts only stored reviews;
    this line adds what prep, reply, polish, learn and the rest spent, so a cost quoted from stats can name both.
    Before the ledger starts the figure is unknown, not zero, and the line says so."""
    sp = w.get("spend") or {}
    if not sp.get("started"):
        return "Model spend, all commands: not recorded (no spend ledger yet; review cost here is stored reviews only)."
    start = sp["started"].replace("T", " ")[:16]
    if w.get("until") and w["until"] <= sp["started"]:
        return f"Model spend, all commands: not recorded (this window ends before the spend ledger starts, {start})."
    gap = f" Calls before {start} are not in the ledger." if not w.get("since") or w["since"] < sp["started"] else ""
    if not sp.get("calls"):
        return f"Model spend, all commands: no model call in the ledger (since {start}).{gap}"
    parts = ", ".join(f"{k} ${v['cost']:.2f} ({v['calls']} call{'' if v['calls'] == 1 else 's'})" for k, v in sp["by_cmd"].items())
    out = sum(v["cost"] for k, v in sp["by_cmd"].items() if k != "review")
    unk = f"; {sp['unknown']} call{'' if sp['unknown'] == 1 else 's'} with no $ figure (timed out or unparsed), not counted" \
        if sp.get("unknown") else ""
    fb = sp.get("fallbacks") or {}
    tag = str(fb.get("counted_since") or "")
    tagd = tag.replace("T", " ")[:16]
    if fb and fb.get("calls") is None:
        fbs = f"; fallback-model calls not recorded (tagged only since {tagd})"
    elif tag and (not w.get("since") or w["since"] < tag):  # part of the window has no tag: say from when we count
        fbs = (f"; {fb['calls']} fallback-model call{'' if fb['calls'] == 1 else 's'} counted since {tagd}, "
               f"{fb.get('answered', 0)} answered")
    else:
        fbs = f"; {fb['calls']} fallback-model call{'' if fb['calls'] == 1 else 's'}, {fb.get('answered', 0)} answered" \
            if fb.get("calls") else ""
    return (f"Model spend, all commands: ${sp['cost']:.2f} in {sp['calls']} calls (ledger since {start}): {parts}; "
            f"outside `crucible review` ${out:.2f}{unk}{fbs}.{gap}")


def failed_line(w):
    """Failed reviews in the window, from the append-only record. Before the record starts the count is unknown,
    not zero, and the line says so."""
    f = w.get("failed") or {}
    if not f.get("started"):
        return "Failed: not recorded (no failure record yet; review.json keeps only a commit's last round)."
    start = f["started"].replace("T", " ")[:16]
    if w.get("until") and w["until"] <= f["started"]:     # the whole window is before the record: unknown, not 0
        return f"Failed: not recorded (this window ends before the failure record starts, {start})."
    gap = f" Failures before {start} are not recorded." if not w.get("since") or w["since"] < f["started"] else ""
    rows = f.get("rows") or []
    eg = f", e.g. \"{str(rows[0].get('reason') or '?')[:80]}\"" if rows else ""
    cap = f.get("usage_limit") or 0
    split = f", {cap} hit a usage limit, {len(rows) - cap} other" if cap else ""
    return f"Failed: {len(rows)} review{'' if len(rows) == 1 else 's'} (record since {start}{split}{eg}).{gap}"


def collect(root, include_self=False, project=None, since=None, metered_only=False, until=None):
    """-> {"overall": row, "projects": {repo: row}, "window": {...}, "metered": row}. A row counts unique findings,
    plus the reviews, their cost and tokens. "window" says what was read: stored reviews, the newest one's time, and
    how many fell in `since`..`until`. "metered" is the overall row over the metered reviews only (for tokens per held-up
    finding); `metered_only` restricts everything to them."""
    reviews, answers, window = _load(root, include_self, project, since, until)
    if metered_only:
        reviews = [(repo, rev) for repo, rev in reviews if metered(rev)]
    g, findings = _Groups(), []                    # findings: (repo, id, title_key, kept, severity)
    other = {}                                     # (repo, id) -> source, for non-model findings shown in the window
    for repo, rev in reviews:
        for f, kept in [(f, True) for f in rev.get("findings", [])] + [(f, False) for f in rev.get("dropped", [])]:
            if not f.get("id"):
                continue
            if f.get("source") != "review" or (f.get("verification") or {}).get("method") == "rule":
                other.setdefault((repo, f["id"]), "rule" if f.get("source") == "review" else f.get("source") or "?")
                continue                           # not the reviewer's precision; answers counted apart below
            ik, tk = ("id", repo, f["id"]), ("title", repo, _norm(f.get("title")))
            g.union(ik, tk)
            findings.append((repo, ik, kept, f.get("severity", "low")))
    uniq = {}
    for repo, ik, kept, sev in findings:
        u = uniq.setdefault(g.find(ik), {"repo": repo, "ids": set(), "kept": False, "sev": "low"})
        u["ids"].add(ik[2])
        if kept:
            u["kept"] = True
            if sev in SEV and SEV.index(sev) < SEV.index(u["sev"]):
                u["sev"] = sev                     # the worst severity it was kept at

    def row():
        return {"unique": 0, "kept": 0, "dropped": 0, "kept_by_severity": collections.Counter(),
                "fixed": 0, "deferred": 0, "declined": 0, "refuted": 0, "unanswered": 0, "reviews": 0, "cost": 0.0,
                "metered_reviews": 0, "tokens": dict.fromkeys(("total", "review", "verify") + TOKEN_KINDS, 0),
                "by_kind_reviews": 0, "by_kind": {}, "prior_dropped": 0, "later_touched": 0}
    overall, per = row(), collections.defaultdict(row)
    for u in uniq.values():
        latest = None
        for fid in u["ids"]:
            a = answers.get((u["repo"], fid))
            if a and (latest is None or (a.get("at") or "") >= (latest.get("at") or "")):
                latest = a
        for r in (overall, per[u["repo"]]):
            r["unique"] += 1
            if not u["kept"]:
                r["dropped"] += 1
                continue
            r["kept"] += 1
            r["kept_by_severity"][u["sev"]] += 1
            r[latest["disposition"] if latest else "unanswered"] += 1
    for repo, rev in reviews:
        for r in (overall, per[repo]):
            r["reviews"] += 1
            r["cost"] += rev.get("cost_usd") or 0
            if metered(rev):
                r["metered_reviews"] += 1
                t = r["tokens"]
                for part in ("review", "verify"):
                    p = rev[f"tokens_{part}"]
                    t[part] += p.get("total", 0)
                    t["total"] += p.get("total", 0)
                    for k in TOKEN_KINDS:
                        t[k] += p.get(k, 0)
                if rev.get("tokens_by_kind"):          # stored since per-kind metering; older reviews lack it
                    r["by_kind_reviews"] += 1
                    for name, k in rev["tokens_by_kind"].items():
                        a = r["by_kind"].setdefault(name, {"calls": 0, "no_tools": True, "cost_usd": 0.0,
                                                           **dict.fromkeys(TOKEN_KINDS, 0)})
                        a["calls"] += k.get("calls", 0)
                        a["cost_usd"] += k.get("cost_usd", 0)
                        if k.get("calls"):
                            a["no_tools"] = a["no_tools"] and k.get("no_tools", False)
                        for n in TOKEN_KINDS:
                            a[n] += k.get(n, 0)
    stamps = {}                                    # (repo, id) -> touched in any re-review that stamped it
    for repo, rev in reviews:
        for p in (rev.get("incremental") or {}).get("prior_dropped") or []:
            k = (repo, p.get("id") or (p.get("file"), p.get("line"), _norm(p.get("title"))))
            stamps[k] = stamps.get(k, False) or bool(p.get("later_touched"))
    for (repo, _), hit in stamps.items():
        for r in (overall, per[repo]):
            r["prior_dropped"] += 1
            r["later_touched"] += hit
    oa = {}                                        # answers on non-model findings, per source and disposition
    for (repo, fid), src in other.items():
        a = answers.get((repo, fid))
        if a:
            oa.setdefault(src, collections.Counter())[a["disposition"]] += 1
    overall["other_answers"] = {k: dict(v) for k, v in sorted(oa.items())}
    out = {"overall": overall, "projects": dict(sorted(per.items())), "window": window, "spread": spread(reviews)}
    if not metered_only:
        out["metered"] = collect(root, include_self, project, since, metered_only=True, until=until)["overall"]
    return out


TAIL_N = 10      # reviews before a p90 means more than "the second-largest"


def _seconds(rev):
    """Wall time of a stored review (started -> finished) in seconds; None when either end is missing or unreadable.
    Two offset stamps subtract as instants, exact across a DST change (self-review CR-85043163 of e8588b5); only a
    naive/offset mix goes through the reader's zone, which can be an hour off across one."""
    try:
        a, b = dt.datetime.fromisoformat(rev["started"]), dt.datetime.fromisoformat(rev["finished"])
        if (a.tzinfo is None) != (b.tzinfo is None):
            a, b = (dt.datetime.fromisoformat(local_stamp(x)) for x in (rev["started"], rev["finished"]))
        return (b - a).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None


def _tail(vals):
    """(value, label) pairs -> {"n", "median", "p90", "max", "max_at"}; p90 is nearest-rank and None below TAIL_N."""
    if not vals:
        return {"n": 0}
    v = sorted(vals, key=lambda x: x[0])
    n = len(v)
    mid = (v[(n - 1) // 2][0] + v[n // 2][0]) / 2
    return {"n": n, "median": mid, "p90": v[math.ceil(0.9 * n) - 1][0] if n >= TAIL_N else None,
            "max": v[-1][0], "max_at": v[-1][1]}


def spread(reviews):
    """Cost and wall time per review as median, p90 and max (the peer reviewer 12-13: a median, or the table's mean, alone reads
    healthy while the tail is the problem). Same reviews as the $/rev mean. Wall time needs both `started` and
    `finished`; a review missing one, or finishing before it started, is counted apart, never as 0 s."""
    label = lambda repo, rev: f"{repo.replace('__', '/', 1)} @ {str(rev.get('sha') or '?')[:7]}"
    cost = [(float(rev.get("cost_usd") or 0), label(repo, rev)) for repo, rev in reviews]
    wall = [(t, label(repo, rev)) for repo, rev in reviews if (t := _seconds(rev)) is not None and t >= 0]
    return {"cost_usd": _tail(cost), "wall_s": _tail(wall), "wall_untimed": len(reviews) - len(wall)}


def _dur(s):
    s = round(s)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def spread_line(sp):
    """One line: cost and wall time per review, median / p90 / max, the max named so its review can be opened."""
    def part(name, t, fmt):
        if not t["n"]:
            return f"{name} not recorded"
        p90 = fmt(t["p90"]) if t["p90"] is not None else f"not quoted (n={t['n']} < {TAIL_N})"
        return f"{name} median {fmt(t['median'])}, p90 {p90}, max {fmt(t['max'])} ({t['max_at']})"
    c, w = sp["cost_usd"], sp["wall_s"]
    untimed = f"; {sp['wall_untimed']} without a usable start and finish time left out of wall time" if sp["wall_untimed"] else ""
    return (f"Per review (n={c['n']}; the $/rev column is the mean): {part('cost', c, lambda x: f'${x:.2f}')}; "
            f"{part('wall time', w, _dur)}{untimed}.")


def held_up(r):
    """Answered kept findings that were not refuted, as (held, answered); None when nothing is answered. A declined
    finding is true (the author chose not to act on it), so it is held up. A record from before "declined" has none."""
    held = sum(r.get(d, 0) for d in HELD)
    answered = held + r["refuted"]
    return (held, answered) if answered else None


def _line(name, r):
    h = held_up(r)
    held = f"{h[0]}/{h[1]} ({h[0] / h[1]:.0%})" if h else "-"
    per = f"${r['cost'] / r['reviews']:.2f}" if r["reviews"] else "-"
    return (f"{name:<44} {r['reviews']:>4} {per:>7} {r['unique']:>6} {r['kept']:>5} {r['dropped']:>5} "
            f"{r['fixed']:>5} {r['deferred']:>5} {r.get('declined', 0):>5} {r['refuted']:>5} {r['unanswered']:>6}  {held}")


def _source(w):
    newest = (w["newest"] or "never").replace("T", " ")[:16]
    undated = f", {w['undated']} undated" if w["undated"] else ""
    of = f" of {w['project']}" if w.get("project") else ""
    n = w["stored"]
    return f"Read {n} finished review{'' if n == 1 else 's'}{of}{undated}; the newest is from {newest}."


CLOCKS = {"window": "finish time (start time for a record without one)",
          "failed": "when the failure was recorded (the run's end)",
          "unfinished": "the lock file's mtime (the latest attempt's start)",
          "spend": "when the model call ended"}


def clocks_line(w):
    """Window, Failed, Started-not-finished and Model spend each filter by a different event time; on a windowed read, say which
    (the peer reviewer 2026-12-15: key every count to one event time, or name the clock). All are in the reader's zone: a stamp
    written in another zone is converted (`local_stamp`), a lock's mtime is an instant."""
    if not windowed(w):
        return None
    return ("Clocks (this reader's local time; other zones' stamps converted): Window counts by " + CLOCKS["window"] + "; Failed by " + CLOCKS["failed"]
            + "; Started, not finished by " + CLOCKS["unfinished"] + "; Model spend by " + CLOCKS["spend"] + ".")


def windowed(w):
    return bool(w.get("since") or w.get("until"))


def span(w):
    """The window in words: "since A", "before B", or "since A and before B"."""
    parts = [f"{k} {w[v].replace('T', ' ')}" for k, v in (("since", "since"), ("before", "until")) if w.get(v)]
    return " and ".join(parts)


def no_data(s):
    """True when the window holds no review: the report must say "no data", not print zeros."""
    return s["window"]["in_window"] == 0


def report(s):
    o, w = s["overall"], s["window"]
    if no_data(s):
        scope = (f" of {w['project']}" if w.get("project") else "") + (
            f" {span(w)}" if windowed(w) else " stored")
        where = "in this window" if windowed(w) else "here"
        hidden = w.get("hidden_self") or 0
        hint = (f"{hidden} self-review{'' if hidden == 1 else 's'} of crucible hidden here; add --include-self to count "
                f"{'it' if hidden == 1 else 'them'}.\n" if hidden else "")
        return (f"No data: no finished review{scope}. {_source(w)}\n"
                f"That is missing data, not a zero: nothing {where} was reviewed or stored.\n{hint}{failed_line(w)}\n{unfinished_line(w)}\n{spend_line(w)}\n"
                f"{unreadable_line(w)}" + (f"\n{clocks_line(w)}" if windowed(w) else ""))
    head = (f"{'project':<44} {'revs':>4} {'$/rev':>7} {'unique':>6} {'kept':>5} {'drop':>5} "
            f"{'fixed':>5} {'defer':>5} {'decl':>5} {'refut':>5} {'unans':>6}  held up (answered, not refuted)")
    out = [head, "-" * len(head)] + [_line(p.replace("__", "/", 1), r) for p, r in s["projects"].items()]
    out += ["-" * len(head), _line("overall", o), ""]
    if o["unique"]:
        sev = ", ".join(f"{k} {o['kept_by_severity'][k]}" for k in SEV if o["kept_by_severity"][k])
        out.append(f"Unique model findings: {o['unique']}; verification kept {o['kept']} ({o['kept'] / o['unique']:.0%})"
                   f" and dropped {o['dropped']}. Kept by severity: {sev or 'none'}.")
        h = held_up(o)
        if h:
            lo, hi = wilson(*h)
            quote = "" if h[1] >= QUOTE_N else f"; n={h[1]} < {QUOTE_N}, too few to quote as a rate"
            out.append(f"Held up: {h[0]}/{h[1]} = {h[0] / h[1]:.0%} (Wilson 95% {lo:.0%}-{hi:.0%}{quote}).")
            out.append(f"Held up covers only answered findings: {o['unanswered']} of {o['kept']} kept are unanswered.")
            if h[0]:
                out.append(f"Cost per held-up finding: ${o['cost'] / h[0]:.2f} (${o['cost']:.2f} over {h[0]}).")
    out.append(spread_line(s["spread"]))
    out.append(later_touched_line(o))
    out.append(other_answers_line(o))
    out.append(no_work_line(w))
    out.append(partial_line(w))
    out.append(failed_line(w))
    out.append(unfinished_line(w))
    out.append(spend_line(w))
    out.append(unreadable_line(w))
    out.append(verdicts_line(w))
    out.append(tokens_line(s))
    if windowed(w):
        out.append(f"Window: reviews finished {span(w)}: {w['in_window']} of {w['stored']}.")
        out.append(clocks_line(w))
    out.append(builds_line(w))
    out.append(_source(w))
    out.append("Counts are unique findings (same id, or same title in one project, count once); model findings only.")
    return "\n".join(out)


def later_touched_line(o):
    """Verifier drops that a later round of the same branch saw again: how many had their cited line (±3) changed by
    the author after. Touched is an upper bound on "dropped, then fixed", not a count of fixes."""
    n, k = o.get("prior_dropped", 0), o.get("later_touched", 0)
    if not n:
        return ("Dropped then touched: not recorded (no re-review here stamped the previous round's drops; "
                "reviews before later_touched stamping, and first rounds, have none).")
    quote = "" if n >= QUOTE_N else f"; n={n} < {QUOTE_N}, too few to quote as a rate"
    return (f"Dropped then touched: {k} of {n} verifier drops seen by a later round had their cited line (±3) changed "
            f"after; an upper bound on dropped-then-fixed, not a count of fixes{quote}.")


def other_answers_line(o):
    """Answers given to non-model findings (style, scanner, rule) shown in the window. They stay out of the held
    figure, but a refuted style finding is shown here rather than silently left out (ZERO-CHECK 12-11)."""
    oa = o.get("other_answers") or {}
    if not oa:
        return "Answers on non-model findings (style/scanner/rule): none in this window; not in the held figure."
    parts = [f"{src} " + ", ".join(f"{d} {c[d]}" for d in DISPOSITIONS if c.get(d)) for src, c in oa.items()]
    return f"Answers on non-model findings, not in the held figure: {'; '.join(parts)}."


def no_work_line(w):
    """Done reviews whose review passes all failed: counted apart, since their empty result is not a clean change."""
    why, n = w.get("no_work") or [], w["in_window"]
    if not why:
        return f"Done with no model work: 0 of {n} reviews (every one with code to review had a review pass come back)."
    budget = why.count("budget")
    other = [r for r in why if r != "budget"]
    parts = ([f"{len(other)} on a failed call, e.g. \"{other[0][:80]}\""] if other else []) + (
        [f"{budget} refused by the budget"] if budget else [])
    return (f"Done with no model work: {len(why)} of {n} reviews ({'; '.join(parts)}). Every review pass failed, so "
            f"their empty result is not a clean change; left out of the token figures.")


def partial_line(w):
    """Reviews that ran without part of their input (the peer reviewer 12-10: count every skip in the output). Their findings
    stay in the held figure; this line says how many there were. Reviews with no model work have their own line and
    are left out of both counts here."""
    part, worked = w.get("partial") or [], w["in_window"] - len(w.get("no_work") or [])
    if not part:
        return f"Partial input: 0 of {worked} reviews with model work (each one read every changed file it was given)."
    files = sum(len(p) for p in part)
    return (f"Partial input: {len(part)} of {worked} reviews with model work (coverage incomplete; {files} changed "
            f"file{'' if files == 1 else 's'} never reviewed). Their findings stay in the held figure.")


def unreadable_line(w):
    """Stored records stats could not read (the peer reviewer 12-12: one bad item is a logged skip, never a stop). A review.json
    that is cut short, not JSON, or not an object is left out of every figure above, at any date, since its date
    can't be read either; so are an unreadable answers.json's answers and failures.jsonl / spend.jsonl lines that are not objects.
    Files are scoped by their project folder like any review; a failure or spend line that isn't an object names no
    project, so those are counted in every scope."""
    files, lines = w.get("unreadable") or [], (w.get("failed") or {}).get("unreadable", 0)
    spend = (w.get("spend") or {}).get("unreadable", 0)
    if not files and not lines and not spend:
        return ("Unreadable records: none (every stored review.json and answers.json, and every failure and spend "
                "line, parsed).")
    parts = ([f"{len(files)} file{'' if len(files) == 1 else 's'}, e.g. {files[0]}"] if files else []) + (
        [f"{lines} failure line{'' if lines == 1 else 's'}"] if lines else []) + (
        [f"{spend} spend line{'' if spend == 1 else 's'}"] if spend else [])
    return (f"Unreadable records: {'; '.join(parts)}. Skipped and left out of every figure here, "
            f"whatever their date; the figures may undercount.")


def _stored_verdict(rev):
    """review.json's stored `verdict` (377bc85; rewritten by `crucible answer` since 8c8de3e), or "none" when the
    record predates the field or holds something else. Never recomputed here: this counts what the store says."""
    v = rev.get("verdict")
    return v if v in ("GREEN", "NOT_GREEN") else "none"     # stats reads only done reviews, which never store FAILED


def verdicts_line(w):
    """The window's reviews by their stored verdict, so a check-in can quote GREEN counts from the store, not a SHA
    chain. A review without the field is counted apart, never as GREEN or NOT_GREEN."""
    v = w.get("verdicts") or {}
    return (f"Stored verdict: {v.get('GREEN', 0)} GREEN, {v.get('NOT_GREEN', 0)} NOT_GREEN, "
            f"{v.get('none', 0)} without the field (stored before 2026-12-12 377bc85).")


def builds_line(w):
    """Which crucible build made the window's reviews: count per `crucible_sha`, unstamped (older) reviews apart."""
    b = dict(w.get("builds") or {})
    un = b.pop("unstamped", 0)
    parts = [f"{sha[:7]} {n}" for sha, n in sorted(b.items(), key=lambda kv: (-kv[1], kv[0]))]
    return f"Built by (crucible_sha): {', '.join(parts) or 'none stamped'}; unstamped {un}."


def tokens(s):
    """The token figures, or None when no review in the window was metered."""
    m = s.get("metered") or {}
    n = m.get("metered_reviews", 0)
    if not n:
        return None
    t, h = m["tokens"], held_up(m)
    kinds = {name: dict(k, cost_usd=round(k["cost_usd"], 4)) for name, k in sorted(m.get("by_kind", {}).items())}
    return {"metered_reviews": n, "reviews": s["overall"]["reviews"], **t, "per_review": round(t["total"] / n),
            "by_kind_reviews": m.get("by_kind_reviews", 0), "by_kind": kinds,
            "held_up": {"held": h[0], "answered": h[1]} if h else None,
            "per_held_up": round(t["total"] / h[0]) if h and h[0] else None}


def tokens_line(s):
    t = tokens(s)
    if not t:
        return ("Tokens: not recorded (no review here has complete token counts: reviews before token metering "
                "stored cost only, and a review with a cache hit or an uncounted call is left out).")
    parts = ", ".join(f"{k.replace('_', ' ')} {t[k]:,}" for k in TOKEN_KINDS)
    line = (f"Tokens ({t['metered_reviews']} of {t['reviews']} reviews metered): {t['per_review']:,} per review "
            f"({t['total']:,} in all: {parts}; review passes {t['review']:,}, verification {t['verify']:,}). ")
    line += kinds_line(t)
    h = t["held_up"]
    if not h:
        return line + "Tokens per held-up finding: none answered yet in the metered reviews."
    if not h["held"]:
        return line + f"Tokens per held-up finding: none held up ({h['answered']} answered in the metered reviews)."
    lo, hi = wilson(h["held"], h["answered"])
    quote = "" if h["answered"] >= QUOTE_N else f"; n={h['answered']} < {QUOTE_N}, too few to quote as a rate"
    return line + (f"Tokens per held-up finding: {t['per_held_up']:,} ({h['held']}/{h['answered']} held up in the "
                   f"metered reviews, Wilson 95% {lo:.0%}-{hi:.0%}{quote}).")


def kinds_line(t):
    """By call kind, over the metered reviews that stored it: calls, the CLI's own $ and the cache write / read
    tokens. The split the no-tools caching A/B starts from (a no-tools call is one turn: its cache writes are only
    re-read by a later identical prefix). Empty when no metered review has it."""
    if not t.get("by_kind"):
        return ""
    parts = [f"{name}{' (no tools)' if k['no_tools'] else ''} {k['calls']} calls ${k['cost_usd']:.2f}, "
             f"cache write {k['cache_creation']:,} / read {k['cache_read']:,}" for name, k in t["by_kind"].items()]
    return f"By call kind ({t['by_kind_reviews']} of {t['metered_reviews']} metered reviews): " + "; ".join(parts) + ". "


def to_json(s):
    def plain(r):
        return dict(r, kept_by_severity=dict(r["kept_by_severity"]), cost=round(r["cost"], 4),
                    by_kind={n: dict(k, cost_usd=round(k["cost_usd"], 4)) for n, k in r["by_kind"].items()})
    if no_data(s):                         # "answered": false, as for any figure that isn't there
        return json.dumps({"answered": False, "overall": None, "projects": {}, "window": s["window"]}, indent=1)
    h = held_up(s["overall"])
    ci = wilson(*h) if h else None
    return json.dumps({"answered": True, "overall": plain(s["overall"]),
                       "projects": {k: plain(v) for k, v in s["projects"].items()}, "window": s["window"],
                       "spread": s["spread"],
                       "held_up": {"held": h[0], "answered": h[1], "wilson95": [round(ci[0], 4), round(ci[1], 4)],
                                   "quotable": h[1] >= QUOTE_N} if h else None,
                       "tokens": tokens(s) or {"answered": False, "reason": "not recorded"}}, indent=1)
