"""Hermes 자체 로그(agent.log·gateway.log·errors.log)에 사람 글 원문과 IPv4가 남지 않게 한다(12-02 시연 발견 ③).

Hermes는 고치지 않는다(v0.23.5 소스 확인):
- agent/turn_context.py는 턴마다 사람 글 앞 80자를 INFO로 남긴다("conversation turn: … msg=…").
  설정(logging.level)은 agent.log 전체 등급만 바꾸므로, 이 로거 하나만 WARNING으로 올린다.
- agent/redact.py의 가림은 비밀값용이고 IPv4는 가리지 않는다. 그래서 루트 출력기(비동기 큐 처리기 포함)에
  IPv4를 가리는 필터를 단다. 필터는 기록이 큐에 들어가기 전에 돌므로 파일에는 가린 글만 남는다.
Hermes가 로그 설정을 다시 할 수 있으므로 register 때와 메시지마다(pre_gateway_dispatch) 다시 적용한다(멱등).
"""
from __future__ import annotations

import logging

from . import guard

QUIET = ("agent.turn_context",)  # 사람 글 원문을 INFO로 남기는 로거


class IPv4Mask(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            masked = guard.mask(msg)
            if masked != msg:
                record.msg, record.args = masked, None
        except Exception:
            pass  # 가리다 실패해도 로그 자체는 막지 않는다(로그 유실이 더 나쁘다)
        return True


_FILTER = IPv4Mask()


def apply() -> int:
    """적용하고, 필터를 새로 단 출력기 수를 돌려준다."""
    for name in QUIET:
        lg = logging.getLogger(name)
        if lg.level < logging.WARNING:
            lg.setLevel(logging.WARNING)
    added = 0
    for h in logging.getLogger().handlers:
        if _FILTER not in h.filters:
            h.addFilter(_FILTER)
            added += 1
    return added


def remove() -> None:
    """시험 정리용."""
    for h in logging.getLogger().handlers:
        h.removeFilter(_FILTER)
    for name in QUIET:
        logging.getLogger(name).setLevel(logging.NOTSET)
