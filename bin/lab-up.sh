#!/usr/bin/env bash
# 실습 환경을 한 번에 다시 세운다(5단계-6 결정 7). Docker Desktop이나 Mac을 다시 켠 뒤에 쓴다. 여러 번 실행해도 된다.
# 재시작 정책(unless-stopped) 대신 이 스크립트를 쓰는 까닭: Docker를 다시 켜면 minikube API의 호스트 포트가 바뀌어
# (12-15: 49462 → 60571) kubeconfig를 minikube start로 고쳐야 하고, Hermes는 ops-lab 뒤에 붙어야 하며(.250 고정 주소,
# bin/run-hermes.sh), 러너 시작기는 고친 kubeconfig로 토큰을 받아야 한다. 순서가 있는 일이라 자동 재시작에 맡기지 않는다.
#
# 순서: 1) minikube ops-lab  2) 앱·모니터링 파드 준비(최대 5분)  3) 감사 기록기·Hermes(bin/run-hermes.sh: 설정 반영·읽기 토큰 새로)
#       4) 러너 시작기(bin/run-runners.sh)  5) 점검(check-target·check-oncall·check-boundary)
# Hermes가 갑자기 꺼졌다면(SIGKILL·Docker 종료) 그때 진행 중이던 Slack 스레드는 Hermes가 "paused"로 멈춰 둔다(끝나지 않은
# 대화를 다시 돌리지 않는 Hermes 안전 장치). 그 스레드에서 이어 말하려면 사람이 /hermes discard 를 보낸다. 자동 사슬 결과물은
# ops-run이 따로 올리므로 영향이 없다(5단계-5).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PROFILE="${OPS_LAB_PROFILE:-ops-lab}"
K=(kubectl --context "$PROFILE")

echo "1/5 minikube $PROFILE"
minikube start -p "$PROFILE" --driver=docker --kubernetes-version=v1.35.1 --memory=3584 --cpus=4 \
  --container-runtime=docker >/dev/null
echo "    API $("${K[@]}" config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null || true)"

echo "2/5 파드 준비 기다림(최대 5분)"
for ns in monitoring url-shortener; do
  "${K[@]}" -n "$ns" wait --for=condition=Ready pod --all --field-selector=status.phase!=Succeeded --timeout=300s >/dev/null \
    || echo "    ⚠️ $ns 파드가 5분 안에 다 준비되지 않음: ${K[*]} -n $ns get pods"
done

echo "3/5 감사 기록기·Hermes"
# 돌고 있는 Hermes는 건드리지 않는다(run-hermes.sh는 docker rm -f라 진행 중 스레드를 paused로 만든다).
if [ "$(docker inspect -f '{{.State.Running}}' "${OPS_AGENT_NAME:-ops-agent-hermes}" 2>/dev/null)" = "true" ]; then
  echo "    Hermes는 이미 돎(설정만 바꿨으면 bin/setup-data.sh 뒤 docker restart)"
  [ "$(docker inspect -f '{{.State.Running}}' "${OPS_SINK_NAME:-ops-agent-sink}" 2>/dev/null)" = "true" ] || "$REPO/bin/run-sink.sh" >/dev/null
else
  "$REPO/bin/run-hermes.sh" >/dev/null
fi

echo "4/5 러너 시작기"
"$REPO/bin/run-runners.sh"

echo "5/5 점검"
fail=0
for c in check-target check-oncall check-boundary; do
  line=$(python3 "$REPO/bin/$c.py" 2>&1 | grep -E '판정' | tail -1 || true)
  case "$line" in *통과*) ;; *) sleep 30; line=$(python3 "$REPO/bin/$c.py" 2>&1 | grep -E '판정' | tail -1 || true);; esac  # 막 켠 직후 한 번 더
  echo "    $c: ${line:-판정 줄 없음}"
  case "$line" in *통과*) ;; *) fail=1;; esac
done
[ "$fail" = 0 ] && echo "준비 끝" || { echo "점검 실패가 있음. 위 명령을 따로 돌려 이유를 본다"; exit 1; }
