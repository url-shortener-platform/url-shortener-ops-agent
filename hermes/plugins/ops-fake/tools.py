"""첫 시연용 가짜 툴 7개(12-03 취소 툴 추가). 실제 AWS·GitHub를 부르지 않고 가짜 장부(ledger)와 시간으로 진행을 흉내 낸다.

모든 툴은 결과를 JSON 문자열로 돌려준다. IP는 결과에 넣지 않는다.
요청 번호(request_id)는 채널+스레드로 서버가 계산하고, LLM이 넘긴 값이 다르면 거절한다.
권한 검사(결정 4: 자동 실행 권한, 결정 2: 요청자 본인 승인)는 여기서 한다.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from typing import Any, Dict, Optional, Tuple

from . import context, exectools, guard, ledger, people, slackread, waits

PR_CHECKS_PASS_S = 15     # PR을 연 뒤 검사가 통과하기까지
PR_MERGED_S = 20          # 자동 병합까지
PLAN_S = 10               # 병합 뒤 plan까지
APPLY_S = 10              # 승인 뒤 apply 완료까지
AUTO_ACTIONS = {"register-access-ip"}  # 결정 4의 자동 실행 4종 중 가짜 경로에 남은 것(api 재시작은 3단계-4부터 실제 경로 exectools)
ALIAS = "home-mac"
# 옛 시연용 가짜 prod DB 접근 경로(IP 등록·tfvars PR·승인·계정이 모두 가짜). 실제 경로(accesstools, 6단계-2c-3)가 생겨
# 실제 Hermes에서는 막는다: 모델이 옛 툴을 부르면 "발급 완료" 같은 거짓 결과가 나갈 수 있어서. 단위 시험·시연만 켠다
FAKE_ACCESS_ENV = "OPS_FAKE_ACCESS"


def fake_access_retired() -> Optional[str]:
    if os.environ.get(FAKE_ACCESS_ENV) == "1":
        return None
    return _err("retired", "옛 시연용 가짜 접근 경로는 쓰지 않는다. prod DB 접근은 ops_access_request로 요청한다(실제 경로). 변경 0건")


# ---------- 공통 ----------
def _ok(**kw: Any) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False)


def _err(code: str, message: str, **kw: Any) -> str:
    return json.dumps({"ok": False, "error": code, "message": message, **kw}, ensure_ascii=False)


def scenario() -> Dict[str, Any]:
    p = ledger.home() / "scenario.json"
    base = {"infra": "on", "allow_test_net": True, "approval_deadline_min": 40}
    try:
        base.update(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return base


def _counter(name: str, fn):
    d = ledger.home()
    d.mkdir(parents=True, exist_ok=True)
    path, lock = d / "counters.json", d / "counters.lock"
    with open(lock, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            value, data[name] = fn(data.get(name))
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return value
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _rid(args: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, str], Optional[str]]:
    ctx = context.get()
    if not ctx.get("chat") or not ctx.get("thread"):
        return None, ctx, _err("no_thread", "Slack 스레드 밖에서는 쓸 수 없음")
    rid = ledger.request_id(ctx["chat"], ctx["thread"])
    given = (args or {}).get("request_id")
    if given and given != rid:
        return None, ctx, _err("request_id_mismatch", f"요청 번호가 서버 계산값과 다름(서버 값 {rid})", request_id=rid)
    return rid, ctx, None


def _step(d: Dict[str, Any], tool: str, goal: str, outcome: str) -> None:
    d.setdefault("steps", []).append({"kst": ledger.kst(), "tool": tool, "goal": goal, "outcome": outcome})


def _open(rid: str, ctx: Dict[str, str], kind: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """스레드의 요청을 연다. 요청자는 첫 턴의 보낸 사람이고, 뒤 턴(▶ 재개 등)은 장부의 요청자를 쓴다."""
    data = ledger.load(rid)
    if data:
        # 툴보다 추가 질문(clarify)이 먼저면 hooks가 값 변경 종류로 미리 연다. 그 뒤 처음 부른 툴의 종류로 바로잡는다(3단계-5 시험에서 발견)
        if (kind != data.get("kind") and data.get("state") != "settled"
                and all(s.get("tool") == "clarify" for s in data.get("steps") or [])):
            data = ledger.update(rid, lambda d: d.__setitem__("kind", kind)) or ledger.load(rid)
        return data, None
    actor = ctx.get("actor") or ""
    p = people.find(actor)
    if not actor or not p:
        return None, _err("unknown_requester", "요청자를 신원 대응표에서 찾지 못함. 쓰기 거절")
    roles = p.get("roles") or []
    if "requester" not in roles and "alert" not in roles:
        return None, _err("not_a_requester", "요청 권한이 없는 발신자. 쓰기 거절")
    return ledger.create(rid, kind=kind, requester=actor, requester_name=p.get("name", ""),
                         chat_id=ctx["chat"], thread_ts=ctx["thread"]), None


def side(kind: str, rid: str) -> Optional[Dict[str, Any]]:
    """다른 쓰기 주체의 파일을 읽기만 한다. approvals/: 가짜 승인 명령, report/: 가짜 ops-report.
    Docker 공유 폴더에서는 파일 잠금이 호스트와 컨테이너 사이에 걸린다는 보장이 없어, 파일마다 쓰는 쪽을 하나로 둔다."""
    try:
        return json.loads((ledger.home() / kind / f"{rid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _closed(d: Dict[str, Any]) -> bool:
    """끝난 요청: 장부 settled, 가짜 ops-report의 만료(2단계-5 전), ops-exec 마감 처리(요청 상태 Issue의 expired)."""
    if d.get("state") == "settled" or bool((side("report", d.get("id", "")) or {}).get("expired")):
        return True
    from . import statesync  # 순환 import를 피한다
    return statesync.closed_remotely(d)


def _since(iso_text: Optional[str]) -> float:
    t = ledger.parse(iso_text)
    return (ledger.now() - t).total_seconds() if t else -1.0


# ---------- 1. ops_aws_get_service ----------
def aws_get_service(args: Dict[str, Any], **_kw: Any) -> str:
    target, kind, goal = args.get("target"), args.get("kind", "query"), args.get("goal", "")
    sc = scenario()
    infra_on = sc.get("infra", "on") == "on"
    rid, ctx, err = _rid(args)
    data = None
    if kind == "change" or target in ("prod-bastion-sg", "rds"):
        # 접근 규칙·RDS 조회도 가짜 시나리오 값이라, 실제 접근이 열려 있는 동안 "규칙 없음"으로 답할 수 있다(검토 L4)
        retired = fake_access_retired()
        if retired:
            return retired
    if kind == "change":
        if err:
            return err
        data, err = _open(rid, ctx, "access")
        if err:
            return err
        if _closed(data):
            return _err("settled", "이미 끝난 요청", outcome=(data.get("settled") or {}).get("outcome"))
        if target == "infra" and not infra_on:
            def off(d):
                _step(d, "ops_aws_get_service", goal, "인프라 꺼짐")
                ledger.settle(d, "failed", "❌ 실패: prod RDS 임시 접근 — 인프라가 꺼져 있음")
            ledger.update(rid, off)
            return _ok(request_id=rid, target="infra", status="off", checked_kst=ledger.kst(),
                       note="인프라가 꺼져 있어 변경 0건으로 끝냈다. 결과물은 ops-report가 게시한다.")
        def look(d):
            _step(d, "ops_aws_get_service", goal, f"{target} 확인")
            # 요청을 연 첫 확인이면 이제 IP 답글을 기다린다. 마감 시각은 툴이 정해 모델이 그대로 쓰게 한다.
            if target == "infra" and not (d.get("ip") or {}).get("registered") and not (d.get("approval") or {}).get("requested_at"):
                return waits.start(d, "ip_reply", int(sc.get("asking_expire_min", waits.IDLE_MIN)))
            return None
        asking = ledger.update(rid, look)
        if asking:
            return _ok(request_id=rid, target="infra", status="running", checked_kst=ledger.kst(), source="가짜 시나리오",
                       reply_by_kst=waits.deadline_kst(asking), reply_limit_min=asking["limit_min"],
                       note="다음은 IP 답글 안내. 안내에 reply_by_kst(마감 시각)와 reply_limit_min을 그대로 쓸 것")
    elif rid:
        data = ledger.load(rid)
    if target == "infra":
        return _ok(request_id=rid if kind == "change" else None, target="infra",
                   status="running" if infra_on else "off", checked_kst=ledger.kst(), source="가짜 시나리오")
    if target == "prod-bastion-sg":
        applied = bool(data and data.get("sg_applied"))
        return _ok(target=target, rule_present=applied, rule=f"{ALIAS}/32 tcp 22" if applied else None,
                   checked_kst=ledger.kst(), source="가짜 시나리오")
    if target == "rds":
        return _ok(target="rds", status="available", checked_kst=ledger.kst(), source="가짜 시나리오")
    return _err("bad_target", "알 수 없는 대상")


# ---------- 2. ops_run_ansible_playbook ----------
def run_playbook(args: Dict[str, Any], **_kw: Any) -> str:
    pb, goal = args.get("playbook"), args.get("goal", "")
    rid, ctx, err = _rid(args)
    if err:
        return err
    if exectools.is_real(pb, args):  # 정해진 실행 경로(ops-exec ops-run.yml, 3단계-3~)
        return exectools.request(rid, ctx, pb, goal, _open, args)
    retired = fake_access_retired()
    if retired:
        return retired
    data = ledger.load(rid)
    if not data:
        return _err("no_request", "이 스레드에 열린 요청이 없음. 먼저 ops_aws_get_service(kind=change)로 요청을 열 것")
    if _closed(data):
        return _err("settled", "이미 끝난 요청", outcome=(data.get("settled") or {}).get("outcome"))
    requester = data["requester"]

    if pb in AUTO_ACTIONS and not people.has_role(requester, "auto_exec"):
        names = ", ".join(people.label(p) for p in people.holders("auto_exec") if p.get("kind") == "human") or "없음"
        msg = f"🚫 이 조치는 자동 실행 권한이 있는 사람만 요청할 수 있습니다(권한 보유: {names}). 실행 0건."

        def deny(d):
            _step(d, "ops_run_ansible_playbook", goal, f"{pb} 거절: 자동 실행 권한 없음")
            d["reject"] = {"reason": "no_auto_exec_permission", "holders": names}
            ledger.settle(d, "rejected", f"🚫 거절: {pb} — 자동 실행 권한 없음")
        ledger.update(rid, deny)
        return _err("no_auto_exec_permission", msg)

    if pb == "register-access-ip":
        if (data.get("ip") or {}).get("registered"):
            return _ok(request_id=rid, run=data["ip"]["run"], alias=data["ip"]["alias"], status="registered",
                       note="이미 등록됨(같은 요청은 다시 실행하지 않는다)")
        ip, why = slackread.requester_ipv4(data["chat_id"], data["thread_ts"], requester,
                                            allow_test_net=bool(scenario().get("allow_test_net")))
        if not ip:
            limit = int(scenario().get("asking_expire_min", waits.IDLE_MIN))
            asking = ledger.update(rid, lambda d: waits.start(d, "ip_reply", limit))
            return _err("no_ip", why + ". 요청자에게 이 스레드에 공인 IPv4를 답글로 보내 달라고 할 것. "
                        "안내에 reply_by_kst(마감 시각)와 reply_limit_min을 그대로 쓸 것",
                        reply_by_kst=waits.deadline_kst(asking), reply_limit_min=limit)
        ssm = ledger.home() / "ssm"
        ssm.mkdir(parents=True, exist_ok=True)
        f = ssm / f"{rid}.access-ip"
        fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(ip)
        run = "run-" + str(_counter("run", lambda v: ((v or 4100) + 1, (v or 4100) + 1)))
        alias = args.get("alias") or ALIAS

        def reg(d):
            d["ip"] = {"registered": True, "alias": alias, "run": run, "kst": ledger.kst(), "source": why}
            d["state"] = "running"
            waits.clear(d, "ip_reply")
            _step(d, "ops_run_ansible_playbook", goal, "접속 IP 등록(별칭만 기록)")
        ledger.update(rid, reg)
        return _ok(request_id=rid, run=run, alias=alias, status="registered",
                   note="등록됨, 아직 접속 안 됨. IP는 툴 밖(SSM 대역)에만 있다.")

    if pb == "rds-temp-user":
        appr = data.get("approval") or {}
        if not appr.get("accepted"):
            ledger.update(rid, lambda d: _step(d, "ops_run_ansible_playbook", goal, "거절: 승인 기록 없음"))
            return _err("no_approval", "승인 기록이 없음. 실행 0건")
        if not data.get("sg_applied"):
            return _err("sg_not_applied", "보안 그룹 규칙이 아직 반영되지 않음. 실행 0건")
        choice = args.get("account_choice") or "new-drop"
        name = "temp_ro_" + ledger.now().astimezone(ledger.KST).strftime("%Y%m%d")

        def make(d):
            d["account"] = {"name": name, "choice": choice, "kst": ledger.kst()}
            _step(d, "ops_run_ansible_playbook", goal, "읽기 전용 임시 계정 발급")
            ledger.settle(d, "success", "✅ 네트워크 허용과 읽기 전용 임시 계정 발급 완료 — 확인해 주세요.")
        ledger.update(rid, make)
        return _ok(request_id=rid, account=name, password="SSM에만 있음(가짜)", status="created")

    return _err("bad_playbook", "알 수 없는 playbook")


def exec_run_status(args: Dict[str, Any], **_kw: Any) -> str:
    rid, _ctx, err = _rid(args)
    if err:
        return err
    return exectools.status(rid, args.get("goal", ""))


# ---------- 3. ops_github_open_tfvars_pr ----------
def open_tfvars_pr(args: Dict[str, Any], **_kw: Any) -> str:
    retired = fake_access_retired()
    if retired:
        return retired
    rid, ctx, err = _rid(args)
    if err:
        return err
    data = ledger.load(rid)
    if not data:
        return _err("no_request", "이 스레드에 열린 요청이 없음")
    if _closed(data):
        return _err("settled", "이미 끝난 요청")
    if not (data.get("ip") or {}).get("registered"):
        return _err("ip_not_registered", "접속 IP 등록이 먼저다")
    if data.get("pr"):
        return _ok(request_id=rid, pr=data["pr"]["number"], status="already_open")
    n = _counter("pr", lambda v: ((v or 170) + 1, (v or 170) + 1))

    def op(d):
        d["pr"] = {"number": n, "opened_at": ledger.iso(), "file": args.get("file"), "key": args.get("key"),
                   "value": args.get("value"), "author": "hermes-pr[bot]"}
        _step(d, "ops_github_open_tfvars_pr", args.get("goal", ""), f"PR #{n} 열림")
    ledger.update(rid, op)
    return _ok(request_id=rid, pr=n, status="checks_pending",
               note="담당자 없는 파일 + AI App이 연 PR이라 검사 통과 뒤 자동 병합된다(가짜)")


# ---------- 4. ops_github_get_pr_status ----------
def get_pr_status(args: Dict[str, Any], **_kw: Any) -> str:
    retired = fake_access_retired()
    if retired:
        return retired
    rid, ctx, err = _rid(args)
    if err:
        return err
    data = ledger.load(rid)
    pr = (data or {}).get("pr")
    if not pr or int(args.get("pr", -1)) != pr["number"]:
        return _err("no_pr", "이 요청의 PR이 아님")
    age = _since(pr["opened_at"])
    checks = "success" if age >= PR_CHECKS_PASS_S else "pending"
    merged = age >= PR_MERGED_S
    if merged and not pr.get("merged"):
        ledger.update(rid, lambda d: (d["pr"].update(merged=True, merged_kst=ledger.kst(), merged_at=ledger.iso()),
                                      _step(d, "ops_github_get_pr_status", args.get("goal", ""), f"PR #{pr['number']} 병합")))
    return _ok(pr=pr["number"], checks=checks, merged=merged)


# ---------- 5. ops_github_get_workflow_run ----------
def get_workflow_run(args: Dict[str, Any], **_kw: Any) -> str:
    retired = fake_access_retired()
    if retired:
        return retired
    rid, ctx, err = _rid(args)
    if err:
        return err
    data = ledger.load(rid)
    if not data or not (data.get("pr") or {}).get("merged"):
        return _ok(status="not_started", note="PR 병합 전")
    if _closed(data):
        return _ok(status="finished", outcome=(data.get("settled") or {}).get("outcome"))
    if _since(data["pr"]["merged_at"]) < PLAN_S:
        return _ok(status="plan_running", run="plan(가짜)")
    appr = dict(data.get("approval") or {})
    if not appr.get("requested_at"):
        deadline = int(scenario().get("approval_deadline_min", 40))

        def ask(d):
            d["approval"] = {"requested_at": ledger.iso(), "requested_kst": ledger.kst(), "deadline_min": deadline}
            d["state"] = "waiting"
            _step(d, "ops_github_get_workflow_run", args.get("goal", ""), "승인 클릭 대기")
            return waits.start(d, "approval", deadline, since=d["approval"]["requested_at"])
        asking = ledger.update(rid, ask)
        return _ok(status="waiting_approval", deadline_kst=waits.deadline_kst(asking), deadline_min=deadline,
                   note="승인 카드는 ops-report가 게시한다. ⏸ 안내에 deadline_kst(마감 시각)를 그대로 쓸 것")
    click = side("approvals", rid)
    if click and click.get("at") and click.get("at") != appr.get("seen_at") and not appr.get("accepted"):
        by = click.get("by", "")
        approvers = [p for p in people.holders("approver") if p.get("kind") == "human"]
        if by not in [p.get("slack_id") for p in approvers]:
            verdict, note = "not_an_approver", "승인자 목록에 없는 사람의 승인이라 받지 않음. 실행 0건"
        elif len(approvers) >= 2 and by == data["requester"]:
            # 결정 2: 승인자가 2명 이상 등록돼 있으면 요청자 본인 승인은 받지 않는다(서버가 비교).
            verdict, note = "self_approval_refused", "승인자가 2명 이상이라 요청자 본인 승인은 받지 않음. 실행 0건, 다른 승인자가 눌러야 함"
        else:
            verdict, note = "accepted", ""

        def judge(d):
            d["approval"]["seen_at"] = click["at"]
            if verdict == "accepted":
                d["approval"].update(accepted=True, by=by, accepted_kst=ledger.kst(), accepted_at=ledger.iso())
                d["state"] = "running"
                waits.clear(d, "approval")
                _step(d, "ops_github_get_workflow_run", args.get("goal", ""), "승인 확인")
            else:
                d["approval"].setdefault("refused", []).append({"by": by, "kst": ledger.kst(), "why": verdict})
                _step(d, "ops_github_get_workflow_run", args.get("goal", ""), f"승인 거절: {verdict}")
        ledger.update(rid, judge)
        if verdict != "accepted":
            return _ok(status=verdict, note=note)
        data = ledger.load(rid)
        appr = data["approval"]
    if not appr.get("accepted"):
        asking = {"what": "approval", "since": appr["requested_at"], "limit_min": int(appr.get("deadline_min", 40))}
        return _ok(status="waiting_approval", requested_kst=appr.get("requested_kst"),
                   deadline_kst=waits.deadline_kst(asking), deadline_min=asking["limit_min"])
    if _since(appr.get("accepted_at")) < APPLY_S:
        return _ok(status="applying", run="apply(가짜)")
    if not data.get("sg_applied"):
        ledger.update(rid, lambda d: (d.update(sg_applied=True),
                                      _step(d, "ops_github_get_workflow_run", args.get("goal", ""), "apply 완료")))
    return _ok(status="success", run="apply(가짜)")


# ---------- 6. ops_wait ----------
def wait(args: Dict[str, Any], **_kw: Any) -> str:
    rid, ctx, err = _rid(args)
    data = ledger.load(rid) if rid else None
    limit = 30 if data and data.get("state") == "waiting" else 15
    try:
        seconds = max(1, min(int(args.get("seconds", 5)), limit))
    except (TypeError, ValueError):
        seconds = 5
    def snap():
        if not rid:
            return None
        cur = ledger.load(rid)
        return ((cur or {}).get("version"), json.dumps(side("approvals", rid)), json.dumps(side("report", rid)))
    s0 = snap()
    end, changed = time.time() + seconds, False
    while time.time() < end:
        time.sleep(min(1.0, max(0.0, end - time.time())))
        if rid and snap() != s0:
            data, changed = ledger.load(rid), True
            break
    return _ok(now_kst=ledger.kst(), state=(data or {}).get("state"), changed=changed, max_seconds=limit)


# ---------- 스키마 ----------
def _changes(d: Dict[str, Any]) -> list:
    """이 요청에서 이미 일어난 변경(가짜 장부 기준). 취소 결과물에 그대로 적는다."""
    out = []
    if (d.get("ip") or {}).get("registered"):
        out.append("접속 IP 등록 1건(SSM 값)")
    ch = d.get("change") or {}
    if ch.get("pr") and (ch.get("last") or {}).get("merged"):
        out.append(f"값 PR #{ch['pr']} 병합됨(되돌리려면 새 요청으로 되돌리기 PR)")
    pr = d.get("pr") or {}
    if pr.get("merged"):
        out.append(f"PR #{pr['number']} 병합(설정 값 변경)")
    if d.get("sg_applied"):
        out.append("SG 규칙 1건")
    if d.get("account"):
        out.append("DB 계정 1건")
    if d.get("kind") == "restart" and (d.get("run") or {}).get("id"):
        out.append("api 재시작 1회(되돌릴 수 없음)")
    return out


def cancel_request(args: Dict[str, Any], **_kw: Any) -> str:
    """요청자(또는 관리자)가 멈추라고 하면 이 스레드의 요청을 바로 닫는다. 이미 바뀐 것을 결과물에 남긴다(12-03 시연 발견 ②)."""
    rid, ctx, err = _rid(args)
    if err:
        return err
    data = ledger.load(rid)
    if not data:
        return _err("no_request", "이 스레드에 열린 요청이 없다. 취소할 것이 없음")
    if _closed(data):
        return _err("settled", "이미 끝난 요청", outcome=(data.get("settled") or {}).get("outcome"))
    actor = ctx.get("actor", "")
    if actor != data.get("requester") and not people.has_role(actor, "admin"):
        return _err("not_requester", "요청자 본인이나 관리자만 취소할 수 있다")

    dispatched = _dispatched_err(data)
    if dispatched:
        return dispatched

    closed_pr = None
    if data.get("change"):  # 값 변경 PR 요청(2단계-4): 이 요청이 연 PR이 열려 있으면 닫는다
        from . import changetools
        closed_pr = changetools.close_for_cancel(data)

    def fn(d):
        # 잠금 안에서 다시 본다: 읽은 뒤 다른 턴이 실행·접근을 접수했거나 닫았으면 취소로 닫지 않는다(6-2c-3 재검토)
        if d.get("state") == "settled" or _dispatched_err(d):
            return None
        changes = _changes(d)
        if closed_pr:
            changes.append(f"PR #{closed_pr} 닫음(병합 안 됨)")
        d["cancel"] = {"by": actor, "kst": ledger.kst(), "changes": changes}
        waits.clear(d)
        _step(d, "ops_cancel_request", args.get("goal", ""), "취소")
        tail = f"이미 바뀐 것 {len(changes)}건" + (f"({', '.join(changes)})" if changes else "")
        ledger.settle(d, "cancelled", f"🛑 취소됨 — 요청자가 멈추라고 해서 닫았습니다. {tail}.")
        return changes
    changes = ledger.update(rid, fn)
    if changes is None:
        cur = ledger.load(rid) or {}
        return _dispatched_err(cur) or _err("settled", "이미 끝난 요청", outcome=(cur.get("settled") or {}).get("outcome"))
    return _ok(request_id=rid, status="cancelled", changed=len(changes), changes=changes,
               note="결과물은 ops-report가 게시한다. summary 한 줄과 🏁 로그 끝만 쓸 것",
               summary=ledger.load(rid)["settled"]["summary"])


def _dispatched_err(data: Dict[str, Any]) -> Optional[str]:
    """ops-exec에 이미 보낸 요청이면 취소 거절 오류. 에이전트는 접수된 run을 멈출 수 없다."""
    if data.get("volume") and not data.get("exec"):  # 증설 PR(6단계-3h): 아직 실행된 것이 없다. 멈추는 방법은 PR을 닫는 것이다
        pr = (data.get("change") or {}).get("pr")
        return _err("close_pr_instead", f"Loki 볼륨 증설은 PR #{pr}을 병합하지 않으면 일어나지 않는다. 멈추려면 사람이 GitHub에서 그 PR을 닫는다"
                                        "(닫으면 이 요청도 닫힌다)", pr=pr)
    if data.get("exec_request"):  # 정해진 실행을 이미 보냈다(3단계-6 시험에서 발견: 취소로 닫았는데 run이 실행됨)
        run = (data.get("exec") or {}).get("run")
        return _err("exec_dispatched",
                    f"정해진 실행이 이미 접수됨{f'(run {run})' if run else ''}. 에이전트는 실행을 멈출 수 없고, 이 요청을 취소로 닫지 않는다. "
                    "멈추려면 관리자가 ops-exec Actions 화면에서 아직 기다리는 그 run을 취소해야 한다(정지 표시 OPS_EXEC_STOP은 이미 기다리는 run에는 닿지 않는다). "
                    "결과는 끝나면 이 스레드에 올라온다", run=run)
    if data.get("access_request"):  # 접근 요청을 ops-exec에 보냈다(6단계-2c-3). 승인 대기 run은 에이전트가 멈출 수 없다
        run = (data.get("access") or {}).get("run")
        return _err("access_dispatched",
                    f"접근 요청이 이미 ops-exec에 접수됨{f'(run {run})' if run else ''}. 에이전트는 멈출 수 없고, 이 요청을 취소로 닫지 않는다. "
                    "승인 전이면 승인자가 승인 카드의 GitHub 화면에서 거절(Reject)하면 부여 0회로 끝나고, 30분 안에 승인이 없어도 부여 0회로 끝난다. "
                    "이미 열렸으면 승인한 시간이 지나면 자동으로 닫힌다. 결과는 이 스레드에 올라온다", run=run)
    return None


def _schema(name: str, description: str, props: Dict[str, Any], required=("goal",)) -> Dict[str, Any]:
    props = dict(props)
    props["goal"] = {"type": "string", "description": "진행 로그에 보일 짧은 단계명. 예: \"2/7 IP 등록\". IP·비밀값 금지"}
    props["request_id"] = {"type": "string", "description": "선택. 서버가 채널과 스레드로 다시 계산해 대조한다"}
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": list(required),
                           "additionalProperties": False}}


TOOLS = [
    ("ops_aws_get_service", _schema(
        "ops_aws_get_service",
        "실제 리소스와 가동 상태를 조회한다(가짜). 변경 요청의 첫 단계면 kind=change로 불러 요청을 연다.",
        {"target": {"type": "string", "enum": ["infra", "prod-bastion-sg", "rds"]},
         "kind": {"type": "string", "enum": ["query", "change"], "description": "단순 조회는 query, 변경 요청의 확인 단계는 change"}},
        required=("target", "goal")), aws_get_service, "⚙️"),
    ("ops_run_ansible_playbook", _schema(
        "ops_run_ansible_playbook",
        "정해진 playbook 실행을 요청한다. noop·rolling-restart·monitoring-agents·security-patch·ip-block·rds-temp-user(env=dev)는 실제 실행 경로(ops-exec ops-run)로, 나머지는 아직 가짜로 돈다. "
        "IP 인자는 없다. 접속 IP와 막을 IP는 서버가 요청자 원문에서 직접 읽는다.",
        {"playbook": {"type": "string", "enum": ["register-access-ip", "rds-temp-user", "rolling-restart",
                                                  "monitoring-agents", "security-patch", "ip-block", "noop"]},
         "target": {"type": "string", "enum": list(exectools.AGENT_TARGETS),
                    "description": "monitoring-agents만: bastion = dev-bastion node_exporter, alloy = Alloy(로그 수집)"},
         "host": {"type": "string", "enum": list(exectools.PATCH_HOSTS), "description": "security-patch만"},
         "minutes": {"type": "integer", "enum": list(exectools.BLOCK_MINUTES),
                     "description": "ip-block만: 막을 시간(분). 요청자 원문의 값만"},
         "alias": {"type": "string", "enum": [ALIAS]},
         "env": {"type": "string", "enum": ["dev", "prod"],
                 "description": "rds-temp-user만: dev = ops-lab DB 실제 임시 계정(3단계-5), prod 또는 생략 = prod RDS 접근 흐름(가짜)"},
         "ttl_min": {"type": "integer", "enum": list(exectools.TTL_CHOICES),
                     "description": "rds-temp-user env=dev만: 사용 시간(분). 요청자 원문의 값만"},
         "account_choice": {"type": "string", "enum": ["new-drop", "new-keep", "existing"],
                            "description": "new-drop: 새 계정·만료 후 삭제(권장), new-keep: 새 계정·만료 후 로그인만 차단, existing: 기존 유효 계정"}},
        required=("playbook", "goal")), run_playbook, "⚙️"),
    ("ops_exec_run_status", _schema(
        "ops_exec_run_status",
        "이 스레드의 정해진 실행(ops-run) 결과를 읽는다. 끝났으면 요청을 닫는다. ops-report 이어보기를 받았거나 요청자가 상태를 물을 때 한 번만 부른다.",
        {}), exec_run_status, "⚙️"),
    ("ops_github_open_tfvars_pr", _schema(
        "ops_github_open_tfvars_pr",
        "AI 수정 허용 설정 파일의 값 PR을 연다(가짜). 값은 별칭만 쓴다.",
        {"file": {"type": "string", "enum": ["terraform/access/surface.auto.tfvars.json"]},
         "key": {"type": "string", "enum": ["access_rules"]},
         "value": {"type": "string", "enum": [ALIAS]}},
        required=("file", "key", "value", "goal")), open_tfvars_pr, "⚙️"),
    ("ops_github_get_pr_status", _schema(
        "ops_github_get_pr_status", "PR 검사와 병합 상태를 조회한다(가짜).",
        {"pr": {"type": "integer"}}, required=("pr", "goal")), get_pr_status, "⚙️"),
    ("ops_github_get_workflow_run", _schema(
        "ops_github_get_workflow_run", "병합 뒤 plan·승인 대기·apply 상태를 조회한다(가짜).",
        {}), get_workflow_run, "⚙️"),
    ("ops_wait", _schema(
        "ops_wait", "기다린 뒤 현재 KST 시각과 요청 상태를 돌려준다. 최대 15초, 승인 대기 중에는 30초. 상태가 바뀌면 바로 돌아온다.",
        {"seconds": {"type": "integer", "minimum": 1, "maximum": 30}}), wait, "⚙️"),
    ("ops_cancel_request", _schema(
        "ops_cancel_request",
        "이 스레드의 진행 중 요청을 취소하고 바로 닫는다. 요청자 본인이나 관리자가 중단·취소를 말했을 때만 부른다.",
        {}), cancel_request, "🛑"),
]
