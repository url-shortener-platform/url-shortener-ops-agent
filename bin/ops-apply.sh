#!/bin/bash
# 핵심 인프라 terraform apply(6단계-3c). 사용자 터미널 전용. 내용은 bin/ops-apply.py 설명을 본다.
#   bin/ops-apply.sh --tfdir <플랫폼 저장소>/terraform
set -euo pipefail
exec python3 -B "$(cd "$(dirname "$0")" && pwd)/ops-apply.py" "$@"
