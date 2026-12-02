#!/usr/bin/env python3
"""봇 user ID를 찾고(auth.test), 신원 대응표(people.yaml)와 SLACK_ALLOWED_USERS 줄을 만든다. 토큰은 출력하지 않는다.

사용:
  python3 bin/bot-ids.py                          # 세 봇의 user ID만 보여 준다
  python3 bin/bot-ids.py --write --a U… --b U…    # 데이터 폴더의 people.yaml을 실제 ID로 채운다
"""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
PEOPLE = BASE / "hermes-data" / "ops-fake" / "people.yaml"
BOTS = (("ops-agent", "SLACK_BOT_TOKEN", None), ("ops-report", "OPS_REPORT_BOT_TOKEN", "U_OPS_REPORT_BOT_PLACEHOLDER"),
        ("alert-sender", "ALERT_SENDER_BOT_TOKEN", "U_ALERT_SENDER_BOT_PLACEHOLDER"))


def env() -> dict:
    out = {}
    for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def auth_test(token: str) -> dict:
    req = urllib.request.Request("https://slack.com/api/auth.test", data=b"", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--a", help="계정 A(본인)의 Slack 멤버 ID")
    ap.add_argument("--b", help="계정 B의 Slack 멤버 ID")
    a = ap.parse_args()
    e = env()
    ids = {}
    for name, key, _ph in BOTS:
        if not e.get(key):
            print(f"{name:13s} 토큰 없음({key})")
            continue
        body = auth_test(e[key])
        if not body.get("ok"):
            print(f"{name:13s} 확인 실패: {body.get('error')}")
            continue
        ids[name] = body["user_id"]
        print(f"{name:13s} user ID {body['user_id']}  (워크스페이스 {body.get('team')})")
    if not a.write:
        return
    if not (a.a and a.b and re.match(r"^U[A-Z0-9]+$", a.a) and re.match(r"^U[A-Z0-9]+$", a.b)):
        raise SystemExit("--a, --b에 U로 시작하는 멤버 ID를 넣을 것")
    if "ops-report" not in ids or "alert-sender" not in ids:
        raise SystemExit("ops-report·alert-sender 봇 토큰을 먼저 키 파일에 넣을 것")
    text = (ROOT / "hermes" / "people.example.yaml").read_text(encoding="utf-8")
    text = (text.replace("U_A_PLACEHOLDER", a.a).replace("U_B_PLACEHOLDER", a.b)
                .replace("U_OPS_REPORT_BOT_PLACEHOLDER", ids["ops-report"])
                .replace("U_ALERT_SENDER_BOT_PLACEHOLDER", ids["alert-sender"]))
    PEOPLE.parent.mkdir(parents=True, exist_ok=True)
    PEOPLE.write_text(text, encoding="utf-8")
    os.chmod(PEOPLE, 0o600)
    print(f"신원 대응표를 썼다: {PEOPLE}")
    print("키 파일에 넣을 허용 목록 줄(ID라 비밀값은 아님):")
    print(f"SLACK_ALLOWED_USERS={a.a},{a.b},{ids['ops-report']},{ids['alert-sender']}")


if __name__ == "__main__":
    main()
