"""cr_to_findings.py <stream.jsonl> <claude config dir> [<review.json to write>] : map one `claude -p "/code-review ..."`
run (--output-format stream-json) to ReviewBench's findings format. Baseline only, not crucible (eval/NOTES 2026-12-04).

Where the findings are (Claude Code 2.1.319, read from probe runs): in -p mode the command runs as a subagent task
(`task_started`, description "/code-review") whose last reply holds a ```json array of {file, line, summary,
failure_scenario}; the parent then rewrites it as prose. So the array is read from the subagent's transcript (the
`task_notification`'s output_file, else <config>/projects/*/*/subagents/agent-<task_id>.jsonl), else from a json block
in the final result. Prose is never parsed.
Exit 3 (rerun the PR): any account-limit message (the CLI reports a refused call as subtype "success", probe 2), a
result that is an error other than the budget cap, or no findings block at all. A run the --max-budget-usd cap cut
writes what it has (often nothing) and exits 0, as a crucible pass the budget cut still scores.
The written review.json is the minimum eval/replays/arm_reach.py reads: findings (title = summary, stage
"code-review"), cost_usd (the result's total_cost_usd, which includes the subagent: probe 1 matched it to the subagent's
own usage), review_model, and model_fallbacks when the requested model did no paid work but another did. It also
carries `tokens` (eval/NOTES 2026-12-06, why the built-in costs less than crucible's single pass): the result's token
kinds per model (modelUsage, which includes the subagent), its num_turns, and the subagent transcripts' assistant turns
and tool calls by name. Nothing in the findings file depends on it."""
import glob, json, os, re, sys

LIMIT_RX = re.compile(r"hit your [\w -]*limit|spend limit|usage limit", re.I)   # crucible.util.LIMIT_RX's wording
BLOCK_RX = re.compile(r"```(?:json)?\s*(\[.*?\])\s*```", re.S)
SEVERITY = "important"      # /code-review gives none; the judge's high view goes by the golden item, not this tag
PRODUCER = "claude-code-review"
RERUN = 3
# crucible.util.TOKEN_FIELDS (the container has no crucible package; a test keeps the two equal)
TOKEN_FIELDS = (("input", "inputTokens", "input_tokens"), ("output", "outputTokens", "output_tokens"),
                ("cache_read", "cacheReadInputTokens", "cache_read_input_tokens"),
                ("cache_creation", "cacheCreationInputTokens", "cache_creation_input_tokens"))


