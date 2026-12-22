#!/usr/bin/env python3
"""키 파일(~/.local/share/ops-agent/.env)에 필요한 값이 있는지 확인한다. 값은 절대 출력하지 않는다.

사용: python3 bin/check-env.py [--need hermes|report|alert|all]
"""
from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm_profile  # noqa: E402  OPS_LLM으로 필요한 LLM 키 하나를 고른다

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
ENV = BASE / ".env"

# 이름: (모양 검사 정규식, 설명)
KEYS = {
    "ANTHROPIC_API_KEY": (r"^sk-ant-\S{20,}$", "Anthropic 시험 전용 키"),
    "OPENAI_API_KEY": (r"^sk-(proj-)?[A-Za-z0-9_-]{20,}$", "OpenAI 키(전용 프로젝트·예산 상한, OPS_LLM=openai일 때만)"),
    "SLACK_BOT_TOKEN": (r"^xoxb-\S+$", "ops-agent 앱의 Bot User OAuth Token"),
    "SLACK_APP_TOKEN": (r"^xapp-\S+$", "ops-agent 앱의 App-Level Token(connections:write)"),
    "SLACK_ALLOWED_USERS": (r"^U[A-Z0-9]+(,U[A-Z0-9]+)*$", "허용 목록: A,B,ops-report 봇,alert-sender 봇의 user ID(쉼표, 공백 없음)"),
    "SLACK_ALLOW_BOTS": (r"^mentions$", "봇 글은 멘션일 때만 받음"),
    "OPS_LAB_CHANNEL_ID": (r"^[CG][A-Z0-9]+$", "#ops-agent-lab 채널 ID"),
    "OPS_REPORT_BOT_TOKEN": (r"^xoxb-\S+$", "ops-report 앱의 Bot User OAuth Token"),
    "ALERT_SENDER_BOT_TOKEN": (r"^xoxb-\S+$", "alert-sender 앱의 Bot User OAuth Token"),
    "ALERT_SENDER_WEBHOOK_URL": (r"^https://hooks\.slack\.com/services/\S+$", "alert-sender 앱의 Incoming Webhook 주소"),
}
# 없어도 되지만 있으면 모양을 본다. prod 채널(6단계-3f)은 EKS를 켜기 전에 넣는다
OPTIONAL = {
    "hermes": {"OPS_PROD_CHANNEL_ID": (r"^[CG][A-Z0-9]{8,}$", "prod 알람 채널 ID(이 채널만 EKS로 읽음)")},
}
NEEDS = {
    "hermes": [llm_profile.PROFILES[llm_profile.active()]["key"], "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_ALLOWED_USERS", "SLACK_ALLOW_BOTS"],
    "report": ["SLACK_BOT_TOKEN", "OPS_REPORT_BOT_TOKEN", "OPS_LAB_CHANNEL_ID"],
    "alert": ["SLACK_BOT_TOKEN", "ALERT_SENDER_BOT_TOKEN", "ALERT_SENDER_WEBHOOK_URL", "OPS_LAB_CHANNEL_ID"],
}
NEEDS["all"] = [k for k in KEYS if k not in llm_profile.LLM_KEYS] + NEEDS["hermes"][:1]


def read_env(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def main() -> int:
    need = "all"
    if "--need" in sys.argv:
        need = sys.argv[sys.argv.index("--need") + 1]
    if not ENV.exists():
        print(f"키 파일 없음: {ENV}")
        return 1
    mode = stat.S_IMODE(ENV.stat().st_mode)
    env = read_env(ENV)
    bad = []
    print(f"키 파일 {ENV} 권한 {oct(mode)}" + ("" if mode == 0o600 else "  ← 600이어야 함"))
    for k in NEEDS[need]:
        pat, desc = KEYS[k]
        v = env.get(k)
        if not v:
            state = "없음"
        elif not re.match(pat, v):
            state = "모양이 다름"
        else:
            state = "있음"
        if state != "있음":
            bad.append(k)
        print(f"  {k:26s} {state:6s} {desc}")
    for k, (pat, desc) in OPTIONAL.get(need, {}).items():
        v = env.get(k)
        state = "안 씀" if not v else "모양이 다름" if not re.match(pat, v) else \
            "lab 채널과 같음" if v == env.get("OPS_LAB_CHANNEL_ID") else "있음"
        if state not in ("있음", "안 씀"):
            bad.append(k)
        print(f"  {k:26s} {state:6s} {desc}")
    if mode != 0o600:
        bad.append("권한")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
