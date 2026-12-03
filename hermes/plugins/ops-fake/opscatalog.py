"""플랫폼 ops/checks/catalog.py의 카탈로그 읽기·판정 함수 사본(2단계-4).

에이전트가 PR을 열기 전에 CI와 같은 규칙으로 거절하기 위해 쓴다(설계 P2·G5: 카탈로그 밖·범위 밖 값은 열기 전에 거절).
카탈로그(ops/catalog.yaml) 자체는 매번 플랫폼 main에서 읽는다. 함수 본문이 플랫폼과 같은지는 tests/test_change_tools.py가
플랫폼 작업 사본이 있을 때 함수별로 대조한다(OPS_PLATFORM_CHECKOUT). 고칠 때는 플랫폼 쪽을 먼저 고치고 여기로 옮긴다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

Finding = Dict[str, Any]
FUNCS = ['finding', '_scalar', '_strip_comment', 'parse_yaml', 'glob_match', 'any_match', 'schema_for', '_type_ok', 'validate', 'grow_only']


def finding(rule: str, field: str, reason: str, allowed: Any = None) -> Finding:
    return {"rule": rule, "field": field, "reason": reason, "allowed": allowed}


def _scalar(v: str) -> Any:
    v = v.strip()
    if v == "" or v in ("null", "~"):
        return None
    if v[0] in "'\"" and v[-1] == v[0] and len(v) >= 2:
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        items = [x.strip() for x in inner.split(",")] if inner else []
        for x in items:  # YAML에서 따옴표 없는 [ ] { }는 흐름 문법이라 값이 아님(PyYAML과 같게 거절)
            if x and x[0] not in "'\"" and any(ch in x for ch in "[]{}"):
                raise ValueError(f"따옴표 없는 괄호가 든 목록 값: {x}")
        return [_scalar(x) for x in items]
    if v in ("true", "false"):
        return v == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _strip_comment(line: str) -> str:
    out, q = [], None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"" and (i == 0 or line[i - 1] in " [,:-"):
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] == " "):
            break
        out.append(ch)
    return "".join(out).rstrip()


def parse_yaml(text: str) -> Any:
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        s = _strip_comment(raw)
        if s.strip():
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))

    def block(i: int, ind: int) -> Tuple[Any, int]:
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            out_l: List[Any] = []
            while i < len(lines) and lines[i][0] == ind and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
                item = lines[i][1][2:].strip()
                if not item:
                    v, i = block(i + 1, lines[i + 1][0])
                    out_l.append(v)
                else:
                    out_l.append(_scalar(item))
                    i += 1
            return out_l, i
        out_m: Dict[str, Any] = {}
        while i < len(lines) and lines[i][0] == ind:
            body = lines[i][1]
            m = re.match(r"^('[^']*'|\"[^\"]*\"|[^:]+?):(\s+(.*))?$", body)
            if not m:
                raise ValueError(f"카탈로그 형식 오류: {body}")
            key = _scalar(m.group(1))
            rest = (m.group(3) or "").strip()
            i += 1
            if rest:
                out_m[key] = _scalar(rest)
            elif i < len(lines) and lines[i][0] > ind:
                out_m[key], i = block(i, lines[i][0])
            else:
                out_m[key] = None
        return out_m, i

    if not lines:
        return {}
    v, i = block(0, lines[0][0])
    if i != len(lines):
        raise ValueError(f"카탈로그 형식 오류(들여쓰기): {lines[i][1]}")
    return v


def glob_match(path: str, pattern: str) -> bool:
    rx = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            rx += ".*"
            i += 2
        elif pattern[i] == "*":
            rx += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            rx += "[^/]"
            i += 1
        else:
            rx += re.escape(pattern[i])
            i += 1
    return re.fullmatch(rx, path) is not None


def any_match(path: str, patterns: List[str]) -> bool:
    return any(glob_match(path, p) for p in patterns or [])


def schema_for(cat: Dict[str, Any], surface: str) -> Dict[str, Any]:
    keys = cat["surfaces"][surface]["keys"]
    props = {}
    for k, spec in keys.items():
        p: Dict[str, Any] = {"type": spec["type"], "description": spec.get("description", "")}
        for f in ("enum", "minimum", "maximum"):
            if f in spec:
                p[f] = spec[f]
        props[k] = p
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
            "additionalProperties": False, "required": sorted(keys), "properties": props}


def _type_ok(v: Any, t: str) -> bool:
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    return False


def validate(schema: Dict[str, Any], data: Any, rule: str = "V3") -> List[Finding]:
    """schema_for가 만드는 부분집합(type·enum·minimum·maximum·required·additionalProperties false)만 검사."""
    if not isinstance(data, dict):
        return [finding(rule, "(파일)", "최상위가 객체가 아님", "JSON 객체")]
    out = []
    props = schema["properties"]
    for k in sorted(set(data) - set(props)):
        out.append(finding(rule, k, "카탈로그에 없는 키", sorted(props)))
    for k in schema["required"]:
        if k not in data:
            out.append(finding(rule, k, "필수 키가 없음", None))
    for k, p in props.items():
        if k not in data:
            continue
        v = data[k]
        if not _type_ok(v, p["type"]):
            out.append(finding(rule, k, f"형식이 {p['type']}가 아님", p["type"]))
            continue
        if "enum" in p and v not in p["enum"]:
            out.append(finding(rule, k, "허용 목록 밖의 값", p["enum"]))
        if "minimum" in p and v < p["minimum"]:
            out.append(finding(rule, k, f"{p['minimum']}보다 작음", {"minimum": p["minimum"], "maximum": p.get("maximum")}))
        if "maximum" in p and v > p["maximum"]:
            out.append(finding(rule, k, f"{p['maximum']}보다 큼", {"minimum": p.get("minimum"), "maximum": p["maximum"]}))
    return out


def grow_only(cat: Dict[str, Any], surface: str, base: Optional[Dict], head: Dict) -> List[Finding]:
    out = []
    if not isinstance(base, dict) or not isinstance(head, dict):
        return out
    for k, spec in cat["surfaces"][surface]["keys"].items():
        if spec.get("grow_only") and k in base and k in head and _type_ok(head[k], "number") and \
                _type_ok(base[k], "number") and head[k] < base[k]:
            out.append(finding("V4", k, f"줄이기 금지(지금 {base[k]} → {head[k]})", {"minimum": base[k]}))
    return out
