#!/usr/bin/env python3
"""알람 수신(설계 I1): minikube Alertmanager가 AI 대상 알람을 Slack #ops-agent-lab에 B 형식으로 보내게 한다.

B 형식(12-02 시연에서 정함): alert-sender 봇 토큰으로 chat.postMessage, 본문 맨 앞(message_text)에 에이전트 멘션.
발생(firing) 때만 멘션하고, 해소(resolved) 글은 멘션 없이 남긴다(에이전트가 해소 글에 반응하지 않게).
보내는 알람: 앱 차트가 ai_ops="enabled" 이름표를 단 것만. 나머지(Watchdog·클러스터 기본 규칙)는 버린다.

채널 ID·에이전트 ID·토큰은 키 파일(~/.local/share/ops-agent/.env)에서 읽어 클러스터 Secret으로만 넣는다.
저장소와 화면에는 남기지 않는다. 사용: python3 bin/target-alerts.py [--check-only]
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
PROFILE = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
NS = "monitoring"
CONFIG_SECRET = "alertmanager-ops"   # kps-values.yaml alertmanagerSpec.configSecret
TOKEN_SECRET = "alert-sender"        # kps-values.yaml alertmanagerSpec.secrets → /etc/alertmanager/secrets/alert-sender/token
AM_POD = "alertmanager-kps-kube-prometheus-stack-alertmanager-0"


def env() -> dict:
    out = {}
    for line in (BASE / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def agent_id(token: str) -> str:
    req = urllib.request.Request("https://slack.com/api/auth.test", data=b"", headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as r:
        body = json.loads(r.read().decode("utf-8"))
    if not body.get("ok"):
        raise SystemExit(f"auth.test 실패: {body.get('error')}")
    return body["user_id"]


def config(channel: str, aid: str) -> str:
    """알람 글(12-03 서식): 발생은 멘션 + 굵은 첫 줄 + 위치·요약·시작(KST), 해소는 멘션 없이.
    Alertmanager는 Slack에 직접 쓰므로 굵게는 *…*. KST 변환은 템플릿 함수 tz(v0.32에서 확인)."""
    first = (f'{{{{ if eq .Status "firing" }}}}<@{aid}> *🚨 알람 발생: {{{{ .CommonLabels.alertname }}}}*'
             f'{{{{ else }}}}*✅ 알람 해소: {{{{ .CommonLabels.alertname }}}}*{{{{ end }}}}')
    start = '{{ ((index .Alerts 0).StartsAt | tz "Asia/Seoul").Format "15:04:05" }}'
    summary = '{{ (index .Alerts 0).Annotations.summary }}'
    return f"""route:
  receiver: drop
  group_by: [alertname, namespace]
  group_wait: 15s
  group_interval: 1m
  repeat_interval: 4h
  routes:
    - receiver: slack-ops
      matchers: ['ai_ops="enabled"']
receivers:
  - name: drop
  - name: slack-ops
    slack_configs:
      - api_url: https://slack.com/api/chat.postMessage
        http_config:
          authorization:
            credentials_file: /etc/alertmanager/secrets/{TOKEN_SECRET}/token
        channel: '{channel}'
        message_text: |-
          {first}
          *위치:* {{{{ .CommonLabels.namespace }}}} · {{{{ .CommonLabels.cluster_id }}}}
          *요약:* {summary}
          *시작:* {start} KST
        title: ''
        text: ''
        fallback: '{{{{ .CommonLabels.alertname }}}} {{{{ .Status }}}}'
        send_resolved: true
"""


def kubectl(*args: str, stdin: bytes = b"") -> subprocess.CompletedProcess:
    return subprocess.run(["kubectl", "--context", PROFILE, *args], input=stdin or None, capture_output=True)


def secret(name: str, data: dict) -> bytes:
    return json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": NS},
                       "type": "Opaque", "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}).encode()


def main() -> int:
    e = env()
    for k in ("ALERT_SENDER_BOT_TOKEN", "OPS_LAB_CHANNEL_ID", "SLACK_BOT_TOKEN"):
        if not e.get(k):
            raise SystemExit(f"키 파일에 {k}가 없음")
    cfg = config(e["OPS_LAB_CHANNEL_ID"], agent_id(e["SLACK_BOT_TOKEN"]))
    # 문법 검사: 실행 중인 Alertmanager 파드의 amtool로(설정 내용은 출력하지 않음).
    # 처음 설치 때는 파드가 없으므로(이 Secret이 있어야 뜬다) 검사를 건너뛰고 Secret부터 넣는다.
    if kubectl("-n", NS, "get", "pod", AM_POD).returncode:
        print("Alertmanager 파드 없음 — 문법 검사 건너뜀(설치 뒤 다시 실행하면 검사함)")
        chk = subprocess.CompletedProcess([], 0, b"", b"")
    else:
        chk = None
    chk = chk or kubectl("-n", NS, "exec", "-i", AM_POD, "-c", "alertmanager", "--", "sh", "-c",
                  "cat > /alertmanager/ops-am-check.yml && amtool check-config /alertmanager/ops-am-check.yml; rc=$?; rm -f /alertmanager/ops-am-check.yml; exit $rc",
                  stdin=cfg.encode())
    out = chk.stdout.decode() + chk.stderr.decode()
    if chk.returncode:
        print("설정 검사 실패:", out.replace(e["OPS_LAB_CHANNEL_ID"], "<채널>")[-400:])
        return 1
    print("설정 검사 통과(amtool):", " ".join(l.strip() for l in out.splitlines() if "SUCCESS" in l or "Found" in l)[:160])
    if "--check-only" in sys.argv:
        return 0
    for name, data in ((TOKEN_SECRET, {"token": e["ALERT_SENDER_BOT_TOKEN"]}), (CONFIG_SECRET, {"alertmanager.yaml": cfg})):
        r = kubectl("apply", "-f", "-", stdin=secret(name, data))
        if r.returncode:
            raise SystemExit(f"Secret {name} 적용 실패: {r.stderr.decode()[:200]}")
        print(f"Secret {NS}/{name} 적용(값 비출력)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
