#!/usr/bin/env python3
"""쉬는 시간 묵음(5단계-2, 설계 I6). 노트북을 잠재우거나 끄기 전에 켜고, 다시 쓸 때 끈다.

on  [--hours N]  ① Alertmanager에 Watchdog silence N시간(기본 2, 최대 12). Healthchecks로 가는 핑을 멈춘다
                 ② AI 알람(ai_ops="enabled") silence N시간. Slack 글·20분 호출·에이전트 호출 모두 멈춤
                 ③ Healthchecks Watchdog 체크를 pause(노트북이 멈춰 핑이 끊겨도 호출하지 않음). 5초 뒤 paused인지 다시 보고
                    아니면(①보다 먼저 떠난 핑) 한 번 더 pause
                 순서가 중요하다: pause는 다음 핑에 스스로 풀리므로 ①로 핑을 먼저 멈춰야 한다. 12-12 22:34 실측 결함 —
                 Watchdog은 ai_ops 이름표가 없어 ②에 안 걸렸고, 깨어 있는 동안 22:36 핑이 pause를 풀어 잠든 뒤 호출 2건.
                 N시간이 지나면 silence가 끝나 핑이 돌아오고 pause도 스스로 풀린다(감시가 꺼진 채 남지 않음).
off              이 도구가 만든 진행 중 silence를 모두 끝내고(이미 끝난 것은 건너뜀) Healthchecks에 핑 1회(바로 재개)
status           Healthchecks 체크 상태, 진행 중 silence(무엇을 막는지)

키: ~/.local/share/ops-agent/oncall/hc-watchdog.url(핑 URL), hc-api.key(read-write API 키). 값은 출력하지 않는다.
Healthchecks API: POST /api/v3/checks/<uuid>/pause(X-Api-Key), GET /api/v3/checks/<uuid>(status) — 12-12 공식 문서 확인.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
ONCALL = BASE / "oncall"
STATE = ONCALL / "quiet.json"
CTX = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
AM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-alertmanager:9093/proxy"
HC_API = "https://healthchecks.io/api/v3/checks/"
AUTHOR = "ops-agent oncall-quiet"
# 묵음 대상. Watchdog을 먼저 막아야 Healthchecks pause가 유지된다(위 설명).
QUIET = (("alertname=Watchdog", "Watchdog 핑 멈춤"), ("ai_ops=enabled", "AI 알람"))
RECHECK_SECONDS = 5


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


def ours_active() -> List[Dict[str, Any]]:
    """이 도구가 만든 진행 중(active·pending) silence. 이미 끝난 것(expired)은 빼므로 off가 다시 끝내려다 실패하지 않는다."""
    return [s for s in json.loads(kraw("get", f"{AM}/api/v2/silences"))
            if s.get("createdBy") == AUTHOR and s.get("status", {}).get("state") in ("active", "pending")]


def what(s: Dict[str, Any]) -> str:
    return ",".join(f"{m.get('name')}={m.get('value')}" for m in s.get("matchers") or [])


def pause_hc(u: str) -> str:
    code, _ = hc("POST", f"{u}/pause")
    if code != 200:
        return f"실패 HTTP {code}"
    time.sleep(RECHECK_SECONDS)
    code, body = hc("GET", u)
    if body.get("status") == "paused":
        return "pause"
    # silence 전에 이미 떠난 Watchdog 핑이 pause를 풀었을 수 있다 → 한 번 더(그 뒤 핑은 silence가 막는다)
    code, _ = hc("POST", f"{u}/pause")
    return "pause(재시도)" if code == 200 else f"실패 HTTP {code}"


def cmd_on(a: argparse.Namespace) -> int:
    if not 1 <= a.hours <= 12:
        raise SystemExit("--hours는 1~12")
    now = ours_active()  # Alertmanager에 닿는지도 여기서 본다(실패하면 아무것도 바꾸기 전에 멈춤)
    if now:
        raise SystemExit("이미 묵음 중: " + ", ".join(f"{what(s)} ~{kst(s['endsAt'])} KST" for s in now)
                         + " — 바꾸려면 off 먼저")
    end = datetime.now(timezone.utc) + timedelta(hours=a.hours)
    sids = []
    ONCALL.mkdir(mode=0o700, parents=True, exist_ok=True)
    for matcher, why in QUIET:  # Watchdog 먼저
        sids.append(amtool("silence", "add", matcher, f"--duration={a.hours}h", f"--author={AUTHOR}",
                           f"--comment=쉬는 시간 묵음: {why}(bin/oncall-quiet.py)"))
        STATE.write_text(json.dumps({"silences": sids, "ends": end.isoformat()}), encoding="utf-8")
    out = {"alertmanager": f"silence {len(sids)}개(Watchdog·AI 알람) ~{kst(end.isoformat())} KST"}
    u = hc_uuid()
    out["healthchecks"] = pause_hc(u) if u else "체크 없음(건너뜀)"
    print("묵음 켬:", json.dumps(out, ensure_ascii=False))
    return 0 if out["healthchecks"] in ("pause", "pause(재시도)", "체크 없음(건너뜀)") else 1


def cmd_off(_: argparse.Namespace) -> int:
    out = {}
    recorded = []
    if STATE.exists():
        try:
            st = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            st = {}
        recorded = st.get("silences") or ([st["silence"]] if st.get("silence") else [])  # 12-12 형식도 읽는다
    active = ours_active()  # 기록이 없어도 이 도구가 만든 진행 중 silence는 모두 끝낸다
    for s in active:
        amtool("silence", "expire", s["id"])
    if STATE.exists():
        STATE.unlink()
    if active:
        out["alertmanager"] = f"silence {len(active)}개 끝"
    else:
        out["alertmanager"] = "이미 끝남(기록만 정리)" if recorded else "묵음 기록 없음"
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
    sil = ours_active()
    print("Alertmanager 묵음:", ", ".join(f"{what(s)} ~{kst(s['endsAt'])} KST" for s in sil) or "없음")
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
