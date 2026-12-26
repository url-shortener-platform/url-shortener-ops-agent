#!/usr/bin/env python3
"""실행 경로 환경 점검(3단계-7, 설계 D1·R1). 값은 출력하지 않는다(경로·이름·개수만).

1. 자격증명 목록: Hermes 컨테이너(root로 전체 검색) 안의 비밀 모양 파일·환경변수 중, 같은 이미지의 빈 컨테이너에는 없는 것이
   허용 목록과 정확히 같아야 한다(App 키 2, k8s 읽기 토큰, Grafana 초안 키, Slack 토큰 2, LLM 키 1). Docker 소켓·SA 토큰 폴더 없음.
   AWS가 켜진 동안에는 EKS 읽기 임시 자격 파일 하나를 더 허용하고, 그 파일의 권한·만료·임시 자격인지를 본다.
2. Hermes의 GitHub App 2개: 설치 권한과 저장소가 정의(bin/github_apps.py ROLES)와 같다.
3. 러너: 2개 online, 라벨(ops-lab+dev-act/dev-wait), 기본 러너 그룹이 공개 저장소를 받지 않음.
4. 카탈로그(ops-exec main)와 Hermes 실제 경로(exectools.PLAYBOOKS)가 같다: 이름·권한(auto_exec / 역할)·실행할 수 있는 클러스터.
5. ops-exec workflow가 모두 켜져 있다(남은 위험 ①: Actions 쓰기로 끌 수 있음 → 탐지).
6. 실행 장부(Issue #50)의 run이 모두 남아 있다(남은 위험 ①: run 삭제 → 탐지).
7. 정지 표시 OPS_EXEC_STOP이 있고 0 또는 1이다. 자동·제안 스위치(OPS_AUTO_MODE_LAB, _EKS)가 auto 또는 suggest이고,
   오판 초기화 시각(OPS_AUTO_RESET_AT_LAB, _EKS)은 없거나 지난 시각이다. 옛 공용 스위치 OPS_AUTO_MODE는 없거나 suggest다.
8. 다시 실행·호출자 검사가 main의 workflow에 들어 있다(dns-notify 포함).
9. 4단계 관문(4단계-6): 화면 승인 환경 exec-prod·dns-apply는 소유자 승인·main만·관리자 우회 없음,
   CODEOWNERS가 관문 파일(workflow·ops/checks·OIDC 역할)을 관리자 팀에 묶음(DNS 값 파일만 소유자 없음),
   apply.yml에 다시 실행·정지·해시·verify 검사가 있고 queue를 쓰지 않음, OIDC 역할 신뢰 조건(main·workflow·환경)이 코드에 있음,
   플랫폼 룰셋 5개가 켜져 있고(관문 파일 반영 때 잠시 해제한 뒤 다시 켰는지) ops-main은 코드 소유자 승인·우회 없음, ops-lock 우회는 정해진 3개.

10. Hermes가 읽는 사용자 명단 사본이 ops-exec main의 원본과 같다(다르면 새 공개키·역할을 모른 채 요청을 거절하거나 받는다).

  python3 bin/check-exec.py
"""
from __future__ import annotations

import ast
import base64
import datetime as dt
import importlib.util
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


# AWS가 켜진 동안만 있는 자격(bin/ops-power.sh up·renew가 쓰고 down이 지운다, 6단계-3f)
EKS_CRED = "/opt/data/ops-read-eks/credentials.json"
EKS_CRED_MAX = dt.timedelta(hours=4, minutes=5)      # ops-power CRED_SECONDS(4시간) + 시계 차이


