#!/bin/bash
# AWS 세션 켜기·끄기(6단계-3). 사용자 터미널 전용. 내용은 bin/ops-power.py 설명을 본다.
#   bin/ops-power.sh up --tfdir <플랫폼 main 폴더>/terraform   # 설치까지. 클러스터는 bin/ops-apply.sh로 먼저 만든다
#   bin/ops-power.sh up        # 연결과 Hermes 자격만
#   bin/ops-power.sh renew     # Hermes EKS 읽기 자격만 다시(클러스터 신원 로그인만 필요)
#   bin/ops-power.sh down --tfdir <플랫폼 terraform 폴더>
#   bin/ops-power.sh status
set -euo pipefail
exec python3 -B "$(cd "$(dirname "$0")" && pwd)/ops-power.py" "$@"
