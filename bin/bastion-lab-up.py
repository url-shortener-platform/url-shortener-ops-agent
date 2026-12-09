#!/usr/bin/env python3
"""ops-lab에 dev-bastion(3단계-6, 설계 A4)을 만든다. 여러 번 돌려도 같다.

1. 러너 RBAC(target/ops-runner-rbac.yaml): dev-act에 dev-bastion-0 exec, Deployment alloy patch만
2. 이미지 ops-bastion:noble-20250529(일부러 오래된 기반 이미지, runit·node_exporter)를 만들어 minikube에 넣음
3. namespace ops-bastion, StatefulSet dev-bastion, Service, ServiceMonitor 적용
4. 확인: Prometheus up{job="dev-bastion"} = 1, 보안 업데이트 대상이 있음, dev-act 권한 경계

  python3 bin/bastion-lab-up.py           # 만들기·확인
  python3 bin/bastion-lab-up.py --check   # 확인만
  python3 bin/bastion-lab-up.py --reset   # 파드를 지워 이미지 상태(패치 전)로 되돌림
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = os.environ.get("OPS_LAB_CONTEXT", "ops-lab")
PROFILE = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
IMAGE = "ops-bastion:noble-20250529"
NS, POD = "ops-bastion", "dev-bastion-0"
PROM = ("monitoring", "prometheus-kps-kube-prometheus-stack-prometheus-0")
ACT = "system:serviceaccount:ops-runner:ops-run-dev-act"


def run(args, inp=None, check=True) -> str:
    r = subprocess.run(args, input=inp, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"실패: {' '.join(args[:5])} … → {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def k(*a, inp=None, check=True) -> str:
    return run(["kubectl", "--context", LAB, *a], inp=inp, check=check)


def up_value() -> str:
    out = k("-n", PROM[0], "exec", PROM[1], "-c", "prometheus", "--", "wget", "-qO-",
            "http://localhost:9090/api/v1/query?query=up%7Bjob%3D%22dev-bastion%22%7D", check=False)
    try:
        res = json.loads(out)["data"]["result"]
        return res[0]["value"][1] if res else "없음"
    except (ValueError, KeyError, IndexError):
        return "?"


def setup() -> None:
    print("1/4 러너 RBAC", flush=True)
    k("apply", "-f", str(ROOT / "target/ops-runner-rbac.yaml"))
    print("2/4 이미지", flush=True)
    d = ROOT / "target/ops-bastion"
    run(["docker", "build", "-q", "-t", IMAGE, "-f", str(d / "bastion.Dockerfile"), str(d)])
    run(["minikube", "-p", PROFILE, "image", "load", IMAGE])
    print("3/4 dev-bastion 적용", flush=True)
    k("apply", "-f", str(d / "bastion.yaml"))
    k("-n", NS, "rollout", "status", "statefulset/dev-bastion", "--timeout=180s")


def check() -> int:
    print("4/4 확인", flush=True)
    rows = []
    v = "?"
    for _ in range(12):  # 첫 수집까지 최대 1분
        v = up_value()
        if v == "1":
            break
        time.sleep(5)
    rows.append((v == "1", f'Prometheus up{{job="dev-bastion"}} = {v}'))
    n = k("-n", NS, "exec", POD, "--", "sh", "-c",
          "apt-get update -qq >/dev/null 2>&1; unattended-upgrade --dry-run -v 2>/dev/null | "
          "sed -n 's/^Packages that will be upgraded: //p' | wc -w", check=False).strip()
    rows.append((n.isdigit() and int(n) > 0, f"보안 업데이트 대상 {n}개(패치 시험 재료)"))
    sa = k("-n", NS, "get", "pod", POD, "-o", "jsonpath={.spec.automountServiceAccountToken}", check=False).strip()
    rows.append((sa == "false", "dev-bastion에 서비스 계정 토큰 없음"))
    for verb, res, ns, name, want in [
        ("create", "pods/exec", NS, POD, "yes"), ("create", "pods/exec", NS, "other-0", "no"),
        ("create", "pods/exec", "url-shortener", "", "no"), ("create", "pods/exec", "monitoring", "", "no"),
        ("patch", "deployments", "monitoring", "alloy", "yes"), ("patch", "deployments", "monitoring", "kps-grafana", "no"),
        ("delete", "deployments", "monitoring", "alloy", "no"), ("delete", "pods", NS, POD, "no"),
        ("create", "pods", NS, "", "no"), ("get", "secrets", NS, "", "no")]:
        target = f"{res}/{name}" if name else res
        if "/" in res and name:
            target = f"pods/{name}"
            ans = k("auth", "can-i", verb, target, "--subresource=exec", "-n", ns, "--as", ACT, check=False).strip()
        else:
            ans = k("auth", "can-i", verb, target, "-n", ns, "--as", ACT, check=False).strip()
        rows.append((ans == want, f"dev-act {verb} {res}{'/' + name if name else ''} -n {ns} → {ans}(기대 {want})"))
    ok = True
    for good, text in rows:
        ok &= good
        print(("통과  " if good else "실패  ") + text)
    print("판정:", "통과" if ok else "실패", f"({sum(g for g, _ in rows)}/{len(rows)})")
    return 0 if ok else 1


if __name__ == "__main__":
    if "--reset" in sys.argv:
        k("-n", NS, "delete", "pod", POD, "--wait=true")
        k("-n", NS, "rollout", "status", "statefulset/dev-bastion", "--timeout=180s")
        print("dev-bastion을 이미지 상태로 되돌림")
        sys.exit(0)
    if "--check" not in sys.argv:
        setup()
    sys.exit(check())
