"""Grafana 초안 대시보드 툴(2단계-8-5, 설계 P4 draft_dashboard·R5 키, 툴셋 ops-change).

지키는 것:
- 키는 Grafana 서비스 계정 ops-agent-draft의 토큰 하나(Viewer + ops-draft 폴더 Edit, bin/grafana-up.py).
  폴더 밖 쓰기는 Grafana가 403으로 막는다(bin/check-grafana-key.py). 툴도 폴더를 ops-draft로 고정한다.
- 하는 일은 대시보드 만들기·고치기 하나뿐. 지우기·폴더·권한·알람·데이터 소스 기능은 없다.
- 영향 없는 서비스라 요청 상태 Issue·승인 없이 바로 만든다(12-09 사용자 결정). 감사 기록은 공통 훅이 남긴다.
- PromQL은 만들기 전에 읽기 계정으로 Prometheus에 물어 문법을 확인한다. 데이터 소스는 Prometheus(uid prometheus) 고정.
- 요청자 표시 이름은 모델 인자가 아니라 세션의 보낸 사람으로 신원 대응표에서 찾는다.
- 같은 제목이면 같은 uid(draft-<해시>)로 덮어쓴다. 다른 폴더의 같은 uid는 Grafana가 거부한다.
토큰은 $OPS_GRAFANA_DIR/token(읽기 전용 연결), 주소는 $OPS_GRAFANA_URL(minikube 네트워크 안 NodePort).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import clusters, context, guard, people, readtools

FOLDER = "ops-draft"
DATASOURCE = {"type": "prometheus", "uid": "prometheus"}
PANEL_TYPES = ("timeseries", "stat")
UNITS = ("none", "short", "percent", "percentunit", "s", "ms", "reqps", "ops", "bytes")
MAX_PANELS = 8
TITLE_RE = re.compile(r"^[^\x00-\x1f<>`]{1,60}$")

_post: Optional[Callable[[str, Dict[str, Any]], Tuple[int, Dict[str, Any]]]] = None


def set_post(fn: Optional[Callable[[str, Dict[str, Any]], Tuple[int, Dict[str, Any]]]]) -> None:
    """시험용: (경로, 본문) → (상태 코드, 응답)을 돌려주는 함수로 바꿔 끼운다."""
    global _post
    _post = fn


def _http_post(path: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    url = os.environ.get("OPS_GRAFANA_URL", "").rstrip("/")
    if not url.startswith("http"):
        raise RuntimeError("Grafana 연결 없음(OPS_GRAFANA_URL 미설정)")
    token = (Path(os.environ.get("OPS_GRAFANA_DIR", "/opt/grafana-draft")) / "token").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(url + path, method="POST", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(2000).decode() or "{}")
        except ValueError:
            return e.code, {}


def _check_promql(expr: str) -> Optional[str]:
    """문법 오류면 이유, 맞으면 None. 읽기 계정으로 지금 값을 한 번 묻는다."""
    path = f"{clusters.LAB.prom}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    try:
        data = readtools._get(path)  # 초안 대시보드는 lab Grafana에만 만든다(채널과 상관없이 lab)
    except RuntimeError as e:  # Prometheus는 문법 오류를 400으로 돌려준다
        return f"Prometheus가 거부함({e})"
    if not isinstance(data, dict) or data.get("status") != "success":
        return str((data or {}).get("error") if isinstance(data, dict) else data)[:200]
    return None


def _uid(title: str) -> str:
    return "draft-" + hashlib.sha256(title.encode("utf-8")).hexdigest()[:12]


def build(title: str, panels: List[Dict[str, Any]], requester: str = "") -> Dict[str, Any]:
    out = []
    for i, p in enumerate(panels):
        fc: Dict[str, Any] = {"defaults": {"unit": p.get("unit") or "short"}, "overrides": []}
        out.append({
            "id": i + 1, "type": p["type"], "title": p["title"], "datasource": DATASOURCE,
            "gridPos": {"x": (i % 2) * 12, "y": (i // 2) * 8, "w": 12, "h": 8},
            "targets": [{"refId": "A", "datasource": DATASOURCE, "expr": p["expr"]}],
            "fieldConfig": fc,
        })
    return {
        "uid": _uid(title), "title": f"[초안] {title}", "tags": ["ops-agent", "draft"],
        "description": "ops-agent가 Slack 요청으로 만든 초안" + (f" · 요청 {requester}" if requester else ""),
        "time": {"from": "now-1h", "to": "now"}, "refresh": "30s", "schemaVersion": 41, "panels": out,
    }


def _validate(args: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    title = str(args.get("title") or "").strip()
    if not TITLE_RE.match(title):
        raise ValueError("제목은 1~60자, 제어 문자·<>` 없이")
    panels = args.get("panels")
    if not isinstance(panels, list) or not 1 <= len(panels) <= MAX_PANELS:
        raise ValueError(f"패널은 1~{MAX_PANELS}개")
    clean = []
    for p in panels:
        if not isinstance(p, dict):
            raise ValueError("패널 형식이 아님")
        pt = str(p.get("title") or "").strip()
        ty = p.get("type") or "timeseries"
        expr = str(p.get("expr") or "").strip()
        unit = p.get("unit") or "short"
        if not TITLE_RE.match(pt):
            raise ValueError("패널 제목은 1~60자")
        if ty not in PANEL_TYPES:
            raise ValueError(f"패널 종류는 {', '.join(PANEL_TYPES)}")
        if not expr or len(expr) > 500:
            raise ValueError("PromQL이 비었거나 500자 초과")
        if unit not in UNITS:
            raise ValueError(f"단위는 {', '.join(UNITS)}")
        if guard.mask(expr) != expr or guard.mask(pt) != pt:
            raise ValueError("PromQL·제목에 IP·비밀값으로 보이는 값이 있음")
        clean.append({"title": pt, "type": ty, "expr": expr, "unit": unit})
    if guard.mask(title) != title:
        raise ValueError("제목에 IP·비밀값으로 보이는 값이 있음")
    return title, clean


def draft_dashboard(args: Dict[str, Any], **_kw: Any) -> str:
    def go() -> str:
        title, panels = _validate(args)
        bad = [{"panel": p["title"], "reason": r} for p in panels if (r := _check_promql(p["expr"]))]
        if bad:
            return readtools._err("bad_promql", json.dumps(bad, ensure_ascii=False))
        who = people.find(context.get().get("actor", "")) or {}
        dash = build(title, panels, str(who.get("name") or who.get("key") or ""))  # Slack ID는 Grafana에 남기지 않는다
        code, body = (_post or _http_post)("/api/dashboards/db", {
            "dashboard": dash, "folderUid": FOLDER, "overwrite": True,
            "message": "ops-agent 초안"})
        if code == 403:
            return readtools._err("forbidden", "Grafana가 거부(초안 폴더 밖이거나 같은 uid가 다른 폴더에 있음)")
        if code >= 400:
            return readtools._err("unavailable", f"Grafana HTTP {code} {str(body.get('message', ''))[:120]}")
        return readtools._ok(f"Grafana 초안 폴더 {FOLDER}", uid=body.get("uid", dash["uid"]), title=dash["title"],
                             path=body.get("url") or f"/d/{dash['uid']}", version=body.get("version"),
                             panels=len(panels), folder=FOLDER,
                             view="사람은 kubectl --context ops-lab -n monitoring port-forward svc/kps-grafana 3000:80 뒤 "
                                  "http://localhost:3000 + path 로 본다")
    return readtools._run(go)


_PANEL = {"type": "object", "additionalProperties": False, "required": ["title", "expr"], "properties": {
    "title": {"type": "string", "description": "패널 제목(60자 이하)"},
    "type": {"type": "string", "enum": list(PANEL_TYPES), "description": "기본 timeseries. 지금 값 하나면 stat"},
    "expr": {"type": "string", "description": "PromQL(500자 이하). 만들기 전에 Prometheus에 물어 문법을 확인한다"},
    "unit": {"type": "string", "enum": list(UNITS), "description": "비율 0~1이면 percentunit, 초면 s"}}}

TOOLS = [
    ("ops_grafana_draft_dashboard", readtools._schema(
        "ops_grafana_draft_dashboard",
        "Grafana의 초안 폴더(ops-draft)에 대시보드 초안을 만들거나 같은 제목이면 고친다. 데이터 소스는 Prometheus 고정, "
        "패널 1~8개(timeseries·stat). 승인 없이 바로 만든다(영향 없는 초안). 정식 대시보드·다른 폴더·지우기·알람·silence는 하지 못한다.",
        {"title": {"type": "string", "description": "대시보드 제목(60자 이하, 앞에 [초안]이 붙는다)"},
         "panels": {"type": "array", "minItems": 1, "maxItems": MAX_PANELS, "items": _PANEL}},
        required=("title", "panels", "goal")), draft_dashboard, "📊"),
]
