"""스레드에서 요청자 본인의 편집되지 않은 글만 읽어 공인 IPv4를 찾는다. IP는 LLM에게 넘기지 않는다."""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from . import guard

Fetch = Callable[[str, str], List[Dict]]
_FETCH: Optional[Fetch] = None  # 시험에서 바꿔 끼운다


def set_fetch(fn: Optional[Fetch]) -> None:
    global _FETCH
    _FETCH = fn


def _slack_fetch(channel: str, thread_ts: str) -> List[Dict]:
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("SLACK_BOT_TOKEN 없음")
    q = urllib.parse.urlencode({"channel": channel, "ts": thread_ts, "limit": 200})
    req = urllib.request.Request(f"https://slack.com/api/conversations.replies?{q}",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(f"Slack 오류: {body.get('error')}")
    return body.get("messages") or []


def requester_ipv4(channel: str, thread_ts: str, requester: str, allow_test_net: bool = False,
                   window_s: int = 600) -> Tuple[Optional[str], str]:
    """(IP 또는 None, 사유). 요청자 글이 아니거나, 편집됐거나, 10분이 지났으면 보지 않는다."""
    fetch = _FETCH or _slack_fetch
    try:
        messages = fetch(channel, thread_ts)
    except Exception as e:  # 네트워크·권한 오류
        return None, f"스레드를 읽지 못함({type(e).__name__})"
    now = time.time()
    found: Optional[str] = None
    for m in messages:
        if m.get("user") != requester or m.get("edited") or m.get("bot_id") or m.get("subtype"):
            continue
        try:
            if now - float(m.get("ts", "0")) > window_s:
                continue
        except ValueError:
            continue
        ips = guard.find_ipv4(m.get("text", ""))
        if len(ips) != 1:
            continue
        if not guard.public_ipv4(ips[0], allow_test_net=allow_test_net):
            return None, "요청자가 보낸 주소가 공인 IPv4가 아님(사설·예약 대역 거절)"
        found = ips[0]  # 가장 최근 글이 이긴다(메시지는 시간순)
    if found is None:
        return None, "요청자 본인이 10분 안에 보낸 편집되지 않은 글에서 IPv4를 찾지 못함"
    return found, "요청자 원문 1건"
