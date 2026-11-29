"""walltime_days.py [first_day last_day] : reviews per UTC day beside their median wall time, $0 (the peer reviewer 11-29 ask).
Default days 2026-11-26..2026-11-28. Reads every stored review.json under ~/.crucible/reviews (CRUCIBLE_REVIEWS to
override) with status "done" and both stamps. Stamps are written naive in the machine's local zone
(review.py: dt.datetime.now()); they are read as local and converted to UTC here.

Two bases, both printed, because they differ for a review that crosses midnight UTC:
  completed-day: the UTC day of `finished` (what the peer reviewer asked for);  created-day: the UTC day of `started`
  (the peer reviewer's own stats basis).
Wall time = finished - started, seconds. Rows split "upstream" (every repo but crucible's own) and "self"
(crucible's own self-reviews), and "all" (both, the basis of the 11-28 note's hand count), since self-reviews are crucible's own large diffs and would move the median alone.
Files = coverage.files (changed files in the review). crucible has no queue, so volume can't slow a review; the last
lines test what does, as rank correlations over single reviews: wall time against files, and against cost (a proxy
for model work: calls and output tokens).

Store caveat: one review.json per (repo, sha). A --force re-run of a commit overwrites the earlier record, so n
counts the commits whose latest review finished in the window, never every run. Failed and still-running reviews are
not counted."""
import datetime as dt, glob, json, os, statistics, sys

ROOT = os.path.expanduser(os.environ.get("CRUCIBLE_REVIEWS", "~/.crucible/reviews"))
if len(sys.argv) not in (1, 3):
    sys.exit("usage: walltime_days.py [first_day last_day]   (both or neither, YYYY-MM-DD, UTC)")
first, last = sys.argv[1:3] if len(sys.argv) == 3 else ("2026-11-26", "2026-11-28")


def utc(stamp):
    t = dt.datetime.fromisoformat(stamp)
    return (t if t.tzinfo else t.astimezone()).astimezone(dt.timezone.utc)   # naive = local, as review.py writes it


rows = []
for p in sorted(glob.glob(os.path.join(ROOT, "*", "*", "review.json"))):
    try:
        r = json.load(open(p))
    except (OSError, ValueError):
        continue
    if r.get("status") != "done" or not r.get("started") or not r.get("finished"):
        continue
    s, f = utc(r["started"]), utc(r["finished"])
    repo = r.get("repo") or p.split(os.sep)[-3]
    rows.append({"group": "self" if repo.endswith("__crucible") else "upstream", "created": s.date().isoformat(),
                 "completed": f.date().isoformat(), "wall": (f - s).total_seconds(),
                 "files": (r.get("coverage") or {}).get("files"), "cost": r.get("cost_usd") or 0.0})


def p90(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(0.9 * len(xs)))]      # nearest-rank, no interpolation


def line(basis, day, group):
    sel = [x for x in rows if x[basis] == day and group in ("all", x["group"])]
    if not sel:
        return f"| {day} | {group} | 0 | - | - | - | - |"
    w = [x["wall"] for x in sel]
    fl = [x["files"] for x in sel if x["files"] is not None]
    return (f"| {day} | {group} | {len(sel)} | {statistics.median(w):.0f} | {p90(w):.0f} | "
            f"{format(statistics.median(fl), 'g') if fl else '-'} | {statistics.median(x['cost'] for x in sel):.2f} |")


days, d = [], dt.date.fromisoformat(first)
while d <= dt.date.fromisoformat(last):
    days.append(d.isoformat()); d += dt.timedelta(days=1)
print(f"Read {len(rows)} done reviews with both stamps under {ROOT.replace(os.path.expanduser('~'), '~')}.")
for basis in ("completed", "created"):
    print(f"\n{basis}-day (UTC), {first}..{last}")
    print("| day | group | n | median wall s | p90 wall s | median files | median $ |")
    print("|---|---|---|---|---|---|---|")
    for day in days:
        for group in ("upstream", "self", "all"):
            print(line(basis, day, group))


def moved(basis, group):
    """Day-to-day steps where n and the median wall time moved the same way (a tie in either counts as neither)."""
    pts = []
    for day in days:
        w = [x["wall"] for x in rows if x[basis] == day and x["group"] == group]
        pts.append((len(w), statistics.median(w)) if w else None)
    steps = [(a, b) for a, b in zip(pts, pts[1:]) if a and b]
    same = sum(1 for a, b in steps if (b[0] - a[0]) * (b[1] - a[1]) > 0)
    opp = sum(1 for a, b in steps if (b[0] - a[0]) * (b[1] - a[1]) < 0)
    return same, opp, len(steps)


print()
cross = sum(1 for x in rows if x["created"] != x["completed"] and first <= x["created"] <= last)
print(f"Reviews in the window whose created and completed UTC days differ: {cross}.")
for group in ("upstream", "self"):
    same, opp, n = moved("completed", group)
    print(f"{group}, completed-day: of {n} day-to-day steps, n and median wall moved together in {same}, "
          f"opposite in {opp}, with n or the median flat in {n - same - opp}.")



def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2                   # ties share their mean rank
        i = j + 1
    return r


for group in ("upstream", "self"):
    sel = [x for x in rows if x["group"] == group and first <= x["completed"] <= last and x["files"] is not None]
    if len(sel) < 3:
        print(f"{group}: {len(sel)} reviews with a file count, too few for a rank correlation.")
        continue
    b = ranks([x["wall"] for x in sel])
    rho = {}
    for k in ("files", "cost"):
        a = ranks([x[k] for x in sel])
        rho[k] = statistics.correlation(a, b) if len(set(a)) > 1 and len(set(b)) > 1 else float("nan")
    print(f"{group}: Spearman rho over {len(sel)} single reviews completed in the window: "
          f"(files, wall) {rho['files']:.2f}, (cost, wall) {rho['cost']:.2f}.")
