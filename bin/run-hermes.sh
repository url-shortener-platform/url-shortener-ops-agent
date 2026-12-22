#!/usr/bin/env bash
# Hermes 게이트웨이를 Docker로 띄운다. 홈 폴더·docker.sock·감사 폴더는 연결하지 않고, 열어 두는 포트도 없다(Slack Socket Mode).
# 감사 기록은 내부 네트워크의 기록기(ops-agent-sink)로 보낸다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
IMG="${OPS_AGENT_IMAGE:-ops-agent-hermes:v0.23.5}"
NAME="${OPS_AGENT_NAME:-ops-agent-hermes}"
# 컨테이너 가드(5단계-8): 같은 데이터 폴더(또는 그 아래)를 연결한 다른 컨테이너가 돌고 있으면 시작하지 않는다.
# 이름만 바꿔 두 번 띄우면 docker rm -f가 앞의 것을 지우지 못해 Hermes가 둘이 된다. 플러그인도 데이터 폴더 잠금으로
# 두 번째 Hermes의 글·툴을 막는다(hermes/plugins/ops-fake/instance.py). 여기서는 토큰·env 파일을 만들기 전에 알려 주고 멈춘다.
guard_shared_data() {  # 소켓 정리 직전에 한 번 더 부른다(그 사이 다른 이름으로 띄운 Hermes의 소켓을 지우지 않게)
  for c in $(docker ps -q); do
    n="$(docker inspect -f '{{.Name}}' "$c" 2>/dev/null)" || continue  # 그 사이 끝난 컨테이너
    n="${n#/}"
    [ "$n" = "$NAME" ] && continue
    mounts="$(docker inspect -f '{{range .Mounts}}{{.Source}}{{"\n"}}{{end}}' "$c" 2>/dev/null)" || continue
    if printf '%s\n' "$mounts" | grep -Fxq -e "$BASE/hermes-data" -e "$BASE" || printf '%s\n' "$mounts" | grep -Fq "$BASE/hermes-data/"; then
      echo "시작 거부: 컨테이너 $n 이(가) 같은 데이터 폴더($BASE/hermes-data)를 쓰는 중입니다. 하나만 남기세요." >&2
      exit 1
    fi
  done
}
guard_shared_data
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
# EKS 읽기(6단계-3f, 결정 ㉠): bin/ops-power.sh up·renew가 쓰는 임시 자격 폴더만 데이터 폴더 위에 읽기 전용으로 덮어 연결한다.
# 컨테이너가 이 폴더를 고치거나 링크로 바꿀 수 없다. AWS가 꺼져 있으면 빈 폴더이고, 읽기 툴은 "EKS 연결 없음"을 돌려준다.
# 폴더는 지우고 다시 만들지 않는다(연결이 옛 폴더를 가리키게 됨. down은 안의 파일만 지운다).
EKS_DIR="$BASE/hermes-data/ops-read-eks"
if [ -L "$EKS_DIR" ] || { [ -e "$EKS_DIR" ] && [ ! -d "$EKS_DIR" ]; }; then
  echo "시작 거부: ops-read-eks가 심볼릭 링크이거나 폴더가 아닙니다. 확인하고 지운 뒤 다시 실행하세요." >&2
  exit 1
fi
( umask 077; mkdir -p "$EKS_DIR" )
chmod 700 "$EKS_DIR"
# prod 알람 채널 ID(결정 ㉣): 이 채널의 글만 EKS로 읽는다. 없으면 모든 채널이 lab이다. 모양·lab과 다른지는 check-env.py가 위에서 봤다.
PROD_CHANNEL="$(grep -E '^OPS_PROD_CHANNEL_ID=' "$BASE/.env" | tail -1 | cut -d= -f2- | tr -d '[:space:]' || true)"
# 가릴 AWS 계정 ID(결정 12): 증거 반출과 같은 목록(aws/keep.json·aws/account-ids)을 파일 하나로 만들어 읽기 전용으로 준다.
# 플러그인이 모델로 가는 글에서 이 값을 정확히 가린다. 값은 출력하지 않는다. 목록이 비면 꼴 규칙으로만 가린다.
ACCOUNTS_F="$BASE/hermes-account-ids"
( umask 077; python3 -B -c 'import importlib.util as u, pathlib, sys
s = u.spec_from_file_location("ev", sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m)
print("\n".join(m.known_accounts(pathlib.Path(sys.argv[2]))))' "$REPO/bin/ops-evidence.py" "$BASE" > "$ACCOUNTS_F.tmp"
  mv "$ACCOUNTS_F.tmp" "$ACCOUNTS_F" )
