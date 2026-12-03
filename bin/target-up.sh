#!/usr/bin/env bash
# 1단계 운영 대상(minikube ops-lab)을 만든다: URL 단축 앱 + Postgres + Redis + Prometheus·Alertmanager + Loki·Alloy.
# 여러 번 실행해도 된다(helm upgrade --install). 버전은 아래에 고정한다.
# 비밀값(DB 비밀번호)은 저장소 밖 $BASE/target/app-secret-values.yaml(권한 600)에 처음 한 번 무작위로 만든다. 출력하지 않는다.
#
# 처음 실행 때 내려받는 것: 차트 3개(약 1MB), 관측 이미지 9개(arm64 약 0.5GB), 앱 빌드용 python 이미지와 pip 패키지(약 0.5GB).
# minikube 기본 이미지·Kubernetes 사전 적재 파일이 캐시에 없으면 그것도 받는다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
PROFILE="${OPS_LAB_PROFILE:-ops-lab}"
PLATFORM_REPO="${PLATFORM_REPO:-$HOME/dev/Url-Shortener-EKS-Platform}"
PLATFORM_REF="${PLATFORM_REF:-3782899}"     # url-shortener-platform/url-shortener-eks-platform main(12-01 커밋, 12-03 조직 이전)
KPS_VERSION=83.7.0                          # 플랫폼 EKS(cluster-addons/prometheus)와 같은 버전
LOKI_VERSION=7.7.0
ALLOY_VERSION=1.16.0
APP_TAG="main-$PLATFORM_REF"
K=(kubectl --context "$PROFILE")
H=(helm --kube-context "$PROFILE")
T="$BASE/target"
SRC="$T/platform-$PLATFORM_REF"
umask 077
mkdir -p "$T/charts"

echo "1/6 minikube $PROFILE"
if ! minikube -p "$PROFILE" status >/dev/null 2>&1; then
  minikube start -p "$PROFILE" --driver=docker --kubernetes-version=v1.35.1 --memory=3584 --cpus=4 \
    --container-runtime=docker --addons=storage-provisioner,default-storageclass
fi

echo "2/6 차트(고정 버전)"
cd "$T/charts"
[ -f "kube-prometheus-stack-$KPS_VERSION.tgz" ] || helm pull prometheus-community/kube-prometheus-stack --version "$KPS_VERSION"
[ -f "loki-$LOKI_VERSION.tgz" ] || helm pull grafana/loki --version "$LOKI_VERSION"
[ -f "alloy-$ALLOY_VERSION.tgz" ] || helm pull grafana/alloy --version "$ALLOY_VERSION"

echo "3/6 관측 스택(monitoring)"
"${K[@]}" create namespace monitoring --dry-run=client -o yaml | "${K[@]}" apply -f - >/dev/null
# 알람 수신(I1): Alertmanager 설정·alert-sender 토큰 Secret. Alertmanager가 이 Secret을 읽어야 뜨므로 설치 전에 넣고,
# 설치 뒤에 amtool 문법 검사와 함께 다시 넣는다
python3 "$REPO/bin/target-alerts.py"
"${H[@]}" upgrade --install kps "$T/charts/kube-prometheus-stack-$KPS_VERSION.tgz" -n monitoring \
  -f "$REPO/target/kps-values.yaml" --wait --timeout 10m >/dev/null
"${H[@]}" upgrade --install loki "$T/charts/loki-$LOKI_VERSION.tgz" -n monitoring \
  -f "$REPO/target/loki-values.yaml" --wait --timeout 8m >/dev/null
"${H[@]}" upgrade --install alloy "$T/charts/alloy-$ALLOY_VERSION.tgz" -n monitoring \
  -f "$REPO/target/alloy-values.yaml" --wait --timeout 8m >/dev/null

python3 "$REPO/bin/target-alerts.py"
"${K[@]}" apply -f "$REPO/target/ops-read-rbac.yaml" >/dev/null   # 읽기 툴(P1) 읽기 전용 계정

echo "4/6 Redis"
"${K[@]}" apply -f "$REPO/target/redis.yaml" >/dev/null
"${K[@]}" -n url-shortener rollout status deploy/redis-master --timeout=180s >/dev/null

echo "5/6 앱 소스($PLATFORM_REF)와 이미지($APP_TAG)"
if [ ! -d "$SRC/url-shortener/app" ]; then
  git -C "$PLATFORM_REPO" fetch -q origin main
  mkdir -p "$SRC"
  git -C "$PLATFORM_REPO" archive "$PLATFORM_REF" url-shortener/app url-shortener/Dockerfile \
    url-shortener/requirements.txt url-shortener/requirements.lock url-shortener/url-shortener-chart | tar -x -C "$SRC"
fi
minikube -p "$PROFILE" image ls 2>/dev/null | grep -q "url-shortener-api:$APP_TAG" || \
  minikube -p "$PROFILE" image build -t "url-shortener-api:$APP_TAG" "$SRC/url-shortener" >/dev/null
# Postgres: Mac에 이미지가 있으면 옮기고, 없으면 Kubernetes가 받는다
minikube -p "$PROFILE" image ls 2>/dev/null | grep -q "postgres:16-alpine" || \
  { docker image inspect postgres:16-alpine >/dev/null 2>&1 && minikube -p "$PROFILE" image load postgres:16-alpine; } || true

echo "6/6 앱(url-shortener)"
S="$T/app-secret-values.yaml"
if [ ! -f "$S" ]; then
  PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  printf 'postgres:\n  password: "%s"\n  databaseUrl: "postgresql://postgres:%s@url-shortener-postgres-svc:5432/tempdb"\nredis:\n  url: "redis://redis-master.url-shortener.svc.cluster.local:6379/0"\n' \
    "$PW" "$PW" > "$S"
  unset PW
fi
"${H[@]}" upgrade --install url-shortener "$SRC/url-shortener/url-shortener-chart" -n url-shortener \
  -f "$REPO/target/app-values.yaml" -f "$S" --set "api.image.tag=$APP_TAG" --wait --timeout 6m >/dev/null
echo "완료: python3 $REPO/bin/check-target.py 로 확인"
