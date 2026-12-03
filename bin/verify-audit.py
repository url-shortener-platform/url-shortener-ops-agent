#!/usr/bin/env python3
"""감사 기록 검사(설계 P9의 바깥 검사기). 기록기가 쓴 파일을 Mac에서 읽어 사슬이 끊겼는지, 의도·결과 짝이 맞는지 본다.

사용: python3 bin/verify-audit.py [op-id]     (op-id를 주면 그 요청의 의도·결과 수도 센다)
종료 코드: 0 이상 없음, 1 끊김이나 짝 없음, 2 파일 없음
12-03 이전 기록(Hermes 플러그인이 직접 쓴 시연판)은 audit/archive/demo-20261202.jsonl로 옮겨 따로 검사한다.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
FILES = {"기록기": BASE / "audit" / "audit.jsonl", "12-02 시연(보관)": BASE / "audit" / "archive" / "demo-20261202.jsonl"}

spec = importlib.util.spec_from_file_location("audit_sink_for_verify", ROOT / "sink" / "audit_sink.py")
sink = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sink)


def main() -> int:
    rid = sys.argv[1] if len(sys.argv) > 1 else None
    seen, bad = False, 0
    for label, path in FILES.items():
        if not path.exists():
            continue
        seen = True
        v = sink.verify(path, rid)
        line = (f"{label}: 줄 {v['lines']} · 의도 {v['intents']} · 결과 {v['results']} · 사슬 끊김 {v['broken']}"
                f" · 결과 없는 호출 {len(v['unpaired_calls'])}")
        if rid:
            line += f" · {rid} 의도 {v['req_intents']}·결과 {v['req_results']}"
        print(line)
        if label == "기록기":
            bad += v["broken"] + len(v["unpaired_calls"])
    if not seen:
        print("감사 파일 없음")
        return 2
    print("판정:", "이상 없음" if not bad else "이상 있음(기록기 파일 기준)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
