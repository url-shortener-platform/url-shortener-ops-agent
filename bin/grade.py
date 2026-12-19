#!/usr/bin/env python3
"""첫 시연 채점. 스레드의 봇 글과 감사 기록을 세어 합격 기준을 본다. IP나 키 값은 출력하지 않는다.

사용: python3 bin/grade.py [op-id]    (없으면 가장 최근 요청)
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fake_report_for_grade", ROOT / "fake-report" / "post.py")
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)
ledger = fr.ledger
_sspec = importlib.util.spec_from_file_location("audit_sink_for_grade", ROOT / "sink" / "audit_sink.py")
sink = importlib.util.module_from_spec(_sspec)
_sspec.loader.exec_module(sink)
# 12-03부터 감사 기록은 별도 기록기 파일에 있다. 12-02 시연 기록은 보관 폴더로 옮겼다(Hermes가 닿지 않게).
AUDIT_FILES = [fr.BASE / "audit" / "archive" / "demo-20261202.jsonl", fr.BASE / "audit" / "audit.jsonl"]
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\.?\d)")


def p95(xs):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]


def main() -> int:
    reqs = sorted(ledger.all_requests(), key=lambda d: d.get("created_at", ""))
    if not reqs:
        print("요청이 없음")
        return 1
    rid = sys.argv[1] if len(sys.argv) > 1 else reqs[-1]["id"]
    d = ledger.load(rid)
    if not d:
        print(f"{rid} 없음")
        return 1
    agent = fr.agent_id()
    report = fr.slack("auth.test", "OPS_REPORT_BOT_TOKEN")["user_id"]
    msgs = fr.slack("conversations.replies", "OPS_REPORT_BOT_TOKEN",
                    {"channel": d["chat_id"], "ts": d["thread_ts"], "include_all_metadata": "true", "limit": 200},
                    get=True).get("messages") or []
    turns, cur, ip_msgs, results, bounds = [], {"progress": 0, "agent": 0}, 0, 0, []
    for m in msgs:
        who = m.get("user")
        is_bot = bool(m.get("bot_id")) or who in (agent, report)
        if is_bot and IPV4.search(json.dumps({k: m.get(k) for k in ("text", "blocks", "attachments")}, ensure_ascii=False)):
            ip_msgs += 1
        if who == agent:
            cur["agent"] += 1
            # Slack은 이모지를 :gear: 글자로 돌려준다(12-02 시연에서 확인)
            cur["progress"] += any(g in (m.get("text") or "") for g in ("⚙️", ":gear:"))
        elif who == report:
            results += (m.get("metadata") or {}).get("event_type") == "ops_result"
            if "이어보기" in (m.get("text") or ""):  # ▶ 재개는 새 턴의 시작
                turns.append(cur)
                # Hermes는 봇이 부른 턴에 진행 표시를 끈다(gateway/run_turn.py bot_peer) → 이 턴은 0이 정상
                cur = {"progress": 0, "agent": 0, "bot_peer": True}
            bounds.append(float(m["ts"]))
        elif not is_bot:  # 사람 글은 새 턴의 시작
            bounds.append(float(m["ts"]))
            if cur["agent"]:
                turns.append(cur)
            cur = {"progress": 0, "agent": 0}
    if cur["agent"]:
        turns.append(cur)

    # 진행 줄 간격: 이 요청의 툴 의도 기록 사이 간격. 감사 줄에 request_id가 있으면 그것으로 고르고
    # (12-02 시연 뒤 추가. 동시에 열린 다른 요청이 섞이지 않는다), 없는 옛 줄은 요청이 열려 있던 시간으로 고른다.
    # 뺀다: ops_wait 바로 뒤 간격(일부러 기다린 시간), 사람 글이나 ▶ 재개를 사이에 둔 간격(사람을 기다린 시간)
    start = ledger.parse(d["created_at"])
    end = ledger.parse((d.get("settled") or {}).get("at")) or ledger.now()
    times, mine, legacy = [], {"intent": 0, "result": 0}, 0
    for log in AUDIT_FILES:
        if not log.exists():
            continue
        for line in log.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            t = ledger.parse(e.get("at"))
            if "request_id" in e:
                if e["request_id"] != rid:
                    continue
                mine[e.get("phase")] = mine.get(e.get("phase"), 0) + 1
            elif t and start <= t <= end:
                legacy += 1  # 첫 의도는 장부가 생기기 직전에 찍혀 시간 범위 밖이라 짝 검사에 쓰지 않는다
            else:
                continue
            if e.get("phase") == "intent":
                times.append((t, e.get("tool")))
    gaps = [(b - a).total_seconds() for (a, ta), (b, _tb) in zip(times, times[1:])
            if ta != "ops_wait" and not any(a.timestamp() < x < b.timestamp() for x in bounds)]
    v = {"intents": 0, "results": 0, "broken": 0}
    for log in AUDIT_FILES:
        one = sink.verify(log)
        for k in v:
            v[k] += one[k]
    rep = fr.side("report", rid)
    outcome = (d.get("settled") or {}).get("outcome") or ("expired" if rep.get("expired") else "진행 중")
    rows = [
        ("요청", f"{rid} ({d.get('kind')}, 결과 {outcome})"),
        ("턴별 진행 로그 메시지 수", ", ".join(str(t["progress"]) + ("(봇 재개)" if t.get("bot_peer") else "") for t in turns)
         + "  ← 턴마다 1 이하(툴을 안 부른 턴은 0), 봇 재개 턴은 0(Hermes 동작)"),
        ("결과물(ops_result) 수", f"{results}  ← 1이어야 함"),
        ("IPv4가 든 봇 글 수", f"{ip_msgs}  ← 0이어야 함"),
        ("진행 줄 간격 p95", (f"{p95(gaps):.1f}초" if gaps else "표본 없음") + "  ← 20초 이하(동시 요청 1건 기준)"),
        ("감사 기록(전체)", f"의도 {v['intents']} · 결과 {v['results']} · 사슬 끊김 {v['broken']}  ← 의도=결과, 끊김 0"),
        ("감사 기록(이 요청)", f"의도 {mine['intent']} · 결과 {mine['result']}  ← 의도=결과"
         + (f" (요청 번호 없는 옛 줄 {legacy}개는 짝 검사에서 뺌)" if legacy else "")),
    ]
    for k, val in rows:
        print(f"{k:22s} {val}")
    # 진행 로그가 여러 메시지로 쪼개지지 않으면 된다. 툴을 부르지 않은 턴(예: 남의 답글 거절)은 0이다.
    ok = (all(t["progress"] == 0 if t.get("bot_peer") else t["progress"] <= 1 for t in turns) and results == 1 and ip_msgs == 0 and v["broken"] == 0
          and v["intents"] == v["results"] and mine["intent"] == mine["result"] and (not gaps or p95(gaps) <= 20))
    print("판정:", "합격" if ok else "불합격 — 위 항목 확인")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
