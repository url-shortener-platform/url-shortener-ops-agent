#!/usr/bin/env python3
"""쉬는 시간 묵음(5단계-2, 설계 I6). 노트북을 잠재우거나 끄기 전에 켜고, 다시 쓸 때 끈다.

on  [--hours N]  ① Healthchecks Watchdog 체크를 pause(노트북이 멈춰 핑이 끊겨도 호출하지 않음. 다음 핑이 오면 스스로 재개)
                 ② Alertmanager에 AI 알람(ai_ops="enabled") silence N시간(기본 2, 최대 12). Slack 글·20분 호출·에이전트 호출 모두 멈춤
off              silence를 끝내고 Healthchecks에 핑 1회(바로 재개). 노트북이 깨어나 Watchdog이 다시 핑해도 재개된다
status           Healthchecks 체크 상태, 진행 중 silence

키: ~/.local/share/ops-agent/oncall/hc-watchdog.url(핑 URL), hc-api.key(read-write API 키). 값은 출력하지 않는다.
Healthchecks API: POST /api/v3/checks/<uuid>/pause(X-Api-Key), GET /api/v3/checks/<uuid>(status) — 12-12 공식 문서 확인.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
ONCALL = BASE / "oncall"
STATE = ONCALL / "quiet.json"
CTX = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
AM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-alertmanager:9093/proxy"
HC_API = "https://healthchecks.io/api/v3/checks/"


def _read(name: str) -> str:
    f = ONCALL / name
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def hc_uuid() -> str:
    url = _read("hc-watchdog.url")
    if not url.startswith("https://hc-ping.com/"):
        return ""
    return url.rstrip("/").split("/")[-1]


def hc(method: str, path: str) -> Tuple[int, Dict[str, Any]]:
    key = _read("hc-api.key")
    if not key:
        return 0, {"error": "API 키 파일 없음"}
    req = urllib.request.Request(HC_API + path, method=method, headers={"X-Api-Key": key},
                                 data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def hc_ping() -> int:
    url = _read("hc-watchdog.url")
    if not url:
        return 0
    with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=15) as r:
        return r.status


def kraw(verb: str, path: str, body: bytes = b"") -> str:
    cmd = ["kubectl", "--context", CTX, verb, "--raw", path] + (["-f", "-"] if body else [])
    p = subprocess.run(cmd, input=body or None, capture_output=True, timeout=30)
    if p.returncode:
        raise SystemExit(f"Alertmanager 요청 실패: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return p.stdout.decode("utf-8", "replace")


AM_POD = ["-n", "monitoring", "alertmanager-kps-kube-prometheus-stack-alertmanager-0", "-c", "alertmanager", "--"]
AM_URL = "--alertmanager.url=http://localhost:9093"


def amtool(*args: str) -> str:
    """silence 만들기·끝내기는 Alertmanager 파드 안의 amtool로(API 프록시는 POST 본문을 받지 않음, 12-12 실측)."""
    p = subprocess.run(["kubectl", "--context", CTX, "exec"] + AM_POD + ["amtool", AM_URL] + list(args),
                       capture_output=True, timeout=30)
    if p.returncode:
        raise SystemExit(f"amtool 실패: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return p.stdout.decode("utf-8", "replace").strip()


def kst(iso: str) -> str:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (t + timedelta(hours=9)).strftime("%m-%d %H:%M")


def cmd_on(a: argparse.Namespace) -> int:
    if not 1 <= a.hours <= 12:
        raise SystemExit("--hours는 1~12")
    amtool("silence", "query")  # Alertmanager에 닿는지 먼저(실패하면 Healthchecks pause 전에 멈춤)
    out = {}
    u = hc_uuid()
    if u:
        code, _ = hc("POST", f"{u}/pause")
        out["healthchecks"] = "pause" if code == 200 else f"실패 HTTP {code}"
    else:
        out["healthchecks"] = "체크 없음(건너뜀)"
    end = datetime.now(timezone.utc) + timedelta(hours=a.hours)
    sid = amtool("silence", "add", "ai_ops=enabled", f"--duration={a.hours}h",
                 "--author=ops-agent oncall-quiet", "--comment=쉬는 시간 묵음(bin/oncall-quiet.py)")
    ONCALL.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"silence": sid, "ends": end.isoformat()}), encoding="utf-8")
    out["alertmanager"] = f"silence ~{kst(end.isoformat())} KST"
    print("묵음 켬:", json.dumps(out, ensure_ascii=False))
    return 0 if out["healthchecks"] in ("pause", "체크 없음(건너뜀)") else 1


def cmd_off(_: argparse.Namespace) -> int:
    out = {}
    if STATE.exists():
        sid = json.loads(STATE.read_text(encoding="utf-8")).get("silence", "")
        if sid:
            amtool("silence", "expire", sid)
        STATE.unlink()
        out["alertmanager"] = "silence 끝"
    else:
        out["alertmanager"] = "묵음 기록 없음"
    out["healthchecks"] = f"핑 HTTP {hc_ping()}" if hc_uuid() else "체크 없음"
    print("묵음 끔:", json.dumps(out, ensure_ascii=False))
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    u = hc_uuid()
    if u:
        code, body = hc("GET", u)
        print("Healthchecks:", body.get("status", f"HTTP {code}"), "· 마지막 핑",
              kst(body["last_ping"]) + " KST" if body.get("last_ping") else "없음")
    else:
        print("Healthchecks: 체크 없음")
    sil = [s for s in json.loads(kraw("get", f"{AM}/api/v2/silences"))
           if s.get("status", {}).get("state") == "active" and s.get("createdBy") == "ops-agent oncall-quiet"]
    print("Alertmanager 묵음:", ", ".join(f"~{kst(s['endsAt'])} KST" for s in sil) or "없음")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="쉬는 시간 묵음(5단계-2)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    on = sub.add_parser("on")
    on.add_argument("--hours", type=int, default=2)
    on.set_defaults(fn=cmd_on)
    sub.add_parser("off").set_defaults(fn=cmd_off)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
