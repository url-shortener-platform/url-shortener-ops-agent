"""자동 사슬(5단계-4, 설계 P7·I3·결정 6). 알람 → 시작 알림 → 정해진 조치(ops-run) → 복구 검증 → 결과.

문은 기계가 정한다(LLM은 이 툴을 부르기만 하고, 원인 판단은 문이 아니다):
1. 스레드 첫 글을 Slack에서 직접 읽어 작성자가 알람 봇(대응표 역할 alert)이고 "🚨 알람 발생" 글인지 본다.
   사용자 계정이 같은 모양으로 쓴 글은 여기서 멈춘다.
2. 글의 지문(fingerprint)으로 Alertmanager에서 그 알람이 지금 활성(active)인지 확인한다. 묵음·해소된 알람은 조치하지 않는다.
3. 고정 대응표(TABLE, ops-exec catalog auto_chain과 같은 내용)에 있는 알람만 정해진 조치 하나로. I9(HighErrorRate)는 없다(늘 호출).
4. 같은 지문·시작 시각은 한 번만(이 Mac의 색인). 실행 쪽 장부도 다시 막는다(정본).
5. 시작 알림(알람·조치·원상 복구 여부·요청 번호·지문)을 스레드에 먼저 올리고, 올라간 경우에만 ops-run을 부른다.
   알림이 실패하면 조치 0회로 멈추고 바로 비상 호출한다. ops-run check도 Slack에서 이 알림을 다시 확인한다.
조치 결과는 ops_exec_run_status가 읽는다. 실패·검증 실패·상한 거절이면 그 툴이 코드로 비상 호출한다.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import context, exectools, ledger, oncalltools, people, readtools, slackread

TABLE: Dict[str, Dict[str, Any]] = {
    "OpsApiMemoryHigh": {"card": "I8", "playbook": "rolling-restart", "args": {"target": "api"}, "title": "api 재시작",
                         "revert": "되돌릴 것 없음(파드만 새로 뜸, 설정 변경 없음)"},
    "OpsTargetDown": {"card": "I10", "playbook": "monitoring-agents", "args": {"target": "bastion"},
                      "title": "dev-bastion node_exporter 재배포",
                      "revert": "되돌릴 것 없음(같은 버전 node_exporter 다시 설치·재시작)"},
}
# Slack은 저장할 때 🚨를 :rotating_light:로 바꾼다(12-15 실물에서 확인). 두 모양 모두 받는다.
FIRING_RE = re.compile(r"(?:🚨|:rotating_light:) 알람 발생: ([A-Za-z][A-Za-z0-9_]{0,59})\*")
FP_RE = re.compile(r"지문:\*?\s*`?([0-9a-f]{16})`?")
NOTICE_WORD = "자동 조치 시작"

Post = Callable[[str, str, str], str]
_post: Optional[Post] = None


def set_post(fn: Optional[Post]) -> None:
    """시험용: (채널, 스레드, 글) → ts. 실패면 예외."""
    global _post
    _post = fn


def _slack_post(channel: str, thread: str, text: str) -> str:
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("SLACK_BOT_TOKEN 없음")
    body = json.dumps({"channel": channel, "thread_ts": thread, "text": text, "unfurl_links": False}).encode()
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        out = json.loads(resp.read().decode("utf-8"))
    if not out.get("ok") or not out.get("ts"):
        raise RuntimeError(f"Slack 오류: {out.get('error')}")
    return str(out["ts"])


def _index_claim(key: str, rid: str) -> Optional[str]:
    """지문|시작 시각 → 요청 번호 색인. 이미 다른 요청이 가졌으면 그 번호, 아니면 rid를 적고 None."""
    d = ledger.home()
    d.mkdir(parents=True, exist_ok=True)
    path, lock = d / "autochain.json", d / "autochain.lock"
    with open(lock, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if data.get(key) and data[key] != rid:
                return data[key]
            data[key] = rid
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return None
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def notice_text(rid: str, name: str, row: Dict[str, Any], fp: str) -> str:
    return (f"⏸ *{NOTICE_WORD}: {row['title']}*\n\n"
            f"*알람:* {name} (카드 {row['card']}) · 지문 `{fp}`\n"
            f"*조치:* `{row['playbook']}` {row['args'].get('target', '')} — 정해진 대응표로 고름(AI 판단 아님)\n"
            f"*원상 복구:* {row['revert']}\n"
            f"*검증:* 조치 뒤 합성 요청·최근 2분 알람 조건·오류 로그. 실패하면 바로 비상 호출\n"
            f"*실행:* 보통은 바로 실행. 제안 모드(스위치·오판 2회)면 🔐 승인 카드에서 승인한 뒤에만 실행\n"
            f"*요청:* {rid}")


def _page(name: str, thread: str, reason: str, summary: str) -> Dict[str, Any]:
    try:
        return json.loads(oncalltools.send("trigger", name, thread, reason, summary))
    except Exception as e:  # 호출까지 실패하면 그대로 알린다(20분 바닥 경로는 남음)
        return {"ok": False, "error": type(e).__name__}


def auto_chain(args: Dict[str, Any], **_kw: Any) -> str:
    goal = str(args.get("goal", ""))[:80]
    ctx = context.get()
    chat, thread = ctx.get("chat"), ctx.get("thread")
    if not chat or not thread:
        return exectools._err("no_thread", "Slack 스레드 밖에서는 쓸 수 없음")
    rid = ledger.request_id(chat, thread)
    try:
        msgs = (slackread._FETCH or slackread._slack_fetch)(chat, thread)
    except Exception as e:
        return exectools._err("thread_unreadable", f"스레드 첫 글을 읽지 못함({type(e).__name__}). 조치 0회")
    first = msgs[0] if msgs and msgs[0].get("ts") == thread else {}
    author = str(first.get("user") or "")
    if not author or not people.has_role(author, "alert"):
        return exectools._err("not_alert_thread", "알람 봇이 연 스레드가 아님(알람 모양 글이어도 조치하지 않음). 조치 0회")
    text = first.get("text") or ""
    m = FIRING_RE.search(text)
    if not m:
        return exectools._err("not_firing", "알람 발생 글이 아님. 조치 0회")
    name = m.group(1)
    row = TABLE.get(name)
    if not row:
        return exectools._ok(request_id=rid, status="no_action", alertname=name,
                             note="자동 조치 대응표 밖(I8·I10만). 원인 분석 규칙대로 한다(I9는 비상 호출)")
    f = FP_RE.search(text)
    if not f:
        return exectools._err("no_fingerprint", "알람 글에 지문이 없음. 조치 0회. 원인 분석 뒤 사람이 판단(필요하면 비상 호출)")
    fp = f.group(1)
    try:
        am = readtools._get(f"{readtools.AM}/api/v2/alerts")
    except Exception as e:
        return exectools._err("alertmanager_unreadable", f"Alertmanager를 읽지 못함({type(e).__name__}). 조치 0회")
    hit = [a for a in am if a.get("fingerprint") == fp and (a.get("labels") or {}).get("alertname") == name
           and (a.get("status") or {}).get("state") == "active"]
    if not hit:
        return exectools._err("not_active", "그 알람이 지금 활성이 아님(풀렸거나 묵음). 조치 0회")
    starts = str(hit[0].get("startsAt") or "")
    data = ledger.load(rid)
    if data and (data.get("exec") or data.get("exec_request")):
        ex = data.get("exec") or {}
        return exectools._ok(request_id=rid, status="already_requested", run=ex.get("run"),
                             note="이 알람 스레드는 이미 자동 조치를 요청했다. 결과는 ops_exec_run_status")
    other = _index_claim(f"{fp}|{starts}", rid)
    if other:
        return exectools._ok(request_id=rid, status="duplicate", alertname=name, first_request=other,
                             note=f"같은 알람(지문 {fp})은 {other}에서 이미 조치함. 이 스레드에서는 조치하지 않는다")
    try:
        ts = (_post or _slack_post)(chat, thread, notice_text(rid, name, row, fp))
    except Exception as e:
        paged = _page(name, thread, "action_failed", f"{name}: 자동 조치 시작 알림을 올리지 못해 조치 0회")
        return exectools._err("notice_failed", f"시작 알림을 올리지 못함({type(e).__name__}). 조치 0회", paged=paged.get("ok", False))
    auto = {"origin": "auto-chain", "alertname": name, "fingerprint": fp, "starts_at": starts, "notice_ts": ts}
    req_ctx = dict(ctx, actor=author)  # 요청자는 스레드 첫 글의 알람 봇(실행 쪽이 Slack에서 다시 확인)
    out = json.loads(exectools.request(rid, req_ctx, row["playbook"], goal, _opener(), dict(row["args"]), auto=auto))
    if not out.get("ok"):
        paged = _page(name, thread, "action_failed", f"{name}: 자동 조치를 부르지 못함({out.get('error')})")
        out["paged"] = paged.get("ok", False)
    else:
        out.update(alertname=name, notice_ts=ts,
                   note="시작 알림을 올리고 ops-run을 불렀다. 결과는 ops-report가 이 스레드로 이어보기를 보낸다")
    return json.dumps(out, ensure_ascii=False)


def _opener():
    from . import tools  # 순환 import를 피한다
    return tools._open


TOOLS = [
    ("ops_auto_chain", readtools._schema(
        "ops_auto_chain",
        "자동 사슬(5단계-4): 알람 봇이 연 활성 알람 스레드에서 부른다. 조치는 서버가 고정 대응표로만 정한다(인자 없음). "
        "스레드 첫 글·Alertmanager 활성·지문 중복을 서버가 확인하고, 시작 알림을 먼저 올린 뒤에만 ops-run을 부른다. "
        "대응표 밖이면 no_action. 결과는 ops_exec_run_status로 본다.",
        {}, required=("goal",)), auto_chain, "🤖"),
]
