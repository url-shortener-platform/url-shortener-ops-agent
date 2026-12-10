#!/usr/bin/env python3
"""api 합성 요청 시험(3단계-8, A1 "5분간 합성 요청 60회 실패 0회"). ops-lab 안에 임시 파드 하나를 띄워
클러스터 서비스 주소로 /readyz를 5초 간격으로 보낸다. 끝나면 결과를 모으고 파드를 지운다.

- 이미지는 이미 ops-lab에 있는 ops-bastion:noble-20250529(python3)를 쓴다(내려받기 없음, imagePullPolicy Never).
- 서비스 계정 토큰 없음, root 아님, 권한 제거. namespace는 default(앱 namespace와 Argo CD 관리 대상 밖).
- 실패 = 2초 안에 200을 못 받음(연결 실패·시간 초과·5xx 포함).

  python3 bin/probe-api.py [--count 60] [--every 5]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

CTX = "ops-lab"
NS = "default"
URL = "http://url-shortener-svc.url-shortener.svc.cluster.local/readyz"
LOOP = r'''
import time, urllib.request, datetime as dt, sys
n, every, url = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
kst = dt.timezone(dt.timedelta(hours=9)); start = time.time(); fails = 0
for i in range(n):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            code = r.status
    except Exception as e:
        code = getattr(e, "code", None) or type(e).__name__
    ok = code == 200
    fails += 0 if ok else 1
    print(f"{i+1:02d} {dt.datetime.now(kst):%H:%M:%S} {code} {int((time.time()-t)*1000)}ms", flush=True)
    time.sleep(max(0, start + (i + 1) * every - time.time()))
print(f"RESULT total={n} fail={fails}", flush=True)
'''


def kubectl(*a: str, inp: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["kubectl", "--context", CTX, *a], input=inp, capture_output=True, text=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=60)
    ap.add_argument("--every", type=float, default=5)
    a = ap.parse_args()
    name = f"ops-probe-{int(time.time())}"
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"name": name, "namespace": NS, "labels": {"ops-agent": "probe"}},
           "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534},
                    "containers": [{"name": "probe", "image": "ops-bastion:noble-20250529", "imagePullPolicy": "Never",
                                    "command": ["python3", "-c", LOOP, str(a.count), str(a.every), URL],
                                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                        "capabilities": {"drop": ["ALL"]}},
                                    "resources": {"limits": {"cpu": "100m", "memory": "64Mi"}}}]}}
    r = kubectl("apply", "-f", "-", inp=json.dumps(pod))
    if r.returncode:
        print("파드 생성 실패:", r.stderr.strip()[:200])
        return 2
    print(f"합성 요청 시작: {name}, {a.count}회 × {a.every:g}초 → {URL}", flush=True)
    try:
        end = time.time() + a.count * a.every + 120
        phase = ""
        while time.time() < end:
            phase = kubectl("-n", NS, "get", "pod", name, "-o", "jsonpath={.status.phase}").stdout
            if phase in ("Succeeded", "Failed"):
                break
            time.sleep(5)
        log = kubectl("-n", NS, "logs", name).stdout
    finally:
        kubectl("-n", NS, "delete", "pod", name, "--wait=false")
    print(log.rstrip())
    last = [l for l in log.splitlines() if l.startswith("RESULT ")]
    if not last:
        print(f"판정: 실패(결과 줄 없음, 파드 {phase or '?'})")
        return 1
    fails = int(last[-1].split("fail=")[1])
    total = int(last[-1].split("total=")[1].split()[0])
    ok = fails == 0 and total == a.count
    print("판정:", "통과" if ok else "실패", f"({total - fails}/{total} 성공)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
