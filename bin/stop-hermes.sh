#!/usr/bin/env bash
# Hermes와 감사 기록기를 멈춘다. 감사 파일과 데이터 폴더는 그대로 둔다.
set -euo pipefail
for n in "${OPS_AGENT_NAME:-ops-agent-hermes}" "${OPS_SINK_NAME:-ops-agent-sink}"; do
  docker rm -f "$n" >/dev/null 2>&1 && echo "$n 멈춤" || echo "$n 돌고 있지 않음"
done
