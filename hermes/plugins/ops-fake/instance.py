"""한 데이터 폴더에 Hermes 하나(4단계에서 넘긴 컨테이너 가드, 5단계-8).

한 번에 하나 자리 잡기·자동 사슬 중복 거름(autochain.json)·장부 잠금은 모두 "데이터 폴더를 쓰는 Hermes가 하나"라는
전제에 기댄다. 같은 폴더를 연결한 두 번째 컨테이너가 뜨면(이름을 바꿔 run-hermes.sh를 돌리는 등) Slack Socket Mode가
글을 두 연결에 나눠 주고, 두 쪽이 같은 알람을 따로 조치할 수 있다.

그래서 플러그인을 실을 때 데이터 폴더의 instance.lock을 flock으로 잡는다. 잡은 쪽만 일한다. 못 잡은 쪽은
들어온 Slack 글을 모델에 넘기기 전에 버리고(hooks.pre_gateway_dispatch), 툴도 모두 막는다(hooks.pre_tool_call).
그 쪽으로 간 알람은 처리되지 않고 Alertmanager 20분 호출이 사람을 부른다(fail-closed).
flock은 프로세스가 죽으면 커널이 풀어 주므로 남은 잠금을 치울 일이 없다. Docker Desktop 공유 폴더에서
두 컨테이너 사이에 잠금이 보이는 것은 12-16 13:27 시험으로 확인했다(두 번째 쪽 errno 11).
잠금 파일을 열거나 잡다가 오류가 나면 일하지 않는 쪽으로 닫는다.

주인이 아니라는 판정은 굳히지 않는다(12-16 검토): 컨테이너 안의 hermes CLI(check-boundary의 `hermes tools list` 등)도
플러그인을 실어 잠금을 잠깐 잡을 수 있다. 게이트웨이가 그 순간 시작했다면 다음 글·툴 호출 때 다시 잡아 본다.
잡은 잠금은 모듈이 아니라 프로세스(sys)에 보관한다. 같은 프로세스가 플러그인을 다시 실어도 자기 잠금에 막히지 않고,
fork한 자식은 pid가 달라 주인이 아니다. 주인이 되는 순간 ON_OWNER(장부 사본 보내기 시작 등)를 부른다.
"""
from __future__ import annotations

import fcntl
import json
import os
import socket
import sys
from typing import Any, Callable, Dict, List

from . import ledger

LOCK_NAME = "instance.lock"
BLOCK = ("차단: 같은 데이터 폴더를 쓰는 다른 Hermes가 이미 떠 있습니다(컨테이너 가드). "
         "이 Hermes는 툴을 실행하지 않습니다. 컨테이너를 하나만 남기세요.")
_KEY = "_ops_fake_instance_lock"  # sys에 두는 {"pid", "path", "fh"}
ON_OWNER: List[Callable[[], Any]] = []  # 주인이 된 직후 한 번씩 부른다(예외는 삼킴)


def _held(path: str) -> bool:
    h = getattr(sys, _KEY, None)
    return bool(h) and h.get("pid") == os.getpid() and h.get("path") == path


def claim() -> bool:
    """이 프로세스가 데이터 폴더의 주인인지. 아니면 지금 잡아 본다(잡으면 ON_OWNER를 부름). 오류는 주인 아님."""
    fh = None
    try:
        path = ledger.home() / LOCK_NAME
        if _held(str(path)):
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+", encoding="utf-8")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        if fh is not None:
            fh.close()
        return False
    try:  # 누가 잡았는지 남긴다(진단용). 실패해도 잠금은 유효하다
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "since": ledger.iso()}))
        fh.flush()
    except OSError:
        pass
    setattr(sys, _KEY, {"pid": os.getpid(), "path": str(path), "fh": fh})
    for fn in list(ON_OWNER):
        try:
            fn()
        except Exception:
            pass
    return True


def owner() -> bool:
    return claim()


def holder() -> Dict[str, Any]:
    """잠금을 잡은 쪽이 남긴 정보(없거나 못 읽으면 빈 dict)."""
    try:
        return json.loads((ledger.home() / LOCK_NAME).read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {}


def release() -> None:
    """시험용: 이 프로세스가 잡은 잠금을 놓는다."""
    h = getattr(sys, _KEY, None)
    if not h:
        return
    try:
        delattr(sys, _KEY)
    except AttributeError:
        pass
    fh = h.get("fh")
    if fh is not None:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()
