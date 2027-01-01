#!/usr/bin/env python3
"""ops-lab에 IP 차단(7단계 T3) 부품을 깐다. 여러 번 돌려도 같다. ops-lab에만 쓴다.

입구 검사와 해제 작업은 플랫폼 저장소의 운영 매니페스트를 그대로 쓴다. 바꾸는 것은 하나다: 입구 검사의 대상을
EKS 그룹 ops-exec-act에서 lab 조치 러너 계정(ops-run-dev-act)으로. 이 글자를 못 찾으면 깔지 않는다.
순서: 입구 검사 → Traefik → 평소 경로 → 해제 작업 → 권한. 권한을 마지막에 주어, 검사 없이 경로를 만들 수 있는 때가 없게 한다.

  python3 bin/block-lab-up.py             # 깔기·확인
  python3 bin/block-lab-up.py --check     # 확인만
  python3 bin/block-lab-up.py --down      # 이 도구가 깐 것만 지우기
  --platform <폴더>                       # 플랫폼 체크아웃(기본 ~/dev/Url-Shortener-EKS-Platform)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
LAB = os.environ.get("OPS_LAB_CONTEXT", "ops-lab")
ACT = "system:serviceaccount:ops-runner:ops-run-dev-act"
GROUP = "'ops-exec-act' in request.userInfo.groups"
NS, ROLE = "url-shortener", "ops-run-block"
NAMES = [f"block-{i:02d}-{e}" for i in range(1, 21) for e in ("web", "websecure")]
POLICIES = ["ops-exec-act-block-only", "ops-exec-act-block-allowlist", "ops-exec-act-block-parts"]
REPO = "https://traefik.github.io/charts"


def run(args: List[str], inp: str | None = None, check: bool = True) -> Tuple[int, str]:
    r = subprocess.run(args, input=inp, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"실패: {' '.join(args[:6])} … → {(r.stderr or r.stdout).strip()[-400:]}")
    return r.returncode, r.stdout + ("" if check else r.stderr)


def k(*a: str, inp: str | None = None, check: bool = True) -> Tuple[int, str]:
    return run(["kubectl", "--context", LAB, *a], inp, check)


def helm(*a: str) -> Tuple[int, str]:
    return run(["helm", "--kube-context", LAB, *a])


def lab_policies(text: str) -> str:
    """운영 입구 검사의 대상만 lab 조치 계정으로. 정책 모두에서 정확히 한 번씩 바뀌어야 한다."""
    if text.count(GROUP) != len(POLICIES):
        raise SystemExit("플랫폼 입구 검사에서 대상 조건을 찾지 못함(모양이 바뀜). 깔지 않음")
    return text.replace(GROUP, f"request.userInfo.username == '{ACT}'")


def chart_version(text: str) -> str:
    m = re.search(r"(?m)^    targetRevision: (\d+\.\d+\.\d+)$", text)
    if not m:
        raise SystemExit("플랫폼 Traefik 차트 버전을 읽지 못함")
    return m.group(1)


def role() -> List[Dict[str, Any]]:
    """운영 Role ops-exec-act의 차단 부분과 같다: 만들기, 그리고 정해진 이름 40개의 읽기·지우기."""
    meta = {"name": ROLE, "namespace": NS, "labels": {"app.kubernetes.io/part-of": "ops-agent"}}
    rule = {"apiGroups": ["traefik.io"], "resources": ["ingressroutes"]}
    return [{"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": meta,
             "rules": [{**rule, "verbs": ["create"]}, {**rule, "resourceNames": NAMES, "verbs": ["get", "delete"]}]},
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": meta,
             "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": ROLE},
             "subjects": [{"kind": "ServiceAccount", "name": "ops-run-dev-act", "namespace": "ops-runner"}]}]


def files(platform: Path) -> Tuple[str, str, str]:
    base = platform / "cluster-addons"
    try:
        return tuple((base / p).read_text(encoding="utf-8") for p in (  # type: ignore[return-value]
            "ops-access/manifests/act-block-only.yaml", "ops-block/manifests/ops-block.yaml", "traefik/application.yaml"))
    except OSError as e:
        raise SystemExit(f"플랫폼 체크아웃에 IP 차단 파일이 없음({Path(str(e.filename)).name}). 최신 main인지 볼 것") from None


def setup(platform: Path) -> None:
    policies, block, app = files(platform)
    policies, version = lab_policies(policies), chart_version(app)
    print("1/5 입구 검사(대상: lab 조치 계정)", flush=True)
    k("apply", "-f", "-", inp=policies)
    print(f"2/5 Traefik {version}", flush=True)
    helm("upgrade", "--install", "traefik", "traefik", "--repo", REPO, "--version", version, "-n", "traefik", "--create-namespace",
         "-f", str(ROOT / "target/ops-block-lab/traefik-values.yaml"), "--wait", "--timeout", "3m")
    print("3/5 평소 경로(시험용 허용 목록)", flush=True)
    k("apply", "-f", str(ROOT / "target/ops-block-lab/routes.yaml"))
    print("4/5 차단 부품·자동 해제 작업", flush=True)
    k("apply", "-f", "-", inp=block)
    print("5/5 조치 계정 권한", flush=True)
    k("apply", "-f", "-", inp=json.dumps({"apiVersion": "v1", "kind": "List", "items": role()}))


def sample(**kw: Any) -> str:
    name = kw.get("name", "block-20-web")
    return json.dumps({
        "apiVersion": "traefik.io/v1alpha1", "kind": "IngressRoute",
        "metadata": {"name": name, "namespace": NS, "labels": kw.get("labels", {"ops-exec/block": "true"}),
                     "annotations": {"ops-exec/request-id": "op-00000000", "ops-exec/minutes": kw.get("minutes", "10")}},
        "spec": {"ingressClassName": "traefik", "entryPoints": ["web"], "routes": [{
            "kind": "Rule", "match": f"Host(`{kw.get('host', 'api.bidservice.store')}`) && ClientIP(`{kw.get('ip', '8.8.4.4')}/32`)", "priority": kw.get("priority", 100000),
            "middlewares": kw.get("mw", [{"name": "ops-block-deny"}]), "services": [{"name": "ops-block-sink", "port": 80}]}]}})


def check() -> int:
    """저장하지 않는 시험 요청(--dry-run=server)으로 입구 검사를 본다."""
    rows = []
    for title, kw, want in (("정상 차단", {}, True), ("허용 목록 IP", {"ip": "11.22.33.44"}, False), ("61분", {"minutes": "61"}, False),
                            ("21번째 자리", {"name": "block-21-web"}, False), ("사설 IP", {"ip": "10.0.0.5"}, False),
                            ("미들웨어 없는 경로", {"mw": []}, False), ("다른 호스트", {"host": "example.com"}, False),
                            ("다른 우선순위", {"priority": 1}, False), ("라벨 없음", {"labels": {}}, False)):
        for _ in range(10):   # 정책을 막 깔았으면 몇 초 걸린다
            code, _out = k("--as", ACT, "create", "--dry-run=server", "-f", "-", inp=sample(**kw), check=False)
            if (code == 0) == want:
                break
            time.sleep(2)
        rows.append(((code == 0) == want, f"{title}: {'통과' if code == 0 else '거절'}"))
    for verb, res in (("patch", "ingressroutes.traefik.io"), ("list", "ingressroutes.traefik.io"), ("create", "middlewares.traefik.io")):
        rows.append((k("--as", ACT, "-n", NS, "auth", "can-i", verb, res, check=False)[1].strip().startswith("no"), f"조치 계정 {verb} {res} 불가"))
    _c, susp = k("-n", "ops-block", "get", "cronjob", "ops-block-expire", "-o", "jsonpath={.spec.suspend}", check=False)
    rows.append((susp.strip() == "false" or susp.strip() == "", "해제 작업이 켜져 있음"))
    for ok, text in rows:
        print(("✅ " if ok else "❌ ") + text)
    good = all(ok for ok, _ in rows)
    print("판정: " + ("통과" if good else "실패"))
    return 0 if good else 1


def down(platform: Path) -> None:
    _p, block, app = files(platform)
    left = k("-n", NS, "get", "ingressroute", "-l", "ops-exec/block=true", "-o", "name", check=False)[1].strip()
    if "block-" in left:
        print("남은 차단도 함께 지움")
        k("-n", NS, "delete", "ingressroute", "-l", "ops-exec/block=true")
    k("-n", NS, "delete", "role,rolebinding", ROLE, "--ignore-not-found")
    k("delete", "-f", "-", "--ignore-not-found", inp=block)
    k("delete", "-f", str(ROOT / "target/ops-block-lab/routes.yaml"), "--ignore-not-found")
    helm("uninstall", "traefik", "-n", "traefik", "--ignore-not-found", "--wait")
    k("delete", "namespace", "traefik", "--ignore-not-found")
    for kind in ("validatingadmissionpolicybinding", "validatingadmissionpolicy"):
        k("delete", kind, *POLICIES, "--ignore-not-found")
    crds = run(["helm", "show", "crds", "traefik", "--repo", REPO, "--version", chart_version(app)])[1]
    k("delete", "-f", "-", "--ignore-not-found", inp=crds)
    print("지움")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--down", action="store_true")
    ap.add_argument("--platform", type=Path, default=Path.home() / "dev/Url-Shortener-EKS-Platform")
    a = ap.parse_args()
    if a.down:
        down(a.platform)
        return 0
    if not a.check:
        setup(a.platform)
    return check()


if __name__ == "__main__":
    sys.exit(main())
