#!/usr/bin/env python3
"""비상 호출 점검(5단계-2, 설계 I6). 알람을 만들지 않고 연결만 본다. 값(URL·키)은 출력하지 않는다.

① 키 파일: 있는지, 권한 600, 형식
② IRM 통합 URL: GET 200(틀린 키면 403 — 12-12 실측)
③ Healthchecks: 체크 상태(up·grace·down·paused·new)와 마지막 핑
④ 실행 중 Alertmanager에 20분 경로(irm-oncall)·Watchdog 경로(hc-watchdog)가 있는지
⑤ Hermes 컨테이너에 IRM URL 파일이 연결됐는지(Healthchecks 키는 연결되지 않아야 함)
⑥ Alertmanager가 쓰는 Secret alert-sender의 irm-url·hc-url이 Mac 파일과 같은지(해시 비교, 12-14 추가)
⑦ Alertmanager webhook 발송 실패 누적 0(12-14 추가)
사용: python3 bin/check-oncall.py   종료 코드 0 통과, 1 실패
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = "alert-sender"  # target-alerts.py TOKEN_SECRET과 같음


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def secret_values(ctx: str) -> dict:
    """alert-sender Secret의 키별 값(메모리에서 비교만, 출력하지 않음)."""
    p = subprocess.run(["kubectl", "--context", ctx, "-n", "monitoring", "get", "secret", SECRET, "-o", "jsonpath={.data}"],
                       capture_output=True, text=True, timeout=30)
    if p.returncode:
        raise SystemExit(f"Secret 조회 실패: {p.stderr.strip()[:160]}")
    return {k: base64.b64decode(v).decode("utf-8", "replace").strip() for k, v in json.loads(p.stdout or "{}").items()}


def failed_webhooks(metrics: str) -> int:
    return sum(int(float(l.split()[-1])) for l in metrics.splitlines()
               if l.startswith('alertmanager_notifications_failed_total{integration="webhook"'))


def cluster_rows(ta, q, oc: dict) -> list:
    """⑥ Alertmanager가 실제로 쓰는 Secret의 URL이 Mac 파일과 같은지(12-14: 파일만 맞고 클러스터가 옛 값이면 호출 때에야 드러남)
    ⑦ Alertmanager webhook 발송 실패 수(시작 뒤 누적)가 0인지."""
    rows = []
    try:
        sec = secret_values(q.CTX)
        for key in ("irm-url", "hc-url"):
            if key in oc:
                same = hashlib.sha256(sec.get(key, "").encode()).digest() == hashlib.sha256(oc[key].encode()).digest()
                rows.append((same, f"Alertmanager Secret {key} " + ("파일과 같음" if same else
                             ("없음" if key not in sec else "파일과 다름") + " → python3 bin/target-alerts.py로 다시 적용")))
    except SystemExit as e:
        rows.append((False, str(e)))
    try:
        n = failed_webhooks(q.kraw("get", f"{q.AM}/metrics"))
        rows.append((n == 0, f"Alertmanager webhook 발송 실패 {n}건(시작 뒤 누적)"))
    except SystemExit as e:
        rows.append((False, f"Alertmanager 지표 조회 실패 {e}"))
    return rows


def main() -> int:
    ta = load("ta_check", "bin/target-alerts.py")
    q = load("quiet_check", "bin/oncall-quiet.py")
    rows = []
    files = {"irm-alertmanager.url": True, "hc-watchdog.url": False, "hc-api.key": False}
    for name, required in files.items():
        f = ta.ONCALL / name
        if not f.exists():
            rows.append((not required, f"{name} 없음" + ("" if not required else " (필수)")))
            continue
        mode = stat.S_IMODE(f.stat().st_mode)
        rows.append((mode == 0o600, f"{name} 권한 {oct(mode)[2:]}"))
    try:
        oc = ta.oncall_files()
        rows.append((True, "URL 형식 " + ", ".join(sorted(oc)) if oc else "URL 형식(파일 없음)"))
    except SystemExit as e:
        oc = {}
        rows.append((False, str(e)))
    if "irm-url" in oc:
        r = ta.check_irm(oc["irm-url"])
        rows.append((r == "ok", f"IRM 통합 URL GET {r}"))
    if q.hc_uuid():
        code, body = q.hc("GET", q.hc_uuid())
        st = body.get("status", f"HTTP {code}")
        rows.append((st in ("up", "grace", "paused", "new"), f"Healthchecks 체크 {st}"))
    rows += cluster_rows(ta, q, oc)
    try:
        cfg = json.loads(q.kraw("get", f"{q.AM}/api/v2/status"))["config"]["original"]
        for name, want in (("irm-oncall", "irm-url" in oc), ("hc-watchdog", "hc-url" in oc)):
            if want:
                rows.append((f"name: {name}" in cfg, f"Alertmanager 경로 {name} " + ("있음" if f"name: {name}" in cfg else "없음")))
    except SystemExit as e:
        rows.append((False, f"Alertmanager 조회 실패 {e}"))
    p = subprocess.run(["docker", "inspect", os.environ.get("OPS_AGENT_NAME", "ops-agent-hermes"), "--format",
                        "{{json .Mounts}}"], capture_output=True, text=True)
    if p.returncode == 0:
        mounts = [m.get("Destination", "") for m in json.loads(p.stdout or "[]")]
        rows.append(("/opt/oncall/irm-alertmanager.url" in mounts, "Hermes에 IRM URL 연결"))
        rows.append((not any("hc-api" in m or m == "/opt/oncall" for m in mounts), "Hermes에 Healthchecks 키 없음"))
    else:
        rows.append((False, "Hermes 컨테이너 조회 실패"))
    for ok, msg in rows:
        print(f"{'통과' if ok else '실패'}  {msg}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
