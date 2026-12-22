#!/usr/bin/env python3
"""ops-lab 실행 러너 시작기(3단계-1, 설계 R1·A0, 결정 1: 전용 컨테이너).

  python3 runner/launcher.py run      # 라벨마다(dev-wait·dev-act) 대기 러너 1개를 늘 유지한다(Ctrl+C로 끝)
  python3 runner/launcher.py once     # 한 번만 맞추고 끝(시험용)
  python3 runner/launcher.py status   # 러너 컨테이너·GitHub 등록 상태(값 없이)
  python3 runner/launcher.py down     # 러너 컨테이너를 멈추고 등록을 지운다

러너 하나 = job 하나(JIT). 러너가 job을 마치면 GitHub가 등록을 지우고 컨테이너가 끝난다(--rm). 시작기가 빈 자리를 새 러너로 채운다.
자격증명이 있는 곳:
- ops-runner App 키: ~/.local/share/ops-agent/github-apps/ops-runner/key.pem(0600). 이 시작기만 읽는다.
- 러너마다 JIT 설정과 kube 토큰(24시간): ~/.local/share/ops-agent/runner/runs/<이름>/(0700, 파일 0600) → 그 러너 컨테이너에만 읽기 전용 연결.
  컨테이너가 끝나면 폴더를 지운다. Hermes 컨테이너에는 어느 것도 연결하지 않는다(bin/check-boundary.py가 확인).
값(키·토큰·JIT 설정)은 출력하지 않는다.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import github_apps as ga  # noqa: E402

LABELS = ("dev-wait", "dev-act")
COMMON_LABEL = "ops-lab"
IMAGE = os.environ.get("OPS_RUNNER_IMAGE", "ops-agent-runner:2.338.2")
NETWORK = "ops-runner-net"
LAB = os.environ.get("OPS_LAB_CONTEXT", "ops-lab")
RUNS = ga.BASE / "runner" / "runs"
TOKEN_TTL = "24h"
RECYCLE_AFTER = 12 * 3600  # 대기 러너는 kube 토큰이 끝나기 전에 새로 바꾼다
PREFIX = "ops-runner-"
HOOK = "job-started.sh"  # main이 아닌 코드의 job을 시작 전에 멈춘다. 이미지를 다시 만들지 않게 러너 폴더에 함께 넣는다(없으면 job이 실패)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def sh(cmd: List[str], **kw) -> Tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    return p.returncode, (p.stdout if p.returncode == 0 else p.stderr).strip()


# ---------------- GitHub(ops-runner App) ----------------

class GitHub:
    def __init__(self) -> None:
        d = ga.role_dir("ops-runner")
        meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
        self.issuer = str(meta.get("client_id") or meta.get("id"))
        self.key = d / "key.pem"
        self.token: Optional[str] = None
        self.exp = 0.0

    def _token(self) -> str:
        if self.token and time.time() < self.exp - 300:
            return self.token
        jwt = ga.app_jwt(self.issuer, self.key)
        st, inst = ga.call("GET", "/app/installations", bearer=jwt)
        mine = [i for i in (inst if st == 200 and isinstance(inst, list) else [])
                if (i.get("account") or {}).get("login") == ga.ORG]
        if not mine:
            raise RuntimeError(f"ops-runner App이 조직 {ga.ORG}에 설치되지 않음(HTTP {st})")
        st, tok = ga.call("POST", f"/app/installations/{mine[0]['id']}/access_tokens", bearer=jwt)
        if st != 201 or not isinstance(tok, dict):
            raise RuntimeError(f"설치 토큰 발급 실패 HTTP {st}")
        self.token, self.exp = tok["token"], time.time() + 3000
        return self.token

    def call(self, method: str, path: str, body: Optional[Dict] = None) -> Tuple[int, object]:
        return ga.call(method, path, bearer=self._token(), body=body)

    def default_group(self) -> Dict:
        st, out = self.call("GET", f"/orgs/{ga.ORG}/actions/runner-groups")
        groups = (out or {}).get("runner_groups", []) if st == 200 and isinstance(out, dict) else []
        dg = [g for g in groups if g.get("default")]
        if not dg:
            raise RuntimeError(f"러너 그룹 조회 실패 HTTP {st}")
        return dg[0]

    def runners(self) -> List[Dict]:
        st, out = self.call("GET", f"/orgs/{ga.ORG}/actions/runners?per_page=100")
        if st != 200 or not isinstance(out, dict):
            raise RuntimeError(f"러너 목록 조회 실패 HTTP {st}")
        return [r for r in out.get("runners", []) if str(r.get("name", "")).startswith(PREFIX)]

    def jit(self, name: str, label: str, group_id: int) -> Tuple[int, str]:
        st, out = self.call("POST", f"/orgs/{ga.ORG}/actions/runners/generate-jitconfig",
                            {"name": name, "runner_group_id": group_id, "labels": [COMMON_LABEL, label],
                             "work_folder": "_work"})
        if st != 201 or not isinstance(out, dict):
            raise RuntimeError(f"JIT 설정 발급 실패 HTTP {st}: {(out or {}).get('message') if isinstance(out, dict) else ''}")
        return int(out["runner"]["id"]), out["encoded_jit_config"]

    def delete(self, runner_id: int) -> int:
        st, _ = self.call("DELETE", f"/orgs/{ga.ORG}/actions/runners/{runner_id}")
        return st


def group_problems(g: Dict) -> List[str]:
    """러너가 공개 저장소에서 돌면 안 된다(GitHub 권고, 설계 R1). Free 조직이라 그룹은 기본 그룹 하나뿐이다."""
    out = []
    if g.get("allows_public_repositories"):
        out.append("기본 러너 그룹이 공개 저장소를 허용함(조직 설정 → Actions → Runner groups → Default에서 끄기)")
    return out


# ---------------- kube 토큰과 kubeconfig ----------------

def lab_cluster() -> Tuple[str, str]:
    code, out = sh(["kubectl", "config", "view", "--raw", "--minify", "--context", LAB, "-o", "json"])
    if code:
        raise RuntimeError(f"kube 설정 읽기 실패: {out[:120]}")
    c = json.loads(out)["clusters"][0]["cluster"]
    port = c["server"].rsplit(":", 1)[1]
    if c.get("certificate-authority-data"):
        ca = c["certificate-authority-data"]
    else:
        ca = base64.b64encode(Path(c["certificate-authority"]).read_bytes()).decode()
    return port, ca


def kubeconfig(label: str) -> str:
    port, ca = lab_cluster()
    code, tok = sh(["kubectl", "--context", LAB, "-n", "ops-runner", "create", "token", f"ops-run-{label}",
                    f"--duration={TOKEN_TTL}"])
    if code:
        raise RuntimeError(f"kube 토큰 발급 실패({label}): {tok[:120]}")
    # 러너는 Hermes와 다른 네트워크에 있으므로 Mac에 열린 API 포트로 간다. 인증서 이름은 localhost로 맞춘다.
    return json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": "ops-lab",
        "clusters": [{"name": "ops-lab", "cluster": {"server": f"https://host.docker.internal:{port}",
                                                     "certificate-authority-data": ca, "tls-server-name": "localhost"}}],
        "users": [{"name": f"ops-run-{label}", "user": {"token": tok}}],
        "contexts": [{"name": "ops-lab", "context": {"cluster": "ops-lab", "user": f"ops-run-{label}"}}],
    })


# ---------------- 컨테이너 ----------------

def docker_args(name: str, label: str, runner_id: int, run_dir: Path) -> List[str]:
    return [
        "docker", "run", "-d", "--rm", "--name", name,
        "--label", "ops-agent=runner", "--label", f"ops-runner-label={label}",
        "--label", f"ops-runner-id={runner_id}", "--label", f"ops-runner-started={int(time.time())}",
        "--network", NETWORK, "--add-host", "host.docker.internal:host-gateway",
        "--user", "1001:1001", "--read-only",
        # /home/runner는 빈 tmpfs(설치본 링크·등록 정보·작업 폴더). job 스크립트가 _work/_temp에서 돌므로 exec 허용
        "--tmpfs", "/home/runner:uid=1001,gid=1001,mode=0700,exec,size=2g",
        "--tmpfs", "/tmp:uid=1001,gid=1001,mode=1777,exec",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "1g", "--pids-limit", "512",
        "-v", f"{run_dir}:/run/ops:ro", "-e", "KUBECONFIG=/run/ops/kubeconfig",
        "-e", f"ACTIONS_RUNNER_HOOK_JOB_STARTED=/run/ops/{HOOK}",
        "--entrypoint", "/opt/ops-entry.sh", IMAGE,
    ]


def containers() -> List[Dict]:
    code, out = sh(["docker", "ps", "-a", "--filter", "label=ops-agent=runner", "--format", "{{json .}}"])
    if code:
        raise RuntimeError(f"docker ps 실패: {out[:120]}")
    rows = []
    for line in out.splitlines():
        d = json.loads(line)
        labels = dict(kv.split("=", 1) for kv in d.get("Labels", "").split(",") if "=" in kv)
        rows.append({"name": d["Names"], "state": d["State"], "label": labels.get("ops-runner-label"),
                     "runner_id": int(labels.get("ops-runner-id", "0")),
                     "started": int(labels.get("ops-runner-started", "0"))})
    return rows


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def start(gh: GitHub, label: str, group_id: int) -> str:
    name = f"{PREFIX}{label}-{time.strftime('%m%d%H%M%S')}"
    run_dir = RUNS / name
    os.makedirs(RUNS, mode=0o700, exist_ok=True)
    os.chmod(RUNS.parent, 0o700)
    os.chmod(RUNS, 0o700)
    os.makedirs(run_dir, mode=0o700)
    try:
        # 러너 uid 1001이 읽을 수 있어야 한다. Docker Desktop 파일 공유는 Mac 사용자 권한으로 읽으므로 0600으로 충분하다.
        write_private(run_dir / HOOK, (ROOT / "runner" / HOOK).read_text(encoding="utf-8"))
        write_private(run_dir / "kubeconfig", kubeconfig(label))
        runner_id, jit = gh.jit(name, label, group_id)
        write_private(run_dir / "jit", jit)
        del jit
        code, out = sh(docker_args(name, label, runner_id, run_dir))
        if code:
            gh.delete(runner_id)
            raise RuntimeError(f"러너 컨테이너 시작 실패: {out[:200]}")
        log(f"{label}: 러너 {name}(id {runner_id}) 시작")
        return name
    except Exception:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise


def stop(gh: GitHub, c: Dict, why: str) -> None:
    if c["runner_id"]:
        gh.delete(c["runner_id"])  # 대기 중이면 등록부터 지워 job을 받지 않게 한다
    sh(["docker", "rm", "-f", c["name"]])
    shutil.rmtree(RUNS / c["name"], ignore_errors=True)
    log(f"{c['label']}: 러너 {c['name']} 정리({why})")


def reconcile(gh: GitHub, group_id: int) -> None:
    cs = containers()
    live = {c["name"] for c in cs if c["state"] == "running"}
    # 끝난 러너의 폴더(자격증명)를 지운다
    if RUNS.exists():
        for d in RUNS.iterdir():
            if d.name not in live:
                shutil.rmtree(d, ignore_errors=True)
    for c in cs:
        if c["state"] != "running":
            sh(["docker", "rm", "-f", c["name"]])
    # GitHub에만 남은 등록(컨테이너가 죽은 러너)을 지운다
    for r in gh.runners():
        if r["name"] not in live and not r.get("busy"):
            gh.delete(int(r["id"]))
            log(f"남은 등록 {r['name']} 삭제")
    busy = {int(r["id"]): bool(r.get("busy")) for r in gh.runners()}
    for label in LABELS:
        mine = [c for c in cs if c["label"] == label and c["state"] == "running"]
        for c in mine:
            if time.time() - c["started"] > RECYCLE_AFTER and not busy.get(c["runner_id"]):
                stop(gh, c, "대기 12시간 넘음, 새 토큰으로 교체")
                mine.remove(c)
        if not mine:
            start(gh, label, group_id)


def check_group(gh: GitHub) -> int:
    g = gh.default_group()
    probs = group_problems(g)
    if probs:
        for p in probs:
            log("중단: " + p)
        raise SystemExit(2)
    return int(g["id"])


def cmd_run(once: bool) -> int:
    gh = GitHub()
    group_id = check_group(gh)
    stopping = {"v": False}
    signal.signal(signal.SIGTERM, lambda *_: stopping.__setitem__("v", True))
    while True:
        try:
            reconcile(gh, group_id)
        except Exception as e:  # 한 번 실패해도 다음 주기에 다시 맞춘다
            log(f"맞추기 실패: {e}")
            if once:
                return 1
        if once or stopping["v"]:
            return 0
        for _ in range(10):
            if stopping["v"]:
                return 0
            time.sleep(1)


def cmd_status() -> int:
    gh = GitHub()
    g = gh.default_group()
    print(f"러너 그룹: {g.get('name')} · 공개 저장소 허용 {g.get('allows_public_repositories')}")
    for c in containers():
        print(f"컨테이너 {c['name']} {c['state']} 라벨 {c['label']} id {c['runner_id']}")
    for r in gh.runners():
        print(f"등록 {r['name']} {r.get('status')} busy={r.get('busy')} 라벨 {[x['name'] for x in r.get('labels', [])]}")
    return 0


def cmd_down() -> int:
    gh = GitHub()
    for c in containers():
        stop(gh, c, "down")
    for r in gh.runners():
        gh.delete(int(r["id"]))
        log(f"등록 {r['name']} 삭제")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="ops-lab 실행 러너 시작기")
    ap.add_argument("cmd", choices=["run", "once", "status", "down"])
    a = ap.parse_args()
    if a.cmd in ("run", "once"):
        return cmd_run(a.cmd == "once")
    return cmd_status() if a.cmd == "status" else cmd_down()


if __name__ == "__main__":
    sys.exit(main())
