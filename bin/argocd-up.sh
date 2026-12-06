#!/usr/bin/env bash
# 2단계-8-3(b): minikube ops-lab에 Argo CD(차트 10.11.1)를 설치하고, url-shortener 앱을 플랫폼 dev 브랜치 추적으로 바꾼다.
# 여러 번 실행해도 된다.
#
# 앞서 bin/target-up.sh가 helm으로 직접 깔았던 url-shortener 릴리스는 자원을 지우지 않고 Argo CD로 넘긴다.
#   1) 비밀값 Secret(url-shortener-secret)을 helm 소유에서 떼어 손으로 관리하는 자원으로 바꾼다(Argo CD가 지우지 않게 Prune=false).
#      Secret이 없으면 저장소 밖 $BASE/target/app-secret-values.yaml(권한 600)의 값으로 만든다. 값은 출력하지 않는다.
#   2) helm 릴리스 기록(sh.helm.release.v1.url-shortener.*)만 백업 후 지운다. Deployment·Postgres·PVC 등은 그대로 남는다.
#   3) target/argocd-app.yaml을 적용하면 Argo CD가 같은 이름의 자원을 이어받고 이미지만 GHCR dev-<sha7>로 바뀐다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
PROFILE="${OPS_LAB_PROFILE:-ops-lab}"
ARGOCD_CHART_VERSION=10.11.1                # 플랫폼 EKS(설치 런북)와 같은 버전
K=(kubectl --context "$PROFILE")
H=(helm --kube-context "$PROFILE")
T="$BASE/target"
NS=url-shortener
umask 077
mkdir -p "$T/charts"

echo "1/4 Argo CD $ARGOCD_CHART_VERSION"
CHART="$T/charts/argo-cd-$ARGOCD_CHART_VERSION.tgz"
[ -f "$CHART" ] || (cd "$T/charts" && helm pull argo-cd --repo https://argoproj.github.io/argo-helm --version "$ARGOCD_CHART_VERSION")
"${H[@]}" upgrade --install argocd "$CHART" -n argocd --create-namespace \
  -f "$REPO/target/argocd-values.yaml" --wait --timeout 10m >/dev/null

echo "2/4 비밀값 Secret(url-shortener-secret)을 helm에서 분리"
"${K[@]}" create namespace "$NS" --dry-run=client -o yaml | "${K[@]}" apply -f - >/dev/null
if "${K[@]}" -n "$NS" get secret url-shortener-secret >/dev/null 2>&1; then
  "${K[@]}" -n "$NS" label secret url-shortener-secret app.kubernetes.io/managed-by- >/dev/null 2>&1 || true
  "${K[@]}" -n "$NS" annotate secret url-shortener-secret meta.helm.sh/release-name- meta.helm.sh/release-namespace- >/dev/null 2>&1 || true
else
  S="$T/app-secret-values.yaml"
  [ -f "$S" ] || { echo "없음: $S (bin/target-up.sh가 처음 한 번 만든다)" >&2; exit 1; }
  # target-up.sh가 만든 형식(postgres.password·databaseUrl, redis.url)에서 값만 읽어 Secret으로 만든다. 출력하지 않는다.
  python3 - "$S" <<'PY' | "${K[@]}" apply -f - >/dev/null
import base64, json, re, sys
text = open(sys.argv[1], encoding="utf-8").read()
def val(key):
    m = re.search(r'^\s+%s:\s*"([^"]*)"' % key, text, re.M)
    if not m or not m.group(1):
        sys.exit(f"값 없음: {key}")
    return m.group(1)
url = val("databaseUrl")
data = {"POSTGRES_PASSWORD": val("password"), "DATABASE_URL": url, "DATABASE_READ_URL": url, "REDIS_URL": val("url")}
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                  "metadata": {"name": "url-shortener-secret", "namespace": "url-shortener"},
                  "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}))
PY
fi
"${K[@]}" -n "$NS" annotate --overwrite secret url-shortener-secret \
  argocd.argoproj.io/sync-options=Prune=false ops-agent/managed-by=bin/argocd-up.sh >/dev/null

echo "3/4 예전 helm 릴리스 기록 정리(자원은 남김)"
REL=$("${K[@]}" -n "$NS" get secret -l owner=helm,name=url-shortener -o name)
if [ -n "$REL" ]; then
  B="$T/helm-release-backup-$(date +%Y%m%d%H%M%S).json"
  "${K[@]}" -n "$NS" get secret -l owner=helm,name=url-shortener -o json > "$B"
  "${K[@]}" -n "$NS" delete secret -l owner=helm,name=url-shortener >/dev/null
  echo "  백업: $B"
fi

echo "4/4 Argo CD 앱(dev 추적)"
"${K[@]}" apply -f "$REPO/target/argocd-app.yaml" >/dev/null
for _ in $(seq 1 60); do
  st=$("${K[@]}" -n argocd get application url-shortener \
    -o jsonpath='{.status.sync.status} {.status.health.status} {.status.sync.revision}' 2>/dev/null || true)
  set -- $st
  if [ "${1:-}" = Synced ] && [ "${2:-}" = Healthy ]; then
    img=$("${K[@]}" -n "$NS" get deploy url-shortener-api -o jsonpath='{.spec.template.spec.containers[0].image}')
    echo "완료: Synced·Healthy, dev ${3:0:7}, 이미지 $img"
    exit 0
  fi
  sleep 5
done
echo "시간 초과: $st (kubectl --context $PROFILE -n argocd get application url-shortener -o yaml 로 확인)" >&2
exit 1
