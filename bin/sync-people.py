#!/usr/bin/env python3
"""비공개 ops-exec의 신원 대응표를 받아 Hermes가 읽기 전용으로 쓰는 사본을 만든다.

  python3 bin/sync-people.py                 # ops-exec main의 people/people.yaml을 받음(사용자 gh 로그인 사용)
  python3 bin/sync-people.py --bootstrap     # ops-exec가 생기기 전: 예전 데이터 폴더 표를 그대로 옮김

형식 검사(bin/people_check.py)를 통과해야 쓴다. 값(Slack ID 등)은 출력하지 않는다.
사본: ~/.local/share/ops-agent/people/people.yaml(0600), 출처: people.source.json
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from people_check import parse_text as parse, problems  # noqa: E402

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
OUT = BASE / "people"
REPO = os.environ.get("OPS_EXEC_REPO", "url-shortener-platform/ops-exec")
PATH = "people/people.yaml"


def fetch() -> tuple[str, str]:
    meta = json.loads(subprocess.run(["gh", "api", f"repos/{REPO}/contents/{PATH}?ref=main"],
                                     check=True, capture_output=True, text=True).stdout)
    commit = json.loads(subprocess.run(["gh", "api", f"repos/{REPO}/commits/main", "--jq", "{sha: .sha}"],
                                       check=True, capture_output=True, text=True).stdout)["sha"]
    return base64.b64decode(meta["content"]).decode("utf-8"), commit


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", action="store_true")
    a = ap.parse_args()
    if a.bootstrap:
        src = BASE / "hermes-data" / "ops-fake" / "people.yaml"
        text, origin = src.read_text(encoding="utf-8"), {"source": "bootstrap:hermes-data/ops-fake/people.yaml"}
    else:
        try:
            text, sha = fetch()
        except subprocess.CalledProcessError as e:
            print(f"받기 실패: {REPO}/{PATH}({(e.stderr or '').strip()[:120]})")
            return 1
        origin = {"source": f"{REPO}/{PATH}", "commit": sha}
    bad = problems(parse(text) or {})
    if bad:
        print("형식 검사 실패, 쓰지 않음:")
        for b in bad:
            print(" -", b)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)
    tmp = OUT / "people.yaml.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(OUT / "people.yaml")
    origin["synced_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    (OUT / "people.source.json").write_text(json.dumps(origin, ensure_ascii=False, indent=1), encoding="utf-8")
    n = len((parse(text) or {}).get("people") or [])
    print(f"신원 대응표 {n}명을 썼다(출처 {origin['source']}{' @' + origin.get('commit', '')[:7] if origin.get('commit') else ''}). "
          "Hermes에 반영하려면 bin/run-hermes.sh로 다시 띄운다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
