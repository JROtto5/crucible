# Baseline, not crucible: plain Claude Code `/code-review` as the reviewer on ReviewBench (eval/NOTES 2026-12-04,
# "Claude Code /code-review as the reviewer"). Same base image and pinned CLI binary as crucible-rb (copy it into the
# build context as ./claude; not committed). The model is baked in (rb-run-set.sh passes no per-arm -e), e.g.
#   docker build --build-arg MODEL=claude-fable-5-2 -t crucible-rb:crfb bench/reviewbench/coderev
# Credential handed in at run time only.
FROM python:3.13-slim
ARG MODEL
ENV RB_CONFIG_MODEL=${MODEL}
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates jq ripgrep \
    && rm -rf /var/lib/apt/lists/*
COPY claude /usr/local/bin/claude
COPY agent.sh cr_to_findings.py /agent/
RUN chmod 755 /usr/local/bin/claude /agent/agent.sh
ENTRYPOINT ["/agent/agent.sh"]
