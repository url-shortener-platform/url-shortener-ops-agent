"""자동 사슬(5단계-4, 설계 P7·I3·결정 6). 알람 → 시작 알림 → 정해진 조치(ops-run) → 복구 검증 → 결과.

문은 기계가 정한다(LLM은 이 툴을 부르기만 하고, 원인 판단은 문이 아니다):
1. 스레드 첫 글을 Slack에서 직접 읽어 작성자가 알람 봇(대응표 역할 alert)이고 "🚨 알람 발생" 글인지 본다.
   사용자 계정이 같은 모양으로 쓴 글은 여기서 멈춘다.
2. 글의 지문(fingerprint)으로 Alertmanager에서 그 알람이 지금 활성(active)인지 확인한다. 묵음·해소된 알람은 조치하지 않는다.
3. 고정 대응표(TABLE, ops-exec catalog auto_chain과 같은 내용)에 있는 알람만 정해진 조치 하나로.
   늘 호출 카드(ALWAYS_PAGE: I9 HighErrorRate, api 전체 다운 OpsApiDown)는 조치 없이 이 툴이 코드로 바로 비상 호출한다
   (5-6 결정 4, 6-3g 결정). LLM은 원인 보고만.
3-1. 60분 안 세 번째 재발(같은 조치·대상이 ops-run 실행 장부에 2번)이면 시작 알림·조치 없이 바로 코드로 호출한다
   (설계 I8, 5-6 결정 2). 장부를 못 읽으면 그대로 진행하고 ops-run check가 같은 검사로 거절한다(정본).
4. 같은 지문·시작 시각은 한 번만(이 Mac의 색인). 실행 쪽 장부도 다시 막는다(정본).
5. 시작 알림(알람·조치·원상 복구 여부·요청 번호·지문)을 스레드에 먼저 올리고, 올라간 경우에만 ops-run을 부른다.
   알림이 실패하면 조치 0회로 멈추고 바로 비상 호출한다. ops-run check도 Slack에서 이 알림을 다시 확인한다.
0. 클러스터는 채널이 정한다(clusters, 6단계-3f 결정 ㉣). 글의 위치 줄이나 알람의 cluster_id가 채널의 클러스터와 다르면 조치 0회로
   바로 비상 호출한다. 대응표 행의 clusters에 없는 클러스터의 알람은 조치하지 않는다(lab 조치가 prod 알람으로 돌지 않게).
6. PR 표(PR_TABLE, 6단계-3h)의 알람은 실행 대신 값 PR을 연다: OpsVolumeUsageHigh → Loki 볼륨 증설 PR. 1·2·4·0번 문은 같고,
   열린 증설 PR·24시간 안 증설·상한·알람 글 뒤 60분을 더 본다. 늘릴 값도 코드가 정한다. 병합은 소유자가 한다.
조치 결과는 ops_exec_run_status가 읽는다. 실패·검증 실패·상한 거절이면 그 툴이 코드로 비상 호출한다.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import clusters, context, exectools, ghapp, ledger, oncalltools, people, readtools, slackread

TABLE: Dict[str, Dict[str, Any]] = {
    "OpsApiMemoryHigh": {"card": "I8", "playbook": "rolling-restart", "args": {"target": "api"}, "title": "api 재시작",
                         "revert": "되돌릴 것 없음(파드만 새로 뜸, 설정 변경 없음)", "limit": (2, 60),
                         "clusters": ("ops-lab", "urlshortener")},
    "OpsTargetDown": {"card": "I10", "playbook": "monitoring-agents", "args": {"target": "bastion"},
                      "title": "dev-bastion node_exporter 재배포",
                      "revert": "되돌릴 것 없음(같은 버전 node_exporter 다시 설치·재시작)", "limit": (2, 60), "clusters": ("ops-lab",)},
}
# clusters = 이 조치의 실행 경로가 있는 클러스터(ops-exec catalog auto_chain의 clusters와 같게). prod(urlshortener)는
# ops-exec의 pre-prod → act-prod → verify-prod(6단계-3g)로 돈다. dev-bastion은 lab에만 있어 OpsTargetDown은 lab만이다.
# limit = ops-exec catalog의 같은 playbook 상한(횟수, 분). 정본은 ops-run이고 여기서는 시작 알림을 아끼려고 미리 본다.
# 알람이 스스로 코드 수정·IP 차단을 시작하지 않으므로 늘 사람에게. 준비된 api 파드 0(OpsApiDown)은 재시작으로 풀리지 않는 원인
# (이미지·설정·DB·노드)이 많고 서비스가 이미 멈춘 상태라 20분 바닥 경로를 기다리지 않고 바로 부른다(6-3g 결정, 12-22).
ALWAYS_PAGE: Dict[str, str] = {"HighErrorRate": "I9", "OpsApiDown": "api 전체 다운"}
# 값 PR을 여는 알람. labels는 값 파일이 정하는 볼륨이다: 다른 PVC의 알람이면 이 PR로 풀리지 않는다.
PR_TABLE: Dict[str, Dict[str, Any]] = {
    "OpsVolumeUsageHigh": {"card": "I7", "title": "Loki 볼륨 증설 PR", "clusters": ("urlshortener",),
                           "labels": {"namespace": "monitoring", "persistentvolumeclaim": "storage-loki-0"}},
}
LEDGER_TITLE = "[ops-run 실행 장부]"
LEDGER_BOT = "github-actions[bot]"
LEDGER_RE = re.compile(r"<!-- ops-run-ledger:(\{.*?\}) -->")
# Slack은 저장할 때 🚨를 :rotating_light:로 바꾼다(12-15 실물에서 확인). 두 모양 모두 받는다.
FIRING_RE = re.compile(r"(?:🚨|:rotating_light:) 알람 발생: ([A-Za-z][A-Za-z0-9_]{0,59})\*")
FP_RE = re.compile(r"지문:\*?\s*`?([0-9a-f]{16})`?")
LOC_RE = re.compile(r"위치:\*?[^\n]*·[ \t]*([a-z0-9][a-z0-9-]{0,62})[ \t]*(?:\n|$)")  # 위치 줄 끝의 cluster_id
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


def _index_claim(key: str, rid: str, write: bool = True) -> Optional[str]:
    """지문|시작 시각 → 요청 번호 색인. 이미 다른 요청이 가졌으면 그 번호, 아니면 rid를 적고 None. write=False면 보기만."""
    d = ledger.home()
    d.mkdir(parents=True, exist_ok=True)
    path, lock = d / "autochain.json", d / "autochain.lock"
    with open(lock, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if data.get(key) and data[key] != rid:
                return data[key]
            if not write:
                return None
            data[key] = rid
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return None
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _index_release(key: str, rid: str) -> None:
    """색인을 지운다(rid가 가진 것만). 조치가 끝내 없었던 알람이 다시 오면 새로 해 볼 수 있게."""
    d = ledger.home()
    path = d / "autochain.json"
    with open(d / "autochain.lock", "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if data.get(key) == rid:
                del data[key]
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _iso(v: Any) -> Optional[dt.datetime]:
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d{1,9})?(Z|[+-]\d\d:\d\d)", str(v or "").strip())
    if not m:
        return None
    return dt.datetime.fromisoformat(m.group(1) + ("+00:00" if m.group(2) == "Z" else m.group(2)))


def recent_runs(playbook: str, key: str, window_min: int, now: Optional[dt.datetime] = None,
                cluster: str = clusters.LAB.id) -> List[Dict[str, Any]]:
    """ops-run 실행 장부(github-actions 댓글만)에서 window_min분 안 같은 클러스터·playbook·대상의 실행 표시. 못 읽으면 예외.
    cluster 칸이 없는 기록은 6-3g 전의 lab 실행이다(ops-run rec_cluster와 같은 규칙)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    since = (now - dt.timedelta(minutes=window_min + 5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    code, items = ghapp.exec_api("GET", "/repos/{repo}/issues?labels=ops-run-ledger&state=open&per_page=10")
    led = [it for it in (items or []) if code == 200 and it.get("title") == LEDGER_TITLE]
    if not led:
        raise RuntimeError(f"실행 장부를 찾지 못함(HTTP {code})")
    out: List[Dict[str, Any]] = []
    for page in range(1, 6):
        code, cs = ghapp.exec_api("GET", f"/repos/{{repo}}/issues/{led[0]['number']}/comments?since={since}&per_page=100&page={page}")
        if code != 200:
            raise RuntimeError(f"실행 장부 댓글 HTTP {code}")
        for c in cs or []:
            m = LEDGER_RE.search(c.get("body") or "") if (c.get("user") or {}).get("login") == LEDGER_BOT else None
            if not m:
                continue
            try:
                e = json.loads(m.group(1))
            except ValueError:
                continue
            t = _iso(e.get("at"))
            if (e.get("cluster") or clusters.LAB.id) == cluster and e.get("playbook") == playbook and e.get("key") == key \
                    and t and dt.timedelta(0) <= now - t < dt.timedelta(minutes=window_min):
                out.append(e)
        if len(cs or []) < 100:
            break
    return out


def notice_text(rid: str, name: str, row: Dict[str, Any], fp: str, cl: clusters.Cluster = clusters.LAB) -> str:
    """대상 줄의 클러스터는 ops-run이 다시 읽어 실제 조치 대상과 대조한다(없으면 lab으로 본다)."""
    where = f"lab(dev) `{cl.id}`" if cl is clusters.LAB else f"🔴 *prod* EKS `{cl.id}`"
    return (f"⏸ *{NOTICE_WORD}: {row['title']}*\n\n"
            f"*알람:* {name} (카드 {row['card']}) · 지문 `{fp}`\n"
            f"*대상:* {where}\n"
            f"*조치:* `{row['playbook']}` {row['args'].get('target', '')} — 정해진 대응표로 고름(AI 판단 아님)\n"
            f"*원상 복구:* {row['revert']}\n"
            f"*검증:* 조치 뒤 합성 요청·최근 2분 알람 조건·오류 로그. 실패하면 바로 비상 호출\n"
            f"*실행:* 이 환경의 스위치가 자동이면 바로 실행. 제안 모드(스위치·오판 2회)면 🔐 승인 카드에서 승인한 뒤에만 실행\n"
            f"*요청:* {rid}")


def _page(name: str, thread: str, reason: str, summary: str, cl: clusters.Cluster) -> Dict[str, Any]:
    try:
        return json.loads(oncalltools.send("trigger", name, thread, reason, summary, cl))
    except Exception as e:  # 호출까지 실패하면 그대로 알린다(20분 바닥 경로는 남음)
        return {"ok": False, "error": type(e).__name__}


def _mismatch(rid: str, name: str, thread: str, cl: clusters.Cluster, seen: str) -> str:
    """채널의 클러스터와 알람의 클러스터가 다르다: 라우팅이 섞였거나 꾸민 글이다. 조치 0회로 사람을 부른다."""
    paged = _page(name, thread, "cluster_mismatch", f"{name}: 채널은 {cl.id}인데 알람은 {seen} — 조치 0회, 알람 경로 확인 필요", cl)
    return exectools._ok(request_id=rid, status="cluster_mismatch", alertname=name, channel_cluster=cl.id, alert_cluster=seen,
                         paged=bool(paged.get("ok")), page_sent=paged.get("sent"),
                         page_note=paged.get("note") or paged.get("message") or paged.get("error"),
                         note=f"이 채널은 {cl.id}인데 알람은 {seen}이라 조치 없이 코드가 비상 호출했다. ops_page_oncall을 다시 부르지 않는다. "
                              "원인 분석은 하지 않는다(다른 클러스터의 자료를 읽게 됨)")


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
    name, cl = m.group(1), clusters.for_channel(chat)
    loc = LOC_RE.search(text)
    if loc and loc.group(1) != cl.id:
        return _mismatch(rid, name, thread, cl, loc.group(1))
    row = TABLE.get(name) or PR_TABLE.get(name)
    if not row and name in ALWAYS_PAGE:
        return _always_page(rid, name, text, thread, cl)
    if not row:
        return exectools._ok(request_id=rid, status="no_action", alertname=name,
                             note="자동 조치 대응표 밖(I7·I8·I10만). 원인 분석 규칙대로 한다(I9는 비상 호출)")
    if cl.id not in row["clusters"]:
        return exectools._ok(request_id=rid, status="no_action", alertname=name, card=row["card"], channel_cluster=cl.id,
                             note=f"{cl.title}에는 이 카드의 자동 조치 경로가 아직 없음. 조치 0회, 원인 분석만 한다"
                                  "(20분 안에 안 풀리면 Alertmanager가 비상 호출)")
    f = FP_RE.search(text)
    if not f:
        return exectools._err("no_fingerprint", "알람 글에 지문이 없음. 조치 0회. 원인 분석 뒤 사람이 판단(필요하면 비상 호출)")
    fp = f.group(1)
    try:
        am = readtools._get(f"{cl.am}/api/v2/alerts", cluster=cl)
    except Exception as e:
        return exectools._err("alertmanager_unreadable", f"Alertmanager를 읽지 못함({type(e).__name__}). 조치 0회")
    hit = [a for a in am if a.get("fingerprint") == fp and (a.get("labels") or {}).get("alertname") == name
           and (a.get("status") or {}).get("state") == "active"]
    if not hit:
        return exectools._err("not_active", "그 알람이 지금 활성이 아님(풀렸거나 묵음). 조치 0회")
    seen = str((hit[0].get("labels") or {}).get("cluster_id") or "")
    if seen != cl.id:
        return _mismatch(rid, name, thread, cl, seen or "이름표 없음")
    starts = str(hit[0].get("startsAt") or "")
    data = ledger.load(rid)
    if name in PR_TABLE:
        return _volume_pr(rid, name, row, fp, starts, hit[0].get("labels") or {}, data, dict(ctx, actor=author), cl, goal)
    if data and (data.get("exec") or data.get("exec_request")):
        ex = data.get("exec") or {}
        return exectools._ok(request_id=rid, status="already_requested", run=ex.get("run"),
                             note="이 알람 스레드는 이미 자동 조치를 요청했다. 결과는 ops_exec_run_status")
    other = _index_claim(f"{fp}|{starts}", rid)
    if other:
        return exectools._ok(request_id=rid, status="duplicate", alertname=name, first_request=other,
                             note=f"같은 알람(지문 {fp})은 {other}에서 이미 조치함. 이 스레드에서는 조치하지 않는다")
    count, window = row["limit"]
    try:
        prev = recent_runs(row["playbook"], row["args"]["target"], window, cluster=cl.id)
    except Exception:
        prev = []  # 못 읽으면 ops-run check가 같은 검사로 거절한다(정본)
    if len(prev) >= count:
        runs = ", ".join(str(e.get("run")) for e in prev[-count:])
        paged = _page(name, thread, "repeat_limit",
                      f"{name}: {window}분 안 {len(prev) + 1}번째 재발 — 자동 조치 없이 호출({row['title']} 이미 {len(prev)}회)", cl)
        return exectools._ok(request_id=rid, status="recurrence_limit", alertname=name, card=row["card"],
                             previous_runs=runs, paged=bool(paged.get("ok")), page_sent=paged.get("sent"),
                             page_note=paged.get("note") or paged.get("message") or paged.get("error"),
                             note=f"{window}분 안 {len(prev) + 1}번째 재발이라 시작 알림·조치 없이 코드가 비상 호출했다(설계 I8). "
                                  "ops_page_oncall을 다시 부르지 않는다. 원인 분석은 보고만 한다")
    try:
        ts = (_post or _slack_post)(chat, thread, notice_text(rid, name, row, fp, cl))
    except Exception as e:
        paged = _page(name, thread, "action_failed", f"{name}: 자동 조치 시작 알림을 올리지 못해 조치 0회", cl)
        return exectools._err("notice_failed", f"시작 알림을 올리지 못함({type(e).__name__}). 조치 0회", paged=paged.get("ok", False))
    auto = {"origin": "auto-chain", "alertname": name, "fingerprint": fp, "starts_at": starts, "notice_ts": ts}
    req_ctx = dict(ctx, actor=author)  # 요청자는 스레드 첫 글의 알람 봇(실행 쪽이 Slack에서 다시 확인)
    out = json.loads(exectools.request(rid, req_ctx, row["playbook"], goal, _opener(), dict(row["args"]), auto=auto))
    if not out.get("ok"):
        paged = _page(name, thread, "action_failed", f"{name}: 자동 조치를 부르지 못함({out.get('error')})", cl)
        out["paged"] = paged.get("ok", False)
    else:
        out.update(alertname=name, notice_ts=ts,
                   note="시작 알림을 올리고 ops-run을 불렀다. 결과는 ops-report가 이 스레드로 이어보기를 보낸다")
    return json.dumps(out, ensure_ascii=False)


def _volume_pr(rid: str, name: str, row: Dict[str, Any], fp: str, starts: str, labels: Dict[str, Any],
               data: Optional[Dict[str, Any]], ctx: Dict[str, str], cl: clusters.Cluster, goal: str) -> str:
    """볼륨 알람 → 증설 PR 하나(I7·C3). 문은 auto_chain이 이미 봤다. PR을 열지 못하면 조치 0회이고, 이유에 따라 코드로 호출한다."""
    from . import changetools  # 순환 import를 피한다
    if data and data.get("volume"):
        pr = (data.get("change") or {}).get("pr")
        if not pr and data.get("settled"):  # 앞에서 열지 못했다. 그때의 호출이 실패했을 수 있어 다시 부른다(10분 안이면 한 번으로 묶임)
            why = "이 스레드에서 증설 PR을 열지 못했음"
            paged = _page(name, ctx["thread"], "action_failed", f"{name}: {why}", cl)
            return exectools._ok(request_id=rid, alertname=name, card=row["card"], status="pr_failed", reason=why, paged=bool(paged.get("ok")),
                                 page_sent=paged.get("sent"), page_note=paged.get("note") or paged.get("message") or paged.get("error"),
                                 note=f"{why}. 코드가 비상 호출했다. ops_page_oncall을 다시 부르지 않는다. 다음 알람 글에서 새로 연다")
        return exectools._ok(request_id=rid, status="already_requested", pr=pr, paged=False,
                             note="이 알람 스레드는 이미 증설 PR을 요청했다." + (f" 상태는 ops_github_pr_status(pr={pr})" if pr else ""))
    base = {"request_id": rid, "alertname": name, "card": row["card"]}
    open_before = float(ctx["thread"]) + changetools.LOKI_OPEN_S - changetools.LOKI_OPEN_MARGIN_S
    if ledger.now().timestamp() > open_before:
        # 호출하지 않는다: 60분이 지났으면 20분 바닥 경로가 이미 불렀다. 색인도 잡지 않아 다음 알람 글에서 새로 연다
        return exectools._ok(**base, status="too_late", paged=False,
                             note="알람 글이 올라온 지 60분이 지나 이 스레드에서는 증설 PR을 열지 않는다(열어도 병합 뒤 확인이 거절됨). "
                                  "20분 바닥 경로가 이미 호출했다. 알람이 다시 오면 그 스레드에서 연다")
    index = f"{fp}|{starts}"
    other = _index_claim(index, rid)
    if other:
        return exectools._ok(**base, status="duplicate", first_request=other, paged=False,
                             note=f"같은 알람(지문 {fp})은 {other}에서 이미 처리함. 이 스레드에서는 PR을 열지 않고, 지금 비상 호출하지 않는다")
    wrong = [k for k, v in row["labels"].items() if labels.get(k) != v]
    if wrong:
        res = {"stop": "failed", "why": f"이 PR이 늘리는 볼륨({row['labels']['persistentvolumeclaim']})의 알람이 아님({', '.join(wrong)})"}
    else:
        res = changetools.open_loki_pr(rid, ctx, {"alertname": name, "index": index}, goal, open_before)
    stop, why = res["stop"], res.get("why")
    if not stop:
        got = res["result"]
        return exectools._ok(**base, status="pr_opened", pr=got["pr"], url=got["url"], summary=got["summary"],
                             approval=got["approval"], apply=got["apply"], paged=False,
                             note="증설 PR을 열었다. 소유자가 승인·병합해야 커지고, 되돌릴 수 없다. 검사(1~3분)가 끝나면 이어보기로 "
                                  "ops_github_pr_status를 부른다. 지금 비상 호출하지 않는다(20분 안에 안 풀리면 Alertmanager가 부름)")
    if stop in ("pr_open", "failed"):  # 이 알람으로 한 일이 없다. 다음 알람 글에서 다시 해 볼 수 있게 색인을 돌려준다
        _index_release(index, rid)
    if stop == "pr_open":
        return exectools._ok(**base, status="pr_open", pr=res["pr"], paged=False,
                             note=f"{why}. 새로 열지 않는다. 지금 비상 호출하지 않는다(20분 안에 안 풀리면 Alertmanager가 부름)")
    paged = _page(name, ctx["thread"], "action_failed" if stop == "failed" else "repeat_limit",
                  f"{name}: {why} — 증설 PR 없이 호출", cl)
    return exectools._ok(**base, status={"cap": "volume_cap", "recent": "volume_recent", "failed": "pr_failed"}[stop], reason=why,
                         paged=bool(paged.get("ok")), page_sent=paged.get("sent"),
                         page_note=paged.get("note") or paged.get("message") or paged.get("error"),
                         note=f"{why}. 증설 PR을 열지 않고 코드가 비상 호출했다. ops_page_oncall을 다시 부르지 않는다. "
                              + ("로그가 갑자기 늘었는지 원인 분석에서 본다" if stop == "recent" else "원인 분석은 보고만 한다"))


def _always_page(rid: str, name: str, text: str, thread: str, cl: clusters.Cluster) -> str:
    """늘 호출 카드(I9·api 전체 다운): 알람 봇 스레드의 활성 알람이면 조치 없이 코드로 바로 호출. 같은 지문·시작 시각은 한 번만.
    Alertmanager를 못 읽어 시작 시각을 모르면 중복 색인을 쓰지 않는다: 지문만으로 묶으면 다음 장애의 호출이 빠진다
    (EKS는 자격 만료·AWS 꺼짐 때 늘 이렇다). 같은 스레드의 반복은 oncalltools가 10분 동안 막는다."""
    f = FP_RE.search(text)
    starts, fp = "", f.group(1) if f else ""
    if fp:
        try:
            am = readtools._get(f"{cl.am}/api/v2/alerts", cluster=cl)
        except Exception:
            am = None  # 못 읽으면 호출한다(늘 호출 카드: 빠뜨리는 쪽이 더 나쁘다)
        if am is not None:
            hit = [a for a in am if a.get("fingerprint") == fp and (a.get("labels") or {}).get("alertname") == name]
            if not any((a.get("status") or {}).get("state") == "active" for a in hit):
                return exectools._err("not_active", "그 알람이 지금 활성이 아님(풀렸거나 묵음). 호출 안 함")
            starts = str(hit[0].get("startsAt") or "")
        other = _index_claim(f"{fp}|{starts}", rid, write=False) if starts else None
        if other:
            return exectools._ok(request_id=rid, status="duplicate", alertname=name, first_request=other,
                                 note=f"같은 알람(지문 {fp})은 {other}에서 이미 호출함. 다시 부르지 않는다")
    paged = _page(name, thread, "always_page", f"{name}(카드 {ALWAYS_PAGE[name]}): 자동 조치 없는 카드라 사람 확인 필요", cl)
    if starts and paged.get("ok"):  # 호출이 된 뒤에만 적는다(실패한 호출이 다음 스레드의 호출을 막지 않게)
        _index_claim(f"{fp}|{starts}", rid)
    return exectools._ok(request_id=rid, status="paged", alertname=name, card=ALWAYS_PAGE[name],
                         paged=bool(paged.get("ok")), page_sent=paged.get("sent"),
                         page_note=paged.get("note") or paged.get("message") or paged.get("error"),
                         note=f"자동 조치 없는 카드({ALWAYS_PAGE[name]})라 코드가 비상 호출했다. ops_page_oncall을 다시 부르지 않는다. "
                              "원인 분석 결과를 보고하고 첫 줄에 호출 결과를 쓴다")


def _opener():
    from . import tools  # 순환 import를 피한다
    return tools._open


TOOLS = [
    ("ops_auto_chain", readtools._schema(
        "ops_auto_chain",
        "자동 사슬(5단계-4): 알람 봇이 연 활성 알람 스레드에서 부른다. 조치는 서버가 고정 대응표로만 정한다(인자 없음). "
        "스레드 첫 글·Alertmanager 활성·지문 중복을 서버가 확인하고, 시작 알림을 먼저 올린 뒤에만 ops-run을 부른다. "
        "OpsVolumeUsageHigh(EKS)는 실행 대신 Loki 볼륨 증설 PR을 연다(pr_opened, 늘릴 값도 서버가 정함). "
        "대응표 밖이면 no_action. 결과는 ops_exec_run_status로 본다.",
        {}, required=("goal",)), auto_chain, "🤖"),
]
