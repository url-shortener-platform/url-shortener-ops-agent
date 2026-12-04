#!/usr/bin/env python3
"""Hermes가 쓸 LLM 공급자를 고른다(Claude ↔ GPT 전환 준비, 12-04 사용자 요청).

고르는 곳은 키 파일(~/.local/share/ops-agent/.env)의 `OPS_LLM=anthropic|openai` 한 줄이다(없으면 anthropic).
저장소 hermes/config.yaml은 그대로 두고, bin/setup-data.sh가 이 스크립트로 model 블록만 바꿔 데이터 폴더에 쓴다.
bin/run-hermes.sh는 고른 공급자의 키 하나만 Hermes에 넘기고, bin/check-boundary.py는 같은 규칙으로 대조한다.
.env에서는 OPS_LLM 줄만 읽는다. 키 값은 읽지도 출력하지도 않는다.

공급자 값은 Hermes v0.23.5 코드에서 확인했다(hermes_cli/auth.py·providers.py: openai-api = api.openai.com, OPENAI_API_KEY,
Responses API). gpt-6.2-sol 가격(입력 $2·출력 $10 / 100만 토큰)은 OpenAI 모델 문서와 Hermes 가격표가 같다(12-04 확인).

사용:
  python3 bin/llm_profile.py show            # 지금 고른 공급자·모델·키 이름
  python3 bin/llm_profile.py key             # 넘길 키 이름 한 줄(run-hermes.sh)
  python3 bin/llm_profile.py render          # 데이터 폴더용 config.yaml을 표준 출력으로(setup-data.sh)
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
ENV = BASE / ".env"
DEFAULT = "anthropic"
PROFILES: Dict[str, Dict[str, str]] = {
    "anthropic": {"provider": "anthropic", "default": "claude-sonnet-5-5", "key": "ANTHROPIC_API_KEY",
                  "console": "Anthropic 콘솔"},
    "openai": {"provider": "openai-api", "default": "gpt-6.2-sol", "key": "OPENAI_API_KEY",
               "console": "OpenAI 대시보드(이 용도 전용 프로젝트)"},
}
LLM_KEYS = {p["key"] for p in PROFILES.values()}


def active(env_file: Optional[Path] = None) -> str:
    """OPS_LLM 값. 환경 변수가 있으면 그것, 없으면 .env의 OPS_LLM 줄. 모르는 값이면 오류."""
    name = os.environ.get("OPS_LLM")
    path = env_file or ENV
    if name is None and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*OPS_LLM\s*=\s*([A-Za-z0-9_-]*)\s*$", line)
            if m:
                name = m.group(1)
    name = (name or DEFAULT).strip().lower()
    if name not in PROFILES:
        raise SystemExit(f"OPS_LLM={name!r}는 모름. {sorted(PROFILES)} 중 하나")
    return name


def render(config_text: str, profile: str) -> str:
    """최상위 model: 블록의 provider·default 줄만 바꾼다. 둘 다 없으면 오류(조용히 넘어가지 않음)."""
    p = PROFILES[profile]
    out, in_model, seen = [], False, set()
    for line in config_text.splitlines(keepends=True):
        if line.strip() and not line[0].isspace() and not line.lstrip().startswith("#"):
            in_model = line.split(":", 1)[0].strip() == "model"
        m = re.match(r"^(\s+)(provider|default)(\s*:\s*)([^#\n]*?)(\s*#.*)?(\r?\n)?$", line) if in_model else None
        if m:
            seen.add(m.group(2))
            line = f"{m.group(1)}{m.group(2)}{m.group(3)}{p[m.group(2)]}{m.group(5) or ''}{m.group(6) or ''}"
        out.append(line)
    if seen != {"provider", "default"}:
        raise SystemExit(f"config.yaml의 model 블록에서 provider·default를 찾지 못함(찾은 것 {sorted(seen)})")
    return "".join(out)


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    name = active()
    p = PROFILES[name]
    if cmd == "key":
        print(p["key"])
    elif cmd == "render":
        sys.stdout.write(render((ROOT / "hermes" / "config.yaml").read_text(encoding="utf-8"), name))
    elif cmd == "show":
        print(f"OPS_LLM={name} · 공급자 {p['provider']} · 모델 {p['default']} · 키 {p['key']} · 청구 확인 {p['console']}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
