#!/usr/bin/env bash
set -euo pipefail
docker rm -f "${OPS_AGENT_NAME:-ops-agent-hermes}" >/dev/null 2>&1 && echo "멈춤" || echo "돌고 있지 않음"
