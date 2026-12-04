"""가짜 요청 상태 장부. 요청 하나당 JSON 파일 하나이고, 가짜 ops-report(fake-report)도 같은 파일을 읽는다.

상태: accepted → running ⇄ waiting → settled(success·partial·failed·rejected)
이 파일은 플러그인만 쓴다. 승인 클릭은 approvals/<id>.json(가짜 승인 명령), 게시·만료는 report/<id>.json(fake-report)이 따로 쓴다.
2단계-5부터 저장할 때마다 statesync가 사본을 ops-exec의 요청 상태 Issue로 보내고, 결과물·만료는 ops-exec workflow가 낸다.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

KST = dt.timezone(dt.timedelta(hours=9), "KST")
SAVE_HOOKS: list = []  # 저장 직후 부를 함수(rid, data). Hermes 플러그인만 등록한다(가짜 ops-report는 등록 안 함)


def home() -> Path:
    base = os.environ.get("OPS_FAKE_HOME")
    if base:
        return Path(base)
    hermes_home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(hermes_home) / "ops-fake"


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def kst(t: Optional[dt.datetime] = None) -> str:
    return (t or now()).astimezone(KST).strftime("%m-%d %H:%M:%S KST")


def iso(t: Optional[dt.datetime] = None) -> str:
    return (t or now()).isoformat()


def parse(s: Optional[str]) -> Optional[dt.datetime]:
    return dt.datetime.fromisoformat(s) if s else None


def request_id(chat_id: str, thread_id: str) -> str:
    """채널과 스레드로 계산한다. 서버가 늘 다시 계산하므로 LLM이 넘긴 값은 믿지 않는다."""
    return "op-" + hashlib.sha256(f"{chat_id}:{thread_id}".encode()).hexdigest()[:8]


def _dir() -> Path:
    d = home() / "ledger"
    d.mkdir(parents=True, exist_ok=True)
    return d


def path(rid: str) -> Path:
    if not rid.startswith("op-") or not rid[3:].isalnum():
        raise ValueError("잘못된 요청 번호")
    return _dir() / f"{rid}.json"


@contextlib.contextmanager
def _locked(rid: str):
    lock = _dir() / f".{rid}.lock"
    with open(lock, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load(rid: str) -> Optional[Dict[str, Any]]:
    p = path(rid)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _save(rid: str, data: Dict[str, Any]) -> None:
    p = path(rid)
    data["version"] = int(data.get("version", 0)) + 1
    data["updated_at"] = iso()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    for hook in list(SAVE_HOOKS):  # 요청 상태 Issue로 보내기(statesync, 2단계-5). 실패해도 장부 쓰기는 끝난 것이다
        try:
            hook(rid, data)
        except Exception:
            pass


def update(rid: str, fn: Callable[[Dict[str, Any]], Any]) -> Any:
    """잠근 채 읽고 fn으로 고친 뒤 저장한다. fn의 반환값을 돌려준다."""
    with _locked(rid):
        data = load(rid)
        if data is None:
            raise KeyError(rid)
        result = fn(data)
        _save(rid, data)
        return result


def create(rid: str, **fields: Any) -> Dict[str, Any]:
    """없으면 만들고, 있으면 그대로 돌려준다(같은 스레드의 요청은 하나)."""
    with _locked(rid):
        data = load(rid)
        if data is not None:
            return data
        data = {"id": rid, "state": "accepted", "created_at": iso(), "created_kst": kst(), "steps": [], **fields}
        _save(rid, data)
        return data


def settle(data: Dict[str, Any], outcome: str, summary: str) -> None:
    """최종 종료. 결과물은 fake-report가 이 값으로만 만든다."""
    if data.get("state") in ("settled", "posting", "posted"):
        return
    data["state"] = "settled"
    data["settled"] = {"outcome": outcome, "summary": summary, "at": iso(), "kst": kst()}


def all_requests() -> list:
    out = []
    for p in sorted(_dir().glob("op-*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out