# Hermes에는 자기 키만 넘긴다(허용 목록). ops-report·alert-sender 토큰과 GitHub 키는 넘기지 않는다(2단계 1단계, 키 분리).
# LLM 키는 고른 공급자(.env의 OPS_LLM) 것 하나만 넘긴다(bin/llm_profile.py).
# 후속 작업(C1·C2, 6단계-1): DNS PR의 then을 받는다. 플랫폼 PR #124(요청서 검사 V6·followup.yml) 병합(12-17 21:10) 뒤 기본 켬. 끄려면 OPS_FOLLOWUP=off
# LLM 상한(5단계 결정 8, 6단계 결정 8: 기본 $10·6단계 시작 12-17부터): 플러그인 llmguard가 넘으면 턴을 막고 알람이면 호출한다. 시험 때만 OPS_LLM_CAP_USD로 낮춘다.
LLM_KEY="$(python3 "$(dirname "$0")/llm_profile.py" key)"
HERMES_KEYS="$LLM_KEY SLACK_APP_TOKEN SLACK_BOT_TOKEN SLACK_ALLOW_BOTS SLACK_ALLOWED_USERS SLACK_HOME_CHANNEL"
ENVF="$BASE/hermes.env"
( umask 077; : > "$ENVF.tmp"
  for k in $HERMES_KEYS; do grep -E "^$k=" "$BASE/.env" >> "$ENVF.tmp" || true; done
  mv "$ENVF.tmp" "$ENVF" )
# 신원 대응표는 비공개 ops-exec에서 bin/sync-people.py로 받아 읽기 전용으로 연결한다(Hermes는 고칠 수 없음).
PEOPLE_DIR="$BASE/people"
[ -f "$PEOPLE_DIR/people.yaml" ] || { echo "신원 대응표 없음: python3 bin/sync-people.py 먼저"; exit 1; }
# GitHub App 키는 hermes-pr(플랫폼 PR, 2단계-2)·hermes-exec(ops-exec workflow 부르기·Issue 읽기, 2단계-5) 것만
# 폴더 하나씩 읽기 전용으로 연결한다. ops-merge·ops-gate 키는 Hermes에 두지 않는다.
APP_ARGS=()
if [ -f "$BASE/github-apps/hermes-pr/key.pem" ]; then
  APP_ARGS+=(-v "$BASE/github-apps/hermes-pr:/opt/github-app:ro" -e OPS_GITHUB_APP_DIR=/opt/github-app)
fi
if [ -f "$BASE/github-apps/hermes-exec/key.pem" ]; then
  APP_ARGS+=(-v "$BASE/github-apps/hermes-exec:/opt/github-app-exec:ro" -e OPS_GITHUB_EXEC_DIR=/opt/github-app-exec)
fi
# Grafana 초안 키(2단계-8-5 R5): bin/grafana-up.py가 만든 토큰 폴더만 읽기 전용으로. 주소는 minikube 네트워크 안 NodePort
# 비상 호출(5단계-2): IRM 통합 URL 파일 하나만 읽기 전용으로 넘긴다(같은 폴더의 Healthchecks API 키는 넘기지 않음)
if [ -f "$BASE/oncall/irm-alertmanager.url" ]; then
  APP_ARGS+=(-v "$BASE/oncall/irm-alertmanager.url:/opt/oncall/irm-alertmanager.url:ro" -e OPS_ONCALL_DIR=/opt/oncall)
fi
# EKS용 IRM 통합(6단계-3f): prod 채널의 호출은 이 통합으로 간다. 파일이 없으면 툴이 lab 통합으로 부르고 그 사실을 적는다
if [ -f "$BASE/oncall/irm-eks-alertmanager.url" ]; then
  APP_ARGS+=(-v "$BASE/oncall/irm-eks-alertmanager.url:/opt/oncall/irm-eks-alertmanager.url:ro" -e OPS_ONCALL_DIR=/opt/oncall)
fi
if [ -f "$BASE/grafana-draft/token" ] && [ -n "$K8S_API" ]; then
  APP_ARGS+=(-v "$BASE/grafana-draft:/opt/grafana-draft:ro" -e OPS_GRAFANA_DIR=/opt/grafana-draft -e OPS_GRAFANA_URL="http://$LAB:30300")
fi
# 시험 전용(5단계-8 LLM 장애 재현): OPS_LLM_FAULT=badkey면 모델 키 자리에 틀린 값을 넣는다(진짜 키는 그대로 .env에).
# 끝나면 스위치 없이 다시 실행한다. check-boundary는 실행 중 키가 틀렸는지는 보지 않으므로 시험 뒤 꼭 되돌린다.
FAULT_ARGS=()
if [ "${OPS_LLM_FAULT:-}" = "badkey" ]; then
  FAULT_ARGS+=(-e "$LLM_KEY=invalid-test-key-5-8")
  echo "⚠️ 시험 모드: $LLM_KEY 를 틀린 값으로 띄움(OPS_LLM_FAULT=badkey)" >&2
