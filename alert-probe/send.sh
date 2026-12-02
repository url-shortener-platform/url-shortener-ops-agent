#!/usr/bin/env bash
# 시험 알람 하나를 보낸다. 사용: alert-probe/send.sh A|B|C|D
set -euo pipefail
CASE="${1:?A, B, C, D 중 하나}"
docker exec ops-agent-alertmanager amtool alert add "alertname=OpsDemoAlert${CASE}" "case=${CASE}" severity=warning \
  --annotation="summary=첫 시연 알람 멘션 형식 시험 ${CASE}" --alertmanager.url=http://localhost:9093
echo "보냄: case ${CASE}"
