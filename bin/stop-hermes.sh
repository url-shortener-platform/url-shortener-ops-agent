#!/usr/bin/env bash
# Hermes와 감사 기록기를 멈춘다. 감사 파일과 데이터 폴더는 그대로 둔다.
set -euo pipefail
# docker stop(SIGTERM, 30초)으로 먼저 멈춘다: 게이트웨이가 control socket을 스스로 지우게. rm -f(SIGKILL)만 쓰면
# Docker Desktop 연결 폴더에 지워지지 않는 소켓 항목이 남아 다음 게이트웨이가 시작하지 못한다(12-19 발견).
for n in "${OPS_AGENT_NAME:-ops-agent-hermes}" "${OPS_SINK_NAME:-ops-agent-sink}"; do
  docker stop -t 30 "$n" >/dev/null 2>&1 || true
  docker rm -f "$n" >/dev/null 2>&1 && echo "$n 멈춤" || echo "$n 돌고 있지 않음"
done
