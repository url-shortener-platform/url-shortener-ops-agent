"""감사 기록 보내기(설계 P9). 기록은 Hermes 밖의 감사 기록기(sink/audit_sink.py, 별도 컨테이너·별도 UID)가 쓴다.

이 모듈은 파일을 읽거나 쓰지 않는다. 기록기 주소(OPS_AUDIT_SINK="호스트:포트")로 한 줄을 보내고 응답을 기다린다.
주소가 없거나, 연결이 안 되거나, 기록기가 실패를 돌려주면 예외를 던진다. pre_tool_call 훅은 그때 툴을 막는다.
보내기 전에 IPv4·비밀값을 가린다(기록기도 IPv4를 한 번 더 가린다). 검사는 bin/verify-audit.py가 한다.
"""
from __future__ import annotations

import json
import os
import socket
from typing import Any, Dict, Tuple

from . import guard

TIMEOUT_S = 3.0


class SinkError(RuntimeError):
    pass


def _addr() -> Tuple[str, int]:
    raw = os.environ.get("OPS_AUDIT_SINK", "").strip()
    host, sep, port = raw.rpartition(":")
    if not raw or not sep or not host or not port.isdigit():
        raise SinkError("감사 기록기 주소(OPS_AUDIT_SINK)가 없음")
    return host, int(port)


def _call(req: Dict[str, Any]) -> Dict[str, Any]:
    data = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
    with socket.create_connection(_addr(), timeout=TIMEOUT_S) as s:
        s.sendall(data)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    reply = json.loads(buf.decode("utf-8") or "{}")
    if not reply.get("ok"):
        raise SinkError(f"감사 기록기 실패: {reply.get('error', '응답 없음')}")
    return reply


def append(entry: Dict[str, Any]) -> str:
    """한 줄을 기록하고 그 줄의 해시를 돌려준다. 실패하면 예외."""
    return _call({"op": "append", "entry": guard.mask_obj(entry)})["hash"]


def ping() -> bool:
    try:
        return bool(_call({"op": "ping"}).get("ok"))
    except Exception:
        return False
