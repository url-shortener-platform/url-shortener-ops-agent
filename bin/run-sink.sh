#!/usr/bin/env bash
# 감사 기록기(설계 P9)를 Hermes와 다른 컨테이너·다른 UID로 띄운다. 감사 파일 폴더는 이 컨테이너에만 연결한다.
# 이미지는 이미 받아 둔 Hermes 이미지의 Python만 쓴다(새로 내려받는 것 없음). 포트는 밖으로 열지 않는다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
IMG="${OPS_AGENT_IMAGE:-ops-agent-hermes:v0.23.5}"
NET="${OPS_AGENT_NET:-ops-agent-net}"
NAME="${OPS_SINK_NAME:-ops-agent-sink}"
SINK_UID="${OPS_SINK_UID:-10001}"
umask 077
mkdir -p "$BASE/audit"
docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --network "$NET" \
  --user "$SINK_UID:$SINK_UID" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 128m --cpus 0.5 \
  -e OPS_SINK_FILE=/audit/audit.jsonl -e OPS_SINK_PORT=7070 -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$BASE/audit:/audit" -v "$REPO/sink:/sink:ro" \
  --entrypoint /opt/hermes/.venv/bin/python3 "$IMG" -B /sink/audit_sink.py >/dev/null
echo "실행: $NAME (uid $SINK_UID, 파일 $BASE/audit/audit.jsonl)"
