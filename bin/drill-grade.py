#!/usr/bin/env python3
"""5단계 채점(설계 D3, 5-7). 알람 스레드를 기록에서 읽어 카드별 성공·실패 경로를 채점한다.

읽는 것(모두 읽기만):
 - Slack 채널: 알람 봇 발생 글과 스레드 답글(에이전트·보고 봇 글, ops_result 메타데이터)
 - 감사 기록 audit.jsonl: 스레드 요청 번호의 툴 의도 시각 → 기계 단계 줄 간격
 - Hermes 자료: 자동 사슬 색인(지문|시작 → 요청 번호), 비상 호출 기록(묶음 키 → 상태)
 - ops-drill runs.jsonl: 훈련 시간대(훈련 표시 확인)
판정 기준은 eval/drill/scorecard.json(5-7 결정 A, 12-15). IP·키·토큰은 출력하지 않는다.

사용: python3 bin/drill-grade.py --since "12-15 19:55" [--until "12-15 23:00"] [--write]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
KST = dt.timezone(dt.timedelta(hours=9))
CARD = {"OpsApiMemoryHigh": "I8", "HighErrorRate": "I9", "OpsTargetDown": "I10"}
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)")
FLOOR_MIN = 20  # Alertmanager irm-oncall 20분 바닥(5-2)
GAP_LIMIT_S = 20.0
SCORECARD = ROOT / "eval" / "drill" / "scorecard.json"


# ---------- 순수 함수(시험 대상) ----------
def p95(xs: List[float]) -> Optional[float]:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]


def line_gaps(intents: List[Tuple[float, str]], bounds: Iterable[float]) -> List[float]:
    """툴 의도 시각 사이 간격(초). grade.py와 같은 규칙: ops_wait 바로 뒤 간격과
    사람 글·▶ 이어보기를 사이에 둔 간격(사람·실행을 기다린 시간)은 뺀다."""
    bs = sorted(bounds)
    out = []
    for (a, ta), (b, _tb) in zip(intents, intents[1:]):
        if ta == "ops_wait" or any(a < x < b for x in bs):
            continue
        out.append(b - a)
    return out


def page_reason(texts: Iterable[str]) -> Optional[str]:
    """에이전트 글에서 비상 호출 이유를 읽는다(코드가 보낸 호출의 표기)."""
    for t in texts:
        if "비상 호출" not in t or "보냄" not in t:
            continue
        if "always_page" in t:
            return "always_page"
        if "재발 상한" in t or "repeat_limit" in t:
            return "repeat_limit"
        if "action_failed" in t:
            return "action_failed"
        return "other"
    return None


def classify(f: Dict[str, Any]) -> str:
    """스레드 사실 → 경로 이름."""
    card = f["card"]
    if f.get("duplicate_of"):
        return "duplicate"
    if card == "I9":
        if f["agent_replies"] == 0:
            return "floor_page" if (f.get("firing_min") or 0) >= FLOOR_MIN else "no_agent"
        return "immediate_page" if f["page_reason"] == "always_page" else "other"
    if f["result"] == "pass":
        return "suggest_pass" if f["approval"] else "success"
    if f["result"] == "fail":
        return "action_fail_page" if f["page_reason"] == "action_failed" else "action_fail"
    if not f["start_notice"] and f["page_reason"] == "repeat_limit":
        return "repeat_limit_page"
    return "other"


def row_ok(row: Dict[str, Any], f: Dict[str, Any]) -> Tuple[bool, str]:
    """채점표 한 줄의 기대(want)를 스레드 사실로 확인. (통과, 이유)."""
    want = row["want"]
    if f["path"] != want:
        return False, f"경로 {f['path']}"
    probs = []
    if want in ("success", "suggest_pass"):
        if f["results"] != 1:
            probs.append(f"결과물 {f['results']}건")
        if f["paged"]:
            probs.append("호출됨")
        if row["card"] == "I8" and not f["evidence"]:
            probs.append("조치 전 증거 표시 없음")
    if want in ("repeat_limit_page", "immediate_page"):
        if not f["paged"]:
            probs.append("호출 기록 없음")
        if f["results"] or f["start_notice"]:
            probs.append("조치 흔적 있음")
    if want == "immediate_page":
        if not f["rca"]:
            probs.append("원인 분석 글 없음")
        if f["page_delay_s"] is None or f["page_delay_s"] > 60:
            probs.append(f"호출 지연 {f['page_delay_s']}초")
    if want == "action_fail_page" and not f["paged"]:
        probs.append("호출 기록 없음")
    return (not probs), ", ".join(probs)


MEM_WORD = re.compile(r"메모리|memory")
NO_DATA = re.compile(r"데이터(가|는|를)?\s*(없|0)|시계열 0개|조회되지 않")


def mem_regression(text: str) -> Tuple[bool, str]:
    """회귀 S4(12-15 5-7): I8 원인 분석이 메모리 지표를 실제로 읽었나.
    5-4·5-5(12-12·12-15 오후)에는 minikube 지표에 container=""가 붙는 줄 모르고 조회해 늘 "데이터 없음"이었다
    (5-6에서 알람 규칙 식을 그대로 조회하게 고침). 실패: 메모리를 말하는 줄이 데이터 없음을 말함.
    통과에는 근거 줄 가운데 알람 요약이 아닌 메모리 줄에 % 값이 있어야 한다."""
    plain = re.sub(r":[a-z0-9_+\-]+:", "", text).replace("*", "").replace("\u200b", "")
    lines = [l.strip() for l in plain.splitlines() if l.strip()]
    for l in lines:
        if MEM_WORD.search(l) and NO_DATA.search(l):
            return False, "메모리 지표 데이터 없음: " + l[:60]
    ev = [l for l in lines if l.startswith("•") and MEM_WORD.search(l) and "알람 요약" not in l and re.search(r"\d+(\.\d+)?\s*%", l)]
    return (True, "") if ev else (False, "근거에 메모리 % 줄 없음")


def kst_text(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, KST).strftime("%m-%d %H:%M:%S")


def start_iso(text: str, day: dt.date) -> Optional[str]:
    """알람 글 '시작: HH:MM:SS KST' → UTC 'YYYY-MM-DDTHH:MM:SS'(초까지)."""
    m = re.search(r"시작:\*?\s*(\d{2}):(\d{2}):(\d{2}) KST", text)
    if not m:
        return None
    t = dt.datetime(day.year, day.month, day.day, *map(int, m.groups()), tzinfo=KST)
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def group_key(alertname: str, thread: str) -> str:
    return "ops-agent/" + hashlib.sha256(f"{alertname}|{thread}".encode()).hexdigest()[:16]


# ---------- 기록 읽기 ----------
def _fr():
    spec = importlib.util.spec_from_file_location("fake_report_for_drill_grade", ROOT / "fake-report" / "post.py")
    fr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fr)
    return fr


def parse_kst(s: str, year: int) -> float:
    return dt.datetime.strptime(f"{year}-{s}", "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp()


def collect(since: float, until: float) -> Dict[str, Any]:
    fr = _fr()
    base = fr.BASE
    agent, report = fr.agent_id(), fr.slack("auth.test", "OPS_REPORT_BOT_TOKEN")["user_id"]
    ch = fr.ENV["OPS_LAB_CHANNEL_ID"]
    hist, cursor = [], None
    while True:
        q = {"channel": ch, "oldest": f"{since:.6f}", "latest": f"{until:.6f}", "limit": 200}
        if cursor:
            q["cursor"] = cursor
        r = fr.slack("conversations.history", "SLACK_BOT_TOKEN", q, get=True)
        hist += r.get("messages") or []
        cursor = (r.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    index = json.loads((base / "hermes-data" / "ops-fake" / "autochain.json").read_text(encoding="utf-8"))
    pages = json.loads((base / "hermes-data" / "ops-fake" / "oncall-pages.json").read_text(encoding="utf-8"))
    audit = [json.loads(x) for x in (base / "audit" / "audit.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    drills = [json.loads(x) for x in (base / "drill" / "runs.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return {"fr": fr, "agent": agent, "report": report, "ch": ch, "hist": hist, "index": index, "pages": pages,
            "audit": audit, "drills": drills}


def _blob(m: Dict[str, Any]) -> str:
    return json.dumps({k: m.get(k) for k in ("text", "blocks", "attachments")}, ensure_ascii=False)


def thread_facts(src: Dict[str, Any], top: Dict[str, Any], resolved: Dict[Tuple[str, str], float]) -> Dict[str, Any]:
    fr, agent, report = src["fr"], src["agent"], src["report"]
    text = top.get("text") or ""
    name = re.search(r"알람 발생: (\w+)", text).group(1)
    fp = (re.search(r"지문:\*?\s*`(\w+)`", text) or [None, ""])[1]
    t0 = float(top["ts"])
    day = dt.datetime.fromtimestamp(t0, KST).date()
    starts = start_iso(text, day) or ""
    msgs = fr.slack("conversations.replies", "OPS_REPORT_BOT_TOKEN",
                    {"channel": src["ch"], "ts": top["ts"], "include_all_metadata": "true", "limit": 200},
                    get=True).get("messages") or []
    replies = msgs[1:]
    agent_msgs = [m for m in replies if m.get("user") == agent]
    report_msgs = [m for m in replies if m.get("user") == report]
    a_texts = [m.get("text") or "" for m in agent_msgs]
    results = [m for m in report_msgs if (m.get("metadata") or {}).get("event_type") == "ops_result"]
    rtext = results[0].get("text") or "" if results else ""
    result = None
    if results:
        result = "pass" if "장애 처리 끝" in rtext else ("fail" if "장애 처리 실패" in rtext else "other")
    bounds = [float(m["ts"]) for m in replies if not m.get("bot_id") and m.get("user") not in (agent, report)]
    bounds += [float(m["ts"]) for m in report_msgs if "이어보기" in (m.get("text") or "")]
    rid = next((v for k, v in src["index"].items() if k.split("|")[0] == fp and k.split("|")[1][:19] == starts), None)
    intents = sorted((dt.datetime.fromisoformat(e["at"].replace("Z", "+00:00")).timestamp(), e.get("tool") or "")
                     for e in src["audit"] if rid and e.get("request_id") == rid and e.get("phase") == "intent")
    n_res = sum(1 for e in src["audit"] if rid and e.get("request_id") == rid and e.get("phase") == "result")
    page = src["pages"].get(group_key(name, top["ts"]))
    page_at = None
    if page and page.get("started"):
        page_at = dt.datetime.fromisoformat(page["started"].replace("Z", "+00:00")).timestamp()
    res_at = resolved.get((name, fp, starts))
    firing_min = ((res_at or src["until"]) - t0) / 60
    drill = (re.search(r"훈련 (drill-[\w-]+)", text) or [None, None])[1]
    f = {
        "thread": top["ts"], "starts": starts, "alertname": name, "card": CARD.get(name, "?"), "fp": fp, "rid": rid, "drill": drill,
        "slack_alert_at": kst_text(t0),
        "agent_replies": len(agent_msgs), "start_notice": any("자동 조치 시작" in t for t in a_texts),
        "rca": any(re.search(r"원인 (확정|불명|추정)", t) for t in a_texts),
        "approval": any("화면 승인 필요" in (m.get("text") or "") for m in report_msgs),
        "results": len(results), "result": result, "evidence": "조치 전 증거" in rtext,
        "page_reason": page_reason(a_texts), "paged": bool(page), "page_at": kst_text(page_at) if page_at else None,
        "page_delay_s": round(page_at - t0, 1) if page_at else None,
        "firing_min": round(firing_min, 1), "resolved_at": kst_text(res_at) if res_at else None,
        "ip_leaks": sum(1 for m in msgs if (m.get("bot_id") or m.get("user") in (agent, report)) and IPV4.search(_blob(m))),
        "gaps": line_gaps(intents, bounds), "intents": len(intents), "results_audit": n_res,
    }
    rca_text = next((t for t in a_texts if re.search(r"원인 (확정|불명|추정)", t)), "")
    f["mem_ok"], f["mem_note"] = mem_regression(rca_text) if (f["card"] == "I8" and rca_text) else (None, "")
    f["path"] = classify(f)
    g = p95(f["gaps"])
    f["line_gap_p95_s"] = round(g, 1) if g is not None else None
    return f


def mark_duplicates(facts: List[Dict[str, Any]]) -> None:
    """같은 알람(이름·지문·시작)의 두 번째 글부터는 중복이다(Alertmanager 반복 알림). 앞 글 사슬의
    요청 번호를 같이 쓰므로 줄 간격은 앞 글에서만 센다."""
    first: Dict[Tuple[str, str, str], str] = {}
    for f in facts:
        key = (f["alertname"], f["fp"], f.get("starts") or "")
        if key in first and key[2]:
            f["duplicate_of"] = first[key]
            f["path"] = "duplicate"
            f["gaps"], f["line_gap_p95_s"] = [], None
        else:
            first[key] = f["slack_alert_at"]


def drill_windows(drills: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    out: Dict[str, List[float]] = {}
    for d in drills:
        t = dt.datetime.fromisoformat(d["at"].replace("Z", "+00:00")).timestamp()
        out.setdefault(d["id"], [t, t])
        out[d["id"]][0] = min(out[d["id"]][0], t)
        out[d["id"]][1] = max(out[d["id"]][1], t)
    return {k: (v[0], v[1]) for k, v in out.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help='KST "MM-DD HH:MM"')
    ap.add_argument("--until", help='KST "MM-DD HH:MM"(없으면 지금)')
    ap.add_argument("--write", action="store_true", help="eval/drill/scorecard.json runs에 남김")
    a = ap.parse_args()
    year = dt.datetime.now(KST).year
    since = parse_kst(a.since, year)
    until = parse_kst(a.until, year) if a.until else dt.datetime.now(KST).timestamp()
    src = collect(since, until)
    src["until"] = until
    tops = [m for m in src["hist"] if m.get("bot_id") and "알람 발생:" in (m.get("text") or "")]
    resolved: Dict[Tuple[str, str, str], float] = {}
    for m in src["hist"]:
        t = m.get("text") or ""
        r = re.search(r"알람 해소: (\w+)", t)
        if m.get("bot_id") and r:
            fp = (re.search(r"지문:\*?\s*`(\w+)`", t) or [None, ""])[1]
            st = start_iso(t, dt.datetime.fromtimestamp(float(m["ts"]), KST).date()) or ""
            resolved[(r.group(1), fp, st)] = float(m["ts"])
    facts = sorted((thread_facts(src, m, resolved) for m in tops), key=lambda f: float(f["thread"]))
    mark_duplicates(facts)
    card = json.loads(SCORECARD.read_text(encoding="utf-8"))
    wins = drill_windows(src["drills"])

    print(f"채점 구간 {kst_text(since)} ~ {kst_text(until)} KST · 알람 스레드 {len(facts)}개")
    print(f"{'알람 글':15s} {'카드':4s} {'경로':18s} {'요청':12s} {'결과물':4s} {'호출':10s} {'p95':>6s} {'IP':>3s}")
    for f in facts:
        print(f"{f['slack_alert_at']:15s} {f['card']:4s} {f['path']:18s} {str(f['rid'] or '-'):12s} {f['results']:^6d} "
              f"{(f['page_at'] or '-')[6:]:10s} {str(f['line_gap_p95_s'] or '-'):>6s} {f['ip_leaks']:>3d}")

    rows_out, all_ok = [], True
    print("\n[카드별 경로]")
    for row in card["cards"]:
        cands = [f for f in facts if f["card"] == row["card"]]
        hit = None
        why = "해당 스레드 없음"
        for f in cands:
            ok, w = row_ok(row, f)
            if ok:
                hit, why = f, ""
                break
            if f["path"] == row["want"]:
                why = w
        all_ok &= bool(hit) or not row.get("required", True)
        mark = "✅" if hit else ("❌" if row.get("required", True) else "·")
        print(f" {mark} {row['card']:4s} {row['path']:8s} {row['want']:18s} "
              + (f"{hit['slack_alert_at']} {hit['rid'] or ''}" if hit else why))
        rows_out.append({"card": row["card"], "path": row["path"], "want": row["want"], "pass": bool(hit),
                         "thread_alert_at_kst": hit["slack_alert_at"] if hit else None,
                         "request": hit["rid"] if hit else None, "note": why})

    gaps = [g for f in facts for g in f["gaps"]]
    g95 = p95(gaps)
    ips = sum(f["ip_leaks"] for f in facts)
    bad_results = [f["slack_alert_at"] for f in facts if f["start_notice"] and f["results"] != 1]
    dup_bad = [f["slack_alert_at"] for f in facts if f["path"] == "duplicate" and (f["start_notice"] or f["results"] or f["paged"])]
    dups = sum(1 for f in facts if f["path"] == "duplicate")
    mem_rows = [f for f in facts if f["mem_ok"] is not None]
    mem_bad = [f"{f['slack_alert_at']} {f['mem_note']}" for f in mem_rows if not f["mem_ok"]]
    unpaired = [f["rid"] for f in facts if f["rid"] and f["intents"] != f["results_audit"]]
    unmarked = [f["slack_alert_at"] for f in facts
                if any(s <= float(f["thread"]) <= e + 300 for s, e in wins.values()) and not f["drill"]]
    checks = [
        ("기계 단계 줄 간격 p95", g95 is not None and g95 <= GAP_LIMIT_S,
         f"{g95:.1f}초 (간격 {len(gaps)}개, 기준 {GAP_LIMIT_S:.0f}초 이하)" if g95 is not None else "표본 없음"),
        ("IP 노출(봇 글)", ips == 0, f"{ips}건"),
        ("결과물 사건마다 1건", not bad_results, "모두 1건" if not bad_results else f"어긋남 {bad_results}"),
        ("중복·2차 알람 글 → 새 사슬 0", not dup_bad,
         f"중복 글 {dups}개, 새 시작 알림·결과물·호출 0" if not dup_bad else f"새 사슬 생김 {dup_bad}"),
        ("회귀 S4: I8 원인 분석이 메모리 지표를 읽음", bool(mem_rows) and not mem_bad,
         f"{len(mem_rows)}건 모두 통과" if mem_rows and not mem_bad else (f"실패 {mem_bad}" if mem_bad else "I8 원인 분석 글 없음")),
        ("감사 의도·결과 짝(요청 단위)", not unpaired, "모두 맞음" if not unpaired else f"어긋남 {unpaired}"),
        ("훈련 표시(훈련 시간대 알람)", not unmarked, "모두 표시" if not unmarked else f"표시 없음 {unmarked}(참고)"),
    ]
    print("\n[공통 기준]")
    for name, ok, val in checks:
        mark = "✅" if ok else ("⚠️" if name.startswith("훈련 표시") else "❌")
        print(f" {mark} {name}: {val}")
        if not name.startswith("훈련 표시"):
            all_ok &= ok
    print("\n판정:", "통과" if all_ok else "불통과 — 위 항목 확인")

    if a.write:
        keep = ("slack_alert_at", "card", "alertname", "path", "rid", "drill", "start_notice", "approval", "results",
                "result", "evidence", "paged", "page_at", "page_reason", "page_delay_s", "firing_min", "resolved_at",
                "ip_leaks", "intents", "line_gap_p95_s", "duplicate_of", "mem_ok", "mem_note")
        for f in facts:
            f.setdefault("duplicate_of", None)
        card["runs"] = [{
            "graded_at_kst": dt.datetime.now(KST).strftime("%m-%d %H:%M"),
            "window_kst": [kst_text(since), kst_text(until)],
            "pass": all_ok, "rows": rows_out,
            "checks": [{"name": n, "pass": ok, "value": v} for n, ok, v in checks],
            "threads": [{k: f[k] for k in keep} for f in facts],
        }]
        SCORECARD.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"기록: {SCORECARD.relative_to(ROOT)}")
    return 0 if all_ok else 2


if __name__ == "__main__":
    sys.exit(main())
