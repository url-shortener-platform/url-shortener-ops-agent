#!/bin/sh
# job이 시작되기 전에 러너가 돌리는 검사(ACTIONS_RUNNER_HOOK_JOB_STARTED, 6단계-3g). 0이 아니면 그 job은 실패하고 조치 단계가 돌지 않는다.
# 까닭: workflow_dispatch는 어느 브랜치로든 부를 수 있다. 옛 브랜치의 ops-run에는 뒤에 더한 검사(클러스터 대조 등)가 없어서,
# main이 아닌 코드가 이 러너의 kube 자격을 쓰면 안 된다. GITHUB_* 값은 GitHub 서버가 정하며 워크플로의 env로는 바뀌지 않는다.
set -u
REPO=url-shortener-platform/ops-exec
if [ "${GITHUB_REPOSITORY:-}" = "$REPO" ] && [ "${GITHUB_REF:-}" = refs/heads/main ]; then
  case "${GITHUB_WORKFLOW_REF:-}" in
    "$REPO/.github/workflows/ops-run.yml@refs/heads/main" | "$REPO/.github/workflows/ops-runner-smoke.yml@refs/heads/main") exit 0 ;;
  esac
fi
echo "::error::이 러너는 ops-exec main의 ops-run·ops-runner-smoke만 받는다. 조치 0회"
exit 1
