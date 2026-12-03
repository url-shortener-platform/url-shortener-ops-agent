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
# 읽기 툴(설계 P1)용: minikube 운영 대상이 있으면 읽기 전용 계정 토큰(7일)과 CA를 데이터 폴더에 두고 네트워크를 잇는다.
# 토큰은 출력하지 않는다. 운영 대상이 없으면 읽기 툴은 "클러스터 연결 없음"을 돌려준다.
LAB="${OPS_LAB_PROFILE:-ops-lab}"
K8S_API=""
if docker network inspect "$LAB" >/dev/null 2>&1 && \
   kubectl --context "$LAB" -n ops-agent get serviceaccount ops-agent-read >/dev/null 2>&1; then
  ( umask 077; mkdir -p "$BASE/hermes-data/ops-read"
    kubectl --context "$LAB" -n ops-agent create token ops-agent-read --duration=168h > "$BASE/hermes-data/ops-read/token.tmp"
    mv "$BASE/hermes-data/ops-read/token.tmp" "$BASE/hermes-data/ops-read/token" )
  cp "$HOME/.minikube/ca.crt" "$BASE/hermes-data/ops-read/ca.crt"
  K8S_API="https://$LAB:8443"
fi
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --network "${OPS_AGENT_NET:-ops-agent-net}" \
  --env-file "$BASE/.env" -e OPS_AUDIT_SINK="$SINK:7070" -e OPS_K8S_API="$K8S_API" \
  -e HERMES_UID="$(id -u)" -e HERMES_GID="$(id -g)" \
  -v "$BASE/hermes-data:/opt/data" \
  --memory 3g --cpus 2 \
  "$IMG" gateway run >/dev/null
[ -n "$K8S_API" ] && docker network connect "$LAB" "$NAME"
echo "실행: $NAME (로그: docker logs -f $NAME)${K8S_API:+ · 읽기 툴 대상 $K8S_API}"
