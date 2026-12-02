#!/usr/bin/env python3
"""알람 멘션 형식 시험(A~D)용 Alertmanager 설정을 만든다. 토큰·webhook 주소는 git 밖 파일로만 쓴다.

  A: 봇 토큰(chat.postMessage), 멘션은 첨부 text에만         → 예상 무반응
  B: 봇 토큰, 멘션은 message_text(최상위), 발신 봇이 신원 대응표에 있음 → 예상 반응
  C: Incoming Webhook, 멘션은 message_text                  → 예상 무반응(user ID 없음)
  D: B와 같음. 시험 전에 데이터 폴더 people.yaml에서 alert-sender 항목을 잠시 뺀다 → 예상 무반응

  C·D를 막는 것은 SLACK_ALLOWED_USERS가 아니라 ops-fake의 pre_gateway_dispatch 훅이다.
  SLACK_ALLOW_BOTS=mentions이면 멘션하는 봇은 사람용 허용 목록을 건너뛴다(12-02 시험에서 확인).

사용: python3 alert-probe/render.py            (키 파일의 값으로 ~/.local/share/ops-agent/alert-probe/에 쓴다)
      python3 alert-probe/render.py --dry-run  (가짜 값으로 문법 검사용 설정만 쓴다)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
OUT = BASE / ("alert-probe-dryrun" if "--dry-run" in sys.argv else "alert-probe")


def env() -> dict:
    out = {}
    for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def agent_id(token: str) -> str:
    req = urllib.request.Request("https://slack.com/api/auth.test", data=b"",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if not body.get("ok"):
        raise SystemExit(f"auth.test 실패: {body.get('error')}")
    return body["user_id"]


def bot_receiver(name: str, case: str, channel: str, top: str, attach: str) -> str:
    out = [f"  - name: {name}", "    slack_configs:",
           "      - api_url: https://slack.com/api/chat.postMessage",
           "        http_config:",
           "          authorization:",
           "            credentials_file: /etc/alertmanager/secrets/alert-bot-token",
           f"        channel: '{channel}'"]
    if top:
        out.append(f"        message_text: '{top}'")
    out += [f"        title: '[{case}] 시험 알람 {{{{ .CommonLabels.alertname }}}}'",
            f"        text: '{attach}'",
            "        send_resolved: false"]
    return "\n".join(out)


def main() -> None:
    dry = "--dry-run" in sys.argv
    if dry:
        bot, hook, channel, aid = "xoxb-dry-run", "https://hooks.slack.com/services/T0/B0/dryrun", "C0DRYRUN0", "U0AGENT00"
    else:
        e = env()
        missing = [k for k in ("ALERT_SENDER_BOT_TOKEN", "ALERT_SENDER_WEBHOOK_URL", "OPS_LAB_CHANNEL_ID", "SLACK_BOT_TOKEN") if not e.get(k)]
        if missing:
            raise SystemExit(f"키 파일에 없음: {', '.join(missing)}")
        bot, hook, channel, aid = e["ALERT_SENDER_BOT_TOKEN"], e["ALERT_SENDER_WEBHOOK_URL"], e["OPS_LAB_CHANNEL_ID"], agent_id(e["SLACK_BOT_TOKEN"])
    secrets = OUT / "secrets"
    secrets.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)
    os.chmod(secrets, 0o700)
    for name, value in (("alert-bot-token", bot), ("alert-webhook-url", hook)):
        p = secrets / name
        p.write_text(value, encoding="utf-8")
        os.chmod(p, 0o644)  # 컨테이너 사용자(nobody)가 읽게. 폴더가 700이라 다른 Mac 사용자는 못 들어온다
    m = f"<@{aid}>"
    cfg = "\n".join([
        "# 알람 멘션 형식 시험 A~D. render.py가 만든다. 손으로 고치지 않는다.",
        "route:",
        "  receiver: case-b",
        "  group_by: [alertname, case]",
        "  group_wait: 1s",
        "  group_interval: 10s",
        "  repeat_interval: 4h",
        "  routes:",
        *[f"    - matchers: ['case=\"{c}\"']\n      receiver: case-{c.lower()}" for c in "ABCD"],
        "receivers:",
        bot_receiver("case-a", "A", channel, "", f"{m} 첨부 본문에만 멘션(case A)"),
        bot_receiver("case-b", "B", channel, f"{m} [B] 시험 알람 {{{{ .CommonLabels.alertname }}}} (최상위 본문 멘션)", "첨부 본문(멘션 없음)"),
        "  - name: case-c",
        "    slack_configs:",
        "      - api_url_file: /etc/alertmanager/secrets/alert-webhook-url",
        f"        message_text: '{m} [C] 시험 알람 {{{{ .CommonLabels.alertname }}}} (Incoming Webhook, 최상위 본문 멘션)'",
        "        title: '[C] 시험 알람'",
        "        text: '첨부 본문(멘션 없음)'",
        "        send_resolved: false",
        bot_receiver("case-d", "D", channel, f"{m} [D] 시험 알람 {{{{ .CommonLabels.alertname }}}} (발신 봇이 신원 대응표 밖)", "첨부 본문(멘션 없음)"),
        "",
    ])
    p = OUT / "alertmanager.yml"
    p.write_text(cfg, encoding="utf-8")
    os.chmod(p, 0o644)
    print(f"설정을 썼다: {p} (비밀 파일은 {secrets})")


if __name__ == "__main__":
    main()
