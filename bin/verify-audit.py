#!/usr/bin/env python3
"""감사 기록 검사(설계 P9의 바깥 검사기). 기록기가 쓴 파일을 Mac에서 읽어 사슬이 끊겼는지, 의도·결과 짝이 맞는지 본다.

사용: python3 bin/verify-audit.py [op-id]     (op-id를 주면 그 요청의 의도·결과 수도 센다)
종료 코드: 0 이상 없음, 1 끊김이나 짝 없음, 2 파일 없음
12-03 이전 기록(Hermes 플러그인이 직접 쓴 시연판)은 audit/archive/demo-20261202.jsonl로 옮겨 따로 검사한다.

결과 없는 호출 가운데, 의도 뒤 첫 Hermes 시작(gateway.log의 "Starting Hermes Gateway") 전에 결과가 없던 것은
"재시작으로 중단"으로 따로 센다(툴이 끝나기 전에 프로세스가 죽어 결과 줄을 쓸 수 없음). 단 의도 뒤 RESTART_WINDOW(60분)
안에 시작이 있어야 한다(오래 걸린 툴 제한·추가 질문 대기보다 길다). 그 밖의 짝 없음만 이상이다.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
GATEWAY_LOG = BASE / "hermes-data" / "logs" / "gateway.log"
START = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO gateway\.run: Starting Hermes Gateway")
RESTART_WINDOW = dt.timedelta(minutes=60)
FILES = {"기록기": BASE / "audit" / "audit.jsonl", "12-02 시연(보관)": BASE / "audit" / "archive" / "demo-20261202.jsonl"}

spec = importlib.util.spec_from_file_location("audit_sink_for_verify", ROOT / "sink" / "audit_sink.py")
sink = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sink)


def gateway_starts(path: Path = GATEWAY_LOG) -> List[dt.datetime]:
    """Hermes 시작 시각(UTC). 로그 시각은 컨테이너 UTC다."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = START.match(line)
        if m:
            out.append(dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc))
    return sorted(out)


def split_unpaired(path: Path, unpaired: List[str], starts: List[dt.datetime]) -> Tuple[List[Dict], List[Dict]]:
    """짝 없는 호출을 (재시작으로 중단, 이상)으로 나눈다. 의도 뒤에 Hermes가 다시 시작했으면 중단이다."""
    want, info = set(unpaired), {}
    for line in path.read_text(encoding="utf-8").splitlines():
        b = json.loads(line)
        if b.get("phase") == "intent" and (b.get("call") or "") in want:
            info.setdefault(b.get("call") or "", {"call": b.get("call") or "", "tool": b.get("tool"), "kst": b.get("kst"),
                                                  "at": dt.datetime.fromisoformat(b["at"])})
    restarted, odd = [], []
    for c in unpaired:
        i = info.get(c) or {"call": c, "tool": None, "kst": None, "at": None}
        (restarted if i["at"] and any(i["at"] < s <= i["at"] + RESTART_WINDOW for s in starts) else odd).append(i)
    return restarted, odd


def main() -> int:
    rid = sys.argv[1] if len(sys.argv) > 1 else None
    seen, bad = False, 0
    for label, path in FILES.items():
        if not path.exists():
            continue
        seen = True
        v = sink.verify(path, rid)
        restarted, odd = split_unpaired(path, v["unpaired_calls"], gateway_starts()) if label == "기록기" else ([], v["unpaired_calls"])
        line = (f"{label}: 줄 {v['lines']} · 의도 {v['intents']} · 결과 {v['results']} · 사슬 끊김 {v['broken']}"
                f" · 결과 없는 호출 {len(v['unpaired_calls'])}(재시작으로 중단 {len(restarted)}·이상 {len(odd)})")
        if rid:
            line += f" · {rid} 의도 {v['req_intents']}·결과 {v['req_results']}"
        print(line)
        for i in restarted:
            print(f"  재시작으로 중단: {i['kst']} {i['tool']}")
        if label == "기록기":
            for i in odd:
                print(f"  이상(결과 없음): {i.get('kst')} {i.get('tool')}")
            bad += v["broken"] + len(odd)
    if not seen:
        print("감사 파일 없음")
        return 2
    print("판정:", "이상 없음" if not bad else "이상 있음(기록기 파일 기준)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
