#!/usr/bin/env bash
# ReviewBench adapter for the /code-review baseline: one PR in, one findings file out. Runs
# `claude -p "/code-review <effort>"` on the PR as a user would before pushing: the PR is one commit on a branch whose
# upstream is a local `main` at the PR's base, so every diff the command's Phase 0 may pick (@{upstream}...HEAD,
# main...HEAD, HEAD~1) is exactly base..head. The commit message is the PR title and body (the author's own words; crucible
# gets the same text as PR_DRAFT.md).
# RB_CONFIG_MODEL (required, e.g. claude-opus-5-5), RB_CONFIG_EFFORT (default high), RB_CONFIG_BUDGET (USD, default 5,
# crucible-rb's), RB_CONFIG_TIMEOUT (seconds, default 3300). Exit 3 = rerun this PR (account limit, or no findings
# block); a run the budget cut scores as what it wrote, as a crucible pass the budget cut does.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export HOME=/tmp/home CLAUDE_CONFIG_DIR=/tmp/claude-config PYTHONDONTWRITEBYTECODE=1
# the container is a throwaway sandbox; the CLI refuses --dangerously-skip-permissions as root without this
export IS_SANDBOX=1
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR"
repo=${RB_REPO:-/work/repo}
model=${RB_CONFIG_MODEL:?set RB_CONFIG_MODEL}
effort=${RB_CONFIG_EFFORT:-high}
budget=${RB_CONFIG_BUDGET:-5}
echo "claude $(claude --version) /code-review $effort model=$model budget=$budget"
git config --global --add safe.directory '*'
git config --global user.email bench@example.invalid; git config --global user.name bench
msg=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("title") or "") + "\n\n" + (d.get("body") or ""))' "$RB_PR_JSON") \
  || { echo "FAILED: could not read $RB_PR_JSON" >&2; exit 3; }
cd "$repo" && git checkout -q --detach "$RB_HEAD" && git branch -f main "$RB_BASE" \
  && git checkout -q -B crucible-pr "$RB_HEAD" && git reset -q --soft "$RB_BASE" \
  && git commit -q --allow-empty --allow-empty-message --no-verify -m "$msg" && git branch -q -u main \
  && [ "$(git rev-parse 'HEAD^{tree}')" = "$(git rev-parse "$RB_HEAD^{tree}")" ] \
  || { echo "FAILED: could not stage the PR as one commit on main" >&2; exit 3; }
timeout "${RB_CONFIG_TIMEOUT:-3300}" claude -p "/code-review $effort" --model "$model" --output-format stream-json \
  --verbose --max-budget-usd "$budget" --dangerously-skip-permissions > /tmp/cr.jsonl 2> /tmp/cr.err
echo "claude exit $?"
tail -n 3 /tmp/cr.err
keep=""
[ "${RB_CONFIG_KEEP_REVIEW:-0}" = 1 ] && keep="$(dirname "$RB_OUT")/review.json"
python3 "$here/cr_to_findings.py" /tmp/cr.jsonl "$CLAUDE_CONFIG_DIR" "$keep" > "$RB_OUT"
