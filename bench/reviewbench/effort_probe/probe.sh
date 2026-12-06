#!/bin/sh
# What reasoning effort an image's Claude Code CLI actually sends, per model and --effort, at $0: the CLI is pointed at
# stub.py (which answers 400), so no request reaches a real API. Run inside an arm image with no network:
#   docker run --rm --network none -v "$PWD/bench/reviewbench/effort_probe:/p:ro" --entrypoint sh IMAGE /p/probe.sh
# MODELS and EFFORTS (space-separated; "none" = no --effort flag, the CLI's own default) pick the cells. PROMPT (default
# "hi") is what -p sends: PROMPT="/code-review high" shows the request a forked skill makes, in a scratch git repo.
# ALL=1 prints every request of a cell, not only the first (any other value: the first).
# Prints a line per cell: the first /v1/messages request's model, thinking, output_config and max_tokens (every request,
# one per line, with ALL=1), or NO REQUEST.
MODELS=${MODELS:-claude-fable-5-2 claude-opus-5-5 claude-sonnet-5-5 claude-haiku-5-5}
EFFORTS=${EFFORTS:-none low medium high}
PORT=${PORT:-18080}
PROMPT=${PROMPT:-hi}
# ALL=1: every request of a cell (the 1000 only bounds a runaway log); anything else: the first only
keep=1; [ "${ALL:-}" = 1 ] && keep=1000
export HOME=/tmp/effprobe-home CLAUDE_CONFIG_DIR=/tmp/effprobe-config IS_SANDBOX=1 ANTHROPIC_API_KEY=sk-effort-probe \
  ANTHROPIC_BASE_URL=http://127.0.0.1:$PORT DISABLE_TELEMETRY=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
unset CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_EFFORT_LEVEL
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR"
work=/tmp/effprobe-repo
rm -rf "$work" && mkdir -p "$work" && git -C "$work" init -q 2>/dev/null
here=$(cd "$(dirname "$0")" && pwd)
log=/tmp/effprobe-stub.log
python3 "$here/stub.py" "$PORT" > "$log" 2>&1 &
stub=$!
trap 'kill $stub 2>/dev/null' EXIT
sleep 1
echo "claude $(claude --version), prompt: $PROMPT"
for m in $MODELS; do
  for e in $EFFORTS; do
    if [ "$e" = none ]; then flag=""; else flag="--effort $e"; fi
    start=$(wc -l < "$log")
    (cd "$work" && timeout 60 claude -p "$PROMPT" --model "$m" $flag --max-turns 1 --dangerously-skip-permissions >/dev/null 2>&1)
    got=$(tail -n +"$((start + 1))" "$log" | grep -a '"/v1/messages' | grep -av count_tokens | head -n "$keep")
    echo "$m effort=$e: ${got:-NO REQUEST}"
  done
done
