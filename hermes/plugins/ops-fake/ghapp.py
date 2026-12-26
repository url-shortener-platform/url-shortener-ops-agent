"""hermes-pr GitHub App으로 플랫폼 저장소를 부른다(2단계-4). 키·토큰은 출력하지 않는다.

키는 컨테이너의 /opt/github-app(읽기 전용, bin/run-hermes.sh가 hermes-pr 폴더만 연결)에 있다.
JWT는 bin/github_apps.py와 같이 openssl로 서명하고, 설치 토큰은 플랫폼 저장소 하나로 좁혀 만료 5분 전까지 다시 쓴다.
권한은 App이 가진 것(contents·pull_requests 쓰기, actions·checks 읽기)이 상한이다. 병합·workflow 수정은 App 권한에 없다.
시험에서는 api()를 바꿔 끼운다(네트워크 없이).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

API = os.environ.get("OPS_GITHUB_API", "https://api.github.com")
REPO = os.environ.get("OPS_PLATFORM_REPO", "url-shortener-platform/url-shortener-eks-platform")
EXEC_REPO = os.environ.get("OPS_EXEC_REPO", "url-shortener-platform/ops-exec")  # hermes-exec App(2단계-5)
_lock = threading.Lock()
_caches: Dict[str, Dict[str, Any]] = {}


def app_dir() -> Path:
    return Path(os.environ.get("OPS_GITHUB_APP_DIR", "/opt/github-app"))


def exec_dir() -> Path:
    """hermes-exec App 키 폴더. ops-exec의 workflow를 부르고(actions 쓰기) Issue를 읽는다(issues 읽기)."""
    return Path(os.environ.get("OPS_GITHUB_EXEC_DIR", "/opt/github-app-exec"))


def exec_available() -> bool:
    return (exec_dir() / "key.pem").exists() and (exec_dir() / "app.json").exists()


def meta(d: Optional[Path] = None) -> Dict[str, Any]:
    return json.loads(((d or app_dir()) / "app.json").read_text(encoding="utf-8"))


def bot_login() -> str:
    """이 App이 연 PR의 작성자 로그인(GitHub 규칙: <slug>[bot])."""
    return f"{meta()['slug']}[bot]"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _jwt(d: Optional[Path] = None) -> str:
    d = d or app_dir()
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(meta(d)["client_id"])}).encode())
    signing = f"{head}.{body}".encode()
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(d / "key.pem")],
                         input=signing, capture_output=True, check=True, timeout=10).stdout
    return f"{head}.{body}.{_b64(sig)}"


def _raw(method: str, path: str, bearer: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {bearer}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ops-agent"})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else None
        except ValueError:
            return e.code, None


def _token(d: Optional[Path] = None, repo: str = REPO) -> str:
    """설치 토큰. 저장소 하나로 좁혀 만들고 만료 5분 전까지 다시 쓴다(App 폴더·저장소마다 따로)."""
    d = d or app_dir()
    with _lock:
        _cache = _caches.setdefault(f"{d}|{repo}", {"token": None, "exp": 0.0})
        if _cache["token"] and time.time() < _cache["exp"] - 300:
            return _cache["token"]
        jwt = _jwt(d)
        st, insts = _raw("GET", "/app/installations", jwt)
        owner = repo.split("/")[0]
        inst = next((i for i in (insts or []) if (i.get("account") or {}).get("login") == owner), None) if st == 200 else None
        if not inst:
            raise RuntimeError(f"{meta(d).get('slug')} App 설치를 찾지 못함(HTTP {st})")
        st, tok = _raw("POST", f"/app/installations/{inst['id']}/access_tokens", jwt,
                       {"repositories": [repo.split("/")[1]]})
        if st != 201:
            raise RuntimeError(f"설치 토큰 발급 실패(HTTP {st})")
        _cache["token"] = tok["token"]
        _cache["exp"] = time.time() + 3600
        return _cache["token"]


def api(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    """플랫폼 저장소 API. path의 {repo}는 REPO로 바꾼다."""
    return _raw(method, path.replace("{repo}", REPO), _token(), body)


def exec_api(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    """ops-exec API(hermes-exec 키). path의 {repo}는 EXEC_REPO로 바꾼다. 권한은 actions 쓰기·issues 읽기뿐이다."""
    return _raw(method, path.replace("{repo}", EXEC_REPO), _token(exec_dir(), EXEC_REPO), body)


# ---------- 자주 쓰는 묶음 ----------
def branch_sha(branch: str) -> Optional[str]:
    st, d = api("GET", f"/repos/{{repo}}/git/ref/heads/{branch}")
    return d["object"]["sha"] if st == 200 else None


def get_file(path: str, ref: str) -> Tuple[Optional[str], Optional[str]]:
    """(내용, blob sha). 없으면 (None, None)."""
    st, d = api("GET", f"/repos/{{repo}}/contents/{path}?ref={ref}")
    if st != 200 or not isinstance(d, dict) or d.get("type") != "file":
        return None, None
    return base64.b64decode(d["content"]).decode("utf-8"), d["sha"]


def put_file(path: str, branch: str, text: str, message: str, sha: Optional[str]) -> Tuple[int, Any]:
    body = {"message": message, "branch": branch, "content": base64.b64encode(text.encode("utf-8")).decode()}
    if sha:
        body["sha"] = sha
    return api("PUT", f"/repos/{{repo}}/contents/{path}", body)


def tip_before(branch: str, hours: float, base_sha: str, now: Optional[dt.datetime] = None) -> str:
    """hours시간 전 branch의 끝 커밋. 플랫폼 ops/checks/gh.py tip_before와 같은 규칙이다: 커밋 날짜가 아니라 GitHub가 서버에서 적는
    브랜치 활동 기록(push·병합 시각)으로 찾고, 확실하지 않으면 예외(부르는 쪽은 통과가 아니라 거절로 본다)."""
    cut = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=hours)
    ref = urllib.parse.quote("refs/heads/" + branch, safe="")
    st, acts = api("GET", f"/repos/{{repo}}/activity?ref={ref}&direction=desc&per_page=100")
    if st != 200 or not isinstance(acts, list):
        raise RuntimeError(f"브랜치 활동 기록을 읽지 못함(HTTP {st})")
    if not any(a["after"] == base_sha for a in acts):  # 방금 병합한 것이 아직 기록에 없으면 "그동안 변화 없음"으로 잘못 읽는다
        raise ValueError("활동 기록에 base 커밋이 없음")
    recent = [a for a in acts if dt.datetime.fromisoformat(a["timestamp"].replace("Z", "+00:00")) >= cut]
    if not recent:
        return base_sha
    sha = recent[-1]["before"]
    if len(recent) == len(acts) or set(sha) == {"0"}:
        raise ValueError(f"활동 기록이 {hours}시간 전까지 닿지 않음")
    return sha
