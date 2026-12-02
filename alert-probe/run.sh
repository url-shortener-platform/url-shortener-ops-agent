#!/usr/bin/env bash
# 로컬 Alertmanager v0.35.1을 띄운다(포트를 열지 않는다. 알람은 send.sh가 컨테이너 안 amtool로 넣는다).
set -euo pipefail
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
AP="$BASE/alert-probe"
[ -f "$AP/alertmanager.yml" ] || { echo "먼저 python3 alert-probe/render.py"; exit 1; }
docker rm -f ops-agent-alertmanager >/dev/null 2>&1 || true
docker run -d --name ops-agent-alertmanager \
  -v "$AP/alertmanager.yml:/etc/alertmanager/alertmanager.yml:ro" \
  -v "$AP/secrets:/etc/alertmanager/secrets:ro" \
  prom/alertmanager:v0.35.1 --config.file=/etc/alertmanager/alertmanager.yml --cluster.listen-address= >/dev/null
echo "실행: ops-agent-alertmanager"
