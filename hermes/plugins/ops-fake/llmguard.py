"""LLM 상한·장애 때 비상 호출(5단계-8, 결정 8: 사슬은 조용히 멈추지 않고 호출로 넘긴다).

알람 봇이 시작한 턴(보낸 사람 역할 alert)에서 모델을 못 쓰게 되면 원인 분석·자동 사슬이 시작조차 못 한다.
지금까지는 Alertmanager 20분 바닥 호출만 남았다. 여기서는 코드가 바로 호출한다(같은 스레드·알람이면 IRM에서 한 건).

1. 상한(pre_llm_call): Hermes 세션 기록(state.db)의 추정 비용 합이 상한 이상이면 턴을 막는다(모델 호출 0).
   알람 턴이면 바로 호출한다. 사용액을 못 읽으면 막지 않는다(비용 안전장치라 읽기 오류로 에이전트를 세우지 않음).
2. 장애(api_request_error·post_api_request): 알람 턴에서 LLM 요청이 오류 나면 감시 타이머(OUTAGE_SEC=90초)를 건다.
   그 사이 성공한 요청이 하나도 없으면 호출한다. 재시도 소진·재시도 불가 오류로 턴이 끝나는 경로는
   _finalize_from_state를 건너뛰어 post_llm_call이 불리지 않으므로(v0.23.5 conversation_loop.py `return early_result`,
   12-16 검토 지적) 턴 끝 훅에 기대지 않는다. 오류 훅은 Hermes 자체 복구(자격 갱신 등)보다 먼저 불리므로
   첫 오류에서 바로 부르지 않고 타이머로 기다린다. 턴 끝 훅이 불리면(막기 등) 그 자리에서도 본다.
   훅 이름·인자는 v0.23.5 hermes_cli/plugins.py VALID_HOOKS, agent/api_request_hooks.py, agent/turn_api_error.py에서 확인.
   타이머 때 오류 뒤 시작한 요청이 아직 진행 중이면(pre_api_request 뒤 결과 없음) 느린 재시도로 보고 EXTEND_MAX번까지 다시 건다.
   훅마다 30초 제한(plugins_dispatch)이 있어 호출은 20초까지만 기다린다.
3. 80% 알림(transform_llm_output): 상한의 80%를 넘으면 하루(KST) 한 번 답 끝에 사용액 한 줄을 붙인다.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import clusters, context, ledger, oncalltools, people

OUTAGE_SEC = 90.0
EXTEND_MAX = 3  # 타이머 때 요청이 진행 중이면(느린 재시도) 다시 건다. 최대 90초×4
PAGE_WAIT = 20.0
BLOCK_HEAD = "🛑 LLM 상한 도달"
ALARM_RE = re.compile(r"알람 발생:\s*\*?\s*([A-Za-z][A-Za-z0-9_]{0,59})")
RESOLVED_RE = re.compile(r"알람 해소:")
FALLBACK_ALERT = "OpsAgentLlmDown"
SPEND_TTL = 60.0
NOTE_RATIO = 0.8

_lock = threading.Lock()
_turns: Dict[str, Dict[str, Any]] = {}   # turn_id → {"err_since": 첫 미해결 오류 시각|None, "reason", "alarm": (name, thread, cluster)|None, "paged"}
_threads: Dict[str, str] = {}            # 알람 스레드 → 알람 이름(장애 훅은 글을 못 받으므로 pre_llm_call에서 적어 둠)
_spend_cache: Dict[str, Any] = {"at": 0.0, "usd": None}
_spend_fn: Optional[Callable[[], Optional[float]]] = None  # 시험에서 바꿔 끼운다


def cap_usd() -> float:
    try:
        return float(os.environ.get("OPS_LLM_CAP_USD", "10"))
    except ValueError:
        return 10.0


def since_kst() -> str:
    v = os.environ.get("OPS_LLM_SINCE", "2026-12-11")
    return v if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else "2026-12-11"


def set_spend(fn: Optional[Callable[[], Optional[float]]]) -> None:
    global _spend_fn
    _spend_fn = fn
    _spend_cache.update(at=0.0, usd=None)


def _db() -> Path:
    return Path(os.environ.get("OPS_LLM_STATE_DB") or ledger.home().parent / "state.db")


def _read_spend() -> Optional[float]:
    """bin/llm-spend.py와 같은 계산(세션 시작 시각이 단계 시작일 이후인 세션의 estimated_cost_usd 합)."""
    start = dt.datetime.fromisoformat(since_kst()).replace(tzinfo=ledger.KST).timestamp()
    con = sqlite3.connect(f"file:{_db()}?mode=ro", uri=True, timeout=2)
    try:
        row = con.execute("SELECT COALESCE(SUM(estimated_cost_usd),0) FROM sessions WHERE started_at >= ?", (start,)).fetchone()
    finally:
        con.close()
    return float(row[0] or 0)


def spend() -> Optional[float]:
    """추정 사용액(달러). 못 읽으면 None. 60초 동안 다시 읽지 않는다."""
    now = time.time()
    if now - _spend_cache["at"] < SPEND_TTL:
        return _spend_cache["usd"]
    try:
        usd = _spend_fn() if _spend_fn else _read_spend()
    except Exception:
        usd = None
    _spend_cache.update(at=now, usd=usd)
    return usd


def _alarm_turn(user_message: Any = None) -> Optional[tuple]:
    """알람 봇이 시작한 턴이면 (알람 이름, 스레드, 채널의 클러스터). 사람이 쓴 글의 턴은 None(사람에게는 답이 곧 알림)."""
    ctx = context.get()
    thread = ctx.get("thread", "")
    if not thread or not people.has_role(ctx.get("actor", ""), "alert"):
        return None
    text = user_message if isinstance(user_message, str) else ""
    if RESOLVED_RE.search(text):  # 해소 글은 부를 일이 아니다(막기는 그대로)
        return None
    m = ALARM_RE.search(text)
    with _lock:
        if m:
            _threads[thread] = m.group(1)
        name = _threads.get(thread, FALLBACK_ALERT)
    return name, thread, clusters.for_channel(ctx.get("chat"), clusters.LAB)


def _page(alarm: tuple, summary: str) -> Optional[bool]:
    """호출하고 결과를 돌려준다: True 보냄(또는 같은 그룹을 이미 부름), False 실패, None 20초 안에 결과 없음.
    실패해도 20분 바닥 경로가 남는다. 실패는 Hermes 로그에 한 줄 남긴다."""
    box: Dict[str, Any] = {}

    def go() -> None:
        try:
            box["r"] = json.loads(oncalltools.send("trigger", alarm[0], alarm[1], "llm_unavailable", summary, alarm[2]))
        except Exception as e:
            box["r"] = {"ok": False, "error": type(e).__name__}
    th = threading.Thread(target=go, name="ops-llm-page", daemon=True)
    th.start()
    th.join(PAGE_WAIT)
    r = box.get("r")
    if r is None:
        print(f"ops-fake: LLM 장애 호출 결과 없음({PAGE_WAIT:.0f}초) {alarm[0]}", flush=True)
        return None
    if not r.get("ok"):
        print(f"ops-fake: LLM 장애 호출 실패 {alarm[0]} {r.get('error')}", flush=True)
        return False
    return True


def _turn(turn_id: str) -> Dict[str, Any]:
    with _lock:
        if len(_turns) > 200:  # 끝난 턴 정리(오래된 것부터)
            for k in list(_turns)[:100]:
                _turns.pop(k, None)
        return _turns.setdefault(turn_id or "-", {"err_since": None, "reason": "", "alarm": None, "paged": False,
                                                    "inflight": False, "extends": 0})


def pre_llm_call(user_message: Any = None, turn_id: str = "", **_kw: Any):
    try:
        alarm = _alarm_turn(user_message)
        _turn(turn_id)["alarm"] = alarm
        usd, cap = spend(), cap_usd()
        if usd is None or usd < cap:
            return None
        tail = ""
        if alarm:
            _turn(turn_id)["paged"] = True
            ok = _page(alarm, f"LLM 상한 도달(${usd:.2f}/${cap:.0f}) — 알람 원인 분석·자동 조치 못 함, 사람 확인 필요")
            tail = {True: " 알람이라 비상 호출로 넘겼습니다.",
                    False: " ⚠️ 비상 호출도 실패했습니다 — 사람에게 직접 알리세요(20분 뒤 Alertmanager 호출은 남음).",
                    None: " 비상 호출 결과를 확인하지 못했습니다(20분 뒤 Alertmanager 호출은 남음)."}[ok]
        return {"action": "block", "message": f"{BLOCK_HEAD}(추정 ${usd:.2f} / ${cap:.0f}). 이 글은 모델에 보내지 않습니다." + tail}
    except Exception:
        return None  # 상한 확인 실패로 에이전트를 세우지 않는다(장애는 아래 훅·20분 경로가 잡음)


def pre_api_request(turn_id: str = "", **_kw: Any) -> None:
    try:
        _turn(turn_id)["inflight"] = True
    except Exception:
        pass


def post_api_request(turn_id: str = "", **_kw: Any) -> None:
    try:
        t = _turn(turn_id)
        t["err_since"], t["inflight"], t["extends"] = None, False, 0  # 성공 한 번이면 그 전 오류는 복구된 것
    except Exception:
        pass


def _outage_check(turn_id: str, since: float) -> None:
    """감시 타이머: 그 오류 뒤로 성공이 없으면 호출한다(턴이 이미 끝났어도)."""
    try:
        with _lock:
            t = _turns.get(turn_id or "-")
            due = bool(t) and t["alarm"] and not t["paged"] and t["err_since"] == since
            if due and t["inflight"] and t["extends"] < EXTEND_MAX:  # 느린 재시도가 아직 도는 중
                t["extends"] += 1
                tm = threading.Timer(OUTAGE_SEC, _outage_check, args=(turn_id, since))
                tm.daemon = True
                tm.start()
                return
            if due:
                t["paged"] = True
        if due:
            _page(t["alarm"], f"LLM 장애({t['reason']}, {OUTAGE_SEC:.0f}초 동안 응답 없음) — 알람 원인 분석·자동 조치 못 함, 사람 확인 필요")
    except Exception:
        pass


def api_request_error(turn_id: str = "", reason: Optional[str] = None, status_code: Optional[int] = None,
                      **_kw: Any) -> None:
    try:
        t = _turn(turn_id)
        t["reason"], t["inflight"] = str(reason or status_code or "?"), False
        if t["err_since"] is None and t["alarm"] and not t["paged"]:
            since = t["err_since"] = time.time()
            tm = threading.Timer(OUTAGE_SEC, _outage_check, args=(turn_id, since))
            tm.daemon = True
            tm.start()
    except Exception:
        pass


def post_llm_call(turn_id: str = "", **_kw: Any) -> None:
    """턴 끝(정상 답·막기). 마지막이 미해결 오류였으면 타이머를 기다리지 않고 지금 부른다."""
    try:
        with _lock:
            t = _turns.pop(turn_id or "-", None)
            due = bool(t) and t["alarm"] and t["err_since"] is not None and not t["paged"]
            if due:
                t["paged"] = True
        if due:
            _page(t["alarm"], f"LLM 장애({t['reason']}) — 알람 원인 분석·자동 조치 못 함, 사람 확인 필요")
    except Exception:
        pass


def _note_file() -> Path:
    return ledger.home() / "llm-note.json"


def budget_note() -> str:
    """상한의 80% 이상이면 하루 한 번 붙일 한 줄. 이미 붙였거나 아래면 빈 값."""
    usd, cap = spend(), cap_usd()
    if usd is None or cap <= 0 or usd < cap * NOTE_RATIO:
        return ""
    today = ledger.now().astimezone(ledger.KST).strftime("%Y-%m-%d")
    f = _note_file()
    try:
        if json.loads(f.read_text(encoding="utf-8")).get("day") == today:
            return ""
    except (OSError, ValueError):
        pass
    try:
        f.write_text(json.dumps({"day": today, "usd": round(usd, 3)}), encoding="utf-8")
    except OSError:
        return ""
    return f"\n\n⚠️ LLM 추정 사용액 ${usd:.2f} / 상한 ${cap:.0f}({usd / cap:.0%}). 상한에 닿으면 모델 호출을 멈추고 알람은 비상 호출로 넘깁니다."
