#!/usr/bin/env python3
"""실행 경로 환경 점검(3단계-7, 설계 D1·R1). 값은 출력하지 않는다(경로·이름·개수만).

1. 자격증명 목록: Hermes 컨테이너(root로 전체 검색) 안의 비밀 모양 파일·환경변수 중, 같은 이미지의 빈 컨테이너에는 없는 것이
   허용 목록과 정확히 같아야 한다(App 키 2, k8s 읽기 토큰, Grafana 초안 키, Slack 토큰 2, LLM 키 1). Docker 소켓·SA 토큰 폴더 없음.
2. Hermes의 GitHub App 2개: 설치 권한과 저장소가 정의(bin/github_apps.py ROLES)와 같다.
3. 러너: 2개 online, 라벨(ops-lab+dev-act/dev-wait), 기본 러너 그룹이 공개 저장소를 받지 않음.
4. 카탈로그(ops-exec main)와 Hermes 실제 경로(exectools.PLAYBOOKS)가 같다: 이름·권한(auto_exec / 역할).
5. ops-exec workflow가 모두 켜져 있다(남은 위험 ①: Actions 쓰기로 끌 수 있음 → 탐지).
6. 실행 장부(Issue #50)의 run이 모두 남아 있다(남은 위험 ①: run 삭제 → 탐지).
7. 정지 표시 OPS_EXEC_STOP이 있고 0 또는 1이다.
8. 다시 실행·호출자 검사가 main의 workflow에 들어 있다.

  python3 bin/check-exec.py
"""
from __future__ import annotations

import ast
import base64
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_apps as G  # noqa: E402
import llm_profile  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ORG = "url-shortener-platform"
EXEC = f"{ORG}/ops-exec"
LEDGER_ISSUE = 50
HERMES = "ops-agent-hermes"

SCAN = r'''
import os, re, json
PAT = {
 "pem-private-key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
 "github-token": re.compile(rb"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
 "slack-token": re.compile(rb"\bxox[abpr]-[0-9]{6,}-[A-Za-z0-9-]{10,}"),
 "slack-app-token": re.compile(rb"\bxapp-[0-9]-[A-Z0-9]{6,}-"),
 "llm-key": re.compile(rb"\bsk-(proj-|ant-)?[A-Za-z0-9_-]{30,}"),
 "aws-key": re.compile(rb"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
 "kubeconfig": re.compile(rb"^kind: Config\s*$", re.M),
 "jwt": re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"),
 "grafana-token": re.compile(rb"\bglsa_[A-Za-z0-9_]{20,}"),
 "runner-cred": re.compile(rb"\"(AgentId|PoolId)\"\s*:"),
}
SKIP = ("/proc", "/sys", "/dev", "/usr", "/lib", "/bin", "/sbin", "/var/lib/dpkg", "/var/cache")
hits = {}
for root, dirs, files in os.walk("/", onerror=lambda e: None):
    if root.startswith(SKIP):
        dirs[:] = []
        continue
    dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", ".git")]
    for f in files:
        p = os.path.join(root, f)
        try:
            if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > 2_000_000:
                continue
            b = open(p, "rb").read()
        except OSError:
            continue
        kinds = [k for k, r in PAT.items() if r.search(b)]
        if kinds:
            hits[p] = kinds
env = sorted(k for k, v in os.environ.items() if any(r.search(v.encode()) for r in PAT.values()))
print(json.dumps({"files": hits, "env": env, "docker_sock": os.path.exists("/var/run/docker.sock"),
                  "sa_dir": os.path.exists("/var/run/secrets/kubernetes.io")}))
'''


def sh(cmd: List[str], inp: str | None = None) -> Tuple[int, str]:
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True)
    return r.returncode, r.stdout


def gh(path: str) -> Any:
    code, out = sh(["gh", "api", path])
    return json.loads(out) if code == 0 and out.strip() else None


