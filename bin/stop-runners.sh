#!/usr/bin/env bash
# 실행 러너 시작기를 멈추고 러너 컨테이너와 GitHub 등록을 지운다(3단계-1). 진행 중인 job이 있으면 그 job은 실패한다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
if [ -f "$BASE/runner/launcher.pid" ]; then
  kill "$(cat "$BASE/runner/launcher.pid")" 2>/dev/null || true
  rm -f "$BASE/runner/launcher.pid"
fi
python3 "$REPO/runner/launcher.py" down
