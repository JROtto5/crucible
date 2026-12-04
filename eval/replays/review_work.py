"""review_work.py [--by-build] [first_day last_day] : one row per stored review completed in the UTC days, its wall time beside its
model work (cost, calls, output tokens), $0 (the peer reviewer 11-30 ask: a per-review work template, to rank wall time against
work). Default days 2026-11-29..2026-11-29. Reads every review.json under ~/.crucible/reviews (CRUCIBLE_REVIEWS to
override) with status "done" and both stamps; each group's summary gives the median wall time and its p90
beside it (nearest rank, an observed value; with fewer than 10 reviews that is the slowest one, printed as "max").
Stamps are naive local time (review.py: dt.datetime.now()) and are converted to UTC here, as in walltime_days.py.

Work columns come from tokens_by_kind (one entry per call kind: review, verify, verify_cheap, ...):
  calls   = real model calls summed over kinds (a cache hit is not one: it is counted in `cached` only, as
            util.Budget.cached_call does), so calls + cached is the number of results the review used;
  cached  = results served from the review/verification cache;  unmetered = calls that reported no usage;
  out_tok = output tokens summed over kinds.
Look columns come from tool_trace, each kept tool call run through trace_files.looked_at() (shell calls included):
  reads   = files a call read (Read, cat/sed/head...), one per file per call, so a file read in two calls counts twice;
  greps   = searches, one per searched path per call (Grep, grep/rg/git grep). Lists and probes are not counted.
"-" when the review stored no tool_trace (before 2026-11-30). A "+" after the pair: some model call ran more tool
calls than the trace keeps (`truncated`), so both counts are a floor.
A review with cached or unmetered calls is "partly metered": its tokens and its calls leave out work that a cache hit
or an unmetered call stood for, so the rank correlations at the end use only fully metered reviews (same rule as stats.metered()).

Why `crucible stats` printed "No data" after 2026-11-28 22:03 although self-review review73..87 ran: stats leaves
crucible's own self-reviews (repo JROtto5__crucible) out unless --include-self, and every review that finished after
the last upstream one (lutris 92ec0fbb, 2026-11-28 22:03:37 local, shown to the minute) is a self-review. This script prints both groups and says how many rows each has.

--by-build (the peer reviewer 12-04 ask, the split our 12-04 note §1 described): each group's reviews again, split by the
crucible build that made them (review.json `crucible_sha`, stamped when the review starts), so a window that spans a
merge splits by the code each review ran on, not by the clock. Per build: n, median wall and its p90 (or max), in the
order each build first finished a review. Builds are told apart by short sha plus "-dirty" (an uncommitted tree is not
the commit's code; the stamp holds no tree hash, so every dirty run at one commit shares that line) or the
"v<version>" label of an install. Reviews stored before the stamp (2026-11-30) are counted
on an "unstamped" line apart and in no build. A build with fewer than 10 reviews prints "n<10, no verdict": compare
two builds' medians only when both have 10 or more, in the same group.

Store caveat (as walltime_days.py): one review.json per (repo, sha). A --force re-run of a commit overwrites its
record, so n counts commits whose latest review finished in the window, not every run. Failed and running reviews
are not counted."""
import datetime as dt, glob, json, os, statistics, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from trace_files import looked_at  # noqa: E402


ROOT = os.path.expanduser(os.environ.get("CRUCIBLE_REVIEWS", "~/.crucible/reviews"))


def utc(stamp):
    t = dt.datetime.fromisoformat(stamp)
    return (t if t.tzinfo else t.astimezone()).astimezone(dt.timezone.utc)   # naive = local, as review.py writes it


def work(r):
    """-> (calls, cached, unmetered, output tokens), or None when the review stored no per-kind counts."""
    kinds = r.get("tokens_by_kind")
    if not kinds:
        return None
    g = lambda k: sum(v.get(k, 0) or 0 for v in kinds.values())
    return g("calls"), g("cached_calls"), g("unmetered_calls"), g("output")


def looks(r):
    """-> (reads, greps, truncated) from the review's tool_trace, or None when it stored none."""
    trace = r.get("tool_trace")
    if trace is None:
        return None
    hows = [h["how"] for t in trace for c in t.get("calls") or [] for h in looked_at(c)]
    return hows.count("read"), hows.count("grep"), any(t.get("truncated") for t in trace)


