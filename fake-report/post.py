#!/usr/bin/env python3
"""가짜 ops-report. LLM 없이 장부 값으로만 승인 카드·▶ 재개 멘션·결과물(요청당 1회)을 게시하고 만료를 처리한다.

사용(저장소 루트에서):
  python3 fake-report/post.py run                      # 3초마다 장부를 보고 게시한다(Ctrl+C로 멈춤)
  python3 fake-report/post.py run --cards-only         # 2단계-5부터: 승인 카드·재개만(결과물·만료는 ops-exec workflow)
  python3 fake-report/post.py approve <op-id> --by a   # 화면 승인 클릭 흉내. a·b는 신원 대응표의 key
  python3 fake-report/post.py status                   # 요청 목록(IP 없음)

쓰는 파일은 report/<id>.json(게시·만료 기록)과 approvals/<id>.json(승인 클릭)뿐이다. 장부(ledger)는 읽기만 한다.
키는 ~/.local/share/ops-agent/.env에서 읽고 출력하지 않는다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
os.environ.setdefault("OPS_FAKE_HOME", str(BASE / "hermes-data" / "ops-fake"))
if (BASE / "people" / "people.yaml").exists():  # ops-exec에서 받은 신원 대응표(bin/sync-people.py)
    os.environ.setdefault("OPS_PEOPLE_FILE", str(BASE / "people" / "people.yaml"))


def _load_plugin():
    plugin = ROOT / "hermes" / "plugins" / "ops-fake"
    spec = importlib.util.spec_from_file_location("ops_fake_report", plugin / "__init__.py",
                                                  submodule_search_locations=[str(plugin)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ops_fake_report"] = mod
    spec.loader.exec_module(mod)
    return (sys.modules["ops_fake_report.ledger"], sys.modules["ops_fake_report.people"],
            sys.modules["ops_fake_report.tools"], sys.modules["ops_fake_report.waits"])


ledger, people, tools, waits = _load_plugin()


def read_env() -> Dict[str, str]:
    out = {}
    for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


ENV = read_env()


# ---------- Slack ----------
def slack(method: str, token_key: str, payload: Optional[Dict[str, Any]] = None, get: bool = False) -> Dict[str, Any]:
    token = ENV.get(token_key, "")
    if not token:
        raise SystemExit(f"{token_key}가 키 파일에 없음")
    if get:
        url = f"https://slack.com/api/{method}?" + urllib.parse.urlencode(payload or {})
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    else:
        req = urllib.request.Request(f"https://slack.com/api/{method}", data=json.dumps(payload or {}).encode("utf-8"),
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(f"Slack {method} 오류: {body.get('error')}")
    return body


_AGENT_ID: Optional[str] = None


def agent_id() -> str:
    global _AGENT_ID
    if _AGENT_ID is None:
        _AGENT_ID = slack("auth.test", "SLACK_BOT_TOKEN")["user_id"]
    return _AGENT_ID


def post(d: Dict[str, Any], text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
    payload = {"channel": d["chat_id"], "thread_ts": d["thread_ts"], "text": text, "unfurl_links": False}
    if metadata:
        payload["metadata"] = metadata
    return slack("chat.postMessage", "OPS_REPORT_BOT_TOKEN", payload)["ts"]


def find_result(d: Dict[str, Any]) -> Optional[str]:
    """이미 게시한 결과물이 스레드에 있는지(게시 직후 죽었다 다시 떠도 두 번 올리지 않기 위해)."""
    body = slack("conversations.replies", "OPS_REPORT_BOT_TOKEN",
                 {"channel": d["chat_id"], "ts": d["thread_ts"], "include_all_metadata": "true", "limit": 200}, get=True)
    for m in body.get("messages") or []:
        md = m.get("metadata") or {}
        if md.get("event_type") == "ops_result" and (md.get("event_payload") or {}).get("request_id") == d["id"]:
            return m.get("ts")
    return None


# ---------- 보조 파일(이 프로그램만 쓴다) ----------
def _side_path(kind: str, rid: str) -> Path:
    p = ledger.home() / kind
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{rid}.json"


def side(kind: str, rid: str) -> Dict[str, Any]:
    try:
        return json.loads(_side_path(kind, rid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_side(kind: str, rid: str, data: Dict[str, Any]) -> None:
    p = _side_path(kind, rid)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ---------- 글 만들기(장부 값만 쓴다) ----------
def hhmm(t: Optional[dt.datetime]) -> str:
    return t.astimezone(ledger.KST).strftime("%H:%M") if t else "-"


def mention(slack_id: Optional[str]) -> str:
    return f"<@{slack_id}>" if slack_id else "-"


def approval_card(d: Dict[str, Any]) -> str:
    """승인 카드(12-03 서식: 굵은 첫 줄, 이모지 이름표 한 줄씩, 누르는 법 목록). Slack에 직접 쓰므로 굵게는 *…*."""
    appr = d["approval"]
    deadline = ledger.parse(appr["requested_at"]) + dt.timedelta(minutes=int(appr.get("deadline_min", 40)))
    approvers = [p for p in people.holders("approver") if p.get("kind") == "human"]
    rule = "요청자 본인 승인 가능(승인자 1명)" if len(approvers) < 2 else "요청자 본인 승인 불가(승인자 2명 이상)"
    who = ", ".join(mention(p.get("slack_id")) for p in approvers) or "없음"
    return "\n".join([
        f"*🔔 승인 요청: prod RDS 임시 접근* `{d['id']}`",
        "",
        f"*마감:* {hhmm(deadline)} KST",
        "*바뀌는 것:* prod-bastion SG 규칙 +1(home-mac/32, tcp 22)",
        "*이어지는 일:* 읽기 전용 계정 생성(승인 겸함)",
        f"*승인 가능:* {who} · {rule}",
        "",
        "👉 *누르는 법*",
        f"• 시연: `python3 fake-report/post.py approve {d['id']} --by a`",
        "• 실제: GitHub 실행 화면 → Review deployments → access-apply → Approve",
    ])


def _mark(ok: bool) -> str:
    """진행 단계 표시(12-03 사용자 결정): 끝난 단계만 ✅, 안 된 단계는 이모지 없이 –."""
    return "✅" if ok else "–"


def _span(d: Dict[str, Any], rep: Dict[str, Any]) -> str:
    start = (d.get("created_kst") or "")[6:11]
    end = ((rep.get("expired") or {}).get("kst") or (d.get("settled") or {}).get("kst") or "")[6:11]
    return f"{start}~{end} KST" if start and end else (f"{start} KST" if start else "")


def result_text(d: Dict[str, Any], rep: Dict[str, Any]) -> str:
    """결과물(12-03 서식): 굵은 상태 줄 → 요청 번호·요청자·시간 → 📋 진행 → (성공 시) 🔑 계정·💻 명령 → 📦 남아 있는 것 → 👉 할 일."""
    st = d.get("settled") or {}
    expired = rep.get("expired")
    head = expired["summary"] if expired else st.get("summary", "결과 없음")
    outcome = "expired" if expired else st.get("outcome")
    success = outcome == "success"
    span = _span(d, rep)
    lines = [f"*{head}*", f"`{d['id']}` · 요청 {mention(d.get('requester'))}" + (f" · {span}" if span else ""), ""]
    if d.get("kind") == "restart":
        run = (d.get("run") or {}).get("id")
        holders = (d.get("reject") or {}).get("holders")
        if holders:
            lines.append(f"*권한 보유:* {holders}")
        lines += ([f"*진행:* 시작 전에 끝남(0/3단계)"] if not run else
                  ["*진행*", f"• ① 대상 api → ② 실행 ✅ {run} → ③ 검증 {_mark(success)} 합성 요청(가짜)"])
        lines += ["",
                  "*남아 있는 것:* 없음",
                  f"👉 *할 일:* {'확인' if success or outcome == 'cancelled' else '필요하면 화면 승인 흐름으로 다시 요청'}"]
        return "\n".join(lines)
    if d.get("kind") in ("value-pr", "revert-pr"):  # 값 변경 PR(2단계-4). 5단계 결과 보고 워크플로가 대체한다
        ch = d.get("change") or {}
        last = ch.get("last") or {}
        merged = bool(last.get("merged"))
        if not ch.get("pr"):
            lines.append("*진행:* PR을 열기 전에 끝남(카탈로그 거절 또는 응답 없음)")
        else:
            lines += ["*진행*",
                      f"• ① PR ✅ #{ch['pr']} → ② 검사 {_mark(last.get('overall') == 'passed' or merged)}"
                      f"{' (고쳐 다시 내기 ' + str(ch.get('revisions')) + '회)' if ch.get('revisions') else ''} → ③ 병합 {_mark(merged)}"]
            rows = [f"• `{k}` {ch.get('before', {}).get(k)} → {v}" for k, v in (ch.get("after") or {}).items()
                    if (ch.get("before") or {}).get(k) != v]
            if rows:
                lines += ["", "*변경*"] + rows
        lines += ["",
                  f"*남아 있는 것:* {'main의 값 변경(적용은 사용자 터미널 terraform apply)' if merged else '없음'}",
                  f"👉 *할 일:* {'terraform apply로 적용' if merged else '필요하면 채널에 새 메시지로 다시 요청'}"]
        return "\n".join(lines)
    pr, appr = d.get("pr") or {}, d.get("approval") or {}
    merged = bool(pr.get("merged"))
    approved = f" {appr.get('accepted_kst', '')[6:11]} {mention(appr.get('by'))}" if appr.get("accepted") else ""
    steps = [bool(pr), merged, merged, bool(appr.get("accepted")), bool(d.get("sg_applied")), bool(d.get("sg_applied"))]
    if not any(steps):
        lines.append("*진행:* 시작 전에 끝남(0/6단계)")
    else:
        lines += ["*진행*",
                  f"• ① PR {_mark(bool(pr))}{(' #' + str(pr['number'])) if pr else ''} → ② plan 검증 {_mark(merged)} → ③ 병합 {_mark(merged)}",
                  f"• ④ 화면 승인 {_mark(bool(appr.get('accepted')))}{approved} → ⑤ apply {_mark(bool(d.get('sg_applied')))} → "
                  f"⑥ 반영 확인 {'✅ SG home-mac/32:22' if d.get('sg_applied') else '–'}"]
    acct = d.get("account")
    if success and acct:
        lines += ["",
                  "*임시 DB 계정*",
                  f"• 사용자명 `{acct['name']}` · 읽기 전용 · DB `appdb`",
                  "• 비밀번호는 SSM에만 있음(가짜)",
                  "",
                  "*접속 명령*(시연용, 실제 AWS 없음)",
                  "```p(){ aws ssm get-parameter --with-decryption --name \"/ops/prod/$1\" --query Parameter.Value --output text; }\n"
                  "r=\"$(p rds)\" && b=\"$(p bastion)\" && ssh -i ~/.ssh/ops_access -N -L \"15432:$r:5432\" \"tunnel@$b\"\n"
                  f"w=\"$(p db/{d['id']})\" && PGPASSWORD=\"$w\" psql \"host=localhost port=15432 dbname=appdb user={acct['name']} sslmode=require\"```"]
    lines.append("")
    if outcome == "cancelled":
        changes = (d.get("cancel") or {}).get("changes") or []
        lines += [f"*남아 있는 것:* {', '.join(changes) if changes else '없음'}",
                  "👉 *할 일:* " + ("관리자에게 회수 요청(시연에서는 회수하지 않음)" if changes else "다시 필요하면 채널에 새 메시지로 요청")]
    elif success:
        lines += ["*남아 있는 것:* SG 규칙 1, DB 계정 1 · 2시간 뒤 로그인 차단, 계정 5분·SG 15분 주기로 회수(시연에서는 하지 않음)",
                  "👉 *할 일:* 접속이 안 되면 이 스레드에 답글"]
    else:
        lines += ["*남아 있는 것:* 없음(변경 0건이거나 되돌림 대상 없음)",
                  "👉 *할 일:* 채널에 새 메시지로 다시 요청"]
    return "\n".join(lines)


# ---------- 마감 판정(장부 값만 쓴다) ----------
CLARIFY_GRACE = dt.timedelta(minutes=1)  # 추가 질문은 플러그인이 시간 초과 즉시 닫는다. 그게 안 됐을 때만 여기서 닫는다


def expiry(d: Dict[str, Any], click: Dict[str, Any], now: dt.datetime, sc: Dict[str, Any]) -> Optional[str]:
    """닫아야 하면 결과물 첫 줄을, 아니면 None을 돌려준다.
    기다리는 것(asking)이 있으면 그 마감으로, 없으면 15분 동안 진행이 없을 때 닫는다."""
    state, appr = d.get("state"), d.get("approval") or {}
    asking = d.get("asking")
    if not asking and state == "waiting" and appr.get("requested_at"):  # asking 칸이 생기기 전 장부
        asking = {"what": "approval", "since": appr["requested_at"], "limit_min": int(appr.get("deadline_min", 40))}
    if asking:
        dl = waits.deadline(asking)
        if asking.get("what") == "clarify":
            dl += CLARIFY_GRACE
        if asking.get("what") == "approval":
            clicked = ledger.parse(click.get("at")) if click.get("at") else None
            if appr.get("accepted") or (clicked and clicked <= dl):
                return None  # 마감 전에 눌렀으면 툴이 판정할 때까지 기다린다
        return waits.expired_summary(asking) if now > dl else None
    if state in ("accepted", "running"):
        idle = (now - ledger.parse(d["updated_at"])).total_seconds() / 60
        if idle > float(sc.get("asking_expire_min", waits.IDLE_MIN)):
            return waits.expired_summary(None)
    return None


# ---------- 한 바퀴 ----------
def tick(cards_only: bool = False) -> None:
    """cards_only: 승인 카드·▶ 재개만 낸다. 결과물·만료는 ops-exec workflow(ops-state·ops-sweep, 2단계-5)가 맡는다."""
    sc = tools.scenario()
    for d in ledger.all_requests():
        rid = d["id"]
        rep = side("report", rid)
        if rep.get("posted"):
            continue
        closed = d.get("state") == "settled" or bool(rep.get("expired"))
        if not closed:
            appr = d.get("approval") or {}
            if d.get("state") == "waiting" and appr.get("requested_at") and not rep.get("card_ts"):
                rep["card_ts"] = post(d, approval_card(d))
                save_side("report", rid, rep)
            click = side("approvals", rid)
            if click.get("at") and click.get("at") != rep.get("resumed_for"):
                rep["resume_ts"] = post(d, f"▶ {click.get('kst', '')[6:11]} 승인 확인({mention(click.get('by'))}). "
                                           f"<@{agent_id()}> 이어보기 {rid}")
                rep["resumed_for"] = click["at"]
                save_side("report", rid, rep)
            if cards_only:
                continue
            summary = expiry(d, click, ledger.now(), sc)
            if summary:
                rep["expired"] = {"kst": ledger.kst(), "summary": summary}
            if rep.get("expired"):
                save_side("report", rid, rep)
                closed = True
        if closed and not cards_only:
            ts = find_result(d)
            if not ts:
                ts = post(d, result_text(d, rep), metadata={"event_type": "ops_result", "event_payload": {"request_id": rid}})
            rep["posted"] = {"ts": ts, "kst": ledger.kst()}
            save_side("report", rid, rep)
            print(f"{ledger.kst()} 결과물 게시 {rid}")


def cmd_run(a) -> None:
    cards_only = bool(getattr(a, "cards_only", False))
    print(f"fake-report 시작. 장부: {ledger.home()}{' · 승인 카드만(결과물은 ops-exec)' if cards_only else ''} (Ctrl+C로 멈춤)")
    while True:
        try:
            tick(cards_only)
        except (RuntimeError, OSError) as e:
            print(f"{ledger.kst()} 오류: {e}")
        time.sleep(3)


def cmd_approve(a) -> None:
    d = ledger.load(a.request_id)
    if not d:
        raise SystemExit("그런 요청 없음")
    who = next((p for p in people.people() if p.get("key") == a.by), None)
    if not who:
        raise SystemExit(f"신원 대응표에 key={a.by} 없음")
    if d.get("state") != "waiting":
        raise SystemExit(f"승인 대기 상태가 아님(state={d.get('state')})")
    save_side("approvals", a.request_id, {"by": who["slack_id"], "by_key": a.by, "at": ledger.iso(), "kst": ledger.kst()})
    print(f"{a.request_id}: {a.by}가 화면 승인을 누른 것으로 기록. 판정은 툴(서버 쪽)이 한다")


def cmd_status(_a) -> None:
    for d in ledger.all_requests():
        rep = side("report", d["id"])
        out = (d.get("settled") or {}).get("outcome") or ("expired" if rep.get("expired") else "-")
        who = (people.find(d.get("requester", "")) or {}).get("key", "?")
        print(f"{d['id']}  {d.get('kind', '-'):8s} {d.get('state', '-'):9s} 결과 {out:9s} 요청자 {who}  "
              f"생성 {d.get('created_kst', '')}  게시 {'예' if rep.get('posted') else '아니오'}")


def main() -> None:
    ap = argparse.ArgumentParser(description="가짜 ops-report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--cards-only", action="store_true", help="승인 카드·재개만. 결과물·만료는 ops-exec workflow(2단계-5)")
    r.set_defaults(fn=cmd_run)
    p = sub.add_parser("approve")
    p.add_argument("request_id")
    p.add_argument("--by", required=True, help="신원 대응표의 key(a, b 등)")
    p.set_defaults(fn=cmd_approve)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
