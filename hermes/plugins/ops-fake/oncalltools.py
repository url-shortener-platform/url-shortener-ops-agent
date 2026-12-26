"""비상 호출 툴(5단계-2, 설계 I6, 툴셋 ops-change). Grafana Cloud IRM 통합으로 사람 휴대폰을 부른다.

지키는 것:
- 보내는 곳은 채널의 클러스터가 정한 IRM 통합 하나다($OPS_ONCALL_DIR 안 lab irm-alertmanager.url, EKS irm-eks-alertmanager.url,
  읽기 전용 연결). 모델 인자로 주소·클러스터를 받지 않는다. 이름표 cluster_id도 그 클러스터 값이다.
- EKS 통합 파일이 없거나 주소 꼴이 아니면 lab 통합으로라도 부르고 그 사실을 결과에 적는다(부르지 않는 쪽이 더 나쁘다. cluster_id는 EKS 그대로).
- Alertmanager 형식으로 보낸다(통합 종류가 Alertmanager). IRM은 groupKey로 묶으므로 같은 스레드·같은 알람의 반복 호출은
  IRM 알람 그룹 1건이 된다(5-0 실측: 같은 groupKey 2회 → 그룹 1건, 추가 푸시 없음). 해소(resolve)도 같은 groupKey로 보낸다.
- 부를 수 있는 사람: 알람 봇 스레드(보낸 사람 역할 alert)와 관리자(admin). 사람의 잡담 요청으로 휴대폰을 울리지 않는다.
- 같은 스레드·알람의 trigger는 10분에 1번만 실제로 보낸다(그 사이 반복은 이미 호출됨으로 답함).
- 20분 바닥 경로(Alertmanager → IRM)는 이 툴과 별개로 늘 켜져 있다. 이 툴이 실패해도 바닥 경로가 남는다.
- 응답이 200이 아니면 실패를 그대로 돌려준다. 403은 틀린 키(통합 삭제·키 교체, 12-12 실측: "Integration key was not found").
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from . import clusters, context, guard, ledger, people, readtools

REASONS = ("unknown_cause", "action_failed", "verify_failed", "always_page", "repeat_limit", "llm_unavailable", "manual")
CODE_REASONS = REASONS + ("cluster_mismatch",)  # 코드만 쓰는 이유(모델 인자 목록에는 없음)
ALERT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,59}$")
RETRIGGER_SEC = 600

_post: Optional[Callable[[Dict[str, Any]], Tuple[int, str]]] = None


def set_post(fn: Optional[Callable[[Dict[str, Any]], Tuple[int, str]]]) -> None:
    """시험용: 본문 → (상태 코드, 응답 글)을 돌려주는 함수로 바꿔 끼운다."""
    global _post
    _post = fn


def _url(cl: clusters.Cluster, opened: str = "") -> Tuple[str, str, str]:
    """(통합 URL, 덧붙일 말, 파일 이름). 열린 호출이 있으면(opened) 그 통합, 다음은 이 클러스터의 통합, 없으면 lab 통합.
    URL에는 통합 키가 들어 있다. 오류 글에 내용을 넣지 않는다."""
    d = Path(os.environ.get("OPS_ONCALL_DIR", "/opt/oncall"))
    known = {c.irm_file for c in clusters.ALL.values()}
    for name in dict.fromkeys(([opened] if opened in known else []) + [cl.irm_file, clusters.LAB.irm_file]):
        try:
            url = (d / name).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if re.fullmatch(r"https://[^\s/]+/\S*", url):
            return url, "" if name == cl.irm_file else f"{cl.id} 통합이 아니라 {name} 통합으로 보냄", name
    raise RuntimeError("비상 호출 연결 없음(IRM URL 파일이 연결되지 않았거나 https 주소가 아님)")


def _http_post(body: Dict[str, Any], url: str) -> Tuple[int, str]:
    req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read(200).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(200).decode("utf-8", "replace")


def _state_file() -> Path:
    return ledger.home() / "oncall-pages.json"


def _load() -> Dict[str, Any]:
    f = _state_file()
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def _save(st: Dict[str, Any]) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def group_key(alertname: str, thread: str, cluster_id: str = clusters.LAB.id) -> str:
    tail = "" if cluster_id == clusters.LAB.id else f"|{cluster_id}"  # lab 키는 예전 그대로(열린 IRM 그룹이 이어지게)
    return "ops-agent/" + hashlib.sha256(f"{alertname}|{thread}{tail}".encode()).hexdigest()[:16]


def payload(status: str, alertname: str, key: str, reason: str, summary: str, started: str,
            cluster_id: str = clusters.LAB.id) -> Dict[str, Any]:
    labels = {"alertname": alertname, "source": "ops-agent", "cluster_id": cluster_id, "reason": reason, "severity": "critical"}
    ann = {"summary": summary}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    alert = {"status": status, "labels": labels, "annotations": ann, "startsAt": started,
             "endsAt": now if status == "resolved" else "0001-01-01T00:00:00Z", "generatorURL": "",
             "fingerprint": key.split("/")[-1]}
    return {"version": "4", "groupKey": key, "truncatedAlerts": 0, "status": status, "receiver": "ops-agent-page",
            "groupLabels": {"alertname": alertname}, "commonLabels": labels, "commonAnnotations": ann,
            "externalURL": "", "alerts": [alert]}


def page_oncall(args: Dict[str, Any], **_kw: Any) -> str:
    def go() -> str:
        action = args.get("action", "trigger")
        if action not in ("trigger", "resolve"):
            raise ValueError("action은 trigger 또는 resolve")
        alertname = str(args.get("alertname", ""))
        if not ALERT_RE.match(alertname):
            raise ValueError("alertname 형식(영문·숫자·_ 60자)")
        reason = args.get("reason", "manual")
        if reason not in REASONS:
            raise ValueError("reason이 허용 목록 밖")
        summary = guard.mask(str(args.get("summary", "")).strip(), clusters.strict_here())[:200]
        if action == "trigger" and not summary:
            raise ValueError("summary 필요(한 줄, 200자)")
        ctx = context.get()
        actor = ctx.get("actor", "")
        if not (people.has_role(actor, "alert") or people.has_role(actor, "admin")):
            raise PermissionError("비상 호출은 알람 스레드나 관리자만 부를 수 있음")
        return _send(action, alertname, ctx.get("thread", ""), reason, summary,
                     clusters.for_channel(ctx.get("chat"), clusters.LAB))
    return readtools._run(go)


def send(action: str, alertname: str, thread: str, reason: str, summary: str, cluster: clusters.Cluster, tag: str = "") -> str:
    """코드가 직접 부르는 비상 호출(5단계-4 자동 사슬: 시작 알림 실패, 조치·검증 실패, 상한 거절).
    모델 인자를 거치지 않으므로 권한 검사 대신 값 모양만 본다. 같은 스레드·알람이면 모델이 부른 것과 같은 IRM 그룹이다.
    cluster는 부르는 쪽이 채널에서 정해 넘긴다(타이머처럼 턴 맥락이 없는 곳에서도 부르므로).
    tag를 주면 IRM에서 따로 묶인다: 앞 호출과 다른 새 사실(예: 병합했는데 볼륨이 안 커짐)이 "이미 호출함"에 묻히지 않게(6단계-3h)."""
    def go() -> str:
        if action not in ("trigger", "resolve") or not ALERT_RE.match(alertname or "") or reason not in CODE_REASONS:
            raise ValueError("호출 값 모양이 다름")
        return _send(action, alertname, thread, reason, guard.mask(str(summary or "").strip(), cluster.strict)[:200], cluster, tag)
    return readtools._run(go)


def _send(action: str, alertname: str, thread: str, reason: str, summary: str, cl: clusters.Cluster, tag: str = "") -> str:
    main = group_key(alertname, thread, cl.id)
    key = group_key(alertname, f"{thread}|{tag}", cl.id) if tag else main
    if action == "resolve" and not tag:  # 따로 묶은 호출도 함께 닫는다(사람은 한 알람으로 안다)
        more = [r["tag"] for r in _load().values() if r.get("of") == main and r.get("status") == "firing"]
        for t in more:
            out = _send(action, alertname, thread, reason, summary, cl, t)
            if not json.loads(out).get("ok"):
                return out
        if more and not _load().get(main):
            return readtools._ok("IRM(Grafana Cloud)", sent=True, action=action, group=main.split("/")[-1], cluster_id=cl.id)
    st = _load()
    rec = st.get(key) or {}
    now = time.time()
    if action == "trigger" and rec.get("status") == "firing" and now - rec.get("sent", 0) < RETRIGGER_SEC:
        return readtools._ok("IRM(이미 호출함)", sent=False, group=key.split("/")[-1],
                             note=f"같은 스레드·알람을 {int((now - rec['sent']) // 60)}분 전에 불렀음. IRM에서 같은 그룹")
    if action == "resolve" and not rec:
        return readtools._ok("IRM(호출한 적 없음)", sent=False, group=key.split("/")[-1])
    started = rec.get("started") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    status = "firing" if action == "trigger" else "resolved"
    body, via, irm = payload(status, alertname, key, reason, summary or rec.get("summary", ""), started, cl.id), "", cl.irm_file
    if _post:
        code, text = _post(body)
    else:
        url, via, irm = _url(cl, rec.get("irm", "") if rec.get("status") == "firing" else "")  # 해소는 연 통합으로
        code, text = _http_post(body, url)
    if code == 403:
        return readtools._err("bad_key", "IRM 통합 키가 틀렸거나 통합이 지워짐(403). 휴대폰 호출이 안 됨 — "
                                         "스레드에 크게 알리고 사람에게 직접 알릴 것. 20분 바닥 경로도 같은 키라 함께 확인 필요")
    if code != 200:
        return readtools._err("unavailable", f"IRM HTTP {code} {text[:80]}")
    st[key] = {"status": status, "sent": now, "started": started, "alertname": alertname,
               "summary": summary or rec.get("summary", ""), "irm": irm, **({"of": main, "tag": tag} if tag else {})}
    _save(st)
    return readtools._ok("IRM(Grafana Cloud)", sent=True, action=action, group=key.split("/")[-1], reason=reason,
                         cluster_id=cl.id, **({"note": via} if via else {}))


TOOLS = [
    ("ops_page_oncall", readtools._schema(
        "ops_page_oncall",
        "비상 호출(온콜): 사람 휴대폰을 울린다(Grafana IRM). 원인 불명, 조치 실패·검증 실패, 늘 호출하는 카드(I9), 반복 상한, "
        "LLM 장애일 때만 쓴다. 같은 스레드·알람은 IRM에서 한 건으로 묶인다. 알람이 풀리면 action=resolve로 닫는다. "
        "알람 스레드나 관리자만 부를 수 있다. 실패하면(ok=false) 그 사실을 스레드 첫 줄에 크게 쓴다.",
        {"action": {"type": "string", "enum": ["trigger", "resolve"]},
         "alertname": {"type": "string", "description": "알람 이름(예: HighErrorRate). 사람 요청이면 OpsManualPage"},
         "reason": {"type": "string", "enum": list(REASONS)},
         "summary": {"type": "string", "description": "휴대폰에 보일 한 줄(200자, IP·비밀값 금지)"}},
        required=("action", "alertname", "reason", "goal")), page_oncall, "📟"),
]
