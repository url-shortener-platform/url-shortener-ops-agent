"""prod DB 접근 요청(6단계-2c-3, 설계 C4·T2). ops-exec의 `ops-access.yml`로 bastion SSH 터널 접근을 연다.

흐름
1. `ops_access_request(minutes?)`: 요청을 열고(종류 access), 요청자 본인이 이 스레드에 보낸 IP 글의 위치(Slack ts)만 찾는다.
   IP 값은 판정만 하고 들고 있지 않는다(장부·툴 결과·인자 어디에도 없음). IP 글이 없으면 답글을 기다리게 하고,
   사용 시간이 없으면 버튼으로 묻게 한다. 둘 다 있으면 장부에 access_request {minutes, ip_ts}를 적고, 그 버전의 장부 사본을
   요청 상태 Issue로 보낸 뒤 hermes-exec App으로 `ops-access.yml`을 부른다. 입력은 요청 번호·장부 버전뿐이다.
2. ops-access가 IP 등록 → 승인 카드 → 화면 승인 → 부여 → 확인을 하고, 끝나면 이 스레드에
   "▶ 접근 요청 처리 끝남(…) 이어보기 op-…"를 올린다.
3. `ops_access_status`: 요청 Issue에서 github-actions가 남기고 고치지 않은 댓글 중 이번 run의 것만 읽어 결과를 정하고 장부를 닫는다.
   성공 결과물에는 접속 안내를 넣는다(6-2e-3): known_hosts 한 줄·지문, 토큰 받기, 복제본 터널, psql(verify-full), 범위·만료.
   bastion 이름·복제본 주소·DB 이름·호스트 키는 ops-exec가 SSM 두 개(/ops/access/endpoint, /ops/access/hostkey)를 대조해
   결과 표지에 실은 값이고, 여기서 형식과 지문을 다시 본다. 하나라도 없거나 틀리면 안내 없이 '일부만 완료'로 닫는다
   (안내 명령은 StrictHostKeyChecking=yes라 호스트 키 없이 처음 보는 키를 믿는 길로 떨어지지 않는다).
   안내 글은 장부(결과물)에만 둔다. 툴 결과(모델로 가는 값)에는 상태·run 번호만 넣는다.

요청자·역할·공개키·IP 글·정지 표시는 ops-exec가 다시 검사한다(정본). 여기 검사는 Slack에서 빨리 거절하기 위한 사본이다.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import ipaddress
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import exectools, ghapp, ledger, people, slackread, statesync, waits

WORKFLOW = "ops-access.yml"
KIND = "access"
TITLE = "prod DB 접근(bastion SSH 터널·읽기 복제본)"
TOOL_REQ, TOOL_STATUS = "ops_access_request", "ops_access_status"
MINUTES_CHOICES = (10, 30, 60, 120, 240)   # ops-exec는 10~240분 정수를 받는다. 버튼·원문 값은 이 다섯 중 하나
# ops-exec는 스레드 첫 글·IP 글이 60분보다 오래되면 거절한다(THREAD_FRESH_MIN). 호출·대기열 시간을 남겨 더 짧게 본다
THREAD_FRESH_MIN = 55
IP_WINDOW_MIN = 50
IP_REPLY_MIN = waits.IDLE_MIN
# 접수 뒤 요청이 유휴 마감으로 닫히지 않게 적는 기다림: 등록 5분 + 승인 유효 30분 + 부여·확인·정리 여유.
# ops-exec ops-state도 접수 뒤 50분·이어보기 뒤 15분은 마감하지 않는다(access_inflight)
ACCESS_WAIT_MIN = 60
BOT = "github-actions[bot]"
SLACK_TS_RE = re.compile(r"^\d{9,10}\.\d{6}\Z")
DOTTED_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)+)((?:/\d+)*)")   # ops-exec opsaccess.DOTTED_RE와 같다
# 접속 안내에 넣는 이름. IP 모양은 받지 않는다(Hermes·ops-state가 IPv4를 가리므로 이름이어야 한다). ops-exec와 같은 정규식
BASTION_RE = re.compile(r"^ec2-\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\.[a-z0-9-]+\.compute\.amazonaws\.com\Z")
DB_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}\.[a-z0-9]{6,20}\.[a-z0-9-]+\.rds\.amazonaws\.com\Z")
EXPIRES_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
# 접속 안내 값(ops-exec opsaccess.DBNAME_RE·HOSTKEY_RE와 같다). 호스트 키는 주석 없는 ed25519 정규형만
DBNAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}\Z")
HOSTKEY_RE = re.compile(r"^ssh-ed25519 ([A-Za-z0-9+/]{68})\Z")
FP_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}\Z")
CA_FILE = "rds-ca-ap-northeast-2.pem"   # 플랫폼 ops/access/의 RDS 지역 CA 묶음(공개)
# 신원 대응표 검사 사본(ops-exec opsaccess.ALIAS_RE·KEY_RE·KEY_BLOB_HEAD와 같다). 정본 검사는 ops-exec가 다시 한다
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
KEY_RE = re.compile(r"^ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [ -~]{0,200})?\Z")
KEY_BLOB_HEAD = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
MAYBE_GRANTED = "부여됐을 수 있음"   # ops-exec gate가 늦은 승인과 겹쳤을 때 거절 이유에 붙이는 말


def _ok(**kw: Any) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False)


def _err(code: str, message: str, **kw: Any) -> str:
    return json.dumps({"ok": False, "error": code, "message": message, **kw}, ensure_ascii=False)


def _step(d: Dict[str, Any], tool: str, goal: str, outcome: str) -> None:
    d.setdefault("steps", []).append({"kst": ledger.kst(), "tool": tool, "goal": goal, "outcome": outcome})


# ---------- IP 글 판정(순수 함수, IP 값은 돌려주지 않는다) ----------
def judge_ip_text(text: Any) -> Tuple[bool, Optional[str]]:
    """(IP 후보가 있음, 문제). ops-exec opsaccess.extract_cidr와 같은 규칙이다: 숫자 네 묶음이 하나만, 접두사는 없거나 /32,
    공인 IPv4. 문제 문구에 IP를 넣지 않는다."""
    found = set()
    for m in DOTTED_RE.finditer(str(text or "")):
        parts = m.group(1).split(".")
        if len(parts) < 4:
            continue  # "2.5시간"·"12.18" 같은 숫자
        if len(parts) > 4:
            return True, "IP 글에 숫자 다섯 묶음 이상(IPv4 모양이 아님)"
        if m.group(2) not in ("", "/32"):
            return True, "IP 글에 /32가 아닌 범위가 있음(주소 하나만)"
        if any(len(p) > 3 for p in parts):
            return True, "IP 글의 숫자 묶음이 IPv4 모양이 아님"
        found.add(m.group(1))
    if not found:
        return False, None
    if len(found) > 1:
        return True, "IP 글에 IPv4 주소가 둘 이상(하나만)"
    try:
        net = ipaddress.IPv4Network(found.pop() + "/32", strict=True)
    except ValueError:
        return True, "IP 글의 주소가 IPv4가 아님"
    addr = net.network_address
    if not addr.is_global or addr.is_multicast:
        return True, "공인 IPv4가 아님(사설·예약·문서용 주소는 받지 않음)"
    return True, None


def find_ip_message(chat: str, thread: str, requester: str, now_s: Optional[float] = None) -> Tuple[Optional[str], str]:
    """(IP 글 ts, 사유). 요청자 본인이 이 스레드에 보낸 글 중 IP 후보가 있는 가장 최근 글 하나만 본다.
    그 글이 고친 글·오래된 글·틀린 주소면 앞 글로 물러나지 않고 거절한다(요청자가 마지막에 보낸 뜻을 따른다)."""
    fetch = slackread._FETCH or slackread._slack_fetch
    try:
        messages = fetch(chat, thread)
    except Exception as e:  # 네트워크·권한 오류
        return None, f"스레드를 읽지 못함({type(e).__name__})"
    now_s = time.time() if now_s is None else now_s
    latest: Optional[Tuple[Dict[str, Any], Optional[str]]] = None
    for m in messages or []:
        if not isinstance(m, dict) or m.get("user") != requester or m.get("bot_id") or m.get("subtype"):
            continue
        has, problem = judge_ip_text(m.get("text"))
        if has:
            latest = (m, problem)  # 메시지는 시간순이다
    if not latest:
        return None, "요청자 본인이 이 스레드에 보낸 IPv4 글이 없음"
    m, problem = latest
    ts = str(m.get("ts") or "")
    if m.get("edited"):
        return None, "고친 글의 IP는 받지 않음(새 답글로 다시 보내야 함)"
    if not SLACK_TS_RE.match(ts):
        return None, "IP 글 번호를 읽지 못함"
    age = now_s - float(ts)
    if age > IP_WINDOW_MIN * 60 or age < -60:
        return None, f"IP 글이 {IP_WINDOW_MIN}분보다 오래됨(새 답글로 다시 보내야 함)"
    if problem:
        return None, problem
    return ts, "요청자 원문 1건"


def _has_ed25519(p: Dict[str, Any]) -> bool:
    """ops-exec opsaccess.ssh_key와 같은 판정: ed25519 공개키 한 줄(base64 68자, 키 머리·32바이트)."""
    m = KEY_RE.match(p.get("ssh_key").strip()) if isinstance(p.get("ssh_key"), str) else None
    if not m:
        return False
    try:
        blob = base64.b64decode(m.group(1), validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(blob) == len(KEY_BLOB_HEAD) + 32 and blob.startswith(KEY_BLOB_HEAD)


def _approvers() -> List[Dict[str, Any]]:
    """화면 승인을 인정하는 사람(ops-exec opsrun.approvers와 같다): approver·admin 역할 사람 중 github_login이 있는 사람."""
    return [p for p in people.people() if p.get("kind") == "human" and p.get("github_login")
            and {"approver", "admin"} & set(p.get("roles") or [])]


def _ts_kst(ts: str) -> str:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).astimezone(ledger.KST).strftime("%H:%M:%S")


# ---------- 1. 요청 ----------
def _reject(rid: str, goal: str, code: str, why: str) -> str:
    def fn(d):
        if d.get("state") == "settled":
            return
        _step(d, TOOL_REQ, goal, f"거절: {why[:60]}")
        d["reject"] = {"reason": code}
        ledger.settle(d, "rejected", f"🚫 거절: {TITLE} — {why}. 부여 0회")
    ledger.update(rid, fn)
    return _err(code, f"🚫 {why}. 부여 0회")


def request(args: Dict[str, Any], **_kw: Any) -> str:
    from . import tools  # 순환 import를 피한다
    rid, ctx, err = tools._rid(args)
    if err:
        return err
    goal = args.get("goal", "")
    minutes = args.get("minutes")
    if minutes is not None:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes not in MINUTES_CHOICES:
            return _err("bad_minutes", f"사용 시간은 {', '.join(map(str, MINUTES_CHOICES))}분 중 하나(최대 4시간). 요청자 원문 값이나 버튼 답만",
                        allowed=list(MINUTES_CHOICES))
    data = ledger.load(rid)
    if data and data.get("access"):
        ac = data["access"]
        return _ok(request_id=rid, status="already_requested", run=ac.get("run"),
                   note="이 스레드는 이미 접근을 요청했다. 같은 요청은 다시 보내지 않는다. 결과는 ops_access_status로 본다")
    actor = ctx.get("actor") or ""
    if data and data.get("requester") and actor != data.get("requester"):
        # 다른 사람의 답글 턴이 요청자의 요청을 진행시키지 못하게(검토 M3). 장부는 그대로 둔다
        return _err("not_requester", "이 스레드의 요청자 본인만 접근 요청을 이어 갈 수 있다. 다른 사람은 새 메시지로 따로 요청. 부여 0회")
    opener = exectools._thread_author(ctx, None)  # 장부가 아니라 Slack 첫 글(첫 턴이면 보낸 사람)로 본다(검토 M3)
    if not opener:
        return _err("thread_unreadable", "스레드를 연 사람을 확인하지 못함. 부여 0회")
    if people.has_role(opener, "alert"):
        return _err("alert_thread", "알람 스레드에서는 접근을 요청할 수 없다. 새 메시지로 요청할 것. 부여 0회")
    if (data and data.get("kind") not in (None, KIND) and data.get("state") != "settled"
            and not all(s.get("tool") == "clarify" for s in data.get("steps") or [])):
        return _err("change_in_progress", "이 스레드는 다른 요청이 진행 중이다. 접근은 새 메시지로 따로 요청한다. 부여 0회")
    if data and ((data.get("ip") or {}).get("registered") or data.get("pr")):
        return _err("fake_flow", "이 스레드는 옛 시연 경로로 진행된 요청이다. 새 메시지로 다시 요청할 것. 부여 0회")
    if opener != actor:
        # 남의 스레드에서는 장부를 만들지 않는다: 만들면 그 스레드 주인이 자기 요청을 못 하게 된다(재검토)
        return _err("not_thread_owner", "스레드를 연 사람만 그 스레드에서 접근을 요청할 수 있다. 새 메시지로 따로 요청. 부여 0회")
    data, err = tools._open(rid, ctx, KIND)
    if err:
        return err
    if tools._closed(data):
        return _err("settled", "이미 끝난 요청", outcome=(data.get("settled") or {}).get("outcome"))
    if data.get("requester") != actor:
        # 읽은 뒤 다른 사람의 턴이 장부를 먼저 만든 경우(재검토)
        return _err("not_requester", "이 스레드의 요청자 본인만 접근 요청을 이어 갈 수 있다. 다른 사람은 새 메시지로 따로 요청. 부여 0회")
    requester = data["requester"]
    if opener != requester:
        return _reject(rid, goal, "not_thread_owner", "스레드를 연 사람과 요청자가 다름")
    p = people.find(requester) or {}
    if p.get("kind") != "human" or "requester" not in (p.get("roles") or []):
        return _reject(rid, goal, "not_a_requester", "요청 권한(requester)이 있는 사람만 접근을 요청할 수 있음")
    if not ALIAS_RE.match(str(p.get("key") or "")):
        return _reject(rid, goal, "bad_alias", "신원 대응표의 요청자 key가 IP 별칭 형식이 아님. 운영자 확인")
    if not _has_ed25519(p):
        return _reject(rid, goal, "no_ssh_key", "신원 대응표에 요청자의 ed25519 공개키(ssh_key)가 없거나 형식이 틀림. 운영자에게 공개키 등록을 요청")
    if not _approvers():
        return _reject(rid, goal, "no_approver", "신원 대응표에 화면 승인자(approver·admin, GitHub 로그인 있음)가 없음")
    try:
        age_min = (time.time() - float(data.get("thread_ts") or 0)) / 60
    except (TypeError, ValueError):
        age_min = float("inf")
    if age_min > THREAD_FRESH_MIN:
        return _reject(rid, goal, "thread_too_old", f"요청 스레드 첫 글이 {THREAD_FRESH_MIN}분보다 오래됨. {waits.REQUEST_AGAIN}")

    if minutes is None:
        minutes = (data.get("access_pending") or {}).get("minutes")
    elif (data.get("access_pending") or {}).get("minutes") != minutes:
        ledger.update(rid, lambda d: d.__setitem__("access_pending", {"minutes": minutes}))

    ip_ts, why = find_ip_message(data["chat_id"], data["thread_ts"], requester)
    if not ip_ts:
        def ask_ip(d):
            if d.get("state") == "settled":
                return None
            cur = d.get("asking") or {}
            if cur.get("what") == "ip_reply":
                return cur
            _step(d, TOOL_REQ, goal, "IP 답글 기다림")
            return waits.start(d, "ip_reply", IP_REPLY_MIN)
        asking = ledger.update(rid, ask_ip)
        if not asking:
            return _err("settled", "이미 끝난 요청")
        return _ok(request_id=rid, status="need_ip", reason=why, reply_by_kst=waits.deadline_kst(asking),
                   reply_limit_min=int(asking["limit_min"]),
                   note="[IP 요청] 서식으로 쓰고 턴을 끝낸다. reason이 '없음'이 아니면 그 이유를 한 줄 덧붙인다. "
                        "reply_by_kst·reply_limit_min을 그대로 쓸 것. IP를 직접 묻거나 되풀이하지 않는다")
    if minutes is None:
        def ask_minutes(d):
            waits.clear(d, "ip_reply")
            _step(d, TOOL_REQ, goal, "IP 글 확인, 사용 시간 묻기")
        ledger.update(rid, ask_minutes)
        return _ok(request_id=rid, status="need_minutes", choices=["30분", "1시간", "2시간", "4시간"],
                   note="clarify로 사용 시간을 묻는다. 선택지는 정확히 \"30분\", \"1시간\", \"2시간\", \"4시간\". "
                        "답을 받으면 minutes(30·60·120·240)로 이 툴을 다시 부른다")
    return _dispatch(rid, goal, int(minutes), ip_ts)


def _dispatch(rid: str, goal: str, minutes: int, ip_ts: str) -> str:
    if not ghapp.exec_available():
        ledger.update(rid, lambda d: (_step(d, TOOL_REQ, goal, "실행 경로 키 없음"),
                                      ledger.settle(d, "failed", f"❌ 실패: {TITLE} — 실행 경로가 연결되지 않음. 부여 0회")))
        return _err("exec_unavailable", "실행 경로(hermes-exec 키)가 연결되지 않음. 부여 0회")

    def put(d):
        # 잠금 안에서 다시 본다: 그 사이 취소·마감됐거나 다른 호출이 먼저 보냈으면 아무것도 쓰지 않는다(검토 M1)
        if d.get("state") == "settled" or d.get("access_request") or d.get("access"):
            return False
        d["access_request"] = {"minutes": minutes, "ip_ts": ip_ts}
        d.pop("access_pending", None)
        d["state"] = "running"
        waits.clear(d)
        _step(d, TOOL_REQ, goal, f"접근 요청 {minutes}분(IP 글 위치만 기록)")
        return True
    if not ledger.update(rid, put):
        cur = ledger.load(rid) or {}
        if cur.get("state") == "settled":
            return _err("settled", "이미 끝난 요청(취소·마감). 부여 0회", outcome=(cur.get("settled") or {}).get("outcome"))
        return _ok(request_id=rid, status="already_requested", run=(cur.get("access") or {}).get("run"),
                   note="이 스레드는 이미 접근을 요청했다. 같은 요청은 다시 보내지 않는다. 결과는 ops_access_status로 본다")
    version = int(ledger.load(rid).get("version") or 0)
    sent = statesync.send(rid)
    if statesync.synced_version(rid) < version:
        ledger.update(rid, lambda d: (_step(d, TOOL_REQ, goal, f"요청 상태 보내기 실패({sent})"),
                                      ledger.settle(d, "failed", f"❌ 실패: {TITLE} — 요청 상태를 ops-exec로 보내지 못함. 부여 0회")))
        return _err("sync_failed", f"요청 상태를 ops-exec로 보내지 못함({sent}). 부여 0회")
    try:
        code, body = ghapp.exec_api("POST", f"/repos/{{repo}}/actions/workflows/{WORKFLOW}/dispatches",
                                    {"ref": "main", "inputs": {"request_id": rid, "version": str(version)},
                                     "return_run_details": True})
    except Exception as e:  # 네트워크·키 오류. 메시지에 토큰은 없다
        code, body = 0, {"error": type(e).__name__}
    run = body.get("workflow_run_id") if isinstance(body, dict) else None
    run = str(run) if isinstance(run, int) and not isinstance(run, bool) else None
    if code not in (200, 204):
        ledger.update(rid, lambda d: (_step(d, TOOL_REQ, goal, f"ops-access 호출 실패(HTTP {code})"),
                                      ledger.settle(d, "failed", f"❌ 실패: {TITLE} — 실행 경로 호출 실패. 부여 0회")))
        return _err("dispatch_failed", f"ops-access를 부르지 못함(HTTP {code}). 부여 0회")

    def mark(d):
        if d.get("access"):  # 덮어쓰지 않는다(검토 M1)
            return
        d["access"] = {"run": run, "minutes": minutes, "version": version, "requested_kst": ledger.kst(), "result": None}
        if d.get("state") != "settled":
            waits.start(d, "approval", ACCESS_WAIT_MIN)
        _step(d, TOOL_REQ, goal, f"ops-access 접수(run {run})")
    ledger.update(rid, mark)
    return _ok(request_id=rid, status="queued", run=run, minutes=minutes, ip_message_kst=_ts_kst(ip_ts),
               note="ops-access가 IP를 등록하고 이 스레드에 🔐 승인 카드(확인 코드·승인 링크)를 올린다. 승인자가 30분 안에 승인해야 열리고, "
                    "끝나면 이어보기로 부른다. 직접 기다리지 않는다. 안내에 ip_message_kst(쓴 IP 글의 시각)를 그대로 넣는다")


# ---------- 2. 결과 ----------
def _trusted(c: Dict[str, Any]) -> bool:
    """github-actions가 남기고 고치지 않은 댓글만(ops-exec opsaccess._bot과 같다)."""
    if (c.get("user") or {}).get("login") != BOT:
        return False
    made, changed = c.get("created_at"), c.get("updated_at")
    return not (made and changed and made != changed)


RESULT_RE = re.compile(r"^<!-- ops-access-result:(\{[^\n]*?\}) -->")
ACCEPT_RE = re.compile(r"^<!-- ops-access-accept:(\d+): -->")
REFUSED_RE = re.compile(r"^🚫 접근 부여 거절: (.*?)\. 부여 0회 · run (\d+)")
# finish가 남기는 결과 댓글(표지 없음, 끝에 "· run N · 시각")
FINISH_FAIL_RE = re.compile(r"^((?:⚠️|❌) (?:등록 단계에서 멈춤|승인 단계에서 멈춤|승인은 됐|규칙이 승인값과 다름)[^\n]*?) · run (\d+) · ")


def latest_run(comments: List[Dict[str, Any]]) -> Optional[str]:
    """dispatch 응답에 run 번호가 없었을 때: 이 요청 Issue에 접수 표지를 남긴 마지막 run."""
    run = None
    for c in comments:
        m = ACCEPT_RE.match(c.get("body") or "") if _trusted(c) else None
        if m:
            run = m.group(1)
    return run


def judge(comments: List[Dict[str, Any]], run: str) -> Tuple[str, Dict[str, Any]]:
    """이번 run의 믿을 수 있는 댓글만으로 (상태, 근거). 상태: granted | refused | failed | anomaly | unknown_end |
    granting | waiting_approval | registering | pending."""
    mine = [c.get("body") or "" for c in comments if _trusted(c)]
    for b in mine:
        m = RESULT_RE.match(b)
        if not m:
            continue
        try:
            rec = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(rec, dict) and str(rec.get("run")) == run and rec.get("outcome") == "granted":
            return "granted", rec
    for b in mine:
        m = REFUSED_RE.match(b)
        if m and m.group(2) == run:
            return "refused", {"why": m.group(1)}
    for b in mine:
        if b.startswith(f"<!-- ops-access-denied:{run}:") and "대응표 밖 승인" in b:
            return "anomaly", {"why": "대응표 밖 승인: 부여됐을 수 있어 대조 회수가 지움"}
    for b in mine:
        m = FINISH_FAIL_RE.match(b)
        if m and m.group(2) == run:
            return "failed", {"why": m.group(1)}
    if any(b.startswith(f"<!-- ops-access-notify:{run} -->") for b in mine):
        return "unknown_end", {"why": "ops-access가 끝났는데 결과 기록을 읽지 못함"}
    if any(b.startswith(f"<!-- ops-access-approved:{run}:") for b in mine):
        return "granting", {}
    if any(b.startswith(f"<!-- ops-access-card:{run}:") for b in mine):
        return "waiting_approval", {}
    if any(b.startswith(f"<!-- ops-access-accept:{run}: -->") for b in mine):
        return "registering", {}
    return "pending", {}


def _kst_hm(utc_text: str, fmt: str = "%H:%M") -> Optional[str]:
    try:
        t = dt.datetime.strptime(utc_text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None
    return t.astimezone(ledger.KST).strftime(fmt)


def _hostkey_fp(key: Any) -> Optional[str]:
    """정규형 ed25519 호스트 키의 OpenSSH 지문(SHA256:…). 형식이 아니면 None."""
    m = HOSTKEY_RE.match(key) if isinstance(key, str) else None
    if not m:
        return None
    try:
        blob = base64.b64decode(m.group(1), validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(blob) != len(KEY_BLOB_HEAD) + 32 or not blob.startswith(KEY_BLOB_HEAD):
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def guide_values(rid: str, rec: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """결과 표지에서 접속 안내 값. 모두 형식이 맞고, DB 사용자가 요청 번호와 짝이고, 지문을 다시 계산해 같을 때만."""
    bastion, db, name = rec.get("bastion"), rec.get("db"), rec.get("dbname")
    replica = db.get("replica") if isinstance(db, dict) else None
    key, fp = rec.get("hostkey"), rec.get("hostkey_fp")
    if not (isinstance(bastion, str) and BASTION_RE.match(bastion) and isinstance(replica, str) and DB_RE.match(replica)
            and isinstance(name, str) and DBNAME_RE.match(name) and rec.get("db_user") == "op_" + rid[3:]
            and isinstance(fp, str) and FP_RE.match(fp) and _hostkey_fp(key) == fp):
        return None
    return {"bastion": bastion, "replica": replica, "dbname": name, "hostkey": key, "hostkey_fp": fp}


def guide_lines(rid: str, g: Dict[str, str], expires: str) -> List[str]:
    """접속 안내(ops-exec opsaccess.guide_lines와 같은 글자: 두 저장소 시험이 같은 값을 고정한다). IP·토큰·비밀번호는 없다.
    psql hostaddr의 127.0.0.1(터널 로컬 끝)만 IPv4 모양이다(statesync·ops-state 사본 검사가 이것만 뺀다)."""
    b, rep_, user = g["bastion"], g["replica"], "op_" + rid[3:]
    kh = f"~/.ssh/{rid}.known_hosts"
    opts = f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={kh} -o GlobalKnownHostsFile=/dev/null -o HostKeyAlgorithms=ssh-ed25519"
    return [
        f"① 호스트 키 고정(지문 `{g['hostkey_fp']}`): `printf '%s\\n' '{b} {g['hostkey']}' > {kh}`",
        f"② 터널(열어 둠): `ssh -N -o ExitOnForwardFailure=yes -L 5432:{rep_}:5432 {opts} {rid}@{b}`",
        f"③ 접속(토큰은 15분, 새 접속마다 다시 받음): `PGPASSWORD=\"$(ssh -T {opts} {rid}@{b})\" psql \"host={rep_} "
        f"hostaddr=127.0.0.1 port=5432 sslmode=verify-full sslrootcert={CA_FILE} dbname={g['dbname']} user={user}\"`",
        f"범위: 읽기 복제본 `{rep_}` · 전체 읽기(쓰기 불가) · DB 사용자 `{user}` · 만료 {_kst_hm(expires, '%m-%d %H:%M') or '?'} KST"
        f" · CA 묶음은 플랫폼 저장소 `ops/access/{CA_FILE}`",
    ]


def granted_summary(rid: str, run: str, minutes: Any, rec: Dict[str, Any]) -> Tuple[str, str, str]:
    """(결과, 장부 결과 칸, 결과물). IP·토큰·비밀번호는 없다. 접속 안내는 값이 모두 맞을 때만 쓴다.
    안내가 없으면(bastion이 꺼졌거나, 접속 정보·호스트 키를 못 읽었거나 맞지 않음) '열림'이라 단정하지 않는다(검토 M2).
    결과물은 여러 줄이다: 첫 줄이 상태(ops-state가 굵게), 나머지가 안내."""
    exp = rec.get("expires") if isinstance(rec.get("expires"), str) and EXPIRES_RE.match(rec.get("expires") or "") else ""
    hm = _kst_hm(exp) if exp else None
    until = f"만료 {hm} KST" if hm else "만료는 승인한 시간대로"
    span = f"({minutes}분)" if isinstance(minutes, int) and not isinstance(minutes, bool) else ""
    g = guide_values(rid, rec)
    if not g or not exp:
        return ("partial", "partial",
                f"⚠️ 일부만 완료: {TITLE} — 접근 규칙은 부여됐지만 접속 안내 값(bastion·복제본 주소·DB 이름·호스트 키)이 없거나 맞지 않음"
                f"(bastion이 꺼졌거나 바꿔 만든 직후일 수 있음). 쓸 수 없는 접근일 수 있어 운영자 확인 필요 · "
                f"규칙·DB 계정은 {until}{span}에 자동으로 닫힘 — run {run}")
    head = (f"✅ {TITLE} 열림: 요청 `{rid}` · DB 사용자 `op_{rid[3:]}` · {until}{span} · "
            f"만료되면 규칙·계정·세션이 자동으로 닫힘 — run {run}")
    return ("success", "granted", "\n".join([head] + guide_lines(rid, g, exp)))


def status(args: Dict[str, Any], **_kw: Any) -> str:
    from . import tools  # 순환 import를 피한다
    rid, _ctx, err = tools._rid(args)
    if err:
        return err
    goal = args.get("goal", "")
    data = ledger.load(rid)
    if data and data.get("access_request") and not data.get("access") and data.get("state") != "settled":
        # 접수(access_request) 뒤 run 기록 전에 Hermes가 멈춘 경우: Issue의 접수 표지로 이어 본다(재검토).
        # 이렇게 하지 않으면 request는 already_requested, status는 not_requested로 서로를 가리킨다
        req = data["access_request"]

        def adopt(d):
            if not d.get("access") and d.get("state") != "settled":
                d["access"] = {"run": None, "minutes": req.get("minutes"), "version": d.get("version"),
                               "requested_kst": None, "result": None}
                waits.start(d, "approval", ACCESS_WAIT_MIN)
        ledger.update(rid, adopt)
        data = ledger.load(rid)
    if not data or not data.get("access"):
        if data and data.get("kind") == KIND and data.get("state") != "settled":
            return _ok(request_id=rid, status="not_requested", note="아직 ops-access에 접수하지 않았다. ops_access_request로 이어 간다")
        return _err("no_access", "이 스레드에는 접근 요청이 없음")
    ac = data["access"]
    if data.get("state") == "settled":
        return _ok(request_id=rid, status=ac.get("result") or (data.get("settled") or {}).get("outcome"),
                   run=ac.get("run"), final=True, note="이미 끝난 요청. 🏁 로그 끝 한 줄만 쓸 것")
    issue = exectools._find_issue(rid)
    if not issue:
        return _ok(request_id=rid, status="pending", run=ac.get("run"), note="요청 상태 Issue가 아직 없음. 한 줄로 알리고 끝낸다")
    comments = exectools._comments(issue["number"])
    run = ac.get("run") or latest_run(comments)
    if not run:
        return _ok(request_id=rid, status="pending", run=None,
                   note="ops-access가 아직 접수하지 않았다(대기열). 한 줄로 알리고 끝낸다. 끝나면 이어보기로 부른다")
    if not ac.get("run"):
        ledger.update(rid, lambda d: d["access"].__setitem__("run", run))
    state, info = judge(comments, run)
    if state in ("pending", "registering", "waiting_approval", "granting"):
        word = {"pending": "접수 전", "registering": "IP 등록 중", "waiting_approval": "승인 대기(승인 카드의 링크)",
                "granting": "승인됨, 부여·확인 중"}[state]
        return _ok(request_id=rid, status=state, run=run,
                   note=f"아직 끝나지 않음({word}). 한 줄로 알리고 끝낸다. 끝나면 ops-access가 이어보기로 부른다")
    minutes = ac.get("minutes")
    result = state
    if state == "granted":
        outcome, result, summary = granted_summary(rid, run, minutes, info)
    elif state == "refused":
        why = info["why"]
        if MAYBE_GRANTED in why or "대조 회수" in why:  # 늦은 승인·정리 실패와 겹침: '부여 0회'라고 쓰지 않는다(검토 L1)
            outcome, result = "failed", "failed"
            summary = f"❌ 실패: {TITLE} — {why}. 부여됐을 수 있어 대조 회수가 지움 — 운영자 확인 — run {run}"
        elif why.startswith("화면 승인 만료"):
            outcome, result = "expired", "expired"
            summary = f"⌛ 시간 초과: {TITLE} — {why}. 부여 0회 · {waits.REQUEST_AGAIN} — run {run}"
        else:
            outcome, summary = "rejected", f"🚫 거절: {TITLE} — {why}. 부여 0회 — run {run}"
    elif state == "anomaly":
        outcome, summary = "failed", f"❌ 실패: {TITLE} — {info['why']}. 운영자가 확인해야 함 — run {run}"
    elif state == "failed":
        outcome, summary = "failed", f"{info['why']} — run {run}"
    else:
        outcome, summary = "failed", f"⚠️ 확인 못 함: {TITLE} — {info['why']}. ops-exec run {run} 기록을 운영자가 확인 — run {run}"

    def fin(d):
        if d.get("state") == "settled":
            return
        d["access"]["result"] = result
        _step(d, TOOL_STATUS, goal, f"결과 {state}")
        ledger.settle(d, outcome, summary)
    ledger.update(rid, fin)
    return _ok(request_id=rid, status=state, run=run, final=True,
               note="요청이 닫혔다. 결과물(접속 안내 포함)은 ops-report가 게시한다. 🏁 로그 끝 한 줄만 쓸 것")


def _schema(name: str, description: str, props: Dict[str, Any], required=("goal",)) -> Dict[str, Any]:
    props = dict(props)
    props["goal"] = {"type": "string", "description": "진행 로그에 보일 짧은 단계명. 예: \"1/2 접근 요청\". IP·비밀값 금지"}
    props["request_id"] = {"type": "string", "description": "선택. 서버가 채널과 스레드로 다시 계산해 대조한다"}
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": list(required),
                           "additionalProperties": False}}


TOOLS = [
    (TOOL_REQ, _schema(
        TOOL_REQ,
        "prod DB(RDS) 읽기 복제본 임시 접근을 요청한다(실제 경로: ops-exec ops-access → 화면 승인 → bastion SSH 터널). "
        "IP 인자는 없다. 접속 IP는 서버가 요청자 본인의 Slack 글에서 직접 찾는다. 같은 스레드에서 IP 답글·시간 답을 받을 때마다 다시 부른다.",
        {"minutes": {"type": "integer", "enum": list(MINUTES_CHOICES),
                     "description": "사용 시간(분). 요청자 원문이나 버튼 답의 값만. 모르면 빼고 부른다"}}), request, "🔐"),
    (TOOL_STATUS, _schema(
        TOOL_STATUS,
        "이 스레드의 prod DB 접근 요청(ops-access) 결과를 읽는다. 끝났으면 요청을 닫는다. 이어보기를 받았거나 요청자가 상태를 물을 때 한 번만 부른다.",
        {}), status, "🔐"),
]
