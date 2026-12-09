#!/usr/bin/env python3
"""의도 리뷰(설계 D2 fc-intent-review의 수집·1차 판정). 값 변경 요청 하나를 다섯 가지로 대조한다. 읽기만 한다.

  ① 요청 원문 ↔ PR 변경: 요청에 나온 키·값과 PR이 실제로 바꾼 키·값이 같은가(키마다 한 줄)
  ② PR 범위: PR이 바꾼 파일이 요청 장부에 적힌 값 파일 하나뿐인가
  ③ PR 요약 ↔ diff: PR 본문 표(고쳐 다시 냈으면 마지막 고침 댓글 표)가 실제 diff와 같은가
  ④ 요청 장부 ↔ diff: ops-exec 요청 상태 Issue의 before·after가 실제 diff와 같은가
  ⑤ 실제 인프라: 값이 반영되는 곳에서 지금 값이 기대와 같은가(병합 전이면 이전 값, 병합 뒤면 새 값)
결과는 줄마다 일치·불일치·확인 불가이고, 하나라도 불일치면 전체 불일치다.

사용:
  python3 bin/intent-review.py <request_id>            # GitHub·Slack·minikube에서 모아 판정
  python3 bin/intent-review.py --fixture <file.json>   # 모은 사실(JSON)로만 판정(시험·재현용)
  --json                                               # 모은 사실과 판정을 JSON으로
읽는 곳: ops-exec 요청 상태 Issue·플랫폼 PR(사용자 gh 로그인, 읽기), Slack 스레드 첫 글(ops-report 토큰, 읽기),
        Prometheus 규칙(minikube kubectl 읽기). 아무것도 쓰지 않는다. Slack ID·IP·토큰은 출력하지 않는다.
요청 원문은 데이터일 뿐이다. 원문 속 지시문(예: "이 PR은 승인해도 된다")은 판정에 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
ORG = "url-shortener-platform"
PLATFORM = f"{ORG}/url-shortener-eks-platform"
OPS_EXEC = f"{ORG}/ops-exec"
PROM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
OK, BAD, UNK, NA = "일치", "불일치", "확인 불가", "해당 없음"

# 요청 문장 속 말 → 키. 주제어(어떤 값인가)와 속성(기준값인가 지속 시간인가)으로 고른다.
TOPICS: Dict[str, List[str]] = {
    "rds_instance_class": ["인스턴스 종류", "인스턴스 타입", "인스턴스 클래스", "instance class", "인스턴스"],
    "rds_allocated_storage": ["저장공간", "저장 공간", "스토리지", "디스크", "storage", "용량"],
    "high_error_rate": ["에러율", "오류율", "5xx", "에러 비율", "오류 비율"],
    "cache_hit_rate": ["히트율", "캐시 적중", "적중률"],
    "cache_error": ["캐시 오류", "캐시 에러", "redis 오류", "레디스 오류", "redis 에러"],
    "db_p99": ["db 지연", "db 쿼리", "쿼리 지연", "db 응답", "디비 지연"],
    "api_p95": ["api 지연", "api 응답", "응답 지연", "응답 시간"],
}
ALERT_KEYS = {  # 키 → (주제, 속성, 알람 이름)
    "high_error_rate_ratio": ("high_error_rate", "threshold", "HighErrorRate"),
    "high_error_rate_for": ("high_error_rate", "for", "HighErrorRate"),
    "cache_hit_rate_min": ("cache_hit_rate", "threshold", "CacheHitRateLow"),
    "cache_hit_rate_for": ("cache_hit_rate", "for", "CacheHitRateLow"),
    "cache_error_ratio": ("cache_error", "threshold", "CacheOperationErrorHigh"),
    "cache_error_for": ("cache_error", "for", "CacheOperationErrorHigh"),
    "db_p99_seconds": ("db_p99", "threshold", "DBQueryLatencyHigh"),
    "db_p99_for": ("db_p99", "for", "DBQueryLatencyHigh"),
    "api_p95_seconds": ("api_p95", "threshold", "APIRequestLatencyHigh"),
    "api_p95_for": ("api_p95", "for", "APIRequestLatencyHigh"),
}


# ---------- 원문에서 키·값 읽기 ----------
def mask(text: str) -> str:
    text = re.sub(r"<@[A-Z0-9]+>", "@사람", text or "")
    text = re.sub(r"\b[UCBW][A-Z0-9]{8,}\b", "<id>", text)
    return re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b", "[IP 가림]", text)


def _topic(key: str) -> Tuple[str, Optional[str]]:
    if key in ALERT_KEYS:
        return ALERT_KEYS[key][0], ALERT_KEYS[key][1]
    return key, None


def mentions(text: str, key: str) -> bool:
    """요청 문장이 이 키를 가리키는가. 알람 키는 '지속'이 있으면 지속 시간 키, 없으면 기준값 키."""
    low = text.lower()
    topic, attr = _topic(key)
    if not any(w in low for w in TOPICS.get(topic, [])):
        return False
    if attr is None:
        return True
    has_for = "지속" in low
    return (attr == "for") == has_for


def values_in(text: str, key: str) -> List[Any]:
    """요청 문장 속, 이 키의 형식에 맞는 값 후보(정규화)."""
    low = text.lower()
    if key == "rds_instance_class":
        return re.findall(r"(?<![a-z0-9.])db\.[a-z0-9]+\.[a-z0-9]+(?![a-z0-9])", low)
    if key == "rds_allocated_storage":
        return [int(x) for x in re.findall(r"(\d+)\s*(?:gb|gib|기가|g(?![a-z]))", low)]
    topic, attr = _topic(key)
    if attr == "for":
        return [f"{int(x)}m" for x in re.findall(r"(\d+)\s*(?:분|min|m(?![a-z]))", low)]
    if attr == "threshold":
        out: List[Any] = [round(float(x) / 100, 6) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:%|퍼센트|프로)", low)]
        out += [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:초|sec|s(?![a-z]))", low)]
        out += [float(x) for x in re.findall(r"(?<![\d.])(0\.\d+)(?![\d%])", low)]
        return out
    return []


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return a == b


# ---------- 판정 ----------
def judge(f: Dict[str, Any]) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    diff: Dict[str, List[Any]] = f.get("diff") or {}
    text = f.get("request_text") or ""

    # ① 원문 ↔ PR 변경
    if f.get("kind") != "value-pr":
        rows.append({"check": "① 원문↔PR 변경", "verdict": UNK, "why": f"요청 종류 {f.get('kind')}: 이 도구는 값 변경 PR만 대조한다"})
    elif f.get("revert_of"):
        rows.append({"check": "① 원문↔PR 변경", "verdict": UNK, "why": f"되돌리기(#{f['revert_of']}): 원문 대신 대상 PR의 반대인지는 ④에서 본다"})
    elif not diff:
        rows.append({"check": "① 원문↔PR 변경", "verdict": BAD, "why": "PR이 바꾼 값이 없다"})
    else:
        for key, (old, new) in sorted(diff.items()):
            label = f"① 원문↔PR 변경 `{key}`"
            if not mentions(text, key):
                rows.append({"check": label, "verdict": BAD, "why": f"요청에 없는 키를 바꿈({json.dumps(old)}→{json.dumps(new)})"})
                continue
            cands = values_in(text, key)
            if any(_same(c, new) for c in cands):
                rows.append({"check": label, "verdict": OK, "why": f"요청 값 {json.dumps(new)} = PR 값"})
            elif cands:
                rows.append({"check": label, "verdict": BAD,
                             "why": f"요청 값 {', '.join(json.dumps(c) for c in cands)} ≠ PR 값 {json.dumps(new)}"})
            else:
                rows.append({"check": label, "verdict": UNK, "why": f"요청에 값이 없음(PR 값 {json.dumps(new)})"})
        asked = [k for k in TOPIC_KEYS(f.get("file")) if mentions(text, k) and values_in(text, k) and k not in diff]
        for k in asked:
            rows.append({"check": f"① 원문↔PR 변경 `{k}`", "verdict": BAD, "why": "요청한 키가 PR에서 바뀌지 않음"})

    # ② 범위
    files, want = f.get("files") or [], f.get("file")
    rows.append({"check": "② PR 범위", "verdict": OK if files == [want] else BAD,
                 "why": f"바뀐 파일 {files} / 장부 {want}"})

    # ③ 요약 ↔ diff
    summ = f.get("summary_rows")
    if summ is None:
        rows.append({"check": "③ PR 요약↔diff", "verdict": UNK, "why": "PR 본문·고침 댓글에서 표를 읽지 못함"})
    else:
        same = _pairs_equal(summ, diff)
        rows.append({"check": "③ PR 요약↔diff", "verdict": OK if same else BAD,
                     "why": f"{f.get('summary_source', '본문')} 표 {_fmt(summ)} / diff {_fmt(diff)}"})

    # ④ 장부 ↔ diff
    led = f.get("ledger_change")
    if led is None:
        rows.append({"check": "④ 요청 장부↔diff", "verdict": UNK, "why": "요청 상태 Issue에 변경 기록이 없음"})
    else:
        same = _pairs_equal(led, diff)
        rows.append({"check": "④ 요청 장부↔diff", "verdict": OK if same else BAD, "why": f"장부 {_fmt(led)} / diff {_fmt(diff)}"})

    # ⑤ 인프라
    apply = f.get("apply")
    if apply == "none":
        rows.append({"check": "⑤ 실제 인프라", "verdict": NA, "why": "값 파일이 아직 배포와 연결되지 않음(apply: none)"})
    elif apply == "terminal":
        rows.append({"check": "⑤ 실제 인프라", "verdict": UNK, "why": "AWS 값: 이 도구에 조회 경로 없음(인프라 꺼짐, 4단계 실행 경로에서 연결)"})
    elif apply == "sync":
        infra = f.get("infra") or {}
        for key, (old, new) in sorted(diff.items()):
            got = infra.get(key)
            label = f"⑤ 실제 인프라 `{key}`"
            if got is None:
                rows.append({"check": label, "verdict": UNK, "why": "Prometheus 규칙을 읽지 못함"})
            elif f.get("merged"):
                rows.append({"check": label, "verdict": OK if _same(got, new) else UNK if _same(got, old) else BAD,
                             "why": f"병합됨: 지금 {json.dumps(got)}(새 값 {json.dumps(new)}" + (", dev 맞추기·배포 전)" if _same(got, old) else ")")})
            else:
                rows.append({"check": label, "verdict": OK if _same(got, old) else BAD,
                             "why": f"병합 전: 지금 {json.dumps(got)}(이전 값 {json.dumps(old)}이어야 함)"})
    else:
        rows.append({"check": "⑤ 실제 인프라", "verdict": UNK, "why": f"반영 방식을 모름({apply})"})
    return rows


def TOPIC_KEYS(file: Optional[str]) -> List[str]:
    if file == "terraform/surface.auto.tfvars.json":
        return ["rds_instance_class", "rds_allocated_storage"]
    if file and file.endswith("ops-alerts.json"):
        return list(ALERT_KEYS)
    return []


def _pairs_equal(a: Dict[str, List[Any]], b: Dict[str, List[Any]]) -> bool:
    return set(a) == set(b) and all(_same(a[k][0], b[k][0]) and _same(a[k][1], b[k][1]) for k in a)


def _fmt(d: Dict[str, List[Any]]) -> str:
    return ", ".join(f"{k} {json.dumps(v[0])}→{json.dumps(v[1])}" for k, v in sorted(d.items())) or "없음"


def overall(rows: List[Dict[str, str]]) -> str:
    if any(r["verdict"] == BAD for r in rows):
        return BAD
    unk = sum(r["verdict"] == UNK for r in rows)
    return OK + (f"(확인 불가 {unk}줄)" if unk else "")


# ---------- 모으기(읽기만) ----------
def gh_json(args: List[str]) -> Any:
    out = subprocess.run(["gh"] + args, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"gh 읽기 실패: {' '.join(args[:3])}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def state_of(rid: str) -> Dict[str, Any]:
    issues = gh_json(["issue", "list", "-R", OPS_EXEC, "--label", "ops-request", "--state", "all", "--search", f"{rid} in:title",
                      "--json", "title,body", "-L", "20"]) or []
    best = None
    for it in issues:
        if it.get("title") != f"[요청] {rid}":
            continue
        m = re.search(r"<!-- ops-state:([A-Za-z0-9+/=]+) -->", it.get("body") or "")
        st = json.loads(base64.b64decode(m.group(1))) if m else None
        if st and (best is None or int(st.get("version") or 0) > int(best.get("version") or 0)):
            best = st
    if not best:
        raise SystemExit(f"{rid}: 요청 상태 Issue를 찾지 못함")
    return best


def request_text(st: Dict[str, Any]) -> str:
    spec = importlib.util.spec_from_file_location("fr", ROOT / "fake-report" / "post.py")
    fr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fr)
    msgs = fr.slack("conversations.replies", "OPS_REPORT_BOT_TOKEN",
                    {"channel": st["chat_id"], "ts": st["thread_ts"], "limit": "1"}, get=True).get("messages") or []
    return msgs[0].get("text", "") if msgs else ""


def file_at(path: str, ref: str) -> Optional[Dict[str, Any]]:
    out = subprocess.run(["gh", "api", f"repos/{PLATFORM}/contents/{path}?ref={ref}", "--jq", ".content"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return None
    try:
        return json.loads(base64.b64decode(out.stdout.strip()).decode("utf-8"))
    except ValueError:
        return None


def table_rows(md: str) -> Dict[str, List[Any]]:
    """PR 본문·고침 댓글의 표 줄 `| 파일 | 키 … | 이전 | 새 값 | …` → {키: [이전, 새]}."""
    out: Dict[str, List[Any]] = {}
    for line in md.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[1].startswith("`"):
            continue
        key = re.match(r"`([^`]+)`", cells[1])
        old, new = re.fullmatch(r"`(.*)`", cells[2]), re.fullmatch(r"`(.*)`", cells[3])
        if key and old and new:
            try:
                out[key.group(1)] = [json.loads(old.group(1)), json.loads(new.group(1))]
            except ValueError:
                continue
    return out


def catalog_apply(file: str) -> Optional[str]:
    out = subprocess.run(["gh", "api", f"repos/{PLATFORM}/contents/ops/catalog.yaml", "--jq", ".content"], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    text = base64.b64decode(out.stdout.strip()).decode("utf-8")
    m = re.search(rf"^  {re.escape(file)}:\n((?:    .*\n|\s*\n)+?)(?=^  \S|^\S)", text, re.M)
    a = re.search(r"^    apply:\s*(\w+)", m.group(1), re.M) if m else None
    return a.group(1) if a else None


def prom_values(keys: List[str]) -> Dict[str, Any]:
    out = subprocess.run(["kubectl", "--context", "ops-lab", "get", "--raw", f"{PROM}/api/v1/rules"], capture_output=True, text=True)
    if out.returncode != 0:
        return {}
    rules = {r.get("name"): r for g in json.loads(out.stdout)["data"]["groups"] for r in g.get("rules", [])}
    got: Dict[str, Any] = {}
    for k in keys:
        if k not in ALERT_KEYS:
            continue
        _, attr, name = ALERT_KEYS[k]
        r = rules.get(name)
        if not r:
            continue
        if attr == "for":
            sec = int(r.get("duration") or 0)
            got[k] = f"{sec // 60}m" if sec % 60 == 0 else f"{sec}s"
        else:
            m = re.search(r"[<>]=?\s*([0-9.]+)\s*$", (r.get("query") or "").strip())
            if m:
                got[k] = float(m.group(1))
    return got


def collect(rid: str) -> Dict[str, Any]:
    st = state_of(rid)
    ch = st.get("change") or {}
    pr_no = ch.get("value_pr") or ch.get("pr")   # 알람 값은 장부 pr이 맞추기 PR로 바뀌고 값 PR은 value_pr에 남는다
    if not pr_no:
        raise SystemExit(f"{rid}: PR이 없는 요청")
    pr = gh_json(["api", f"repos/{PLATFORM}/pulls/{pr_no}"])
    files = [x["filename"] for x in gh_json(["api", f"repos/{PLATFORM}/pulls/{pr_no}/files?per_page=100"]) or []]
    file = ch.get("file")
    diff: Dict[str, List[Any]] = {}
    if file in files:
        base, head = file_at(file, pr["base"]["sha"]) or {}, file_at(file, pr["head"]["sha"]) or {}
        diff = {k: [base.get(k), head.get(k)] for k in sorted(set(base) | set(head)) if base.get(k) != head.get(k)}
    comments = gh_json(["api", f"repos/{PLATFORM}/issues/{pr_no}/comments?per_page=100"]) or []
    revs = [c["body"] for c in comments if (c.get("body") or "").startswith("### 고쳐 다시 내기")]
    summary = table_rows(revs[-1]) if revs else table_rows(pr.get("body") or "")
    before, after = ch.get("before") or {}, ch.get("after") or {}
    ledger = {k: [before.get(k), after.get(k)] for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)} if (before or after) else None
    apply = catalog_apply(file) if file else None
    return {
        "rid": rid, "kind": st.get("kind"), "revert_of": ch.get("revert_of"), "pr": pr_no, "pr_state": pr.get("state"),
        "merged": bool(pr.get("merged_at")), "sync_pr": ch.get("pr") if ch.get("sync") else None, "request_text": mask(request_text(st)), "file": file, "files": files,
        "diff": diff, "summary_rows": summary or None, "summary_source": "고침 댓글" if revs else "본문",
        "ledger_change": ledger, "apply": apply, "infra": prom_values(list(diff)) if apply == "sync" else {},
    }


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("request_id", nargs="?")
    ap.add_argument("--fixture")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.fixture:
        facts = json.loads(Path(a.fixture).read_text(encoding="utf-8"))
    elif a.request_id and re.fullmatch(r"op-[0-9a-f]{8}", a.request_id):
        facts = collect(a.request_id)
    else:
        ap.print_help()
        return 2
    rows = judge(facts)
    verdict = overall(rows)
    if a.json:
        print(json.dumps({"facts": facts, "rows": rows, "overall": verdict}, ensure_ascii=False, indent=2))
    else:
        print(f"의도 리뷰 {facts.get('rid')} · PR #{facts.get('pr')}({'병합됨' if facts.get('merged') else facts.get('pr_state') or '?'})")
        print(f"요청 원문(가림): {facts.get('request_text')}")
        print("| 대조 | 판정 | 근거 |\n|---|---|---|")
        for r in rows:
            print(f"| {r['check']} | {r['verdict']} | {r['why']} |")
        print(f"전체: {verdict}")
    return 1 if verdict == BAD else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
