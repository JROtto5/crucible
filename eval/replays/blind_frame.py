# Frame for the 30+30 blind sample: kept, model-review findings (deduped exactly as crucible stats does),
# split by latest answer: refuted vs held up (fixed|deferred). Seeded draw; prints ids only, no labels shown.
import os, sys, random, collections
sys.path.insert(0, os.path.expanduser("~/dev/crucible"))
from crucible import stats
from crucible.util import HOME
SEED = int(sys.argv[1])
reviews, answers, _ = stats._load(os.path.join(HOME, "reviews"), include_self=False, project=None)
g, findings = stats._Groups(), []
for repo, rev in reviews:
    for f, kept in [(f, True) for f in rev.get("findings", [])] + [(f, False) for f in rev.get("dropped", [])]:
        if not f.get("id") or f.get("source") != "review" or (f.get("verification") or {}).get("method") == "rule":
            continue
        ik, tk = ("id", repo, f["id"]), ("title", repo, stats._norm(f.get("title")))
        g.union(ik, tk); findings.append((repo, ik, kept))
uniq = {}
for repo, ik, kept in findings:
    u = uniq.setdefault(g.find(ik), {"repo": repo, "ids": set(), "kept": False})
    u["ids"].add(ik[2]); u["kept"] |= kept
pools = collections.defaultdict(list)
for u in uniq.values():
    if not u["kept"]: continue
    latest = None
    for fid in u["ids"]:
        a = answers.get((u["repo"], fid))
        if a and (latest is None or (a.get("at") or "") >= (latest.get("at") or "")): latest = a
    if not latest: continue
    arm = "refuted" if latest["disposition"] == "refuted" else "held_up"
    pools[arm].append(f'{u["repo"]}:{min(u["ids"])}')
rng = random.Random(SEED)
for arm in ("refuted", "held_up"):
    pool = sorted(pools[arm])
    print(f"POOL {arm} {len(pool)}")
    for x in rng.sample(pool, 30): print(arm, x)
