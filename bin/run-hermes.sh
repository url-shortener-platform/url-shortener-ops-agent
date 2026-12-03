#!/usr/bin/env bash
# Hermes 게이트웨이를 Docker로 띄운다. 홈 폴더·docker.sock·감사 폴더는 연결하지 않고, 열어 두는 포트도 없다(Slack Socket Mode).
# 감사 기록은 내부 네트워크의 기록기(ops-agent-sink)로 보낸다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
IMG="${OPS_AGENT_IMAGE:-ops-agent-hermes:v0.23.5}"
NAME="${OPS_AGENT_NAME:-ops-agent-hermes}"
python3 "$REPO/bin/check-env.py" --need hermes
"$REPO/bin/setup-data.sh"
# 감사 기록기가 없으면 먼저 띄운다(Hermes는 기록기 없이는 툴을 실행하지 않는다)
SINK="${OPS_SINK_NAME:-ops-agent-sink}"
[ "$(docker inspect -f '{{.State.Running}}' "$SINK" 2>/dev/null)" = "true" ] || "$REPO/bin/run-sink.sh"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --network "${OPS_AGENT_NET:-ops-agent-net}" \
  --env-file "$BASE/.env" -e OPS_AUDIT_SINK="$SINK:7070" \
  -e HERMES_UID="$(id -u)" -e HERMES_GID="$(id -g)" \
  -v "$BASE/hermes-data:/opt/data" \
  --memory 3g --cpus 2 \
  "$IMG" gateway run >/dev/null
echo "실행: $NAME (로그: docker logs -f $NAME)"
