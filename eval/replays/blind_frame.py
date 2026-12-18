# Frame for the 30+30 blind sample: kept, model-review findings (deduped exactly as crucible stats does),
# split by latest answer: refuted vs held up (fixed|deferred). Seeded draw; prints ids only, no labels shown.
# --packet IDS_FILE [--clones DIR ...]: the labeller's packet for each repo:id (title, problem, file:line, diff hunk).
# Built from an allowlist, so no verification, verdict, answer, disposition or arm field can reach the labeller.
import os, sys, random, collections, subprocess
sys.path.insert(0, os.path.expanduser("~/dev/crucible"))
from crucible import stats
from crucible.util import HOME

PACKET_FIELDS = ("title", "problem", "file", "line")    # reviewer's own claim only; everything else is left out


def hunk(clone, base, sha, path, line, ctx=3):
    """The diff hunk of base..sha in `path` that touches `line` (or the first hunk), or None without a clone/commit."""
    if not (clone and base and sha and path):
        return None
    r = subprocess.run(["git", "-C", clone, "diff", f"-U{ctx}", base, sha, "--", path], capture_output=True, text=True,
                       env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))
    if r.returncode != 0 or "@@" not in r.stdout:
        return None
    hunks = ["@@" + h for h in ("\n" + r.stdout).split("\n@@")[1:]]
    for h in hunks:
        try:
            start, n = (h.split("+", 1)[1].split(" ", 1)[0].split(",") + ["1"])[:2]
            if line and int(start) <= int(line) < int(start) + int(n):
                return h.rstrip("\n")
        except (ValueError, IndexError):
            continue
    return hunks[0].rstrip("\n") if hunks else None


def packet(ids, reviews, clones=()):
    """One labeller item per 'repo:id', in the given order: PACKET_FIELDS plus 'hunk'. Nothing else is copied."""
    by = {}
    for repo, rev in reviews:
        for f in rev.get("findings", []) + rev.get("dropped", []):
            if f.get("id"):
                by.setdefault((repo, f["id"]), (f, rev))
    names = {os.path.basename(c).lower(): c for c in clones}
    where = {}

    def clone_for(repo, sha, base):
        # The same-name clone first; else any clone holding both commits. Worktrees are often named per PR
        # (bvh-961, not three-mesh-bvh), so name matching alone left those packets without a hunk.
        if not (sha and base):
            return None
        if sha not in where:
            from crucible.anchoring import locate
            where[sha] = locate(list(clones), sha, base, prefer=names.get(repo.split("__", 1)[-1].lower()))
        return where[sha]

    out = []
    for rid in ids:
        repo, fid = rid.split(":", 1)
        f, rev = by.get((repo, fid), ({}, {}))
        item = {"id": rid, **{k: f.get(k) for k in PACKET_FIELDS}}
        clone = clone_for(repo, rev.get("sha"), rev.get("base"))
        item["hunk"] = hunk(clone, rev.get("base"), rev.get("sha"), f.get("file"), f.get("line"))
        out.append(item)
    return out


def render(items):
    lines = []
    for i, it in enumerate(items, 1):
        lines += [f"## {i}. {it['id']}", f"{it['file']}:{it['line']}", f"**{it['title']}**", "", it["problem"] or "", ""]
        lines += ["```diff", it["hunk"], "```", ""] if it["hunk"] else ["(no local clone has this commit; no hunk)", ""]
    return "\n".join(lines)


def arms(reviews, answers):
    """Kept findings with an answer, pooled by the answer's arm: refuted, declined (its own arm since 12-18,
    never folded into held_up) or held_up."""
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
        d = latest["disposition"]
        arm = d if d in ("refuted", "declined") else "held_up"
        pools[arm].append(f'{u["repo"]}:{min(u["ids"])}')
    return pools


def main(argv):
    reviews, answers, _ = stats._load(os.path.join(HOME, "reviews"), include_self=False, project=None)
    if argv and argv[0] == "--packet":
        ids = [l.strip() for l in open(argv[1]) if l.strip()]
        dirs = [argv[i + 1] for i, a in enumerate(argv) if a == "--clones"]
        from crucible.anchoring import find_clones
        print(render(packet(ids, reviews, find_clones(dirs) if dirs else ())))
        return
    SEED = int(argv[0])
    pools = arms(reviews, answers)
    rng = random.Random(SEED)
    for arm in ("refuted", "held_up", "declined"):  # declined last, so the first two draws match the 12-17 frame
        pool = sorted(pools[arm])
        print(f"POOL {arm} {len(pool)}")
        for x in rng.sample(pool, min(30, len(pool))): print(arm, x)


if __name__ == "__main__":
    main(sys.argv[1:])
