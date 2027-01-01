"""정해진 실행(3단계-3, 설계 P3). 카탈로그 playbook을 ops-exec의 `ops-run.yml`로 실행한다.

흐름
1. `ops_run_ansible_playbook(playbook=<실제 경로 playbook>)`: 장부에 실행 요청(exec_request)을 적고, 그 버전의 장부 사본을
   요청 상태 Issue로 보낸 뒤(statesync.send) hermes-exec App으로 `ops-run.yml`을 부른다. 입력은 요청 번호·장부 버전뿐이다.
2. ops-run이 끝나면 ops-report가 같은 스레드에서 "▶ 정해진 실행 끝남(…) … 이어보기 op-…"로 에이전트를 부른다.
3. `ops_exec_run_status`: 요청 상태 Issue에 github-actions가 남긴 댓글(이번 run 번호가 있는 것만)을 읽어 결과를 정하고,
   끝났으면 장부를 마감한다. 결과물은 ops-state가 장부 사본으로 게시한다.

이 모듈은 아무것도 직접 실행하지 않는다. hermes-exec 권한은 actions 쓰기·issues 읽기뿐이다.
무엇을 실행할지는 ops-exec의 카탈로그가 정하고, 요청자·역할·정지 표시·중복·상한은 ops-run이 다시 검사한다.
아래 PLAYBOOKS는 Slack에서 미리 거절하기 위한 사본이다(ops-run이 정본).
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from . import clusters, context, ghapp, ledger, people, statesync, waits

WORKFLOW = "ops-run.yml"
# 화면 승인 대기(4단계-1). ops-run gate job은 30분 기다린 뒤 exec-gate를 취소하고 거절을 알린다.
# 그동안 요청이 "15분 진행 없음"으로 닫히지 않게 장부에 승인 대기를 적는다(12-10 ③ 시험에서 16:59에 먼저 닫힘).
# 마감은 gate 30분 + 승인 뒤 실행·알림 여유 10분
APPROVAL_WAIT_MIN = 40
# 자동 사슬은 ops-run이 제안 모드(스위치·오판 2회)로 바꿀 수 있어 Hermes는 미리 모른다. 늘 승인 대기로 적어
# 유휴 정리가 먼저 닫지 않게 한다: 승인 30분 + 조치 + 복구 검증(최대 10분). 12-15 15:23 실물에서 제안 모드 요청을 15분 만에 닫은 것을 고침
# prod는 job 제한 시간의 합(접수 5 + 승인 40 + 시작 전 확인 10 + 조치 15 + 검증 10 + 정리 5 = 85분)보다 길고, ops-sweep이
# 실행 중인 요청의 마감을 미루는 시간(opsstate INFLIGHT_MIN 90분)과 같다(6단계-3g).
# 먼저 닫히면 실패 결과를 읽어도 비상 호출이 나가지 않으므로 넉넉한 쪽으로 둔다
AUTO_WAIT_MIN = {clusters.LAB.id: 50, clusters.EKS.id: 90}
BOT = "github-actions[bot]"
# 실제 경로로 실행하는 playbook(ops-exec playbooks/catalog.json에서 켠 것). 나머지는 아직 가짜 경로다.
PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    # followup: DNS 값 PR의 후속 작업(C1·C2, 6단계-1)으로 쓸 수 있는 것. 지금은 시험용 noop만
    "noop": {"roles": ["admin"], "title": "실행 경로 시험(noop)", "args": {}, "followup": True},
    # 결정 4 자동 실행(A1, 3단계-4). 같은 대상 60분 2회 상한은 ops-run이 실행 장부로 센다(정본 하나)
    # clusters: 실행 경로가 있는 클러스터(칸이 없으면 lab만). prod는 자동 사슬만 쓴다(아래 request가 사람 요청을 거절, 6단계-3g)
    "rolling-restart": {"roles": ["auto_exec"], "title": "api 재시작", "args": {"target": "api"}, "clusters": ["ops-lab", "urlshortener"]},
    # A3(3단계-5). dev(ops-lab) DB만. 자동 4종 밖이라 approver·admin만(결정 3). 인자는 툴 입력에서 허용 값만 받는다(build_args)
    # screen: 화면 승인(4단계-1 결정 4). ops-run이 Slack 원문으로 승인 카드를 올리고 GitHub 환경 승인 뒤에만 실행한다
    "rds-temp-user": {"roles": ["approver", "admin"], "title": "dev DB 읽기 전용 임시 계정", "args": None, "screen": True},
    # A4(3단계-6). 에이전트 재배포는 결정 4 자동 4종("K8s 에이전트 재배포"), OS 패치는 자동 4종 밖(결정 3)
    "monitoring-agents": {"roles": ["auto_exec"], "title": "모니터링 에이전트 재배포", "args": None},
    "security-patch": {"roles": ["approver", "admin"], "title": "dev-bastion 보안 패치", "args": None, "screen": True},
    # T3(7단계 결정 2·3·10). prod에서 사람 요청을 받는 유일한 조치(human_prod). IP는 인자로 받지 않고 요청자 글 번호(ip_ts)만 적는다:
    # 값은 ops-run이 Slack 원문에서 읽는다. 화면 승인이 필요한지(스위치·24시간 합계 60분)도 ops-run이 정한다
    "ip-block": {"roles": ["approver", "admin"], "title": "IP 차단", "args": None, "clusters": ["ops-lab", "urlshortener"], "human_prod": True},
}
BLOCK = "ip-block"
BLOCK_MINUTES = (10, 30, 60)
# 값 PR이 병합된 뒤 ops-exec만 부르는 읽기 확인(6단계-3h). Hermes가 실행을 요청할 수 없으므로 PLAYBOOKS에 넣지 않는다
GROW = "disk-grow"
FOLLOW_TITLES: Dict[str, str] = {"disk-grow": "Loki 볼륨 증설 확인"}
AGENT_TARGETS = ("bastion", "alloy")
PATCH_HOSTS = ("dev-bastion",)
TTL_CHOICES = (10, 30, 60, 120, 240)
ON_EXPIRE = {"new-drop": "drop", "new-keep": "nologin"}


def _ok(**kw: Any) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False)


def _err(code: str, message: str, **kw: Any) -> str:
    return json.dumps({"ok": False, "error": code, "message": message, **kw}, ensure_ascii=False)


def _step(d: Dict[str, Any], tool: str, goal: str, outcome: str) -> None:
    d.setdefault("steps", []).append({"kst": ledger.kst(), "tool": tool, "goal": goal, "outcome": outcome})


def is_real(playbook: Optional[str], args: Optional[Dict[str, Any]] = None) -> bool:
    """실제 경로로 갈 요청인가. rds-temp-user는 env=dev일 때만(prod RDS 흐름은 6단계까지 가짜)."""
    if playbook == "rds-temp-user":
        return (args or {}).get("env") == "dev"
    return playbook in PLAYBOOKS


def build_args(playbook: str, tool_args: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """ops-run에 보낼 인자. 허용 값 밖이면 (None, 오류 JSON)."""
    entry = PLAYBOOKS[playbook]
    if entry["args"] is not None:
        return dict(entry["args"]), None
    if playbook == "monitoring-agents":
        target = tool_args.get("target")
        if target not in AGENT_TARGETS:
            return None, _err("bad_target", "에이전트 재배포 대상은 bastion(dev-bastion node_exporter) 또는 alloy만. 실행 0건",
                              allowed=list(AGENT_TARGETS))
        return {"target": target}, None
    if playbook == "security-patch":
        host = tool_args.get("host")
        if host not in PATCH_HOSTS:
            return None, _err("bad_host", "보안 패치 대상은 dev-bastion만(dev). 실행 0건", allowed=list(PATCH_HOSTS))
        return {"host": host}, None
    if playbook == BLOCK:
        minutes = tool_args.get("minutes")
        if isinstance(minutes, bool) or minutes not in BLOCK_MINUTES:
            return None, _err("bad_minutes", f"차단 시간은 {', '.join(map(str, BLOCK_MINUTES))}분 중 하나여야 함(최대 60분). 실행 0건",
                              allowed=list(BLOCK_MINUTES))
        return {"minutes": int(minutes)}, None
    try:
        ttl = int(tool_args.get("ttl_min"))
    except (TypeError, ValueError):
        ttl = 0
    if ttl not in TTL_CHOICES:
        return None, _err("bad_ttl", f"사용 시간은 {', '.join(map(str, TTL_CHOICES))}분 중 하나여야 함(최대 4시간). 실행 0건",
                          allowed=list(TTL_CHOICES))
    choice = tool_args.get("account_choice")
    if choice == "existing":
        return None, _err("existing_not_supported", "dev에서는 기존 계정 재사용을 하지 않음. 새 계정(만료 후 삭제·로그인 차단)만. 실행 0건")
    if choice not in ON_EXPIRE:
        return None, _err("need_account_choice", "만료 후 처리(account_choice: new-drop 또는 new-keep)가 없음. 요청자에게 물을 것")
    return {"ttl_min": ttl, "on_expire": ON_EXPIRE[choice]}, None


# ---------- 1. 실행 요청 ----------
def _thread_author(ctx: Dict[str, str], data: Optional[Dict[str, Any]]) -> Optional[str]:
    """스레드를 연 사람. 장부가 있으면 장부의 요청자, 첫 턴이면 보낸 사람, 답글이면 Slack 첫 글을 직접 읽는다."""
    if data:
        return data.get("requester")
    if ctx.get("message") and ctx.get("message") == ctx.get("thread"):
        return ctx.get("actor")  # 첫 턴: 보낸 사람이 곧 스레드를 연 사람(메시지 번호를 모르면 Slack에서 읽는다)
    from . import slackread
    try:
        msgs = (slackread._FETCH or slackread._slack_fetch)(ctx["chat"], ctx["thread"])
    except Exception:
        return None
    return msgs[0].get("user") if msgs and msgs[0].get("ts") == ctx["thread"] else None


def request(rid: str, ctx: Dict[str, str], playbook: str, goal: str, open_request,
            tool_args: Optional[Dict[str, Any]] = None, auto: Optional[Dict[str, Any]] = None) -> str:
    """auto: 자동 사슬(autochain)이 부를 때만. 알람 봇이 연 스레드의 조치는 자동 사슬로만 한다(5단계-4에서 닫은 빈틈:
    알람 스레드에서 사람 말 한마디와 모델 판단만으로 재시작이 되던 길)."""
    entry = PLAYBOOKS[playbook]
    try:
        cl = clusters.for_channel(ctx.get("chat"))
    except clusters.UnknownChannel as e:
        return _err("cluster_no_exec", f"{e}. 실행 0건")
    if not clusters.runs_here(entry, cl):  # prod 채널의 요청이 lab을 조치하지 않게(6단계-3f)
        return _err("cluster_no_exec", f"이 채널은 {cl.title}이고 '{entry['title']}'의 실행 경로는 lab(ops-lab)에만 있다. "
                                       "lab 조치면 lab 채널에서 새 메시지로 요청할 것. 실행 0건")
    if cl is not clusters.LAB and not auto and not entry.get("human_prod"):  # IP 차단 말고 prod 조치는 알람 봇 스레드의 자동 사슬만(6단계-3g). ops-run도 같은 이유로 거절한다
        return _err("cluster_no_exec", f"이 채널은 {cl.title}이고 prod 조치는 알람의 자동 사슬로만 한다(사람 요청은 IP 차단만). 사람 요청으로는 실행하지 않는다. "
                                       "lab 조치면 lab 채널에서 새 메시지로 요청할 것. 실행 0건")
    run_args, bad = build_args(playbook, tool_args or {})
    if bad:
        return bad
    data = ledger.load(rid)
    if not auto:
        opener = _thread_author(ctx, data)
        if not opener:
            return _err("thread_unreadable", "스레드를 연 사람을 확인하지 못함. 실행 0건")
        if people.has_role(opener, "alert"):
            return _err("alert_thread_auto_only", "알람 스레드의 조치는 자동 사슬(대응표)로만 한다. 사람이 조치하려면 "
                                                  "새 메시지로 요청할 것. 실행 0건")
        # 늘 화면 승인을 받는 조치가 아니면 지금 말한 사람 = 스레드를 연 사람 = 장부 요청자일 때만. 권한 없는 사람의 답글이
        # 권한 있는 사람의 요청으로 실행되지 못하게(전체 검토 1). 스레드를 연 사람은 장부가 아니라 Slack 첫 글로 본다(접근 요청과 같음)
        if not entry.get("screen") and {_thread_author(ctx, None), opener} != {ctx.get("actor") or ""}:
            return _err("not_requester", f"{entry['title']}은(는) 스레드를 연 요청자 본인의 말로만 진행한다. 다른 사람은 새 메시지로 따로 요청. 실행 0건")
    if data and (data.get("exec_request") or {}).get("origin") == "followup":
        return _err("followup_only", "이 요청의 실행은 DNS 반영 뒤 후속 작업으로 정해져 있다. ops-exec가 확인 뒤 부르므로 직접 실행하지 않는다. 실행 0건")
    if (not auto and data and data.get("kind") not in (None, "exec") and data.get("state") != "settled"
            and not all(s.get("tool") == "clarify" for s in data.get("steps") or [])):
        # 값·DNS PR이 진행 중인 스레드에서 바로 실행하면 반영 전에 조치가 돌고 그 요청이 실행 결과로 닫힌다(검토 1)
        return _err("change_in_progress", "이 스레드는 변경 PR 요청이 진행 중이다. 반영 뒤 서버 작업은 DNS PR의 then(후속 작업)으로만 "
                                          "붙일 수 있고, 아니면 새 메시지로 따로 요청한다. 실행 0건")
    if data and data.get("exec"):
        ex = data["exec"]
        return _ok(request_id=rid, status="already_requested", run=ex.get("run"),
                   note="이 스레드는 이미 실행을 요청했다. 같은 요청은 다시 실행하지 않는다. ops_exec_run_status로 결과를 볼 것")
    data, err = open_request(rid, ctx, "exec")
    if err:
        return err
    if data.get("state") == "settled":
        return _err("settled", "이미 끝난 요청")
    requester = data["requester"]
    if not auto and not entry.get("screen") and requester != ctx.get("actor"):   # 읽은 뒤 다른 사람의 턴이 장부를 먼저 만든 경우
        return _err("not_requester", f"{entry['title']}은(는) 스레드를 연 요청자 본인의 말로만 진행한다. 실행 0건")
    if not set(entry["roles"]) & set((people.find(requester) or {}).get("roles") or []):
        names = ", ".join(people.label(p) for p in people.people()
                          if p.get("kind") == "human" and set(entry["roles"]) & set(p.get("roles") or [])) or "없음"
        auto = entry["roles"] == ["auto_exec"]
        who = "자동 실행 권한이 있는 사람" if auto else f"{'·'.join(entry['roles'])} 역할"
        code = "no_auto_exec_permission" if auto else "role_required"

        def deny(d):
            _step(d, "ops_run_ansible_playbook", goal, f"{playbook} 거절: {who}만 가능")
            d["reject"] = {"reason": code, "holders": names}
            ledger.settle(d, "rejected", f"🚫 거절: {entry['title']} — {who}만 요청할 수 있음")
        ledger.update(rid, deny)
        return _err(code, f"🚫 이 조치는 {who}만 요청할 수 있습니다(권한 보유: {names}). 실행 0건.")
    ip_ts = None
    if playbook == BLOCK:  # 요청자 본인의 가장 최근 IP 글 번호만 찾는다. 값은 읽지도 적지도 않는다
        from . import accesstools
        ip_ts, why = accesstools.find_ip_message(ctx["chat"], ctx["thread"], requester)
        if not ip_ts:
            return _err("need_ip_message", f"{why}. 요청자가 막을 공인 IPv4 하나를 이 스레드에 새 답글로 보내야 함. 실행 0건")
    if not ghapp.exec_available():
        ledger.update(rid, lambda d: (_step(d, "ops_run_ansible_playbook", goal, "실행 경로 키 없음"),
                                      ledger.settle(d, "failed", f"❌ 실패: {entry['title']} — 실행 경로가 연결되지 않음")))
        return _err("exec_unavailable", "실행 경로(hermes-exec 키)가 연결되지 않음. 실행 0건")

    # 이 조치를 시킨 글의 번호. ops-run이 Slack에서 그 글을 찾아 요청자가 직접 썼는지 본다. 없으면 ops-run이 화면 승인으로 보낸다.
    # IP 차단은 IP 글(ip_ts) 자체를, 늘 승인받는 조치는 승인 카드를 보므로 보내지 않는다
    ask_ts = ctx.get("message") if not auto and not entry.get("screen") and playbook != BLOCK else None

    def put(d):
        # cluster는 채널에서 정한 값만 적는다(ops-run이 채널·알람 글·시작 알림과 다시 대조한다)
        d["exec_request"] = {"playbook": playbook, "args": run_args, **(dict(auto, cluster=cl.id) if auto else {}),
                             **({"ip_ts": ip_ts, **({"cluster": cl.id} if cl is not clusters.LAB else {})} if ip_ts else {})}
        if ask_ts:
            d["exec_request"]["ask_ts"] = ask_ts
        d["state"] = "running"
        _step(d, "ops_run_ansible_playbook", goal, f"{playbook} 실행 요청")
    ledger.update(rid, put)
    version = int(ledger.load(rid).get("version") or 0)
    sent = statesync.send(rid)
    if statesync.synced_version(rid) < version:
        ledger.update(rid, lambda d: (_step(d, "ops_run_ansible_playbook", goal, f"요청 상태 보내기 실패({sent})"),
                                      ledger.settle(d, "failed", f"❌ 실패: {entry['title']} — 요청 상태를 ops-exec로 보내지 못함")))
        return _err("sync_failed", f"요청 상태를 ops-exec로 보내지 못함({sent}). 실행 0건")
    try:
        code, body = ghapp.exec_api("POST", f"/repos/{{repo}}/actions/workflows/{WORKFLOW}/dispatches",
                                    {"ref": "main", "inputs": {"request_id": rid, "version": str(version)},
                                     "return_run_details": True})
    except Exception as e:  # 네트워크·키 오류. 메시지에 토큰은 없다
        code, body = 0, {"error": type(e).__name__}
    run = (body or {}).get("workflow_run_id") if isinstance(body, dict) else None
    if code not in (200, 204):
        ledger.update(rid, lambda d: (_step(d, "ops_run_ansible_playbook", goal, f"ops-run 호출 실패(HTTP {code})"),
                                      ledger.settle(d, "failed", f"❌ 실패: {entry['title']} — 실행 경로 호출 실패")))
        return _err("dispatch_failed", f"ops-run을 부르지 못함(HTTP {code}). 실행 0건")

    def mark(d):
        d["exec"] = {"run": str(run) if run else None, "playbook": playbook, "version": version,
                     "requested_kst": ledger.kst(), "result": None}
        if entry.get("screen"):
            waits.start(d, "approval", APPROVAL_WAIT_MIN)
        elif auto or playbook == BLOCK:  # IP 차단도 승인이 필요한지 Hermes는 미리 모른다
            waits.start(d, "approval", AUTO_WAIT_MIN[cl.id])
        _step(d, "ops_run_ansible_playbook", goal, f"ops-run 접수(run {run})")
    ledger.update(rid, mark)
    if entry.get("screen"):
        return _ok(request_id=rid, status="queued", run=str(run) if run else None, playbook=playbook, screen=True,
                   note="화면 승인 대상. ops-run이 이 스레드에 승인 카드(확인 코드·만료 30분·GitHub 승인 링크)를 올린다. "
                        "승인자가 GitHub에서 승인해야 실행되고, 끝나면 ops-report가 이어보기로 부른다. 직접 기다리지 않는다")
    if playbook == BLOCK:
        return _ok(request_id=rid, status="queued", run=str(run) if run else None, playbook=playbook,
                   note="ops-run이 요청자 글에서 IP를 읽어 검사한다. 화면 승인이 필요하면 이 스레드에 승인 카드가 올라온다(30분 안에 승인). "
                        "끝나면 ops-report가 이어보기로 부른다. 직접 기다리지 않는다")
    return _ok(request_id=rid, status="queued", run=str(run) if run else None, playbook=playbook,
               note="실행은 ops-exec 대기열에서 한 건씩 돈다. 끝나면 ops-report가 이 스레드에서 이어보기로 부른다. 직접 기다리지 않는다")


# ---------- 2. 결과 읽기 ----------
def _find_issue(rid: str) -> Optional[Dict[str, Any]]:
    title, found = f"[요청] {rid}", []
    for page in range(1, 6):
        code, items = ghapp.exec_api("GET", f"/repos/{{repo}}/issues?labels=ops-request&state=all&per_page=100&page={page}")
        if code != 200 or not items:
            break
        found += [it for it in items if it.get("title") == title and "pull_request" not in it]
    # 같은 요청 Issue가 둘이면(12-07 op-7e2255b1) ops-state·ops-exec와 같은 것을 고른다:
    # 본문 상태 버전이 가장 높은 것, 같으면 먼저 만든 것(opsstate.newest). 번호만 보면 닫힌 중복을 읽을 수 있다
    return max(found, key=lambda it: (_issue_version(it), -int(it.get("number") or 0))) if found else None


def _issue_version(issue: Dict[str, Any]) -> int:
    m = re.search(r"<!-- ops-state:([A-Za-z0-9+/=]+) -->", issue.get("body") or "")
    try:
        return int((json.loads(base64.b64decode(m.group(1)).decode()) if m else {}).get("version") or 0)
    except (ValueError, TypeError, AttributeError):
        return 0


def _comments(number: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for page in range(1, 6):
        code, items = ghapp.exec_api("GET", f"/repos/{{repo}}/issues/{number}/comments?per_page=100&page={page}")
        if code != 200 or not items:
            break
        out += items
    return out


def judge(comments: List[Dict[str, Any]], run: str) -> Tuple[str, Optional[str]]:
    """이번 run의 github-actions 댓글만 본다(사람·다른 봇·다른 run 댓글은 무시). (상태, 이유)."""
    tag = f"run {run}"
    mine = [c.get("body") or "" for c in comments
            if (c.get("user") or {}).get("login") == BOT and re.search(re.escape(tag) + r"(?!\d)", c.get("body") or "")]
    text = "\n".join(mine)
    if "실행 끝: 성공" in text:
        return "success", None
    m = re.search(r"실행 끝: 실패[^·\n]*", text)
    if m:
        return "failed", m.group(0)
    for line in mine:
        if "이미 실행한 요청" in line:
            continue
        m = re.search(r"(?:정해진 실행 거절|조치 직전 검사에서 멈춤|실행 전에 멈춤|화면 승인 단계에서 멈춤)[:(]\s*([^·\n]*)", line)
        if m:
            return "rejected", re.sub(r"\.\s*조치 0회\.?$", "", m.group(1).strip()).strip(" .")
    if "ops-run-claim" in text or "실행 시작" in text:
        return "running", None
    if "ops-run-accept" in text or "접수" in text:
        return "queued", None
    return "pending", None


def result_of(comments: List[Dict[str, Any]], run: str) -> Dict[str, str]:
    """이번 run의 성공 댓글에 붙은 결과(ops-run이 정해진 칸만 남긴 것)."""
    for c in comments:
        body = c.get("body") or ""
        if (c.get("user") or {}).get("login") != BOT or "실행 끝: 성공" not in body or not re.search(rf"run {run}(?!\d)", body):
            continue
        m = re.search(r"결과 `(\{[^`]*\})`", body)
        if m:
            try:
                data = json.loads(m.group(1))
            except ValueError:
                return {}
            return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    return {}


VERIFY_RE = re.compile(r"복구 검증 (통과|실패|못 함) `([A-Za-z0-9_:=/+\-. ]{0,160})`")


def verify_of(comments: List[Dict[str, Any]], run: str) -> Optional[Tuple[str, str]]:
    """이번 run의 github-actions 끝 댓글에 붙은 복구 검증(5단계-3) (판정, 수치). 없으면 None."""
    for c in comments:
        body = c.get("body") or ""
        if (c.get("user") or {}).get("login") != BOT or "실행 끝" not in body or not re.search(rf"run {run}(?!\d)", body):
            continue
        m = VERIFY_RE.search(body)
        if m:
            return m.group(1), m.group(2)
    return None


def title_of(playbook: Optional[str]) -> str:
    return FOLLOW_TITLES.get(str(playbook)) or PLAYBOOKS.get(str(playbook), {}).get("title", str(playbook))


def success_summary(playbook: str, run: str, res: Dict[str, str]) -> str:
    title = title_of(playbook)
    if playbook == GROW:
        return f"✅ {title}: {res.get('size_gib', '?')}GiB로 커짐(PVC·PV·파일시스템) — run {run}"
    if playbook == "rds-temp-user" and res.get("account") and res.get("secret"):
        after = "삭제" if res.get("on_expire") == "drop" else "로그인 차단"
        return (f"✅ {title} 발급: `{res['account']}` — 만료 {res.get('valid_until_kst', '?')}(만료 뒤 세션 종료·{after}). "
                f"비밀번호: `kubectl --context ops-lab -n ops-temp get secret {res['secret']} -o jsonpath='{{.data.password}}' | base64 -d` "
                f"· 접속: `kubectl --context ops-lab -n url-shortener port-forward svc/url-shortener-postgres-svc 5432` 뒤 "
                f"`psql -h 127.0.0.1 -U {res['account']} -d postgres` — run {run}")
    if playbook == "monitoring-agents" and res.get("target") == "bastion":
        return (f"✅ {title}: dev-bastion node_exporter `{res.get('agent_version', '?')}` 다시 설치·재시작, 지표 확인 — run {run}. "
                f"수집 회복은 Prometheus `up{{job=\"dev-bastion\"}}`로 확인")
    if playbook == "monitoring-agents" and res.get("target") == "alloy":
        return f"✅ {title}: Alloy 재시작, 새 파드 준비 — run {run}"
    if playbook == "security-patch" and res.get("patched"):
        rep = (f" (예: `{res['pkg']}` {res.get('before', '?')} → {res.get('after', '?')})" if res.get("pkg") else "")
        return (f"✅ {title}: 보안 업데이트 {res['patched']}개 적용, 남은 보안 업데이트 {res.get('remaining', '?')}개{rep}. "
                f"재부팅 없음. 컨테이너라 파드가 다시 뜨면 패치 전 이미지로 돌아감 — run {run}"
                + (". ⚠️ node_exporter는 패치 전부터 꺼져 있었음(에이전트 재배포 필요)" if res.get("agent") == "down-before" else ""))
    if playbook == BLOCK and res.get("target"):
        return (f"✅ {title}: 80·443을 403으로 막음(자리 `{res['target']}`, {res.get('minutes', '?')}분). {res.get('until_kst', '?')} KST가 지나면 "
                f"5분 안팎에 클러스터가 저절로 풂 — run {run}")
    return f"✅ {title} 완료 — run {run}"


# ops-exec opsblock.py가 차단을 만들지 않고 멈춘 이유
BLOCK_STOPS = {"slots:full": "동시에 막을 수 있는 20개가 모두 차 있음", "already:this-ip": "그 IP는 이미 막혀 있음",
               "denied:allowlisted": "허용 목록에 든 IP라 막을 수 없음", "ip-changed": "승인·접수 때의 IP 글과 달라짐"}


def failed_summary(title: str, run: str, why: Optional[str]) -> str:
    """시작 전 확인에서 멈춘 실패(배포 중, prod는 정지 표시·바뀐 배포 등도)는 이유와 조치 0회를 알린다. 복구 검증 실패(5단계-3)는 조치가 끝났지만
    복구를 확인하지 못했다고 수치와 함께 알린다. 그 밖의 실패는 다음 할 일을 붙인다(4단계 drift 시험에서 실패 뒤 답이
    "로그 끝"뿐이던 것, 6단계-0b). 같은 요청 다시 실행·Re-run은 ops-run이 조치하지 않으므로 새 요청으로 안내한다."""
    v = VERIFY_RE.search(why or "")
    if v and v.group(1) != "통과":
        return (f"❌ 실패: {title} — 조치는 끝났지만 복구 검증 {v.group(1)}(`{v.group(2) or '?'}`). "
                f"복구되지 않았을 수 있으니 사람이 확인해야 함 — run {run}")
    left = re.search(r"자리 `(block-\d{2})`에 차단이 남았을 수 있음", why or "")
    if left:
        return (f"❌ 실패: {title} — 끝까지 확인하지 못함. 자리 `{left.group(1)}`에 차단이 남아 IP가 막혀 있을 수 있음. "
                f"기한이 지나면 클러스터가 저절로 풀고, 급하면 관리자가 런북의 수동 해제 명령을 씀 — run {run}")
    m = re.search(r"시작 전 확인에서 멈춤, (?:배포 중 )?`([^`]+)`", why or "")
    if m and m.group(1) in BLOCK_STOPS:
        return f"❌ 실패: {title} — {BLOCK_STOPS[m.group(1)]}, 조치 0회 — run {run}"
    if m and "배포 중" not in m.group(0):
        return (f"❌ 실패: {title} — 시작 전 확인에서 멈춤(`{m.group(1)}`), 조치 0회. "
                f"대상은 바뀌지 않음. 이유 확인 필요 — run {run}")
    if m:
        return (f"❌ 실패: {title} — 배포 중이라 시작하지 않음(`{m.group(1)}`), 조치 0회. "
                f"배포가 끝난 뒤 새 메시지로 다시 요청 — run {run}")
    return (f"❌ 실패: {title} — run {run}. 조치가 중간에 멈춰 대상 상태가 바뀌었을 수 있습니다. "
            f"다음 할 일: ① ops-exec run {run} 로그에서 멈춘 단계 확인 ② 대상 상태를 사람이 확인 "
            f"③ 다시 하려면 새 메시지로 새 요청(같은 요청·Re-run은 실행하지 않음)")


GROW_HINT = {"argo-not-applied": "Argo CD가 PVC 크기를 바꾸지 못함. Loki 앱 동기화 상태를 볼 것",
             "pvc-recreated": "PVC가 새로 만들어짐. 이전 로그가 사라졌을 수 있음"}


def grow_failed_summary(run: str, why: Optional[str]) -> str:
    """증설 확인의 실패(5-3의 "조치는 끝났지만"을 쓰지 않는다: 이 실행은 조치가 없고, 바꾸는 쪽은 Argo CD다)."""
    title, v = title_of(GROW), VERIFY_RE.search(why or "")
    got = v.group(2) if v else ""
    hint = next((f" {text}." for key, text in GROW_HINT.items() if key in got), "")
    if v and v.group(1) == "실패":
        what = f"볼륨이 PR 값만큼 커지지 않음(`{got or '?'}`).{hint}"
    elif v:
        what = f"값을 읽지 못해 커졌는지 모름(`{got or '?'}`)."
    else:
        what = "확인이 끝나지 못해 커졌는지 모름."
    return f"❌ {title} 실패 — {what} 증설 PR은 이미 병합돼 있음. PVC `storage-loki-0`을 사람이 확인해야 함 — run {run}"


# "실행 전에 멈춤"은 접수 표시도 못 남긴 run일 수 있다(접수 검사를 끝내지 못함). 빼면 결과가 있는데도 마감까지 기다린다
FOLLOW_RUN_RE = re.compile(r"ops-run-(?:accept|claim):(\d+)|(?:정해진 실행 거절:|실행 전에 멈춤\()[^\n]*?run (\d+)")
FOLLOW_ZERO_RE = re.compile(r"^<!-- ops-follow:[0-9a-f]{40}:zero -->⛔ 후속 작업 0회: ([^\n]*)")
FOLLOW_EXPIRED_RE = re.compile(r"^<!-- ops-follow-expired:[0-9a-f]{40} -->(⌛ 후속 작업 만료: [^\n]*)")


def followup_stopped(comments: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """ops-exec가 후속 작업을 시작하지 않기로 한 기록(github-actions 글, 본문이 표지로 시작). (결과, 이유)."""
    for c in comments:
        if (c.get("user") or {}).get("login") != BOT:
            continue
        body = c.get("body") or ""
        m = FOLLOW_ZERO_RE.match(body)
        if m:
            return "partial", m.group(1).split(" · 병합 커밋")[0]
        m = FOLLOW_EXPIRED_RE.match(body)
        if m:
            return "expired", m.group(1).split(" · ")[0]
    return None


def followup_run(comments: List[Dict[str, Any]]) -> Optional[str]:
    """후속 작업(C1·C2)은 ops-exec가 ops-run을 부르므로 Hermes는 run 번호를 모른다. 요청 Issue의 github-actions 댓글에서 찾는다
    (접수·실행 표시 또는 check 거절). 여러 개면 마지막 것."""
    run = None
    for c in comments:
        if (c.get("user") or {}).get("login") != BOT:
            continue
        for m in FOLLOW_RUN_RE.finditer(c.get("body") or ""):
            run = m.group(1) or m.group(2)
    return run


def _verified(v: Optional[Tuple[str, str]]) -> str:
    return f" · 복구 검증 통과(`{v[1]}`)" if v and v[0] == "통과" else ""


def status(rid: str, goal: str) -> str:
    data = ledger.load(rid)
    if data and not data.get("exec") and (data.get("exec_request") or {}).get("origin") == "followup" \
            and data.get("state") != "settled":
        pr = (data.get("change") or {}).get("pr")
        if data.get("volume"):  # 확인 결과가 "병합됨" 알림보다 먼저 왔을 수 있다: PR을 읽어 병합됐으면 이어서 결과까지 읽는다
            from . import changetools
            return changetools.pr_status({"pr": pr, "goal": goal})
        return _ok(request_id=rid, status="dns_pending", followup=True, pr=pr,
                   note=f"후속 작업은 DNS 결과 뒤에 시작한다. ops_github_pr_status(pr={pr})로 DNS 결과부터 확인한다")
    if data and data.get("volume") and data.get("state") == "settled" and not data.get("exec"):
        return _ok(request_id=rid, status=(data.get("settled") or {}).get("outcome"), run=None, final=True,
                   note="이미 끝난 요청. 🏁 로그 끝 한 줄만 쓸 것")
    if not data or not data.get("exec"):
        return _err("no_exec", "이 스레드에는 정해진 실행 요청이 없음")
    ex = data["exec"]
    if data.get("state") == "settled":
        late = _late_grow(rid, data, goal)
        if late:
            return late
        return _ok(request_id=rid, status=ex.get("result") or (data.get("settled") or {}).get("outcome"),
                   run=ex.get("run"), final=True, note="이미 끝난 요청. 🏁 로그 끝 한 줄만 쓸 것")
    if not ex.get("run") and ex.get("followup"):
        issue = _find_issue(rid)
        comments = _comments(issue["number"]) if issue else []
        run = followup_run(comments)
        stopped = None if run else followup_stopped(comments)
        if stopped:   # ops-exec가 반영 확인에 실패해 후속 작업을 시작하지 않음(0회)
            outcome, why = stopped
            summary = f"{ex.get('lead') or ex.get('dns') or 'DNS 반영'} → 후속 작업 `{ex.get('playbook')}` 0회: {why}"

            def stop(d):
                _grow_todo(d, "not_started", summary)
                if d.get("state") == "settled":
                    return
                d["exec"]["result"] = "not_started"
                _step(d, "ops_exec_run_status", goal, f"후속 0회: {why[:40]}")
                ledger.settle(d, outcome, summary)
            ledger.update(rid, stop)
            paged = _page_if_auto(data, "not_started", why, summary)
            return _ok(request_id=rid, status="not_started", reason=why, final=True, **paged,
                       note="요청이 닫혔다. 결과물은 ops-report가 게시한다. " + ("비상 호출 결과를 한 줄 쓰고 " if paged else "")
                            + "🏁 로그 끝 한 줄만 쓸 것")
        if not run and data.get("volume"):
            return _ok(request_id=rid, status="pending", run=None, followup=True, merged=True,
                       note="증설 PR이 병합됐다. Argo CD가 볼륨을 늘리고 ops-exec가 정말 커졌는지 확인한다(최대 15분). 한 줄로 알리고 끝낸다. "
                            "끝나면 ops-report가 다시 부른다")
        if not run:
            return _ok(request_id=rid, status="pending", run=None, followup=True,
                       note="DNS는 반영됐고 후속 작업은 ops-exec가 아직 시작하지 않았다(반영 확인·대기열). 한 줄로 알리고 끝낸다. "
                            "끝나면 ops-report가 다시 부른다")
        ledger.update(rid, lambda d: d["exec"].__setitem__("run", run))
        ex = dict(ex, run=run)
    if not ex.get("run"):
        return _err("no_run", "실행 번호를 모름(호출 응답에 없었음). 사람이 ops-exec Actions에서 확인해야 함")
    issue = _find_issue(rid)
    if not issue:
        return _ok(request_id=rid, status="pending", run=ex["run"], note="요청 상태 Issue가 아직 없음. 잠시 뒤 다시")
    comments = _comments(issue["number"])
    state, why = judge(comments, ex["run"])
    if state in ("pending", "queued", "running"):
        return _ok(request_id=rid, status=state, run=ex["run"],
                   note="아직 끝나지 않음. 한 줄로 알리고 끝낸다. 끝나면 ops-report가 다시 부른다")
    outcome, summary = _final(ex, state, why, comments)
    if ex.get("followup") and ex.get("dns"):   # DNS 결과 뒤 후속 작업(C1·C2): 결과물 한 건에 둘 다
        summary = f"{ex['dns']} → 후속 작업: {summary}"
    elif ex.get("lead"):
        summary = f"{ex['lead']} → {summary}"

    def fin(d):
        _grow_todo(d, state, summary)
        if d.get("state") == "settled":
            return
        d["exec"]["result"] = state
        _step(d, "ops_exec_run_status", goal, f"결과 {state}" + (f": {why}" if why else ""))
        ledger.settle(d, outcome, summary)
    ledger.update(rid, fin)
    paged = _page_if_auto(data, state, why, summary)
    return _ok(request_id=rid, status=state, run=ex["run"], reason=why, final=True, **paged,
               note=("요청이 닫혔다. 장애 양식 결과물은 ops-run이 이미 이 스레드에 게시했다(5단계-5). "
                     if (data.get("exec_request") or {}).get("origin") == "auto-chain" else "요청이 닫혔다. 결과물은 ops-report가 게시한다. ")
                    + ("비상 호출 결과를 한 줄 쓰고 " if paged else "") + "🏁 로그 끝 한 줄만 쓸 것")


def _final(ex: Dict[str, Any], state: str, why: Optional[str], comments: List[Dict[str, Any]]) -> Tuple[str, str]:
    """끝난 실행의 (장부 결과, 결과물 첫 줄)."""
    pb, grow = title_of(ex.get("playbook")), ex.get("playbook") == GROW
    if state == "success":
        return "success", (success_summary(ex.get("playbook"), ex["run"], result_of(comments, ex["run"]))
                           + _verified(verify_of(comments, ex["run"])))
    if state == "failed":
        return "failed", grow_failed_summary(ex["run"], why) if grow else failed_summary(pb, ex["run"], why)
    if grow:  # PR은 이미 병합됐다. "거절"로 닫으면 증설이 없었던 것으로 읽힌다
        return "partial", f"⚠️ {pb} 0회: {why or '검사에서 멈춤'}. 커졌는지 모름, 사람이 PVC `storage-loki-0`을 확인해야 함 — run {ex['run']}"
    return "rejected", f"🚫 거절: {pb} — {why or '검사에서 멈춤'}"


def _grow_todo(d: Dict[str, Any], state: str, summary: str) -> None:
    """증설 확인의 끝을 장부에 적는다(요청을 닫는 저장과 같은 저장에서). 통과가 아니면 호출할 일도 함께 적어, 호출이 실패하거나 그 사이
    꺼져도 5분마다 다시 부른다. 이미 적은 결과는 다시 적지 않는다."""
    if not d.get("volume") or (d.get("exec") or {}).get("result"):
        return
    from . import changetools
    d["exec"]["result"] = state
    if state != "success":  # 통과 말고는 모두 부른다: 볼륨이 차고 있는데 커졌는지 모르는 것이다
        changetools.loki_todo(d, ("verify_failed", summary), close=False)


def _late_grow(rid: str, data: Dict[str, Any], goal: str) -> Optional[str]:
    """요청이 마감으로 닫힌 뒤 도착한 증설 확인의 나쁜 결과. ops-exec는 이때도 알린다: 결과물은 이미 냈으므로 호출만 한다(한 번)."""
    ex = data.get("exec") or {}
    if not data.get("volume") or ex.get("result") or (data.get("settled") or {}).get("outcome") == "success":
        return None
    issue = _find_issue(rid)
    comments = _comments(issue["number"]) if issue else []
    run = ex.get("run") or followup_run(comments)
    state, why = judge(comments, run) if run else ("pending", None)
    if state not in ("failed", "rejected"):
        return None

    summary = _final(dict(ex, run=run), state, why, comments)[1]

    def fn(d):
        d["exec"]["run"] = run
        _grow_todo(d, state, summary)
        _step(d, "ops_exec_run_status", goal, f"마감 뒤 결과 {state}")
    ledger.update(rid, fn)
    paged = _page_if_auto(data, state, why, summary)
    return _ok(request_id=rid, status=state, run=run, reason=why, final=True, late=True, **paged,
               note="요청은 마감으로 먼저 닫혔고 결과물도 나갔다. 비상 호출 결과를 한 줄 쓰고 🏁 로그 끝 한 줄만 쓸 것")


def page_reason(state: str, why: Optional[str]) -> Optional[str]:
    """자동 사슬 결과가 사람을 불러야 하는가(결정 6·I6). 같은 알람을 다른 요청이 이미 조치한 중복은 부르지 않는다."""
    w = why or ""
    if state == "rejected" and w.startswith("알람이 이미 풀림"):
        return None  # prod 조치 직전에 EKS Alertmanager를 다시 읽어 활성이 아님(ops-run NOT_ACTIVE, 6단계-3g). 다시 발생하면 새 알람이 온다
    if state == "success" or "이미 조치함" in w or "이미 실행한" in w or "화면 승인 거절" in w:
        return None  # 중복, 또는 제안 모드에서 사람이 거절함(사람이 이미 결정했다). 만료는 아무도 답하지 않은 것이라 부른다
    if state == "failed":
        return "verify_failed" if "복구 검증" in w else "action_failed"
    if state == "rejected":
        return "repeat_limit" if "상한" in w else "action_failed"
    return None


def _page_if_auto(data: Dict[str, Any], state: str, why: Optional[str], summary: str) -> Dict[str, Any]:
    req = data.get("exec_request") or {}
    if data.get("volume"):  # 부를 일은 _grow_todo가 장부에 적었다(6단계-3h)
        from . import changetools
        return changetools.loki_cleanup(data["id"])
    reason = page_reason(state, why)
    if req.get("origin") != "auto-chain" or not reason:
        return {}
    from . import oncalltools
    try:
        out = json.loads(oncalltools.send("trigger", req.get("alertname", ""), data.get("thread_ts", ""), reason,
                                          re.sub(r"\s+", " ", summary)[:200], clusters.for_channel(data.get("chat_id"), clusters.LAB)))
    except Exception as e:
        out = {"ok": False, "error": type(e).__name__}
    return {"paged": bool(out.get("ok")), "page_reason": reason,
            "page_note": "이미 호출함" if out.get("ok") and out.get("sent") is False else (out.get("message") or "")}