fi
# OPS_FAKE_ACCESS=0 고정(6-2c-3): .env에 1이 남아도 옛 시연용 가짜 prod 접근 경로(거짓 "발급 완료")가 다시 켜지지 않게.
# -e 값이 --env-file 값보다 이긴다(로컬 컨테이너로 확인)
# 정상 종료 먼저(stop-hermes.sh와 같은 이유: SIGKILL이면 control socket 항목이 연결 폴더에 남는다).
docker stop -t 30 "$NAME" >/dev/null 2>&1 || true
docker rm -f "$NAME" >/dev/null 2>&1 || true
if docker inspect "$NAME" >/dev/null 2>&1; then
  echo "시작 거부: 앞의 $NAME 을(를) 멈추지 못했습니다(소켓을 건드리지 않음)." >&2
  exit 1
fi
guard_shared_data
# 남은 control socket 정리(12-19 발견): Docker Desktop 연결 폴더에 남은 gateway.sock 항목은 호스트에서 지워도
# 컨테이너 안에서 bind가 EADDRINUSE로 실패해 게이트웨이가 약 20초마다 재시작을 되풀이했다(12-19 12:59~23:40 KST).
# 별도 컨테이너에서 같은 이름으로 bind했다 지우면 항목이 비워진다(그날 이 방법으로 복구). 게이트웨이와 같은 uid·네트워크 없이 돈다.
# 소켓에 접속되면(살아 있는 리스너) 손대지 않고 멈추고, 정리 뒤에도 항목이 보이면 멈춘다(Hermes는 남의 uid 소켓이면 시작을 거부).
# 옛 fallback 포인터(gateway.sock.path)도 지운다: 지금 게이트웨이가 없으므로 가리킬 리스너가 없다.
docker run --rm --user "$(id -u):$(id -g)" --network none -v "$BASE/hermes-data:/opt/data" \
  --entrypoint /opt/hermes/.venv/bin/python "$IMG" -c '
import os, socket, sys
p = "/opt/data/gateway.sock"
probe = socket.socket(socket.AF_UNIX)
probe.settimeout(2)
try:
    probe.connect(p)
    sys.exit("control socket에 살아 있는 리스너가 있음: 다른 Hermes가 돌고 있다. 시작하지 않음")
except OSError:
    pass
for q in (p, "/opt/data/gateway.sock.path"):
    try:
        os.unlink(q)
    except OSError:
        pass
s = socket.socket(socket.AF_UNIX)
try:
    s.bind(p)
    s.close()
    os.unlink(p)
except OSError as e:
    sys.exit("control socket 정리 실패(errno %s): 게이트웨이가 시작하지 못하므로 멈춤" % e.errno)
if os.path.lexists(p):
    sys.exit("control socket 항목이 남음: 게이트웨이가 시작하지 못하므로 멈춤")
'
docker run -d --name "$NAME" --network "${OPS_AGENT_NET:-ops-agent-net}" \
  --env-file "$ENVF" -e OPS_AUDIT_SINK="$SINK:7070" -e OPS_K8S_API="$K8S_API" \
  -e OPS_LLM_CAP_USD="${OPS_LLM_CAP_USD:-10}" -e OPS_LLM_SINCE="${OPS_LLM_SINCE:-2026-12-17}" \
  -e OPS_FOLLOWUP="${OPS_FOLLOWUP:-on}" -e OPS_FAKE_ACCESS=0 \
  ${FAULT_ARGS[@]+"${FAULT_ARGS[@]}"} \
  -e HERMES_UID="$(id -u)" -e HERMES_GID="$(id -g)" -e HERMES_DISABLE_LAZY_INSTALLS=1 \
  -v "$BASE/hermes-data:/opt/data" \
  -v "$EKS_DIR:/opt/data/ops-read-eks:ro" -e OPS_PROD_CHANNEL_ID="$PROD_CHANNEL" \
  -v "$ACCOUNTS_F:/opt/ops-account-ids:ro" -e OPS_ACCOUNT_IDS_FILE=/opt/ops-account-ids \
  -v "$PEOPLE_DIR:/opt/people:ro" -e OPS_PEOPLE_FILE=/opt/people/people.yaml \
  ${APP_ARGS[@]+"${APP_ARGS[@]}"} \
  --memory 3g --cpus 2 \
  "$IMG" gateway run >/dev/null
# minikube는 자기 네트워크의 첫 주소(.2)를 고정으로 쓴다. ops-lab이 꺼진 사이 Hermes가 먼저 붙으면 .2를 가져가
# minikube가 "Address already in use"로 못 켜진다(12-04 발견). 그래서 Hermes는 같은 /24의 .250에 고정으로 붙인다.
if [ -n "$K8S_API" ]; then
  SUBNET="$(docker network inspect "$LAB" -f '{{(index .IPAM.Config 0).Subnet}}' 2>/dev/null || true)"
  if [[ "$SUBNET" =~ ^([0-9]+\.[0-9]+\.[0-9]+)\.0/24$ ]]; then
    docker network connect --ip "${BASH_REMATCH[1]}.250" "$LAB" "$NAME"
  else
    docker network connect "$LAB" "$NAME"
  fi
fi
echo "실행: $NAME (로그: docker logs -f $NAME)${K8S_API:+ · 읽기 툴 대상 $K8S_API}${PROD_CHANNEL:+ · prod 알람 채널 연결됨}"