def eks_cred(path: Path, now: dt.datetime) -> Tuple[bool, str] | None:
    """EKS 읽기 임시 자격 파일 판정. 파일이 없으면(AWS 꺼짐) None. 값은 내지 않는다(만료 시각만)."""
    if not path.exists():
        return None
    try:
        mode = path.lstat().st_mode & 0o777
        c = json.loads(path.read_text(encoding="utf-8"))
        exp = dt.datetime.fromisoformat(str(c["Expiration"]).replace("Z", "+00:00"))
        temporary = str(c["AccessKeyId"]).startswith("ASIA") and bool(c["SessionToken"])
        left = exp - now
    except (OSError, ValueError, KeyError, TypeError):
        return False, "EKS 읽기 임시 자격 파일의 모양이 틀림"
    why = [w for w, bad in ((f"권한 {mode:o}", mode != 0o600), ("임시 자격이 아님", not temporary),
                            ("만료됨. bin/ops-power.sh renew, AWS를 껐으면 down이 끝났는지 확인", left <= dt.timedelta(0)),
                            ("4시간보다 긺", left > EKS_CRED_MAX)) if bad]
    kst = exp.astimezone(dt.timezone(dt.timedelta(hours=9)))
    return not why, f"EKS 읽기 임시 자격(AWS 켜짐): 권한 600·4시간 이내, {kst:%m-%d %H:%M} KST 만료" + (f" ({', '.join(why)})" if why else "")