def p90(xs):
    """Nearest-rank 90th percentile: the ceil(0.9 n)-th smallest value, so it is always an observed wall time (no
    interpolation between two reviews). Below 10 values that is the maximum, so tail() labels it "max" there.
    the peer reviewer 12-02 technique 2: quote the tail beside the median, since a flat median can hide a tail that moved."""
    xs = sorted(xs)
    return xs[max(0, -(-9 * len(xs) // 10) - 1)]


def tail(walls):
    """The summary's tail label: "p90 X s" from 10 reviews up, "max X s" below (where the nearest-rank p90 is the max)."""
    return f"{'p90' if len(walls) >= 10 else 'max'} {p90(walls):.0f} s"


def build_label(stamp):
    """The build's short name: 7 hex digits, keeping "-dirty"; a "v<version>" install label whole; None if unstamped."""
    if not stamp:
        return None
    if stamp.startswith("v"):
        return stamp
    return stamp[:7] + ("-dirty" if stamp.endswith("-dirty") else "")


def by_build(sel):
    """Lines for one group's reviews split by build: n, median and tail per build in first-finished order, then the
    unstamped count. "no verdict" below 10 reviews, where one slow review moves the median."""
    builds, unstamped = {}, 0
    for x in sel:                                           # sel is in completion order, so dict order = first finished
        if x["build"] is None:
            unstamped += 1
        else:
            builds.setdefault(x["build"], []).append(x["wall"])
    out = []
    for b, walls in builds.items():
        verdict = "" if len(walls) >= 10 else ", n<10, no verdict"
        out.append(f"  {b}: n={len(walls)}, median wall {statistics.median(walls):.0f} s ({tail(walls)}){verdict}")
    out.append(f"  unstamped (no crucible_sha, counted in no build): {unstamped}")
    return out


def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r, i = [0.0] * len(xs), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2                   # ties share their mean rank
        i = j + 1
    return r


def rho(a, b):
    a, b = ranks(a), ranks(b)
    return statistics.correlation(a, b) if len(set(a)) > 1 and len(set(b)) > 1 else float("nan")


USAGE = "usage: review_work.py [--by-build] [first_day last_day]   (both days or neither, YYYY-MM-DD, UTC)"


def main(argv):
    split = "--by-build" in argv[1:]
    argv = [a for a in argv if a != "--by-build"]
    if len(argv) not in (1, 3) or any(a.startswith("-") for a in argv[1:]):
        sys.exit(USAGE)
    first, last = argv[1:3] if len(argv) == 3 else ("2026-11-29", "2026-11-29")
    try:                                                    # the filter compares strings, so a malformed day must not pass
        first, last = (dt.date.fromisoformat(d).isoformat() for d in (first, last))
    except ValueError:
        sys.exit(USAGE)
    if first > last:
        sys.exit(f"review_work.py: first day {first} is after last day {last}")

    rows = []
    for p in sorted(glob.glob(os.path.join(ROOT, "*", "*", "review.json"))):
        try:
            with open(p) as fh:
                r = json.load(fh)
        except (OSError, ValueError):
            continue
        if r.get("status") != "done" or not r.get("started") or not r.get("finished"):
            continue
        s, f = utc(r["started"]), utc(r["finished"])
        if not first <= f.date().isoformat() <= last:
            continue
        repo = r.get("repo") or p.split(os.sep)[-3]
        rows.append({"group": "self" if repo.endswith("__crucible") else "upstream", "done": f, "sha": (r.get("sha") or "")[:8],
                     "wall": (f - s).total_seconds(), "build": build_label(r.get("crucible_sha")), "cost": r.get("cost_usd") or 0.0, "work": work(r), "looks": looks(r)})
    rows.sort(key=lambda x: x["done"])

    print(f"Reviews completed {first}..{last} (UTC), read under {ROOT.replace(os.path.expanduser('~'), '~')}: {len(rows)} "
          f"({sum(x['group'] == 'self' for x in rows)} self, {sum(x['group'] == 'upstream' for x in rows)} upstream).")
    print("| completed UTC | group | sha | wall s | $ | calls | cached | unmetered | out_tok | reads | greps |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for x in rows:
        w = x["work"]
        cols = " | ".join(str(v) for v in w) if w else "- | - | - | -"
        lk = x["looks"]
        cols += f" | {lk[0]}{'+' * lk[2]} | {lk[1]}{'+' * lk[2]}" if lk else " | - | -"
        print(f"| {x['done']:%Y-%m-%d %H:%M} | {x['group']} | {x['sha']} | {x['wall']:.0f} | {x['cost']:.2f} | {cols} |")

    print()
    for group in ("self", "upstream"):
        sel = [x for x in rows if x["group"] == group]
        full = [x for x in sel if x["work"] and not x["work"][1] and not x["work"][2]]
        if not sel:
            print(f"{group}: no reviews in the window.")
            continue
        walls = [x["wall"] for x in sel]
        print(f"{group}: n={len(sel)}, median wall {statistics.median(walls):.0f} s ({tail(walls)}), median "
              f"${statistics.median(x['cost'] for x in sel):.2f}, {len(full)} fully metered.")
        if split:
            print(f"{group} by build (crucible_sha):")
            print("\n".join(by_build(sel)))
        if len(full) < 5:
            print(f"{group}: {len(full)} fully metered reviews, too few for a rank correlation.")
            continue
        wall = [x["wall"] for x in full]
        print(f"{group}: Spearman rho over {len(full)} fully metered reviews: (calls, wall) "
              f"{rho([x['work'][0] for x in full], wall):.2f}, (out_tok, wall) {rho([x['work'][3] for x in full], wall):.2f}, "
              f"($, wall) {rho([x['cost'] for x in full], wall):.2f}. One window of one group: a template, not a rate.")


if __name__ == "__main__":
    main(sys.argv)
