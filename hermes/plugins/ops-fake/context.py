"""이번 턴의 세션 값(보낸 사람, 채널, 스레드). v0.23.5 내부 함수 get_session_env를 쓴다(공식 플러그인 API 아님)."""
from __future__ import annotations

import os
from typing import Callable, Dict, Optional

_PROVIDER: Optional[Callable[[], Dict[str, str]]] = None  # 시험에서 바꿔 끼운다

_NAMES = {
    "actor": "HERMES_SESSION_ACTOR_ID",
    "chat": "HERMES_SESSION_CHAT_ID",
    "thread": "HERMES_SESSION_THREAD_ID",
    "message": "HERMES_SESSION_MESSAGE_ID",
    "platform": "HERMES_SESSION_PLATFORM",
}


def set_provider(fn: Optional[Callable[[], Dict[str, str]]]) -> None:
    global _PROVIDER
    _PROVIDER = fn


def get() -> Dict[str, str]:
    if _PROVIDER is not None:
        return _PROVIDER()
    try:
        from gateway.session_context import get_session_env
    except Exception:  # Hermes 밖(시험)
        def get_session_env(name: str, default: str = "") -> str:
            return os.environ.get(name, default)
    out = {k: (get_session_env(v, "") or "") for k, v in _NAMES.items()}
    # 채널 최상위 멘션이면 그 글이 스레드의 시작이다
    out["thread"] = out["thread"] or out["message"]
    return out
