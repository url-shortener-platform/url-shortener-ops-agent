#!/usr/bin/env bash
# Hermes 데이터 폴더($HERMES_HOME=/opt/data로 연결)를 만들고 설정·지시문·플러그인을 복사한다.
# 비밀값은 다루지 않는다. 키는 ~/.local/share/ops-agent/.env에 있고 run-hermes.sh가 환경 변수로 넘긴다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${OPS_AGENT_HOME:-$HOME/.local/share/ops-agent}"
DATA="$BASE/hermes-data"
umask 077
mkdir -p "$DATA/plugins" "$DATA/ops-fake/ledger" "$DATA/ops-fake/ssm"
mkdir -p "$BASE/audit"   # 감사 기록기 전용(Hermes 컨테이너에는 연결하지 않음)
# LLM 공급자는 .env의 OPS_LLM(anthropic|openai)으로 고르고 model 블록만 바꿔 쓴다(bin/llm_profile.py)
python3 "$REPO/bin/llm_profile.py" render > "$DATA/config.yaml.tmp" && mv "$DATA/config.yaml.tmp" "$DATA/config.yaml"
cp "$REPO/hermes/SOUL.md" "$DATA/SOUL.md"
# 빈 .env를 두어 컨테이너가 기본 .env(.env.example)를 복사하지 않게 한다. Hermes는 이 파일을 덮어쓰기로 읽는다.
[ -f "$DATA/.env" ] || : > "$DATA/.env"
rsync -a --delete --exclude __pycache__ "$REPO/hermes/plugins/ops-fake/" "$DATA/plugins/ops-fake/"
[ -f "$DATA/ops-fake/people.yaml" ] || cp "$REPO/hermes/people.example.yaml" "$DATA/ops-fake/people.yaml"
[ -f "$DATA/ops-fake/scenario.json" ] || \
  printf '{"infra": "on", "allow_test_net": true, "approval_deadline_min": 40}\n' > "$DATA/ops-fake/scenario.json"
echo "데이터 폴더 준비: $DATA · $(python3 "$REPO/bin/llm_profile.py" show)"
