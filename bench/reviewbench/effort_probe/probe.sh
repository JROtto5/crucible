#!/bin/sh
# What reasoning effort an image's Claude Code CLI actually sends, per model and --effort, at $0: the CLI is pointed at
# stub.py (which answers 400), so no request reaches a real API. Run inside an arm image with no network:
#   docker run --rm --network none -v "$PWD/bench/reviewbench/effort_probe:/p:ro" --entrypoint sh IMAGE /p/probe.sh
# MODELS and EFFORTS (space-separated; "none" = no --effort flag, the CLI's own default) pick the cells.
# Prints one line per cell: the first /v1/messages request's model, thinking, output_config and max_tokens, or NO REQUEST.
MODELS=${MODELS:-claude-fable-5-2 claude-opus-5-5 claude-sonnet-5-5 claude-haiku-5-5}
EFFORTS=${EFFORTS:-none low medium high}
PORT=${PORT:-18080}
export HOME=/tmp/effprobe-home CLAUDE_CONFIG_DIR=/tmp/effprobe-config IS_SANDBOX=1 ANTHROPIC_API_KEY=sk-effort-probe \
  ANTHROPIC_BASE_URL=http://127.0.0.1:$PORT DISABLE_TELEMETRY=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
unset CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_EFFORT_LEVEL
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR"
here=$(cd "$(dirname "$0")" && pwd)
log=/tmp/effprobe-stub.log
python3 "$here/stub.py" "$PORT" > "$log" 2>&1 &
stub=$!
trap 'kill $stub 2>/dev/null' EXIT
sleep 1
echo "claude $(claude --version)"
for m in $MODELS; do
  for e in $EFFORTS; do
    if [ "$e" = none ]; then flag=""; else flag="--effort $e"; fi
    start=$(wc -l < "$log")
    (cd /tmp && timeout 60 claude -p "hi" --model "$m" $flag --max-turns 1 >/dev/null 2>&1)
    got=$(tail -n +"$((start + 1))" "$log" | grep -a '"/v1/messages' | grep -av count_tokens | head -1)
    echo "$m effort=$e: ${got:-NO REQUEST}"
  done
done
