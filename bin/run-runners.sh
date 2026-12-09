#!/usr/bin/env bash
# 실행 러너 시작기(3단계-1)를 띄운다. 라벨마다(dev-wait·dev-act) job 하나짜리 러너를 1개씩 유지한다.
# 러너 컨테이너는 Hermes와 다른 네트워크(ops-runner-net)·uid 1001·읽기 전용 루트·권한 없음으로 돈다(runner/launcher.py).
# 필요: ops-runner App 키(bin/app-manifests.py), 러너 이미지(없으면 runner/Dockerfile로 만듦), ops-lab RBAC(target/ops-runner-rbac.yaml).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
LAB="${OPS_LAB_CONTEXT:-ops-lab}"
IMG="${OPS_RUNNER_IMAGE:-ops-agent-runner:2.338.2}"
umask 077
mkdir -p "$BASE/runner"
chmod 700 "$BASE/runner"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$REPO/runner"
docker network inspect ops-runner-net >/dev/null 2>&1 || docker network create --label ops-agent=runner ops-runner-net >/dev/null
kubectl --context "$LAB" apply -f "$REPO/target/ops-runner-rbac.yaml" >/dev/null
if [ -f "$BASE/runner/launcher.pid" ] && kill -0 "$(cat "$BASE/runner/launcher.pid")" 2>/dev/null; then
  echo "시작기가 이미 돈다(pid $(cat "$BASE/runner/launcher.pid"))"; exit 0
fi
nohup python3 -u "$REPO/runner/launcher.py" run >>"$BASE/runner/launcher.log" 2>&1 &
echo $! > "$BASE/runner/launcher.pid"
echo "시작기 pid $! · 기록 $BASE/runner/launcher.log · 상태: python3 runner/launcher.py status"
