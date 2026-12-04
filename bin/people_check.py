"""신원 대응표(people.yaml) 형식 검사. sync-people.py·check-people.py·시험이 함께 쓴다(표준 라이브러리만)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

KINDS = {"human", "bot", "ai"}
ROLES = {"requester", "approver", "admin", "auto_exec", "reporter", "alert"}
# 역할 → GitHub 팀(2단계 결정 1: 팀 단위 권한). 봇 역할은 팀이 없다.
TEAMS = {"admin": "ops-admins", "approver": "ops-approvers", "requester": "ops-requesters"}
# 팀별 저장소 권한(2단계-7). 승인자 팀은 플랫폼 쓰기(값 파일 공동 담당 + ops-lock 우회),
# 요청자 팀은 triage(승인이 인정되지 않고 병합 불가). 다른 저장소 권한이 붙으면 실패다.
TEAM_REPOS = {
    "ops-admins": {"url-shortener-eks-platform": "admin", "url-shortener-ops-agent": "admin", "ops-exec": "admin"},
    "ops-approvers": {"url-shortener-eks-platform": "write"},
    "ops-requesters": {"url-shortener-eks-platform": "triage"},
}
SLACK_ID = re.compile(r"^[UBW][A-Z0-9]{6,}$")
LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def problems(table: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    people = table.get("people") if isinstance(table, dict) else None
    if not isinstance(people, list) or not people:
        return ["people 목록이 없음"]
    keys, ids, logins = set(), set(), set()
    for i, p in enumerate(people):
        where = f"{i + 1}번째"
        if not isinstance(p, dict):
            out.append(f"{where}: 항목이 표가 아님")
            continue
        k = p.get("key")
        where = f"{k or where}"
        for f in ("key", "name", "slack_id", "kind", "roles"):
            if not p.get(f):
                out.append(f"{where}: {f} 없음")
        if k in keys:
            out.append(f"{where}: key 중복")
        keys.add(k)
        sid = str(p.get("slack_id", ""))
        if sid and not SLACK_ID.match(sid):
            out.append(f"{where}: slack_id 모양이 아님")
        if sid in ids:
            out.append(f"{where}: slack_id 중복")
        ids.add(sid)
        if p.get("kind") not in KINDS:
            out.append(f"{where}: kind는 {sorted(KINDS)} 중 하나")
        roles = p.get("roles") or []
        if not isinstance(roles, list) or set(roles) - ROLES:
            out.append(f"{where}: 모르는 역할 {sorted(set(roles) - ROLES) if isinstance(roles, list) else roles}")
        login = p.get("github_login")
        if login:
            if not LOGIN.match(str(login)):
                out.append(f"{where}: github_login 모양이 아님")
            if login in logins:
                out.append(f"{where}: github_login 중복")
            logins.add(login)
        if p.get("kind") != "human" and set(roles) & {"admin", "approver"}:
            out.append(f"{where}: 사람이 아닌데 관리·승인 역할")
    if not any(p.get("kind") == "human" and "admin" in (p.get("roles") or []) for p in people if isinstance(p, dict)):
        out.append("관리자(사람) 0명")
    return out


def parse_text(text: str) -> Dict[str, Any]:
    """YAML 모듈이 있으면 그것으로, 없으면 플러그인 people.py와 같은 작은 읽기기로 읽는다(시험이 둘의 일치를 확인)."""
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        pass
    out: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        s = line.strip()
        if not s or s == "people:":
            continue
        if s.startswith("- "):
            cur = {}
            out.append(cur)
            s = s[2:]
        if cur is not None and ":" in s:
            k, v = s.split(":", 1)
            v = v.strip()
            cur[k.strip()] = ([x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
                              if v.startswith("[") and v.endswith("]") else v.strip("'\""))
    return {"people": out}
