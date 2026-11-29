#!/usr/bin/env bash
# stage1_golden.sh [--write] : stage1.py's verdict output on the stored placebo rounds (r8base, r8train), every arm,
# both directions and with --rerun, diffed against stage1_placebo.golden. Pins a change to stage1.py's bars or
# counting that was meant to keep its output. Needs RB (a ReviewBench checkout with both runs, on the build host). $0.
set -u
cd "$(dirname "$0")"
out=$(for a in seat rf mentions; do
  python3 stage1.py $a r8base; python3 stage1.py $a r8train --ref r8base; python3 stage1.py $a r8base --rerun r8train
done 2>&1; python3 stage1.py check r8train 2>&1)
# stage1.py exits 1 on a FAIL verdict, so its status can't tell a verdict from a crash: read the output instead.
if grep -qE '^(Traceback|INCOMPLETE|refused)' <<<"$out" || ! grep -q '^STAGE 1 seat:' <<<"$out"; then
  printf '%s\n' "$out" | grep -E '^(Traceback|INCOMPLETE|refused|[A-Za-z]*Error)' | head -5
  echo "no verdict output (RB=${RB:-unset} lacks the stored runs?): nothing written, nothing compared" >&2; exit 2
fi
if [ "${1:-}" = --write ]; then printf '%s\n' "$out" > stage1_placebo.golden; echo "wrote stage1_placebo.golden"; exit 0; fi
diff <(printf '%s\n' "$out") stage1_placebo.golden && echo "stage1.py output matches stage1_placebo.golden"
