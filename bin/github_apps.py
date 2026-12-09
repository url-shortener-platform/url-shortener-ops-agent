"""GitHub App 6개(2단계-2의 4개 + 2단계-8-6 ops-approval + 3단계-1 ops-runner)의 역할·권한·설치 저장소 정의와 공통 함수.

설계(25-items-repo)의 권한표를 코드로 고정한다. 생성 도우미(bin/app-manifests.py)와 점검(bin/check-apps.py)이 같은 표를 쓴다.
개인 키와 토큰은 읽기만 하고 출력하지 않는다. 키 위치: ~/.local/share/ops-agent/github-apps/<역할>/key.pem(0600, 폴더 0700)
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ORG = os.environ.get("OPS_GITHUB_ORG", "url-shortener-platform")
PLATFORM = "url-shortener-eks-platform"
OPS_EXEC = "ops-exec"
HOMEPAGE = f"https://github.com/{ORG}/url-shortener-ops-agent"
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
APPS_DIR = BASE / "github-apps"
API = "https://api.github.com"

# 역할 → App 정의. permissions는 manifest default_permissions 키 이름(metadata:read는 GitHub가 늘 붙인다).
ROLES: Dict[str, Dict] = {
    "hermes-pr": {
        "name": "url-shortener-hermes-pr",
        "purpose": "에이전트(Hermes)가 브랜치를 만들고 PR을 연다. 병합·실행은 못 한다",
        "permissions": {"contents": "write", "pull_requests": "write", "actions": "read", "checks": "read",
                        "metadata": "read"},
        "repos": [PLATFORM],
        "holder": "Hermes 컨테이너(읽기 전용 연결)",
    },
    "hermes-exec": {
        "name": "url-shortener-hermes-exec",
        "purpose": "정해진 실행 workflow 호출(3단계부터). 코드·요청 상태 Issue는 못 쓴다",
        "permissions": {"actions": "write", "issues": "read", "metadata": "read"},
        "repos": [OPS_EXEC],
        "holder": "3단계에서 Hermes에 연결(지금은 보관만)",
    },
    "ops-merge": {
        "name": "url-shortener-ops-merge",
        "purpose": "검사를 통과한 AI PR 병합(결정 5). 키는 platform 환경 automerge의 비밀값으로만 둔다",
        "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
        "repos": [PLATFORM],
        "holder": "GitHub 환경 automerge 비밀값(등록 뒤 Mac 사본 삭제, Hermes에는 두지 않음)",
    },
    "ops-gate": {
        "name": "url-shortener-ops-gate",
        "purpose": "승인된 실행 호출과 요청 상태 Issue 기록. 코드는 못 쓴다",
        "permissions": {"actions": "write", "issues": "write", "metadata": "read"},
        "repos": [OPS_EXEC, PLATFORM],
        "holder": "GitHub 환경 access-revoke·dispatch·exec-prod, ops-exec 비밀값(등록 뒤 Mac 사본 삭제)",
    },
    "ops-approval": {
        "name": "url-shortener-ops-approval",
        "purpose": "본인 승인 필수 검사(2단계-8-6)의 커밋 상태 ops-approval만 쓴다. 코드·PR·검사 결과는 못 쓴다",
        "permissions": {"statuses": "write", "metadata": "read"},
        "repos": [PLATFORM],
        "holder": "ops-exec 저장소 secret OPS_APPROVAL_PRIVATE_KEY(Mac 사본 없음, Hermes에는 두지 않음)",
    },
    "ops-runner": {
        "name": "url-shortener-ops-runner",
        "purpose": "러너 시작기가 job 하나짜리 러너(JIT)를 등록·정리한다(3단계-1). 저장소·코드·workflow는 못 본다",
        "permissions": {"organization_self_hosted_runners": "write", "metadata": "read"},
        "repos": [OPS_EXEC],
        "holder": "Mac 러너 시작기(runner/launcher.py)만. Hermes와 러너 컨테이너에는 두지 않음",
    },
}
RUNNER_PERMS = {"organization_self_hosted_runners": "write", "metadata": "read"}
WRITE_FORBIDDEN_ON_OPS_EXEC = ("contents", "workflows", "administration", "secrets", "environments")


def manifest(role: str, redirect_url: str) -> Dict:
    r = ROLES[role]
    return {
        "name": r["name"],
        "url": HOMEPAGE,
        "description": f"url-shortener ops-agent · {role}: {r['purpose']}",
        "public": False,
        "hook_attributes": {"url": HOMEPAGE, "active": False},
        "redirect_url": redirect_url,
        "default_events": [],
        "default_permissions": dict(r["permissions"]),
        "request_oauth_on_install": False,
        "setup_on_update": False,
    }


def policy_problems(roles: Dict[str, Dict] = ROLES) -> List[str]:
    """설계의 키 분리 원칙을 표 자체에서 검사한다."""
    out = []
    for role, r in roles.items():
        p = r["permissions"]
        if "workflows" in p:
            out.append(f"{role}: workflows 권한 금지(workflow 파일 수정 불가여야 함)")
        if OPS_EXEC in r["repos"]:
            for k in WRITE_FORBIDDEN_ON_OPS_EXEC:
                if p.get(k) == "write":
                    out.append(f"{role}: ops-exec에 설치되므로 {k}:write 금지")
        if p.get("administration") or p.get("secrets") or p.get("environments"):
            out.append(f"{role}: 관리·비밀값·환경 권한 금지")
        if p.get("metadata") != "read":
            out.append(f"{role}: metadata:read 필요")
    if "ops-approval" in roles and roles["ops-approval"]["permissions"] != {"statuses": "write", "metadata": "read"}:
        out.append("ops-approval: statuses:write·metadata:read만이어야 함(상태 위조 말고는 할 수 있는 것이 없게)")
    if "ops-runner" in roles and roles["ops-runner"]["permissions"] != RUNNER_PERMS:
        out.append("ops-runner: organization_self_hosted_runners:write·metadata:read만이어야 함(저장소 관리 권한 금지)")
    for role, r in roles.items():
        if role != "ops-runner" and "organization_self_hosted_runners" in r["permissions"]:
            out.append(f"{role}: 러너 등록 권한은 ops-runner만")
    hp = roles["hermes-pr"]["permissions"]
    if hp.get("issues") or roles["hermes-pr"]["repos"] != [PLATFORM]:
        out.append("hermes-pr: platform 한 곳, Issue 권한 없음이어야 함")
    return out


def role_dir(role: str) -> Path:
    return APPS_DIR / role


def file_mode_ok(p: Path, want: int) -> bool:
    return p.exists() and (p.stat().st_mode & 0o777) == want


# ---- JWT(RS256)와 API. 서명은 시스템 openssl로 한다(표준 라이브러리에 RSA가 없음) ----

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def app_jwt(issuer: str, key: Path, now: Optional[int] = None) -> str:
    now = int(now if now is not None else time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": issuer}, separators=(",", ":")).encode())
    signing = f"{head}.{body}".encode()
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)], input=signing,
                         capture_output=True, check=True).stdout
    return f"{head}.{body}.{_b64(sig)}"


def call(method: str, path: str, bearer: Optional[str] = None, body: Optional[Dict] = None) -> Tuple[int, object]:
    req = urllib.request.Request(API + path, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "ops-agent-github-apps")
    if bearer:
        req.add_header("Authorization", f"Bearer {bearer}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, None


def public_app_info(app: Dict) -> Dict:
    """App 응답에서 비밀이 아닌 칸만 남긴다(client_secret·webhook_secret·pem은 버림)."""
    keep = ("id", "slug", "client_id", "name", "html_url", "permissions", "events", "created_at")
    out = {k: app.get(k) for k in keep}
    out["owner"] = (app.get("owner") or {}).get("login")
    return out
