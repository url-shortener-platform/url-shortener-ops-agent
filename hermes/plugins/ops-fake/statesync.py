"""장부 사본을 ops-exec의 요청 상태 Issue로 보낸다(2단계-5, 결정 1·4).

장부가 저장될 때마다(ledger.SAVE_HOOKS) hermes-exec App으로 ops-exec의 `ops-state.yml`을 부른다.
결과물 게시와 마감 처리는 ops-exec workflow가 Issue 상태로 한다. 이 모듈은 게시하지 않는다.

- 사본은 허용한 칸만 담는다. Slack 사람 ID 대신 신원 대응표 key, IP 등록은 별칭·실행 번호만.
- 보낸 버전은 synced/<id>.json에 적는다. Hermes가 보내기 전에 죽었으면 다시 뜰 때 덜 보낸 장부를 다시 보낸다.
- 같은 요청의 사본은 늘 전체 상태다. workflow는 Issue보다 낮은 버전을 무시하므로 순서가 뒤바뀌어도 된다.
- 마감으로 닫힌 요청(Issue의 expired)은 툴이 확인할 때와 아래 깨우기 때 장부에도 닫힘으로 적는다(closed_remotely).
- 열린 요청(Issue가 있는 것)이 있는 동안 5분마다 ops-exec의 `ops-sweep.yml`을 부른다(kick_sweep). GitHub 예약 실행은
  늦거나 빠질 수 있어(12-04: private 저장소에서 4시간 동안 0회) 마감 처리를 cron에만 맡기지 않는다. cron은 1시간 예비다.
  열린 요청이 없으면 부르지 않아 Actions 시간을 쓰지 않는다.
- hermes-exec 키가 없으면(시험·키 연결 전) 아무것도 하지 않는다.
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ghapp, ledger, people

WORKFLOW = "ops-state.yml"
SWEEP_WORKFLOW = "ops-sweep.yml"
SWEEP_S = 300           # 열린 요청이 있을 때 ops-sweep을 부르는 간격(마감 판정 단위와 같다)
MAX_INPUT = 60_000      # workflow_dispatch 입력 합계 상한(65,535자) 아래로
RETRY_S = (5, 15, 60)   # 실패하면 이 간격으로 다시, 그 뒤는 주기 훑기(RESCAN_S)가 맡는다
RESCAN_S = 60
REMOTE_TTL_S = 20
# 루프백 127.0.0.1 하나만 뺀다: DB 접속 안내의 psql hostaddr(터널 로컬 끝, 6-2e-3)이고 요청자 IP는 공인 /32만 받으므로
# 이 값일 수 없다. ops-exec opsstate.SNAPSHOT_IPV4_RE(사본 검사)와 같은 식이다.
# 경계는 \b가 아니라 숫자 경계다: 글자·밑줄·한글에 붙은 IP(ip203.0.113.5)도 잡고, 문장 끝 마침표(…5.)는 막지 않는다
# 점으로 이은 숫자 묶음이 5개 이상이어도 통째로 잡는다(옛 \b 식이 잡던 1.203.0.113.5·203.0.113.5.1을 놓치지 않게)
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?!127\.0\.0\.1(?!\.?\d))\d{1,3}(?:\.\d{1,3}){3,}(?!\.?\d)")


def ip_text(obj: Any) -> str:
    """IPv4 검사용 직렬화. 남은 \\uXXXX 이스케이프(제어 문자 등)는 공백으로 바꾼다: 끝 숫자가 IP 앞에 붙어 숨지 않게.
    ops-exec opsstate.snapshot_text와 같은 처리다."""
    return re.sub(r"\\u[0-9a-fA-F]{4}", " ", json.dumps(obj, ensure_ascii=False))

_lock = threading.Condition()
_pending: Dict[str, float] = {}   # 요청 번호 → 보낼 수 있는 가장 이른 시각
_tries: Dict[str, int] = {}
_started = False
_remote: Dict[str, Any] = {"at": 0.0, "items": []}


def enabled() -> bool:
    return os.environ.get("OPS_STATESYNC", "1") != "0" and ghapp.exec_available()


# ---------- 사본 ----------
def _person_key(slack_id: Optional[str]) -> Optional[str]:
    p = people.find(slack_id or "") if slack_id else None
    return (p or {}).get("key")


def snapshot(d: Dict[str, Any]) -> Dict[str, Any]:
    """Issue에 둘 칸만 고른다. 값은 장부 그대로이며 IP·비밀값은 장부에도 없다(그래도 IPv4 모양이면 뺀다)."""
    keep = ("id", "version", "kind", "state", "chat_id", "thread_ts", "created_at", "created_kst", "updated_at",
            "settled", "asking", "sg_applied", "run", "exec_request", "exec")
    # 접근 요청(6단계-2c-3): ops-exec ops-access가 읽는 칸은 access_request {minutes, ip_ts}뿐이다(IP 값이 아니라 글 위치)
    st: Dict[str, Any] = {k: d[k] for k in keep if k in d}
    st["requester_key"] = _person_key(d.get("requester"))
    req = d.get("access_request")
    if isinstance(req, dict):
        st["access_request"] = {k: req.get(k) for k in ("minutes", "ip_ts")}
    if isinstance(d.get("access"), dict):
        st["access"] = {k: d["access"].get(k) for k in ("run", "minutes", "requested_kst", "result")}
    st["steps"] = [{k: s.get(k) for k in ("kst", "tool", "goal", "outcome")} for s in (d.get("steps") or [])[-40:]]
    ch = d.get("change")
    if ch:
        st["change"] = {k: ch.get(k) for k in ("pr", "url", "file", "before", "after", "revisions", "last", "revert_of", "promote", "sync", "sha", "alert", "value_pr") if k in ch}
    if d.get("pr"):
        st["pr"] = {k: d["pr"].get(k) for k in ("number", "merged")}
    appr = d.get("approval") or {}
    if appr:
        st["approval"] = {"accepted": bool(appr.get("accepted")), "accepted_kst": appr.get("accepted_kst"),
                          "by_key": _person_key(appr.get("by"))}
    if d.get("ip"):
        st["ip"] = {k: d["ip"].get(k) for k in ("registered", "alias", "run", "kst")}
    if d.get("account"):
        st["account"] = {"name": d["account"].get("name")}
    if d.get("cancel"):
        st["cancel"] = {"changes": (d["cancel"].get("changes") or [])}
    if IPV4.search(ip_text(st)):  # 장부에 IP를 두지 않지만, 혹시 섞이면 단계 글만 비운다
        st["steps"] = [{"kst": s.get("kst"), "tool": s.get("tool"), "goal": "", "outcome": ""} for s in st["steps"]]
        for k in ("settled",):
            if st.get(k) and IPV4.search(ip_text(st[k])):
                st[k] = dict(st[k], summary=IPV4.sub("x.x.x.x", st[k].get("summary", "")))
    return st


def encode(st: Dict[str, Any]) -> str:
    raw = base64.b64encode(json.dumps(st, ensure_ascii=False, sort_keys=True).encode()).decode()
    while len(raw) > MAX_INPUT and st.get("steps"):
        st["steps"] = st["steps"][len(st["steps"]) // 2:] if len(st["steps"]) > 1 else []
        raw = base64.b64encode(json.dumps(st, ensure_ascii=False, sort_keys=True).encode()).decode()
    return raw


# ---------- 보낸 기록 ----------
def _synced_path(rid: str) -> Path:
    p = ledger.home() / "synced"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{rid}.json"


def synced_version(rid: str) -> int:
    try:
        return int(json.loads(_synced_path(rid).read_text(encoding="utf-8")).get("version") or 0)
    except (OSError, ValueError):
        return 0


def _mark_synced(rid: str, version: int) -> None:
    p = _synced_path(rid)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": version, "kst": ledger.kst()}), encoding="utf-8")
    os.replace(tmp, p)


def _handled_by_fake_report(rid: str) -> bool:
    """2단계-5 전 요청은 가짜 ops-report가 이미 결과물을 냈다. 다시 보내지 않는다."""
    try:
        return bool(json.loads((ledger.home() / "report" / f"{rid}.json").read_text(encoding="utf-8")).get("posted"))
    except (OSError, ValueError):
        return False


# ---------- 보내기 ----------
def send(rid: str) -> str:
    """지금 장부를 한 번 보낸다. 결과: sent | skip | fail:<이유>"""
    d = ledger.load(rid)
    if not d:
        return "skip"
    version = int(d.get("version") or 0)
    if version <= synced_version(rid) or _handled_by_fake_report(rid):
        return "skip"
    st = snapshot(d)
    try:
        code, body = ghapp.exec_api("POST", f"/repos/{{repo}}/actions/workflows/{WORKFLOW}/dispatches",
                                    {"ref": "main", "inputs": {"request_id": rid, "version": str(version), "snapshot": encode(st)}})
    except Exception as e:  # 네트워크·키 오류. 메시지에 토큰은 없다
        return f"fail:{type(e).__name__}"
    if code in (200, 204):
        _mark_synced(rid, version)
        return "sent"
    return f"fail:HTTP {code}"


def enqueue(rid: str, _data: Any = None) -> None:
    with _lock:
        _pending.setdefault(rid, 0.0)
        _lock.notify()


def _rescan() -> None:
    for d in ledger.all_requests():
        rid = d.get("id", "")
        if int(d.get("version") or 0) > synced_version(rid) and not _handled_by_fake_report(rid):
            enqueue(rid)


def _worker() -> None:
    last_scan = last_sweep = time.time()
    while True:
        with _lock:
            now = time.time()
            due = [r for r, t in _pending.items() if t <= now]
            for r in due:
                _pending.pop(r, None)
            if not due:
                nxt = min(list(_pending.values()) + [last_scan + RESCAN_S, last_sweep + SWEEP_S])
                _lock.wait(timeout=max(0.5, nxt - now))
        if time.time() - last_scan >= RESCAN_S:
            last_scan = time.time()
            try:
                _rescan()
            except Exception:
                pass
        if time.time() - last_sweep >= SWEEP_S:
            last_sweep = time.time()
            try:
                kick_sweep()
            except Exception:
                pass
        for rid in due:
            result = send(rid)
            with _lock:
                if result.startswith("fail"):
                    n = _tries.get(rid, 0)
                    _tries[rid] = n + 1
                    if n < len(RETRY_S):
                        _pending[rid] = max(_pending.get(rid, 0.0), time.time() + RETRY_S[n])
                    # 그 뒤는 주기 훑기(RESCAN_S)가 다시 잡는다
                else:
                    _tries.pop(rid, None)


def start() -> bool:
    """플러그인 등록 때 한 번. 키가 없으면 False."""
    global _started
    if _started or not enabled():
        return False
    _started = True
    ledger.SAVE_HOOKS.append(enqueue)
    threading.Thread(target=_worker, name="ops-statesync", daemon=True).start()
    _rescan()  # 죽기 전에 못 보낸 장부
    return True


# ---------- 마감으로 닫힌 요청 ----------
def _closed_issues() -> List[Dict[str, Any]]:
    now = time.time()
    if now - _remote["at"] < REMOTE_TTL_S:
        return _remote["items"]
    code, items = ghapp.exec_api("GET", "/repos/{repo}/issues?labels=ops-request&state=closed&sort=updated&direction=desc&per_page=50")
    _remote.update(at=now, items=items if code == 200 and isinstance(items, list) else [])
    return _remote["items"]


# 살아 있는 Hermes는 이어보기를 받아 ops_exec_run_status로 닫으며 실패면 코드로 호출한다. 그보다 먼저 장부를 닫으면
# 호출 판단을 건너뛰므로, ops-run이 닫은 Issue는 닫힌 지 이만큼 지난 뒤에만 따라 닫는다(Hermes가 꺼져 있던 경우용).
POSTED_SETTLE_S = 600
POSTED_OUTCOME = {"ops-run-done": "success", "ops-run-failed": "failed", "ops-run-refused": "rejected"}


def remote_expired(rid: str) -> Optional[str]:
    hit = remote_closed(rid)
    return hit[1] if hit and hit[0] == "expired" else None


def remote_closed(rid: str) -> Optional[tuple]:
    """요청 상태 Issue가 닫혔으면 (결과, 결과물 첫 줄): 마감이면 ("expired", 요약),
    ops-run이 결과물을 게시하고 닫았으면(라벨 ops-posted, 5단계-5 자동 사슬) (success|failed|rejected, 안내).
    Hermes가 꺼져 있던 동안 끝난 자동 사슬 장부를 닫는 데 쓴다(12-15 5-5 시험 b).
    같은 요청 Issue가 둘 생긴 경우(12-07 op-7e2255b1) 낡은 사본의 마감은 믿지 않는다:
    마감된 사본의 버전이 마지막으로 보낸 버전보다 낮으면 무시한다."""
    sent = synced_version(rid)
    best: Optional[Dict[str, Any]] = None
    best_issue: Optional[Dict[str, Any]] = None
    for it in _closed_issues():
        if it.get("title") != f"[요청] {rid}":
            continue
        m = re.search(r"<!-- ops-state:([A-Za-z0-9+/=]+) -->", it.get("body") or "")
        try:
            st = json.loads(base64.b64decode(m.group(1)).decode()) if m else {}
        except ValueError:
            st = {}
        if best is None or int(st.get("version") or 0) > int(best.get("version") or 0):
            best, best_issue = st, it
    if not best:
        return None
    if best.get("version") is not None and int(best["version"]) < sent:
        return None  # 버전이 적힌 낡은 사본. 버전이 없는 상태(옛 형식)는 예전처럼 믿는다
    if (best.get("expired") or {}).get("summary"):
        return "expired", best["expired"]["summary"]
    names = {(l or {}).get("name") for l in (best_issue or {}).get("labels") or []}
    closed_at = ledger.parse(str((best_issue or {}).get("closed_at") or "").replace("Z", "+00:00") or None)
    if "ops-posted" in names and closed_at and (ledger.now() - closed_at).total_seconds() >= POSTED_SETTLE_S:
        outcome = next((v for k, v in POSTED_OUTCOME.items() if k in names), "closed")
        return outcome, f"결과물은 ops-run이 이 스레드에 게시함(요청 상태 Issue 닫힘 · {outcome})"
    return None


def closed_remotely(d: Dict[str, Any]) -> bool:
    """ops-exec가 마감으로 닫은 요청이면 장부도 닫는다(결과물은 이미 게시됨). 키가 없거나 조회 실패면 False."""
    if not enabled() or d.get("state") == "settled":
        return False
    try:
        hit = remote_closed(d.get("id", ""))
    except Exception:
        return False
    if not hit:
        return False
    outcome, summary = hit
    from . import changetools  # 순환 import를 피한다

    def fn(x: Dict[str, Any]) -> None:
        if x.get("state") == "settled":
            return
        asked = (x.get("asking") or {}).get("what")
        x["asking"] = None
        ledger.settle(x, outcome, summary)
        if x.get("volume"):
            changetools.loki_expired(x, outcome, asked)
    ledger.update(d["id"], fn)
    _volume_cleanup(d["id"])
    return True


def _volume_cleanup(rid: str) -> None:
    """닫힌 Loki 증설 요청의 PR 닫기·호출(6단계-3h). 실패하면 장부에 표시가 남아 다음 깨우기에서 다시 한다."""
    from . import changetools
    try:
        changetools.loki_cleanup(rid)
    except Exception:
        pass


# ---------- 마감 처리 깨우기 ----------
def open_synced() -> List[Dict[str, Any]]:
    """Issue로 보낸 적 있고 장부가 아직 열린 요청(2단계-5 전 요청은 뺀다)."""
    return [d for d in ledger.all_requests()
            if d.get("state") != "settled" and synced_version(d.get("id", "")) > 0 and not _handled_by_fake_report(d.get("id", ""))]


def kick_sweep() -> str:
    """열린 요청이 있으면 ops-sweep을 한 번 부른다. 결과: idle | sent | fail:<이유>
    마감으로 이미 닫힌 요청은 먼저 장부도 닫아(closed_remotely) 다시 부를 이유에서 뺀다."""
    if not enabled():
        return "idle"
    from . import changetools
    for d in ledger.all_requests():
        if changetools.loki_left(d):
            _volume_cleanup(d["id"])
    live = [d for d in open_synced() if not closed_remotely(d)]
    if not live:
        return "idle"
    try:
        code, _ = ghapp.exec_api("POST", f"/repos/{{repo}}/actions/workflows/{SWEEP_WORKFLOW}/dispatches", {"ref": "main"})
    except Exception as e:
        return f"fail:{type(e).__name__}"
    return "sent" if code in (200, 204) else f"fail:HTTP {code}"
