#!/usr/bin/env python3
"""GitHub App 4개 점검(2단계-2). 각 App의 키로 직접 GitHub에 물어 권한·설치 저장소·키 보관을 확인한다.

  python3 bin/check-apps.py [--role hermes-pr]

확인: 키 파일 0600·폴더 0700, App 권한이 설계표와 정확히 같음, 웹후크 이벤트 없음, 조직에 한 번만 설치,
"선택한 저장소만" 설치, 설치 저장소가 표와 같음(설치 토큰으로 조회 후 즉시 폐기), 저장소 안에 키 파일 없음.
ops-merge는 키를 GitHub Actions 환경에만 둔다(2단계-6 결정 3). 이 Mac에 키가 없어야 통과이고, App 권한은 사용자 gh 로그인으로 읽은 App 정보로,
키 보관은 환경 secret 이름(값은 읽을 수 없음)으로 확인한다. 설치 저장소는 키가 없어 여기서 보지 않는다.
토큰과 키는 출력하지 않는다. 종료 코드: 0 통과, 1 실패
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import github_apps as ga  # noqa: E402

Row = Tuple[bool, str]
PLATFORM = "url-shortener-platform/url-shortener-eks-platform"
ACTIONS_ONLY = {"ops-merge": (PLATFORM, "ops-merge", "OPS_MERGE_PRIVATE_KEY"),  # 역할: (저장소, 환경(None이면 저장소 secret), secret)
                "ops-approval": ("url-shortener-platform/ops-exec", None, "OPS_APPROVAL_PRIVATE_KEY")}


def app_rows(role: str, app: Dict) -> List[Row]:
    want = ga.ROLES[role]["permissions"]
    return [
        (app.get("permissions") == want,
         f"{role}: App 권한이 설계표와 같음 {'' if app.get('permissions') == want else '— 지금 ' + json.dumps(app.get('permissions'), sort_keys=True)}"),
        ("workflows" not in (app.get("permissions") or {}), f"{role}: workflows 권한 없음"),
        (not app.get("events"), f"{role}: 웹후크 이벤트 구독 없음"),
        ((app.get("owner") or {}).get("login") == ga.ORG, f"{role}: 소유자가 조직 {ga.ORG}"),
    ]


def judge_app(role: str, app: Optional[Dict], installs: Optional[List[Dict]], repos: Optional[List[str]]) -> List[Row]:
    r = ga.ROLES[role]
    want = r["permissions"]
    if not isinstance(app, dict):
        return [(False, f"{role}: 키로 App 조회 실패")]
    rows = app_rows(role, app)
    if installs is None:
        return rows + [(False, f"{role}: 설치 목록 조회 실패")]
    mine = [i for i in installs if (i.get("account") or {}).get("login") == ga.ORG]
    rows.append((len(installs) == 1 and len(mine) == 1, f"{role}: 조직에 한 번만 설치(지금 {len(installs)}곳)"))
    if not mine:
        return rows + [(False, f"{role}: 아직 설치 안 됨 → 설치 화면에서 {', '.join(r['repos'])}만 선택")]
    inst = mine[0]
    rows.append((inst.get("repository_selection") == "selected",
                 f"{role}: '선택한 저장소만' 설치(지금 {inst.get('repository_selection')})"))
    rows.append((inst.get("permissions") == want, f"{role}: 설치에 승인된 권한이 설계표와 같음"))
    if repos is None:
        rows.append((False, f"{role}: 설치 저장소 조회 실패"))
    else:
        rows.append((sorted(repos) == sorted(r["repos"]),
                     f"{role}: 설치 저장소 {sorted(repos)} = 설계 {sorted(r['repos'])}"))
    return rows


def key_rows(role: str) -> List[Row]:
    d = ga.role_dir(role)
    return [
        (ga.file_mode_ok(d, 0o700), f"{role}: 키 폴더 권한 0700"),
        (ga.file_mode_ok(d / "key.pem", 0o600), f"{role}: 키 파일 권한 0600"),
        ((d / "app.json").exists(), f"{role}: App 정보(app.json) 있음"),
    ]


def repo_has_no_keys() -> Row:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True).stdout.split()
    bad = [p for p in out if p.endswith(".pem") or "github-apps/" in p]
    hits = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", "-E", "-e", "-----BEGIN [A-Z ]*PRIVATE KEY-----"],
                          capture_output=True, text=True).stdout.split()
    return (not bad and not hits, f"저장소에 키 파일·키 내용 없음{'' if not (bad or hits) else ' — ' + ','.join(bad + hits)}")


def check_actions_only(role: str) -> List[Row]:
    repo, env, secret = ACTIONS_ONLY[role]
    d = ga.role_dir(role)
    rows: List[Row] = [
        (not (d / "key.pem").exists(), f"{role}: 이 Mac에 키 없음(Actions {'환경 ' + env if env else repo + ' 저장소 secret'}에만)"),
        ((d / "app.json").exists(), f"{role}: App 정보(app.json) 있음"),
    ]
    if not (d / "app.json").exists():
        return rows
    meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
    got = subprocess.run(["gh", "api", f"apps/{meta.get('slug')}"], capture_output=True, text=True)  # 비공개 App: 사용자 gh 로그인으로 조회
    try:
        app = json.loads(got.stdout) if got.returncode == 0 else None
    except ValueError:
        app = None
    if not isinstance(app, dict) or app.get("id") != meta.get("id"):
        return rows + [(False, f"{role}: App 정보 조회 실패(gh 로그인 확인)")]
    rows += app_rows(role, app)
    path = f"repos/{repo}/environments/{env}/secrets" if env else f"repos/{repo}/actions/secrets"
    out = subprocess.run(["gh", "api", path, "-q", ".secrets[].name"], capture_output=True, text=True)
    where = f"환경 {env}" if env else f"{repo} 저장소"
    rows.append((out.returncode == 0 and secret in out.stdout.split(), f"{role}: {where}에 {secret} 있음(값은 읽지 않음)"))
    # 설치: 사용자 토큰으로는 설치 저장소 목록을 못 읽어(read:user 필요) 선택 설치·권한만 본다. 설치 저장소는 첫 실행 기록으로 확인
    got = subprocess.run(["gh", "api", f"orgs/{ga.ORG}/installations", "-q",
                          f'.installations[] | select(.app_slug=="{meta.get("slug")}") | {{s: .repository_selection, p: .permissions}}'],
                         capture_output=True, text=True)
    try:
        inst = json.loads(got.stdout) if got.returncode == 0 and got.stdout.strip() else None
    except ValueError:
        inst = None
    rows.append((bool(inst) and inst.get("s") == "selected", f"{role}: 선택한 저장소에만 설치"))
    rows.append((bool(inst) and inst.get("p") == ga.ROLES[role]["permissions"], f"{role}: 설치에 승인된 권한이 설계표와 같음"))
    return rows


def check_role(role: str) -> List[Row]:
    if role in ACTIONS_ONLY:
        return check_actions_only(role)
    rows = key_rows(role)
    d = ga.role_dir(role)
    if not (d / "key.pem").exists() or not (d / "app.json").exists():
        return rows + [(False, f"{role}: 아직 만들지 않음(bin/app-manifests.py serve)")]
    meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
    jwt = ga.app_jwt(str(meta.get("client_id") or meta.get("id")), d / "key.pem")
    st, app = ga.call("GET", "/app", bearer=jwt)
    app = app if st == 200 else None
    if app and app.get("id") != meta.get("id"):
        return rows + [(False, f"{role}: 키가 기록된 App과 다름")]
    st, inst = ga.call("GET", "/app/installations", bearer=jwt)
    installs = inst if st == 200 and isinstance(inst, list) else None
    repos = None
    mine = [i for i in (installs or []) if (i.get("account") or {}).get("login") == ga.ORG]
    if mine:
        st, tok = ga.call("POST", f"/app/installations/{mine[0]['id']}/access_tokens", bearer=jwt)
        token = tok.get("token") if st == 201 and isinstance(tok, dict) else None
        if token:
            st, lst = ga.call("GET", "/installation/repositories?per_page=100", bearer=token)
            if st == 200 and isinstance(lst, dict):
                repos = [x.get("name") for x in lst.get("repositories") or []]
            ga.call("DELETE", "/installation/token", bearer=token)  # 조회용 토큰은 바로 폐기
            del token
    rows += judge_app(role, app, installs, repos)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="GitHub App 점검")
    ap.add_argument("--role", choices=list(ga.ROLES))
    a = ap.parse_args()
    rows: List[Row] = [(not ga.policy_problems(), "권한표가 키 분리 원칙을 지킴(workflows 없음·ops-exec 코드 쓰기 없음)"),
                       (ga.file_mode_ok(ga.APPS_DIR, 0o700), "App 키 상위 폴더 권한 0700"),
                       repo_has_no_keys()]
    for role in ([a.role] if a.role else list(ga.ROLES)):
        rows += check_role(role)
    for ok, msg in rows:
        print(f"{'통과' if ok else '실패'}  {msg}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
