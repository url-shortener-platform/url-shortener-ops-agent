#!/usr/bin/env python3
"""1단계 운영 대상(minikube ops-lab) 확인. 모든 조회는 Kubernetes API 서비스 프록시로 한다(설계 P1의 읽기 경로와 같음).

확인: ① 앱 상태·항목 생성·조회 ② Prometheus가 앱을 수집하고 앱 알람 규칙이 올라옴 ③ Loki에 앱 로그
      ④ (선택 --alert) 지금 발생 중인 알람과 Alertmanager 도착
사용: python3 bin/check-target.py [--alert]
종료 코드: 0 통과, 1 실패, 2 클러스터에 닿지 못함
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.parse
from typing import Any, List, Tuple

PROFILE = "ops-lab"
APP = "/api/v1/namespaces/url-shortener/services/url-shortener-svc:80/proxy"
PROM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
AM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-alertmanager:9093/proxy"
LOKI = "/api/v1/namespaces/monitoring/services/loki:3100/proxy"
APP_RULES = {"HighErrorRate", "CacheHitRateLow", "CacheOperationErrorHigh", "DBQueryLatencyHigh", "APIRequestLatencyHigh"}
LAB_RULES = {"OpsApiMemoryHigh", "OpsTargetDown"}   # 5단계-1 target/ops-lab-rules.yaml


def raw(path: str, body: bytes = b"") -> Any:
    cmd = ["kubectl", "--context", PROFILE, "create" if body else "get", "--raw", path] + (["-f", "-"] if body else [])
    p = subprocess.run(cmd, input=body or None, capture_output=True, timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace").strip()[:200])
    return json.loads(p.stdout.decode("utf-8"))


def q(params: dict) -> str:
    return urllib.parse.urlencode(params)


def main() -> int:
    ap = argparse.ArgumentParser(description="1단계 운영 대상 확인")
    ap.add_argument("--alert", action="store_true", help="발생 중인 알람과 Alertmanager 도착도 본다")
    a = ap.parse_args()
    rows: List[Tuple[bool, str]] = []
    try:
        h = raw(f"{APP}/healthz")
    except Exception as e:
        print(f"점검 불가: 앱에 닿지 못함({e})")
        return 2
    rows.append((h.get("status") == "ok", f"앱 healthz {h.get('status')} (버전 {h.get('version')})"))
    item = raw(f"{APP}/items", json.dumps({"name": "check-target", "description": time.strftime("%m-%d %H:%M")}).encode())
    got = raw(f"{APP}/items/{item['id']}")
    rows.append((got.get("id") == item.get("id"), f"항목 생성·조회(id {item.get('id')})"))

    targets = raw(f"{PROM}/api/v1/targets?state=active")["data"]["activeTargets"]
    app_t = [t for t in targets if t["labels"].get("namespace") == "url-shortener"]
    rows.append((bool(app_t) and all(t["health"] == "up" for t in app_t), f"Prometheus 앱 수집 대상 {len(app_t)}개 up"))
    down = [t["labels"].get("job") for t in targets if t["health"] != "up"]
    rows.append((not down, f"Prometheus 수집 대상 {len(targets)}개 중 down {len(down)}개 {down or ''}"))
    rules = {r["name"] for g in raw(f"{PROM}/api/v1/rules?type=alert")["data"]["groups"] for r in g["rules"]}
    rows.append((APP_RULES <= rules, f"앱 알람 규칙 {len(APP_RULES & rules)}/{len(APP_RULES)}개"))
    rows.append((LAB_RULES <= rules, f"ops-lab 알람 규칙(I8·I10) {len(LAB_RULES & rules)}/{len(LAB_RULES)}개"))

    lq = q({"query": '{namespace="url-shortener"}', "start": f"{int(time.time() - 900)}000000000", "limit": "500"})
    streams = raw(f"{LOKI}/loki/api/v1/query_range?{lq}")["data"]["result"]
    by = {}
    for s in streams:
        c = s["stream"].get("container", "?")
        by[c] = by.get(c, 0) + len(s["values"])
    rows.append((by.get("api", 0) > 0, f"Loki 앱 로그(최근 15분) {by}"))

    if a.alert:
        firing = sorted({x["labels"]["alertname"] for x in raw(f"{PROM}/api/v1/alerts")["data"]["alerts"]
                         if x["state"] == "firing" and x["labels"]["alertname"] != "Watchdog"})
        am = sorted({x["labels"]["alertname"] for x in raw(f"{AM}/api/v2/alerts") if x["labels"]["alertname"] != "Watchdog"})
        rows.append((True, f"발생 중 알람 {firing or '없음'} · Alertmanager에 도착 {am or '없음'}"))

    for ok, msg in rows:
        print(f"{'통과' if ok else '실패'}  {msg}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
