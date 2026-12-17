"""요청자를 기다리는 것과 그 제한 시간. 안내 문구와 시간 초과 문구를 한곳에서 만든다(12-02 시연 뒤 추가).

기다리는 것은 아래와 같다.
  ip_reply  IP 답글        제한: 시나리오 asking_expire_min(기본 15분). 시작은 요청을 연 때(1/7)
  clarify   추가 질문 버튼  제한: Hermes agent.clarify_timeout(시연 540초 = 9분). 시작은 clarify 호출 때
  approval  승인 클릭      제한: 시나리오 approval_deadline_min(기본 40분). 시작은 승인 요청 때
  checks·revise·merge  값 변경 PR의 검사 판정(30분)·거절 뒤 고친 PR 제출(30분)·소유자 병합(24시간). changetools가 적는다

장부의 asking 칸에 {"what", "since", "limit_min"}을 적는다(쓰는 쪽은 플러그인뿐).
가짜 ops-report는 이 값으로 마감을 판정하고 결과물 첫 줄을 만든다. 모델이 시각을 지어내지 않게 툴 결과에 마감 시각을 넣는다.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional

from . import ledger

LABEL = {"ip_reply": "IP 답글", "clarify": "추가 질문 답", "approval": "승인 클릭",
         "checks": "PR 검사 판정", "revise": "고친 PR 제출", "merge": "PR 병합",  # 뒤 셋: 값 변경 PR(2단계-4)
         "followup": "후속 작업 결과"}  # DNS 반영 뒤 후속 작업(C1·C2, 6단계-1). ops-exec opsstate.LABELS와 같게
CLARIFY_TIMEOUT_FALLBACK_S = 540  # hermes/config.yaml agent.clarify_timeout과 같아야 한다(단위 시험으로 확인)
IDLE_MIN = 15                      # 기다리는 것이 없는데 진행이 멈춘 요청을 닫는 시간
REQUEST_AGAIN = "채널에 새 메시지로 다시 요청해 주세요"  # 같은 스레드는 같은 요청 번호라 새 메시지가 필요하다


def _hermes_clarify_timeout_s() -> Optional[int]:
    """Hermes가 실제로 쓰는 clarify 제한 시간(초). Hermes 밖이면 None. 시험에서 바꿔 끼운다."""
    try:
        from tools.clarify_gateway import get_clarify_timeout  # Hermes 내부 함수(v0.23.5)
        return int(get_clarify_timeout())
    except Exception:
        return None


def clarify_limit_min() -> int:
    """clarify 제한 시간(분). Hermes 밖(시험·가짜 ops-report)에서는 대비값을 쓴다. 0이면 제한 없음."""
    seconds = _hermes_clarify_timeout_s()
    if seconds is None:
        seconds = CLARIFY_TIMEOUT_FALLBACK_S
    return max(1, round(seconds / 60)) if seconds > 0 else 0


def start(d: Dict[str, Any], what: str, limit_min: int, since: Optional[str] = None) -> Dict[str, Any]:
    d["asking"] = {"what": what, "since": since or ledger.iso(), "limit_min": int(limit_min)}
    return d["asking"]


def clear(d: Dict[str, Any], what: Optional[str] = None) -> None:
    """기다림을 지운다. what을 주면 그 종류일 때만 지운다."""
    cur = d.get("asking")
    if cur and (what is None or cur.get("what") == what):
        d["asking"] = None


def deadline(asking: Dict[str, Any]) -> dt.datetime:
    return ledger.parse(asking["since"]) + dt.timedelta(minutes=int(asking.get("limit_min", IDLE_MIN)))


def hhmm(t: dt.datetime) -> str:
    return t.astimezone(ledger.KST).strftime("%H:%M")


def deadline_kst(asking: Dict[str, Any]) -> str:
    """마감 시각. 시작한 날과 날짜가 다르면(예: 병합 대기 24시간) 날짜를 붙인다(12-04 시험: "마감 11:34"가 오늘로 읽혔다)."""
    end = deadline(asking)
    if end.astimezone(ledger.KST).date() != ledger.parse(asking["since"]).astimezone(ledger.KST).date():
        return end.astimezone(ledger.KST).strftime("%m-%d %H:%M")
    return hhmm(end)


def expired_summary(asking: Optional[Dict[str, Any]]) -> str:
    """결과물 첫 줄. 무엇을 몇 분 기다렸는지 적는다."""
    if not asking:
        return f"⌛ 시간 초과 — {IDLE_MIN}분 동안 진행이 없어 요청을 닫았습니다. 변경 0건. {REQUEST_AGAIN}."
    label = LABEL.get(asking.get("what", ""), "응답")
    if asking.get("what") == "followup":   # 앞 작업(DNS)은 이미 반영됐다. "변경 0건"이라고 쓰지 않는다
        return (f"⌛ 후속 작업 시간 초과 — DNS 변경은 반영됐고, {label}를 {asking.get('limit_min')}분 안에 받지 못해 요청을 닫았습니다"
                f"(마감 {deadline_kst(asking)} KST). 후속 작업 실행 여부는 ops-exec 요청 기록에서 확인. {REQUEST_AGAIN}.")
    return (f"⌛ 응답 시간 초과 — {label}을 {asking.get('limit_min')}분 안에 받지 못해 요청을 닫았습니다"
            f"(마감 {deadline_kst(asking)} KST). 변경 0건. {REQUEST_AGAIN}.")


def locale_ko() -> Dict[str, str]:
    """Hermes가 Slack 추가 질문 카드에 붙이는 고정 문구(한국어판)를 덮어쓴다. register_locale로 넣는다.

    gateway.clarify.skip_hint: 카드 질문 아래 줄(원래 "Reply \"skip\" to skip this question.")
    gateway.clarify.expired: 응답 없이 시간이 끝난 카드에 붙는 줄(gateway/run_turn_runner.py)
    platform.slack.clarify.expired: 이미 끝난 카드의 버튼을 눌렀을 때 줄({user}는 Hermes가 채운다)
    Hermes는 이 문구에 시각 값을 넘기지 않으므로 마감 시각 대신 "N분"만 쓴다."""
    m = clarify_limit_min()
    if m <= 0:  # 제한 없음(clarify_timeout <= 0)이면 시간을 말하지 않는다
        return {"gateway.clarify.skip_hint": "버튼으로 골라 주세요.",
                "gateway.clarify.expired": f"⌛ 이 질문은 닫혔습니다. 변경 0건. {REQUEST_AGAIN}."}
    return {
        "gateway.clarify.skip_hint": f"⏱ {m}분 안에 버튼으로 골라 주세요. 지나면 변경 없이 요청이 닫힙니다.",
        "gateway.clarify.expired": f"⌛ 응답 시간 초과 — {m}분 안에 답이 없어 이 질문과 요청을 닫았습니다. 변경 0건. {REQUEST_AGAIN}.",
        "platform.slack.clarify.expired": f"⌛ 이미 닫힌 질문입니다(응답 시간 초과 등). 변경 0건. {REQUEST_AGAIN}. (누른 사람 {{user}})",
    }
