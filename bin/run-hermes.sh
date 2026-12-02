#!/usr/bin/env bash
# Hermes 게이트웨이를 Docker로 띄운다. 홈 폴더·docker.sock은 연결하지 않고, 열어 두는 포트도 없다(Slack Socket Mode).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
IMG="${OPS_AGENT_IMAGE:-ops-agent-hermes:v0.23.5}"
NAME="${OPS_AGENT_NAME:-ops-agent-hermes}"
python3 "$REPO/bin/check-env.py" --need hermes
"$REPO/bin/setup-data.sh"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" \
  --env-file "$BASE/.env" \
  -e HERMES_UID="$(id -u)" -e HERMES_GID="$(id -g)" \
  -v "$BASE/hermes-data:/opt/data" \
  --memory 3g --cpus 2 \
  "$IMG" gateway run >/dev/null
echo "실행: $NAME (로그: docker logs -f $NAME)"
