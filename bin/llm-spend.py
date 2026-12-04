#!/usr/bin/env python3
"""1단계 LLM 지출 추적. Hermes 세션 기록(state.db)의 추정 비용을 단계 시작일부터 더해 상한과 비교한다.

사용(저장소 루트에서):
  python3 bin/llm-spend.py                       # 기본: 12-03 KST부터, 상한 $15(사용자 결정 12-03)
  python3 bin/llm-spend.py --since 2026-12-03 --cap 15
종료 코드: 0 상한의 50% 미만, 1 50% 이상(경고), 2 상한 이상(중단)
추정치는 Hermes가 모델 가격표로 계산한 값이다. 실제 청구액은 공급자 화면(Anthropic 콘솔·OpenAI 대시보드, bin/llm_profile.py show)에서만 보이므로 단계를 마칠 때 대조한다.
대화 내용은 읽지 않는다(sessions 표의 숫자 칸만 읽음).
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
import sys
from pathlib import Path

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
DB = BASE / "hermes-data" / "state.db"
KST = dt.timezone(dt.timedelta(hours=9))
STAGE1_START = "2026-12-03"   # 1단계 본 작업 시작(KST)
STAGE1_CAP_USD = 15.0         # 사용자 결정(12-03)


def spend(db: Path, since_kst: str):
    start = dt.datetime.fromisoformat(since_kst).replace(tzinfo=KST).timestamp()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    row = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(api_call_count),0), COALESCE(SUM(estimated_cost_usd),0), "
        "COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), COALESCE(SUM(cache_read_tokens),0), "
        "SUM(CASE WHEN estimated_cost_usd IS NULL THEN 1 ELSE 0 END) "
        "FROM sessions WHERE started_at >= ?", (start,)).fetchone()
    con.close()
    keys = ("sessions", "api_calls", "usd", "input", "output", "cache_read", "unpriced")
    return dict(zip(keys, row))


def main() -> int:
    ap = argparse.ArgumentParser(description="1단계 LLM 지출 추적")
    ap.add_argument("--since", default=STAGE1_START, help="시작일(KST, YYYY-MM-DD)")
    ap.add_argument("--cap", type=float, default=STAGE1_CAP_USD, help="상한(달러)")
    a = ap.parse_args()
    if not DB.exists():
        print(f"세션 기록 없음: {DB}")
        return 0
    s = spend(DB, a.since)
    ratio = s["usd"] / a.cap if a.cap > 0 else 0
    print(f"{a.since} KST부터: 세션 {s['sessions']}개 · API 호출 {s['api_calls']}회 · "
          f"토큰 입력 {s['input']:,} / 출력 {s['output']:,} / 캐시 읽기 {s['cache_read']:,}")
    print(f"추정 비용 ${s['usd']:.3f} / 상한 ${a.cap:.2f} ({ratio:.1%})"
          + (f" · 가격 미산정 세션 {s['unpriced']}개" if s["unpriced"] else ""))
    if ratio >= 1:
        print("판정: 상한 도달 — 작업을 멈추고 사용자에게 보고")
        return 2
    if ratio >= 0.5:
        print("판정: 상한의 50% 넘음 — 중간 보고")
        return 1
    print("판정: 여유 있음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