def records(path):
    out = []
    for ln in open(path, errors="replace"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def texts(recs):
    """Every assistant text block, in order."""
    for d in recs:
        m = d.get("message")
        if d.get("type") == "assistant" and isinstance(m, dict):
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text":
                    yield c.get("text") or ""


def no_paid_work(res):
    """A result record of a run no model was paid for: what a refused call leaves (probe 2: cost 0, modelUsage {})."""
    return not res.get("total_cost_usd") and not any((u or {}).get("costUSD") for u in (res.get("modelUsage") or {}).values())


def limit_hit(recs):
    """The first account-limit message in a stream or transcript, or None. The result's text counts only when the run
    errored or did no paid work: a finished review's prose can say "usage limit" about the code it reviewed."""
    for d in recs:
        if (d.get("type") == "result" and (d.get("is_error") or no_paid_work(d))
                and LIMIT_RX.search(str(d.get("result") or ""))):
            return str(d["result"])[:200]
        m = d.get("message")
        if d.get("type") == "assistant" and (d.get("isApiErrorMessage") or (isinstance(m, dict) and
                                             m.get("model") == "<synthetic>")):
            for t in texts([d]):
                if LIMIT_RX.search(t):
                    return t[:200]
    return None


def last_block(strings):
    """The last parseable ```json array in the strings, or None."""
    found = None
    for s in strings:
        for m in BLOCK_RX.finditer(s):
            try:
                v = json.loads(m.group(1))
            except ValueError:
                continue
            if isinstance(v, list):
                found = v
    return found


def transcripts(recs, config):
    """The /code-review subagent transcripts of a stream, as paths that exist."""
    ids = [d.get("task_id") for d in recs if d.get("subtype") == "task_started"
           and str(d.get("description") or "").startswith("/code-review")]
    out = []
    for d in recs:
        if d.get("subtype") == "task_notification" and d.get("task_id") in ids:
            p = d.get("output_file") or ""
            if p and os.path.isfile(p):
                out.append(p)
                ids.remove(d["task_id"])
    for t in ids:
        out += glob.glob(os.path.join(config, "projects", "*", "*", "subagents", f"agent-{t}.jsonl"))
    return out


def tokens_of(res, subs):
    """Where the run's tokens went, for comparing its cost with a crucible pass: token kinds per model and summed,
    from the result's modelUsage (the CLI's own per-model totals, subagent included); num_turns from the result; and
    from the subagent transcripts the assistant turns (one per message id: stream-json splits a message into one
    record per content block, each repeating its usage, so usage is never summed from transcripts) and tool calls
    by tool name."""
    by_model = {m: {k: int((u or {}).get(camel) or 0) for k, camel, _ in TOKEN_FIELDS}
                for m, u in (res.get("modelUsage") or {}).items() if isinstance(u, dict)}
    out = {k: sum(u[k] for u in by_model.values()) for k, _, _ in TOKEN_FIELDS}
    turns, tools = set(), {}
    for recs in subs:
        for d in recs:
            m = d.get("message")
            if d.get("type") != "assistant" or not isinstance(m, dict) or m.get("model") == "<synthetic>":
                continue
            turns.add(m.get("id") or id(m))
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    tools[str(c.get("name"))] = tools.get(str(c.get("name")), 0) + 1
    return {**out, "by_model": by_model, "num_turns": res.get("num_turns"), "subagent_turns": len(turns),
            "tool_calls": dict(sorted(tools.items()))}


def rows(block, repo="/work/repo"):
    """ReviewBench rows from the findings array; an item with no file or no positive int line is left out."""
    out = []
    for x in block:
        if not isinstance(x, dict):
            continue
        f, line = str(x.get("file") or ""), x.get("line")
        if f.startswith(repo.rstrip("/") + "/"):
            f = f[len(repo.rstrip("/")) + 1:]
        f = f.removeprefix("./")
        if not f or isinstance(line, bool) or not isinstance(line, int) or line < 1:
            continue
        s, why = str(x.get("summary") or "").strip(), str(x.get("failure_scenario") or "").strip()
        out.append({"file": f, "start_line": line, "end_line": line, "producer": PRODUCER,
                    "message": f"[{SEVERITY}] {s}: {why}"[:4000] if why else f"[{SEVERITY}] {s}"[:4000],
                    "_item": {"title": s, "problem": why, "severity": SEVERITY, "file": f, "line": line,
                              "stage": "code-review"}})
    return out


def convert(stream, config, model=None, repo="/work/repo"):
    """(findings rows, review dict, failure reason or None)."""
    recs = records(stream)
    res = next((d for d in reversed(recs) if d.get("type") == "result"), {})
    subs = [records(p) for p in transcripts(recs, config)]
    usage = res.get("modelUsage") or {}
    paid = {m: (u or {}).get("costUSD") or 0 for m, u in usage.items()}
    review = {"status": "done", "reviewer": "claude-code /code-review", "cost_usd": res.get("total_cost_usd"),
              "review_model": model or (max(paid, key=paid.get) if paid else None), "model_usage": paid,
              "result_subtype": res.get("subtype"), "budget_cut": str(res.get("subtype") or "").startswith(
                  "error_max_budget"), "model_fallbacks": [], "tokens": tokens_of(res, subs), "findings": []}
    if model and not paid.get(model) and any(paid.values()):
        review["model_fallbacks"] = [{"requested": model, "used": sorted(m for m, c in paid.items() if c)}]
    why = limit_hit(recs) or next((h for h in map(limit_hit, subs) if h), None)
    if why:
        why = f"account limit: {why}"
    elif not res:
        why = "no result record (the CLI died or timed out)"
    elif res.get("is_error") and not review["budget_cut"]:
        why = f"result {res.get('subtype')}: {str(res.get('result'))[:160]}"
    block = last_block(t for s in subs for t in texts(s))
    if block is None:
        block = last_block([str(res.get("result") or "")])
    if block is None and not why and not review["budget_cut"]:
        why = "no findings block in the /code-review output"
    out = rows(block or [], repo)
    review["findings"] = [r.pop("_item") for r in out]
    if why:
        review["status"], review["reason"] = "failed", why
    return out, review, why


def main(argv):
    stream, config = argv[0], argv[1]
    keep = argv[2] if len(argv) > 2 else ""
    out, review, why = convert(stream, config, os.environ.get("RB_CONFIG_MODEL"), os.environ.get("RB_REPO", "/work/repo"))
    if keep:
        with open(keep, "w") as fh:
            json.dump(review, fh, indent=1)
    n = len(out)
    print(f"kept {n} of {n} findings; cost ${review.get('cost_usd') or 0:.2f} model {review.get('review_model')}"
          + (" (budget cut)" if review["budget_cut"] else ""), file=sys.stderr)
    if why:
        print(f"FAILED: {why}; rerun this PR", file=sys.stderr)
    pr = json.load(open(os.environ["RB_PR_JSON"]))
    print(json.dumps({"pr": {"repo": pr.get("repo") or f"https://github.com/{os.environ['RB_NWO']}",
                             "pr_number": int(os.environ["RB_PR_NUMBER"]), "base": os.environ["RB_BASE"],
                             "head": os.environ["RB_HEAD"]}, "agent": PRODUCER, "findings": out}))
    return RERUN if why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
