#!/usr/bin/env python3
"""감사 기록기(audit sink, 설계 P9). Hermes와 다른 컨테이너·다른 UID에서 돌며, 감사 파일은 이 프로세스만 쓴다.

왜 따로 두나: 기록을 Hermes 플러그인이 직접 쓰면, 에이전트가 뚫렸을 때 기록을 지우거나 고칠 수 있고
"의도·결과 일치"도 측정받는 쪽이 스스로 매긴 점수가 된다. 그래서
- Hermes는 내부 네트워크로 "한 줄 추가" 요청만 보낼 수 있다. 지우기·고치기·읽기 명령은 없다.
- 시각(at·kst)과 해시 사슬(prev·hash)은 기록기가 붙인다. 요청에 이 칸이 있어도 버린다.
- 파일은 O_APPEND로만 열고 줄마다 fsync한다. IPv4는 기록기에서도 한 번 더 가린다.
- 기록에 실패하면 실패를 돌려주고, Hermes 쪽 훅은 그 툴을 막는다(fail closed).
검사(verify)는 이 모듈의 함수를 Mac 쪽 스크립트(bin/verify-audit.py)가 부른다.

표준 라이브러리만 쓴다. 실행: OPS_SINK_FILE=/audit/audit.jsonl OPS_SINK_PORT=7070 python3 -B audit_sink.py
프로토콜(한 줄 JSON 요청 → 한 줄 JSON 응답):
  {"op": "append", "entry": {...}} → {"ok": true, "hash": "..."}
  {"op": "ping"}                   → {"ok": true}
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

GENESIS = "0" * 64
MAX_LINE = 64 * 1024
RESERVED = ("at", "kst", "prev", "hash")
KST = dt.timezone(dt.timedelta(hours=9))
# guard.IPV4와 같은 식(숫자 경계, 문장 끝 마침표·글자에 붙은 IP도 가린다)
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\.?\d)")
IP_MASK = "[IP 가림]"


def _mask(obj: Any) -> Any:
    if isinstance(obj, str):
        return IPV4.sub(IP_MASK, obj)
    if isinstance(obj, dict):
        return {k: _mask(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask(v) for v in obj]
    return obj


def _canon(body: Dict[str, Any]) -> str:
    return json.dumps(body, ensure_ascii=False, sort_keys=True)


class Chain:
    """해시 사슬로 한 줄씩 덧붙이는 파일. 마지막 해시는 시작할 때 한 번 읽고 메모리에 둔다."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.last = GENESIS
        if self.path.exists():
            with open(self.path, "rb") as fh:
                lines = fh.read().splitlines()
            if lines:
                self.last = json.loads(lines[-1].decode("utf-8"))["hash"]

    def append(self, entry: Dict[str, Any]) -> str:
        clean = {k: v for k, v in _mask(entry).items() if k not in RESERVED}
        with self.lock:
            now = dt.datetime.now(dt.timezone.utc)
            body = {"at": now.isoformat(), "kst": now.astimezone(KST).strftime("%m-%d %H:%M:%S KST"),
                    **clean, "prev": self.last}
            body["hash"] = hashlib.sha256((self.last + _canon(body)).encode("utf-8")).hexdigest()
            line = (_canon(body) + "\n").encode("utf-8")
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
            self.last = body["hash"]
            return body["hash"]


def verify(path: Path, request_id: Optional[str] = None) -> Dict[str, Any]:
    """사슬 검사와 의도·결과 짝. request_id를 주면 그 요청의 짝도 따로 센다."""
    path = Path(path)
    out = {"lines": 0, "broken": 0, "intents": 0, "results": 0, "req_intents": 0, "req_results": 0,
           "unpaired_calls": []}
    if not path.exists():
        return out
    prev, calls = GENESIS, {}
    for line in path.read_text(encoding="utf-8").splitlines():
        body = json.loads(line)
        h = body.pop("hash", "")
        if body.get("prev") != prev or hashlib.sha256((prev + _canon(body)).encode("utf-8")).hexdigest() != h:
            out["broken"] += 1
        prev = h
        out["lines"] += 1
        phase, call = body.get("phase"), body.get("call") or ""
        if phase == "intent":
            out["intents"] += 1
            if not body.get("blocked"):  # 막힌 호출은 결과 줄이 없다
                calls[call] = calls.get(call, 0) + 1
        elif phase == "result":
            out["results"] += 1
            calls[call] = calls.get(call, 0) - 1
        if request_id is not None and body.get("request_id") == request_id:
            out["req_intents"] += phase == "intent"
            out["req_results"] += phase == "result"
    out["unpaired_calls"] = sorted(c for c, n in calls.items() if n)
    return out


class _Handler(socketserver.StreamRequestHandler):
    chain: Chain

    def handle(self) -> None:
        raw = self.rfile.readline(MAX_LINE + 1)
        try:
            if len(raw) > MAX_LINE:
                raise ValueError("요청이 너무 큼")
            req = json.loads(raw.decode("utf-8"))
            op = req.get("op")
            if op == "ping":
                reply = {"ok": True}
            elif op == "append" and isinstance(req.get("entry"), dict):
                reply = {"ok": True, "hash": self.chain.append(req["entry"])}
            else:
                reply = {"ok": False, "error": "지원하지 않는 요청(append·ping만 받음)"}
        except Exception as e:  # 기록 실패는 그대로 알린다 → Hermes 쪽이 툴을 막는다
            reply = {"ok": False, "error": type(e).__name__}
        self.wfile.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(path: Path, host: str = "0.0.0.0", port: int = 7070) -> Server:
    """서버를 만들어 돌려준다(시험은 port=0으로 띄우고 server_address로 포트를 읽는다)."""
    handler = type("Handler", (_Handler,), {"chain": Chain(path)})
    return Server((host, port), handler)


def main() -> None:
    path = Path(os.environ.get("OPS_SINK_FILE", "/audit/audit.jsonl"))
    port = int(os.environ.get("OPS_SINK_PORT", "7070"))
    path.parent.mkdir(parents=True, exist_ok=True)
    srv = serve(path, port=port)
    print(f"감사 기록기 시작: {path} (uid {os.getuid()}, 포트 {port})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
