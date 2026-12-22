#!/usr/bin/env python3
"""알람 수신(설계 I1): minikube Alertmanager가 AI 대상 알람을 Slack #ops-agent-lab에 B 형식으로 보내게 한다.

B 형식(12-02 시연에서 정함): alert-sender 봇 토큰으로 chat.postMessage, 본문 맨 앞(message_text)에 에이전트 멘션.
발생(firing) 때만 멘션하고, 해소(resolved) 글은 멘션 없이 남긴다(에이전트가 해소 글에 반응하지 않게).
보내는 알람: 앱 차트가 ai_ops="enabled" 이름표를 단 것만. 나머지(Watchdog·클러스터 기본 규칙)는 버린다.

훈련 표시(5단계-1): ops-drill이 훈련 중 표시 파일(~/.local/share/ops-agent/drill/active.json)을 두면
발생·해소 글 첫 줄에 "🧪 훈련 <id>"를 붙인다. 멘션은 그대로 맨 앞에 둔다(훈련도 실제 사슬을 지나야 하므로).
훈련 중에는 같은 시간의 다른 AI 알람도 표시가 붙는다(한 번에 훈련 하나, 짧게 돌리는 이유).
비상 호출(5단계-2, 설계 I6): 키 폴더(~/.local/share/ops-agent/oncall/)에 파일이 있으면 경로를 더한다.
  - irm-alertmanager.url: AI 알람이 20분 동안 안 풀리면 Grafana IRM(통합 ops-lab)으로 보낸다(바닥 경로, Hermes가 꺼져도 동작).
    Slack 경로는 continue로 그대로 둔다. 20분 안에 풀리면 IRM에는 아무것도 가지 않는다(group_wait 20m).
  - hc-watchdog.url: Watchdog(늘 발생)을 1분마다 Healthchecks로 보낸다. 끊기면(Prometheus·Alertmanager·노트북이 멈추면) Healthchecks가 호출.
  URL은 alert-sender Secret의 키로만 넣고(url_file) 설정에는 파일 경로만 둔다. 적용 전에 IRM URL을 GET으로 확인한다(틀린 키면 403).
채널 ID·에이전트 ID·토큰은 키 파일(~/.local/share/ops-agent/.env)에서 읽어 클러스터 Secret으로만 넣는다.
저장소와 화면에는 남기지 않는다. 사용: python3 bin/target-alerts.py [--check-only]
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
PROFILE = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
NS = "monitoring"
CONFIG_SECRET = "alertmanager-ops"   # kps-values.yaml alertmanagerSpec.configSecret
TOKEN_SECRET = "alert-sender"        # kps-values.yaml alertmanagerSpec.secrets → /etc/alertmanager/secrets/alert-sender/token
AM_POD = "alertmanager-kps-kube-prometheus-stack-alertmanager-0"
ONCALL = BASE / "oncall"
SECRET_DIR = f"/etc/alertmanager/secrets/{TOKEN_SECRET}"
PAGE_WAIT = "20m"   # 설계 I6: 원인 불명·조치 실패가 아니어도 20분 안 풀리면 사람을 부른다(처리 제한 시간 합 15분 + 여유 5분)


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


DRILL_ID = re.compile(r"^drill-[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,20}$")


def drill_mark() -> str:
    """훈련 중이면 표시 문구("🧪 훈련 <id> · "), 아니면 빈 문자열. id 형식이 어긋나면 표시하지 않는다(템플릿 주입 방지)."""
    f = BASE / "drill" / "active.json"
    if not f.exists():
        return ""
    did = str(json.loads(f.read_text(encoding="utf-8")).get("id", ""))
    if not DRILL_ID.match(did):
        raise SystemExit("훈련 표시 파일의 id 형식이 잘못됨")
    return f"🧪 훈련 {did} · "


def oncall_files() -> dict:
    """있는 비상 호출 URL 파일만 {Secret 키: 값}. 형식이 어긋나면 멈춘다(값은 출력하지 않음)."""
    out = {}
    for key, name, prefix in (("irm-url", "irm-alertmanager.url", "https://"), ("hc-url", "hc-watchdog.url", "https://hc-ping.com/")):
        f = ONCALL / name
        if f.exists():
            v = f.read_text(encoding="utf-8").strip()
            if not v.startswith(prefix) or any(c.isspace() for c in v):
                raise SystemExit(f"{name} 형식이 잘못됨({prefix}로 시작해야 함)")
            out[key] = v
    return out


def check_irm(url: str) -> str:
    """IRM 통합 URL을 GET으로 확인한다(알람을 만들지 않음). 맞으면 200, 틀린 키면 403(12-12 실측)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=15) as r:
            return "ok" if r.status == 200 else f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except Exception as e:  # 연결 실패
        return type(e).__name__