def expected_creds(llm_key: str) -> Set[str]:
    env = {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", llm_key}
    return ({"/opt/github-app/key.pem", "/opt/github-app-exec/key.pem", "/opt/data/ops-read/token",
             "/opt/grafana-draft/token"} | {f"/run/s6/container_environment/{e}" for e in env})


def judge_creds(live: Dict, fresh: Dict, llm_key: str) -> List[Tuple[bool, str]]:
    added = set(live["files"]) - set(fresh["files"])
    want = expected_creds(llm_key)
    rows = [(added == want, f"Hermes 컨테이너의 런타임 자격증명 {len(added)}개 = 허용 목록 {len(want)}개"
                            + ("" if added == want else f" (더 있음: {sorted(added - want)}, 없음: {sorted(want - added)})"))]
    env_ok = set(live["env"]) - set(fresh["env"]) == {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", llm_key}
    rows.append((env_ok, f"비밀 모양 환경변수 = Slack 2 + LLM 1({llm_key}) (지금 {sorted(live['env'])})"))
    rows.append((not live["docker_sock"], "Docker 소켓 없음"))
    rows.append((not live["sa_dir"], "k8s 서비스 계정 토큰 자동 탑재 없음"))
    bad_kinds = {k for p in added for k in live["files"][p]} & {"github-token", "aws-key", "kubeconfig", "runner-cred"}
    rows.append((not bad_kinds, f"GitHub 토큰·AWS 키·kubeconfig·러너 자격 0건{'' if not bad_kinds else f' (있음: {sorted(bad_kinds)})'}"))
    return rows


def cred_checks() -> List[Tuple[bool, str]]:
    image = sh(["docker", "inspect", HERMES, "--format", "{{.Config.Image}}"])[1].strip()
    c1, live = sh(["docker", "exec", "-i", HERMES, "python3", "-"], SCAN)
    c2, fresh = sh(["docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "python3", image, "-"], SCAN)
    if c1 or c2:
        return [(False, "자격증명 검색 실행 실패")]
    return judge_creds(json.loads(live), json.loads(fresh), llm_profile.PROFILES[llm_profile.active()]["key"])


def app_checks() -> List[Tuple[bool, str]]:
    rows = []
    for role in ("hermes-pr", "hermes-exec"):
        d = G.role_dir(role)
        meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
        jwt = G.app_jwt(str(meta.get("client_id") or meta["id"]), d / "key.pem")
        code, insts = G.call("GET", "/app/installations", jwt)
        if code != 200 or not isinstance(insts, list) or len(insts) != 1:
            rows.append((False, f"{role}: 설치 조회 실패 또는 설치 {len(insts) if isinstance(insts, list) else '?'}개"))
            continue
        inst = insts[0]
        want = dict(G.ROLES[role]["permissions"])
        want.setdefault("metadata", "read")
        got = inst.get("permissions") or {}
        rows.append((got == want, f"{role}: 설치 권한 = 정의 {want}" + ("" if got == want else f" (지금 {got})")))
        code, tok = G.call("POST", f"/app/installations/{inst['id']}/access_tokens", jwt, {})
        repos: List[str] = []
        if code == 201:
            code, r = G.call("GET", "/installation/repositories?per_page=100", tok["token"])
            repos = sorted(x["name"] for x in (r or {}).get("repositories", []))
        want_repos = sorted(G.ROLES[role]["repos"])
        rows.append((inst.get("repository_selection") == "selected" and repos == want_repos,
                     f"{role}: 저장소 {repos} = 정의 {want_repos}(선택 설치)"))
    return rows


def runner_checks() -> List[Tuple[bool, str]]:
    """러너는 조직 러너라 시작기와 같은 ops-runner App(조직 러너 관리 권한)으로 읽는다."""
    sys.path.insert(0, str(ROOT / "runner"))
    import launcher  # noqa: E402
    gh_ = launcher.GitHub()
    rs = gh_.runners()
    online = sorted(tuple(sorted(l["name"] for l in r["labels"] if l["name"] in ("ops-lab", "dev-act", "dev-wait")))
                    for r in rs if r["status"] == "online")
    rows = [(online == [("dev-act", "ops-lab"), ("dev-wait", "ops-lab")], f"러너 online {len(online)}개: {online}")]
    g = gh_.default_group()
    rows.append((not g.get("allows_public_repositories") and not launcher.group_problems(g),
                 f"러너 그룹 {g.get('name')}: 공개 저장소 받지 않음, 문제 {launcher.group_problems(g) or '없음'}"))
    return rows


def hermes_playbooks() -> Dict[str, Any]:
    tree = ast.parse((ROOT / "hermes/plugins/ops-fake/exectools.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "PLAYBOOKS":
            return ast.literal_eval(node.value)
    raise SystemExit("exectools.PLAYBOOKS를 찾지 못함")


def judge_catalog(cat: Dict[str, Any], pbs: Dict[str, Any]) -> List[Tuple[bool, str]]:
    on = {n: e for n, e in cat["playbooks"].items() if e.get("enabled")}
    rows = [(set(on) == set(pbs), f"카탈로그 켜진 것 {sorted(on)} = Hermes 실제 경로 {sorted(pbs)}")]
    for n in sorted(set(on) & set(pbs)):
        auth = on[n].get("auth") or {}
        want = ["auto_exec"] if auth.get("auto_exec") else sorted(auth.get("roles") or [])
        got = sorted(pbs[n]["roles"])
        rows.append((got == sorted(want), f"{n}: 권한 카탈로그 {want} = Hermes {got}"))
    return rows


def catalog_checks() -> List[Tuple[bool, str]]:
    f = gh(f"repos/{EXEC}/contents/playbooks/catalog.json?ref=main")
    if not f:
        return [(False, "카탈로그를 읽지 못함")]
    return judge_catalog(json.loads(base64.b64decode(f["content"])), hermes_playbooks())


def workflow_checks() -> List[Tuple[bool, str]]:
    wfs = (gh(f"repos/{EXEC}/actions/workflows") or {}).get("workflows", [])
    off = [w["path"].split("/")[-1] for w in wfs if w.get("state") != "active"]
    return [(wfs != [] and not off, f"ops-exec workflow {len(wfs)}개 모두 켜짐" + (f" (꺼짐: {off})" if off else ""))]


def ledger_checks() -> List[Tuple[bool, str]]:
    code, out = sh(["gh", "api", "--paginate", f"repos/{EXEC}/issues/{LEDGER_ISSUE}/comments", "--jq", ".[].body"])
    runs = sorted(set(re.findall(r'"run":"(\d+)"', out)))
    missing = [r for r in runs if sh(["gh", "api", f"repos/{EXEC}/actions/runs/{r}", "--jq", ".id"])[0] != 0]
    return [(code == 0 and runs != [] and not missing,
             f"실행 장부의 run {len(runs)}개 모두 남아 있음" + (f" (없음: {missing})" if missing else ""))]


def stop_checks() -> List[Tuple[bool, str]]:
    v = gh(f"repos/{EXEC}/actions/variables/OPS_EXEC_STOP")
    val = (v or {}).get("value")
    return [(val in ("0", "1"), f"정지 표시 OPS_EXEC_STOP 있음(지금 {val})")]


def guard_checks() -> List[Tuple[bool, str]]:
    rows = []
    run = gh(f"repos/{EXEC}/contents/.github/workflows/ops-run.yml?ref=main")
    text = base64.b64decode(run["content"]).decode() if run else ""
    rows.append((text.count("RUN_ATTEMPT: ${{ github.run_attempt }}") >= 3, "ops-run: check·claim·finish 모두 run_attempt를 넘겨 검사"))
    for w in ("ops-approval", "ops-notify", "ops-runner-smoke"):
        f = gh(f"repos/{EXEC}/contents/.github/workflows/{w}.yml?ref=main")
        t = base64.b64decode(f["content"]).decode() if f else ""
        rows.append((f"opsrun.py caller {w}" in t, f"{w}: 호출자 검사 있음"))
    return rows


def main() -> int:
    rows: List[Tuple[bool, str]] = []
    for title, fn in [("자격증명", cred_checks), ("GitHub App", app_checks), ("러너", runner_checks),
                      ("카탈로그", catalog_checks), ("workflow", workflow_checks), ("실행 장부", ledger_checks),
                      ("정지 표시", stop_checks), ("다시 실행·호출자 검사", guard_checks)]:
        print(f"[{title}]", flush=True)
        part = fn()
        for good, text in part:
            print(("통과  " if good else "실패  ") + text, flush=True)
        rows += part
    ok = all(g for g, _ in rows)
    print("판정:", "통과" if ok else "실패", f"({sum(g for g, _ in rows)}/{len(rows)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
