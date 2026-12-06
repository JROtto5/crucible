#!/bin/sh
# What an image's Claude Code CLI charges for a known token count, per model, at $0: the CLI is pointed at stub.py, which
# reports a fixed usage block for the model under test (zero for the CLI's own side calls), and total_cost_usd is read
# from --output-format json. Run inside an arm image with no network:
#   docker run --rm --network none -v "$PWD/bench/reviewbench/cost_probe:/p:ro" --entrypoint sh IMAGE /p/probe.sh
# Cells: one token field at a time, 1,000,000 tokens each, so each printed cost is that field's $ per Mtok as the CLI
# prices it. AUTH=oauth authenticates with a dummy OAuth token, as the bench runs do. MODELS (space-separated) picks the models.
MODELS=${MODELS:-claude-fable-5-2 claude-opus-5-5 claude-sonnet-5-5 claude-haiku-5-5}
PORT=${PORT:-18081}
export HOME=/tmp/costprobe-home CLAUDE_CONFIG_DIR=/tmp/costprobe-config IS_SANDBOX=1 ANTHROPIC_API_KEY=sk-cost-probe \
  ANTHROPIC_BASE_URL=http://127.0.0.1:$PORT DISABLE_TELEMETRY=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
unset CLAUDE_CODE_OAUTH_TOKEN
# AUTH=oauth: authenticate as the bench runs do (a subscription OAuth token, here a dummy) instead of an API key
if [ "${AUTH:-}" = oauth ]; then unset ANTHROPIC_API_KEY; export CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-cost-probe; fi
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR"
work=/tmp/costprobe-repo
rm -rf "$work" && mkdir -p "$work"
here=$(cd "$(dirname "$0")" && pwd)
echo "claude $(claude --version), auth ${AUTH:-apikey}"
for m in $MODELS; do
  line="$m"
  for cell in "input 1000000 0 0 0" "output 0 1000000 0 0" "cache_write 0 0 1000000 0" "cache_read 0 0 0 1000000"; do
    set -- $cell
    name=$1; shift
    TARGET=$m python3 "$here/stub.py" "$PORT" "$@" > /tmp/costprobe-stub.log 2>&1 &
    stub=$!
    sleep 1
    cost=$(cd "$work" && timeout 60 claude -p hi --model "$m" --max-turns 1 --output-format json \
      --dangerously-skip-permissions 2>/dev/null | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("total_cost_usd"))
except Exception: print("NO-RESULT")')
    kill $stub 2>/dev/null; wait $stub 2>/dev/null
    line="$line $name=\$$cost/Mtok"
  done
  echo "$line"
done