def judge_creds(live: Dict, fresh: Dict, llm_key: str, eks: Tuple[bool, str] | None = None) -> List[Tuple[bool, str]]:
    added = set(live["files"]) - set(fresh["files"])
    want = expected_creds(llm_key) | ({EKS_CRED} if eks else set())
    rows = [(added == want, f"Hermes 컨테이너의 런타임 자격증명 {len(added)}개 = 허용 목록 {len(want)}개"
                            + ("" if added == want else f" (더 있음: {sorted(added - want)}, 없음: {sorted(want - added)})"))]
    env_ok = set(live["env"]) - set(fresh["env"]) == {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", llm_key}
    rows.append((env_ok, f"비밀 모양 환경변수 = Slack 2 + LLM 1({llm_key}) (지금 {sorted(live['env'])})"))
    rows.append((not live["docker_sock"], "Docker 소켓 없음"))
    rows.append((not live["sa_dir"], "k8s 서비스 계정 토큰 자동 탑재 없음"))
    if eks:
        rows.append(eks)
    # EKS 임시 자격 파일은 AWS 키 한 종류만 넘긴다. 다른 파일의 AWS 키나 이 파일 속 다른 종류는 그대로 잡는다
    bad_kinds = {k for p in added for k in live["files"][p] if not (eks and p == EKS_CRED and k == "aws-key")} \
        & {"github-token", "aws-key", "kubeconfig", "runner-cred"}
    rows.append((not bad_kinds, f"GitHub 토큰·AWS 키·kubeconfig·러너 자격 0건{'' if not bad_kinds else f' (있음: {sorted(bad_kinds)})'}"))
    return rows


def cred_checks() -> List[Tuple[bool, str]]:
    image = sh(["docker", "inspect", HERMES, "--format", "{{.Config.Image}}"])[1].strip()
    c1, live = sh(["docker", "exec", "-i", HERMES, "python3", "-"], SCAN)
    c2, fresh = sh(["docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "python3", image, "-"], SCAN)
    if c1 or c2:
        return [(False, "자격증명 검색 실행 실패")]
    return judge_creds(json.loads(live), json.loads(fresh), llm_profile.PROFILES[llm_profile.active()]["key"],
                       eks_cred(G.BASE / "hermes-data/ops-read-eks/credentials.json", dt.datetime.now(dt.timezone.utc)))


def judge_people(copy: str | None, original: str | None) -> List[Tuple[bool, str]]:
    """값(Slack ID·공개키)은 내지 않는다."""
    if not original:
        return [(False, "사용자 명단 원본(ops-exec main)을 읽지 못함")]
    if not copy:
        return [(False, "Hermes의 사용자 명단 사본이 없음 → python3 bin/sync-people.py")]
    return [(copy == original, "Hermes의 사용자 명단 사본 = ops-exec main 원본"
             + ("" if copy == original else " (다름 → python3 bin/sync-people.py)"))]


def people_checks() -> List[Tuple[bool, str]]:
    spec = importlib.util.spec_from_file_location("sync_people", ROOT / "bin/sync-people.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    try:
        original = sp.fetch()[0]
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError):
        original = None
    try:
        copy = (sp.OUT / "people.yaml").read_text(encoding="utf-8")
    except (OSError, ValueError):
        copy = None
    return judge_people(copy, original)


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


def hermes_playbooks(name: str = "PLAYBOOKS") -> Dict[str, Any]:
    tree = ast.parse((ROOT / "hermes/plugins/ops-fake/exectools.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == name:
            return ast.literal_eval(node.value)
    raise SystemExit(f"exectools.{name}를 찾지 못함")


def judge_catalog(cat: Dict[str, Any], pbs: Dict[str, Any], follow: Any = ()) -> List[Tuple[bool, str]]:
    """follow: 값 PR 병합 뒤 ops-exec만 부르는 읽기 확인(6단계-3h). Hermes가 요청할 수 있는 목록과 섞이면 안 된다."""
    every = {n: e for n, e in cat["playbooks"].items() if e.get("enabled")}
    reads = {n for n, e in every.items() if e.get("read_only")}
    on = {n: e for n, e in every.items() if n not in reads}
    rows = [(set(on) == set(pbs), f"카탈로그 켜진 것 {sorted(on)} = Hermes 실제 경로 {sorted(pbs)}"),
            (reads == set(follow), f"후속 전용 읽기 확인 {sorted(reads)} = Hermes {sorted(follow)}")]
    for n in sorted(set(on) & set(pbs)):
        auth = on[n].get("auth") or {}
        want = ["auto_exec"] if auth.get("auto_exec") else sorted(auth.get("roles") or [])
        got = sorted(pbs[n]["roles"])
        rows.append((got == sorted(want), f"{n}: 권한 카탈로그 {want} = Hermes {got}"))
        # 어긋나면 위험하다: Hermes만 prod를 알면 옛 ops-run이 클러스터 칸을 모르고 lab을 조치한다(6단계-3g)
        where, here = (sorted(e.get("clusters") or ["ops-lab"]) for e in (on[n], pbs[n]))
        rows.append((where == here, f"{n}: 클러스터 카탈로그 {where} = Hermes {here}"))
    return rows


def catalog_checks() -> List[Tuple[bool, str]]:
    f = gh(f"repos/{EXEC}/contents/playbooks/catalog.json?ref=main")
    if not f:
        return [(False, "카탈로그를 읽지 못함")]
    return judge_catalog(json.loads(base64.b64decode(f["content"])), hermes_playbooks(), hermes_playbooks("FOLLOW_TITLES"))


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


def judge_switches(v: Dict[str, str], now: dt.datetime) -> List[Tuple[bool, str]]:
    """자동·제안 스위치. ops-run은 정확히 auto일 때만 자동으로 보고, 못 읽는 초기화 시각과 미래 시각은 무시한다(모두 셈)."""
    rows = []
    for env in ("LAB", "EKS"):
        mode = (v.get(f"OPS_AUTO_MODE_{env}") or "").strip()
        what = {"auto": "자동(오판 2회면 승인)", "suggest": "화면 승인"}.get(mode)
        rows.append((what is not None, f"스위치 OPS_AUTO_MODE_{env}: {what or '없거나 auto, suggest가 아님 → 화면 승인으로 돎'}"))
        raw = (v.get(f"OPS_AUTO_RESET_AT_{env}") or "").strip()
        try:
            t = dt.datetime.fromisoformat(re.sub(r"Z$", "+00:00", raw)) if raw else None
            good = t is None or (t.tzinfo is not None and t <= now)
        except ValueError:
            good = False
        rows.append((good, f"오판 초기화 OPS_AUTO_RESET_AT_{env}: " + ("없음(모두 셈)" if not raw else "지난 시각" if good else
                                                             "시각이 아니거나 시간대가 없거나 미래 → 무시되고 모두 셈")))
    old = v.get("OPS_AUTO_MODE")
    rows.append((old is None or old.strip() == "suggest",
                 "옛 공용 스위치 OPS_AUTO_MODE: " + ("없음" if old is None else "suggest(코드를 되돌려도 승인)" if old.strip() == "suggest"
                                              else "suggest가 아님 → 코드를 되돌리면 두 환경이 자동이 됨")))
    return rows


def switch_checks() -> List[Tuple[bool, str]]:
    r = gh(f"repos/{EXEC}/actions/variables?per_page=100")
    if not isinstance(r, dict) or "variables" not in r:
        return [(False, "저장소 변수를 읽지 못함")]
    return judge_switches({x["name"]: x["value"] for x in r["variables"]}, dt.datetime.now(dt.timezone.utc))


def guard_checks() -> List[Tuple[bool, str]]:
    rows = []
    run = gh(f"repos/{EXEC}/contents/.github/workflows/ops-run.yml?ref=main")
    text = base64.b64decode(run["content"]).decode() if run else ""
    rows.append((text.count("RUN_ATTEMPT: ${{ github.run_attempt }}") >= 3, "ops-run: check·claim·finish 모두 run_attempt를 넘겨 검사"))
    for w in ("ops-approval", "ops-notify", "ops-runner-smoke", "dns-notify"):
        f = gh(f"repos/{EXEC}/contents/.github/workflows/{w}.yml?ref=main")
        t = base64.b64decode(f["content"]).decode() if f else ""
        rows.append((f"opsrun.py caller {w}" in t, f"{w}: 호출자 검사 있음"))
    return rows


PLATFORM = "url-shortener-platform/url-shortener-eks-platform"
OWNER_LOGIN = "joungGo"
ADMINS = "@url-shortener-platform/ops-admins"
GATE_PATHS = [".github/workflows/apply.yml", ".github/workflows/exec-gate.yml", ".github/CODEOWNERS",
              "ops/checks/dns_apply.py", "ops/checks/catalog.py", "terraform/github-oidc/main.tf"]
UNOWNED_OK = ["terraform/dns/surface.auto.tfvars.json"]
RULESETS = ["ops-main", "ops-dev", "ops-lock", "ops-main-lock-test", "ops-lock-lock-test"]
LOCK_BYPASS = sorted(["RepositoryRole:5", "Integration:6041217", "Team:20987998"])  # 관리자 역할·ops-merge App·ops-approvers 팀(12-11 기준)


def plat_file(path: str) -> str:
    f = gh(f"repos/{PLATFORM}/contents/{path}?ref=main")
    return base64.b64decode(f["content"]).decode() if f else ""


def codeowners_of(text: str, path: str) -> List[str] | None:
    """마지막으로 맞는 줄의 소유자(GitHub 규칙: 뒤 줄이 이긴다). 맞는 줄이 없으면 None."""
    import fnmatch
    owners = None
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        pat, *who = line.split()
        p = pat.lstrip("/")
        hit = (pat == "*") or (p.endswith("/") and path.startswith(p)) or fnmatch.fnmatch(path, p) \
            or (not p.endswith("/") and path.startswith(p + "/"))
        if hit:
            owners = who
    return owners


def judge_env(name: str, env: Dict[str, Any] | None, branches: List[str]) -> List[Tuple[bool, str]]:
    env = env or {}
    rules = env.get("protection_rules") or []
    reviewers = [r["reviewer"].get("login") for x in rules for r in (x.get("reviewers") or []) if r.get("reviewer")]
    pol = env.get("deployment_branch_policy") or {}
    return [(OWNER_LOGIN in reviewers, f"환경 {name}: 화면 승인자에 소유자"),
            (env.get("can_admins_bypass") is False, f"환경 {name}: 관리자 우회 없음"),
            (bool(pol.get("custom_branch_policies")) and branches == ["main"], f"환경 {name}: main 브랜치만({branches})")]


def stage4_checks() -> List[Tuple[bool, str]]:
    rows: List[Tuple[bool, str]] = []
    for name in ("exec-prod", "dns-apply"):
        env = gh(f"repos/{PLATFORM}/environments/{name}")
        pols = gh(f"repos/{PLATFORM}/environments/{name}/deployment-branch-policies") or {}
        rows += judge_env(name, env, sorted(b["name"] for b in pols.get("branch_policies") or []))
    co = plat_file(".github/CODEOWNERS")
    for path in GATE_PATHS:
        rows.append((ADMINS in (codeowners_of(co, path) or []), f"CODEOWNERS: {path} → 관리자 팀"))
    for path in UNOWNED_OK:
        rows.append((codeowners_of(co, path) == [], f"CODEOWNERS: {path}만 소유자 없음(자동 병합 값)"))
    ap = plat_file(".github/workflows/apply.yml")
    for needle, text in (("run_attempt", "다시 실행 검사"), ("OPS_EXEC_STOP", "정지 표시"), ("--want", "승인 뒤 해시 대조"),
                         ("environment: dns-apply", "쓰기 job은 화면 승인 환경"), ("  verify:", "반영 확인 job")):
        rows.append((needle in ap, f"apply.yml: {text}"))
    rows.append(("queue:" not in ap.replace("queue: max는", ""), "apply.yml: queue 안 씀(승인 버튼 숨김 방지)"))
    sets = {r["name"]: gh(f"repos/{PLATFORM}/rulesets/{r['id']}") or {} for r in gh(f"repos/{PLATFORM}/rulesets") or []}
    for name in RULESETS:
        rows.append(((sets.get(name) or {}).get("enforcement") == "active", f"룰셋 {name}: 켜짐(active)"))
    main_rs = sets.get("ops-main") or {}
    pr_rule = next((r.get("parameters") or {} for r in main_rs.get("rules") or [] if r.get("type") == "pull_request"), {})
    rows.append((pr_rule.get("require_code_owner_review") is True, "룰셋 ops-main: 코드 소유자 승인 필요"))
    rows.append((not main_rs.get("bypass_actors"), "룰셋 ops-main: 우회 없음"))
    lock_bypass = sorted(f"{b.get('actor_type')}:{b.get('actor_id')}" for b in (sets.get("ops-lock") or {}).get("bypass_actors") or [])
    rows.append((lock_bypass == LOCK_BYPASS, f"룰셋 ops-lock: 우회 {len(lock_bypass)}개가 정해진 것과 같음"))
    oidc = plat_file("terraform/github-oidc/main.tf")
    for needle, text in ((":job_workflow_ref", "workflow 경로"), (":ref\"", "main ref"), (":repository_id", "저장소 ID"),
                         (":environment:${var.apply_environment}", "쓰기 역할은 환경 sub")):
        rows.append((needle in oidc, f"OIDC 역할 신뢰: {text}"))
    return rows


def judge_branches(branches: List[str], open_heads: List[str]) -> List[Tuple[bool, str]]:
    """main 말고는 열린 PR의 브랜치만 남아야 한다. 옛 브랜치의 ops-run은 뒤에 더한 검사 없이 불릴 수 있다(6단계-3g)."""
    old = sorted(set(branches) - {"main"} - set(open_heads))
    more = " 등" if len(old) > 5 else ""
    return [(bool(branches) and not old, f"ops-exec에 열린 PR 없는 옛 브랜치 {len(old)}개" + (f": {', '.join(old[:5])}{more} → 지우기" if old else ""))]


def branch_checks() -> List[Tuple[bool, str]]:
    names = [b["name"] for b in gh(f"repos/{EXEC}/branches?per_page=100") or []]
    heads = [p["head"]["ref"] for p in gh(f"repos/{EXEC}/pulls?state=open&per_page=100") or []]
    return judge_branches(names, heads)


def main() -> int:
    rows: List[Tuple[bool, str]] = []
    for title, fn in [("자격증명", cred_checks), ("사용자 명단", people_checks), ("GitHub App", app_checks), ("러너", runner_checks),
                      ("카탈로그", catalog_checks), ("workflow", workflow_checks), ("실행 장부", ledger_checks),
                      ("정지 표시", stop_checks), ("자동·제안 스위치", switch_checks), ("다시 실행·호출자 검사", guard_checks), ("옛 브랜치", branch_checks), ("4단계 관문", stage4_checks)]:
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