def config(channel: str, aid: str, mark: str = "", irm: bool = False, hc: bool = False) -> str:
    """알람 글(12-03 서식): 발생은 멘션 + 굵은 첫 줄 + 위치·요약·시작(KST)·지문, 해소는 멘션 없이.
    지문(fingerprint)은 자동 사슬(5단계-4)이 Alertmanager에서 같은 알람이 활성인지 대조하는 열쇠다.
    Alertmanager는 Slack에 직접 쓰므로 굵게는 *…*. KST 변환은 템플릿 함수 tz(v0.32에서 확인).
    mark: 훈련 표시(drill_mark). 멘션 바로 뒤, 굵은 제목 앞에 붙는다."""
    first = (f'{{{{ if eq .Status "firing" }}}}<@{aid}> {mark}*🚨 알람 발생: {{{{ .CommonLabels.alertname }}}}*'
             f'{{{{ else }}}}{mark}*✅ 알람 해소: {{{{ .CommonLabels.alertname }}}}*{{{{ end }}}}')
    # 한 묶음에 해소된 알람이 섞여도 발생 중인 알람을 가리킨다(Hermes는 지문이 활성일 때만 조치한다). prod 글과 같은 방식(6-3e)
    one = "(index (or .Alerts.Firing .Alerts) 0)"
    start = f'{{{{ ({one}.StartsAt | tz "Asia/Seoul").Format "15:04:05" }}}}'
    summary = f"{{{{ {one}.Annotations.summary }}}}"
    routes = ""
    receivers = ""
    if hc:
        routes += """    - receiver: hc-watchdog
      matchers: ['alertname="Watchdog"']
      group_by: [alertname]
      group_wait: 0s
      group_interval: 1m
      repeat_interval: 1m
"""
        receivers += f"""  - name: hc-watchdog
    webhook_configs:
      - url_file: {SECRET_DIR}/hc-url
        send_resolved: false
        max_alerts: 1
        timeout: 10s
"""
    routes += f"""    - receiver: slack-ops
      matchers: ['ai_ops="enabled"']{chr(10) + "      continue: true" if irm else ""}
"""
    if irm:
        routes += f"""    - receiver: irm-oncall
      matchers: ['ai_ops="enabled"']
      group_wait: {PAGE_WAIT}
      group_interval: 5m
      repeat_interval: 4h
"""
        receivers += f"""  - name: irm-oncall
    webhook_configs:
      - url_file: {SECRET_DIR}/irm-url
        send_resolved: true
        max_alerts: 50
        timeout: 10s
"""
    return f"""route:
  receiver: drop
  group_by: [alertname, namespace]
  group_wait: 15s
  group_interval: 1m
  repeat_interval: 4h
  routes:
{routes}receivers:
  - name: drop
{receivers}  - name: slack-ops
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
          *지문:* `{{{{ {one}.Fingerprint }}}}`
        title: '{{{{ "" }}}}'
        title_link: '{{{{ "" }}}}'
        text: '{{{{ "" }}}}'
        fallback: '{mark}{{{{ .CommonLabels.alertname }}}} {{{{ .Status }}}}'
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
    mark = drill_mark()
    oc = oncall_files()
    if "irm-url" in oc:
        r = check_irm(oc["irm-url"])
        if r != "ok":
            raise SystemExit(f"IRM 통합 URL 확인 실패({r}) — 틀린 키이거나 통합이 지워짐. 적용하지 않음")
    cfg = config(e["OPS_LAB_CHANNEL_ID"], agent_id(e["SLACK_BOT_TOKEN"]), mark, irm="irm-url" in oc, hc="hc-url" in oc)
    print("훈련 표시:", mark.strip(" ·") or "없음", "· 비상 호출:", ", ".join(
        n for n, k in (("IRM 20분", "irm-url"), ("Healthchecks Watchdog", "hc-url")) if k in oc) or "없음")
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
    for name, data in ((TOKEN_SECRET, {"token": e["ALERT_SENDER_BOT_TOKEN"], **oc}), (CONFIG_SECRET, {"alertmanager.yaml": cfg})):
        r = kubectl("apply", "-f", "-", stdin=secret(name, data))
        if r.returncode:
            raise SystemExit(f"Secret {name} 적용 실패: {r.stderr.decode()[:200]}")
        print(f"Secret {NS}/{name} 적용(값 비출력)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
