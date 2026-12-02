"""간이 감사 기록(audit.jsonl). 줄마다 앞줄의 해시를 넣어 사슬로 잇는다.
1단계 본 작업의 별도 UID sink 대신 쓰는 시연판이다. 기록에 실패하면 pre 훅이 툴을 막는다."""
from __future__ import annotations

import fcntl
import hashlib
import json
from typing import Any, Dict

from . import guard, ledger

GENESIS = "0" * 64


def _paths():
    d = ledger.home()
    d.mkdir(parents=True, exist_ok=True)
    return d / "audit.jsonl", d / "audit.lock"


def append(entry: Dict[str, Any]) -> str:
    log, lock = _paths()
    with open(lock, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            prev = GENESIS
            if log.exists():
                with open(log, "rb") as fh:
                    lines = fh.read().splitlines()
                if lines:
                    prev = json.loads(lines[-1].decode("utf-8"))["hash"]
            body = {"at": ledger.iso(), "kst": ledger.kst(), **guard.mask_obj(entry), "prev": prev}
            raw = json.dumps(body, ensure_ascii=False, sort_keys=True)
            body["hash"] = hashlib.sha256((prev + raw).encode("utf-8")).hexdigest()
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n")
            return body["hash"]
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def verify() -> Dict[str, Any]:
    """사슬 검사: 끊긴 줄 수, 의도와 결과 짝."""
    log, _ = _paths()
    if not log.exists():
        return {"lines": 0, "broken": 0, "intents": 0, "results": 0}
    prev, broken, intents, results = GENESIS, 0, 0, 0
    for line in log.read_text(encoding="utf-8").splitlines():
        body = json.loads(line)
        h = body.pop("hash")
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True)
        if body.get("prev") != prev or hashlib.sha256((prev + raw).encode("utf-8")).hexdigest() != h:
            broken += 1
        prev = h
        intents += body.get("phase") == "intent"
        results += body.get("phase") == "result"
    return {"lines": intents + results, "broken": broken, "intents": intents, "results": results}
