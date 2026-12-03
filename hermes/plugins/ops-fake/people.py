"""신원 대응표(people.yaml). 역할 검사는 Hermes가 아니라 툴(서버 쪽)이 한다."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ledger

_OVERRIDE: Optional[Dict[str, Any]] = None  # 시험에서 표를 직접 넣을 때


def set_table(table: Optional[Dict[str, Any]]) -> None:
    global _OVERRIDE
    _OVERRIDE = table


def path() -> Path:
    """OPS_PEOPLE_FILE(읽기 전용으로 연결한 ops-exec 사본)이 있으면 그것, 없으면 예전 데이터 폴더 위치(시험·호스트용)."""
    import os
    f = os.environ.get("OPS_PEOPLE_FILE")
    return Path(f) if f else ledger.home() / "people.yaml"


def table() -> Dict[str, Any]:
    if _OVERRIDE is not None:
        return _OVERRIDE
    p = path()
    if not p.exists():
        return {"people": []}
    text = p.read_text(encoding="utf-8")
    for mod in ("hermes_yaml", "yaml"):  # Hermes 이미지는 hermes_yaml(ruamel), 그 밖은 PyYAML
        try:
            return __import__(mod).safe_load(text) or {"people": []}
        except ImportError:
            continue
    if text.lstrip().startswith("{"):
        return json.loads(text)
    return _mini_yaml(text)  # 호스트 Python(fake-report)에는 YAML 모듈이 없다(12-02 시연에서 확인)


def _scalar(v: str) -> Any:
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
    return v.strip("'\"")


def _mini_yaml(text: str) -> Dict[str, Any]:
    """people.example.yaml 모양(people: 아래 '- key: 값' 목록, 값은 글자나 [a, b])만 읽는다."""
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
            cur[k.strip()] = _scalar(v)
    return {"people": out}


def people() -> List[Dict[str, Any]]:
    return [p for p in (table().get("people") or []) if isinstance(p, dict)]


def find(slack_id: str) -> Optional[Dict[str, Any]]:
    if not slack_id:
        return None
    return next((p for p in people() if p.get("slack_id") == slack_id), None)


def has_role(slack_id: str, role: str) -> bool:
    p = find(slack_id)
    return bool(p and role in (p.get("roles") or []))


def holders(role: str) -> List[Dict[str, Any]]:
    return [p for p in people() if role in (p.get("roles") or [])]


def label(p: Dict[str, Any]) -> str:
    return f"<@{p['slack_id']}>" if p.get("slack_id") else str(p.get("name") or p.get("key") or "?")
