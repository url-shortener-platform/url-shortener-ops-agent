#!/usr/bin/env python3
"""GitHub App 4개를 manifest로 만드는 로컬 도우미(2단계-2).

  python3 bin/app-manifests.py serve [--port 8765]   # http://localhost:8765 를 열어 App을 하나씩 만든다
  python3 bin/app-manifests.py show <역할>            # 그 역할의 manifest(권한표)를 출력
  python3 bin/app-manifests.py import <역할> <pem> --app-id N
                                                     # 대체 경로: App 설정에서 직접 만든 키를 제자리로 옮김

흐름: 로컬 페이지의 버튼 → GitHub 조직 App 생성 화면(권한이 미리 채워짐) → 사용자가 "Create GitHub App" 클릭
→ GitHub가 http://localhost:<port>/callback?code=…&state=… 로 돌려보냄 → 이 도우미가 code를 바꿔 개인 키를 받아
~/.local/share/ops-agent/github-apps/<역할>/key.pem(0600)에 바로 쓴다. 키·client_secret·webhook_secret은 화면과 로그에
내지 않고, client_secret·webhook_secret은 저장하지도 않는다(웹후크·OAuth를 쓰지 않음).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import secrets
import shutil
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import github_apps as ga  # noqa: E402

STATE_TTL = 3600  # GitHub 문서: manifest 흐름의 세 단계를 1시간 안에 끝내야 함


def write_app(role: str, pem: str, info: Dict) -> Path:
    d = ga.role_dir(role)
    os.makedirs(ga.APPS_DIR, mode=0o700, exist_ok=True)
    os.chmod(ga.APPS_DIR, 0o700)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    key = d / "key.pem"
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # 이미 있으면 덮어쓰지 않는다
    with os.fdopen(fd, "w") as f:
        f.write(pem)
    meta = dict(info, role=role, saved_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    fd = os.open(d / "app.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return key


def created(role: str) -> Optional[Dict]:
    p = ga.role_dir(role) / "app.json"
    if (ga.role_dir(role) / "key.pem").exists() and p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def install_url(slug: str) -> str:
    return f"https://github.com/organizations/{ga.ORG}/settings/apps/{slug}/installations"


PAGE_CSS = """
body{font:15px/1.6 -apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo',sans-serif;max-width:980px;margin:32px auto;padding:0 20px;color:#1d1d1f}
h1{font-size:22px;margin:0 0 4px} .sub{color:#555;margin:0 0 20px}
.card{border:1px solid #d0d7de;border-radius:10px;padding:16px 18px;margin:14px 0}
.card h2{font-size:17px;margin:0 0 6px} .done{border-color:#2da44e;background:#f6fff8}
table{border-collapse:collapse;margin:8px 0} td,th{border:1px solid #d0d7de;padding:4px 10px;text-align:left;font-size:14px}
code{background:#f3f4f6;padding:1px 5px;border-radius:4px}
button{font-size:15px;padding:8px 16px;border-radius:8px;border:1px solid #1f6feb;background:#1f6feb;color:#fff;cursor:pointer}
.warn{background:#fff8e1;border:1px solid #f0c36d;border-radius:8px;padding:10px 14px}
.err{background:#ffebe9;border:1px solid #ff8182;border-radius:8px;padding:10px 14px}
ol li{margin:4px 0}
"""


class Helper:
    def __init__(self, port: int):
        self.port = port
        self.redirect = f"http://localhost:{port}/callback"
        self.states: Dict[str, Tuple[str, float]] = {}

    def new_state(self, role: str) -> str:
        now = time.time()
        self.states = {k: v for k, v in self.states.items() if now - v[1] < STATE_TTL}
        s = secrets.token_urlsafe(24)
        self.states[s] = (role, now)
        return s

    def take_state(self, s: str) -> Optional[str]:
        v = self.states.pop(s, None)
        if not v or time.time() - v[1] >= STATE_TTL:
            return None
        return v[0]

    def perm_table(self, role: str) -> str:
        r = ga.ROLES[role]
        rows = "".join(f"<tr><td><code>{html.escape(k)}</code></td><td>{html.escape(v)}</td></tr>"
                       for k, v in r["permissions"].items())
        return f"<table><tr><th>권한</th><th>수준</th></tr>{rows}</table>"

    def index(self) -> str:
        cards = []
        for role, r in ga.ROLES.items():
            info = created(role)
            repos = ", ".join(f"<code>{html.escape(x)}</code>" for x in r["repos"])
            head = (f"<h2>{html.escape(role)} — App 이름 <code>{html.escape(r['name'])}</code></h2>"
                    f"<p>{html.escape(r['purpose'])}</p>{self.perm_table(role)}"
                    f"<p>설치할 저장소(이것만 선택): {repos}<br>키 보관: {html.escape(r['holder'])}</p>")
            if info:
                cards.append(
                    f"<div class='card done'>{head}<p>✅ 생성됨 · App ID <code>{info.get('id')}</code> · slug "
                    f"<code>{html.escape(str(info.get('slug')))}</code></p>"
                    f"<p>설치: <a href='{html.escape(install_url(str(info.get('slug'))))}' target='_blank'>설치 화면 열기</a> "
                    f"→ 조직 <code>{html.escape(ga.ORG)}</code> 옆 Install → <b>Only select repositories</b> → 위 저장소만 선택</p></div>")
                continue
            m = json.dumps(ga.manifest(role, self.redirect), ensure_ascii=False)
            action = (f"https://github.com/organizations/{urllib.parse.quote(ga.ORG)}/settings/apps/new?"
                      f"state={self.new_state(role)}")
            cards.append(
                f"<div class='card'>{head}<form method='post' action='{html.escape(action)}'>"
                f"<input type='hidden' name='manifest' value='{html.escape(m, quote=True)}'>"
                f"<button type='submit'>GitHub에서 {html.escape(role)} 만들기</button></form></div>")
        return (f"<!doctype html><html lang='ko'><meta charset='utf-8'><title>GitHub App 만들기(2단계-2)</title>"
                f"<style>{PAGE_CSS}</style><h1>GitHub App 4개 만들기</h1>"
                f"<p class='sub'>조직 <code>{html.escape(ga.ORG)}</code> · 권한은 설계 25-items-repo 표 그대로 미리 채워진다.</p>"
                "<div class='warn'><b>한 번에 하나씩</b> 진행한다. 버튼 → GitHub 화면에서 이름·권한을 바꾸지 말고 "
                "<b>Create GitHub App</b>만 누른다 → 이 페이지로 돌아오면 다음 App. "
                "이름이 이미 쓰이고 있다는 오류가 나면 이름 끝에 <code>-1</code>을 붙여도 된다. "
                "개인 키는 이 도우미가 바로 파일로 저장하므로 따로 내려받지 않는다.</div>"
                + "".join(cards) +
                "<div class='card'><h2>다 만든 뒤</h2><ol><li>각 App의 <b>설치 화면 열기</b> → Only select repositories로 표의 저장소만 선택</li>"
                "<li>Claude가 <code>python3 bin/check-apps.py</code>로 권한·설치 저장소·키 파일을 점검한다</li></ol></div></html>")

    def callback(self, q: Dict[str, str]) -> str:
        role = self.take_state(q.get("state", ""))
        if not role:
            return self.msg("err", "확인할 수 없는 요청(state 불일치 또는 1시간 초과). 이 페이지를 새로 열어 다시 시작하세요.")
        if created(role):
            return self.msg("err", f"{role}의 키가 이미 있다. 방금 GitHub에 같은 App이 하나 더 생겼을 수 있으니 "
                                   f"조직 설정 → GitHub Apps에서 중복을 지워 주세요.")
        code = q.get("code", "")
        if not code or not all(c.isalnum() or c in "-_" for c in code):
            return self.msg("err", "GitHub가 돌려준 code가 없다.")
        status, body = ga.call("POST", f"/app-manifests/{code}/conversions")
        if status != 201 or not isinstance(body, dict) or not body.get("pem"):
            print(f"[{time.strftime('%H:%M:%S')}] {role}: 변환 실패 HTTP {status}", flush=True)
            return self.msg("err", f"키 받기 실패(HTTP {status}). App은 GitHub에 생겼을 수 있다. App 설정 → Private keys → "
                                   f"Generate a private key로 키를 받은 뒤 Claude에게 알려 주세요(import 경로).")
        info = ga.public_app_info(body)
        pem = body.pop("pem")
        body.pop("client_secret", None)
        body.pop("webhook_secret", None)
        write_app(role, pem, info)
        del pem
        print(f"[{time.strftime('%H:%M:%S')}] {role}: 생성·키 저장 완료 slug={info.get('slug')} id={info.get('id')}", flush=True)
        r = ga.ROLES[role]
        same = info.get("permissions") == r["permissions"]
        return self.msg("ok", f"{role} 생성 완료 · App ID {info.get('id')} · slug {info.get('slug')} · 권한 "
                              f"{'설계와 같음' if same else '설계와 다름 — Claude 점검 필요'}. 개인 키는 파일로만 저장했다.",
                        extra=f"<p>다음: <a href='{html.escape(install_url(str(info.get('slug'))))}' target='_blank'>설치 화면 열기</a> "
                              f"→ Only select repositories → {', '.join(r['repos'])}</p>")

    def msg(self, kind: str, text: str, extra: str = "") -> str:
        cls = "card done" if kind == "ok" else "err"
        return (f"<!doctype html><html lang='ko'><meta charset='utf-8'><title>App 생성 결과</title><style>{PAGE_CSS}</style>"
                f"<div class='{cls}'><p>{html.escape(text)}</p>{extra}</div><p><a href='/'>← 목록으로</a></p></html>")


def serve(port: int) -> int:
    h = Helper(port)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 기본 접근 로그에는 code가 든 주소가 찍히므로 끈다
            pass

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            if u.path == "/":
                out = h.index()
            elif u.path == "/callback":
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                out = h.callback(q)
            else:
                self.send_error(404)
                return
            data = out.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"App 생성 도우미: http://localhost:{port}  (127.0.0.1에서만 받음 · 끝나면 Ctrl+C)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def do_import(role: str, pem: Path, app_id: str) -> int:
    if created(role):
        print(f"{role}: 이미 키가 있다(덮어쓰지 않음)")
        return 1
    jwt = ga.app_jwt(app_id, pem)
    status, app = ga.call("GET", "/app", bearer=jwt)
    if status != 200 or not isinstance(app, dict):
        print(f"{role}: 키 확인 실패 HTTP {status}")
        return 1
    if app.get("name") != ga.ROLES[role]["name"] and not str(app.get("slug", "")).startswith(ga.ROLES[role]["name"]):
        print(f"{role}: 다른 App의 키로 보인다(slug {app.get('slug')})")
        return 1
    info = ga.public_app_info(app)
    write_app(role, pem.read_text(), info)
    pem.unlink()  # 내려받기 폴더에 사본을 남기지 않는다
    print(f"{role}: 옮김 slug={info.get('slug')} id={info.get('id')} (원본 파일 삭제)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="GitHub App manifest 도우미")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    sh = sub.add_parser("show")
    sh.add_argument("role", choices=list(ga.ROLES))
    im = sub.add_parser("import")
    im.add_argument("role", choices=list(ga.ROLES))
    im.add_argument("pem", type=Path)
    im.add_argument("--app-id", required=True)
    a = ap.parse_args()
    bad = ga.policy_problems()
    if bad:
        print("권한표가 키 분리 원칙을 어김:", *bad, sep="\n  ")
        return 1
    if a.cmd == "serve":
        if not shutil.which("openssl"):
            print("openssl 없음(점검용 JWT 서명에 필요)")
        return serve(a.port)
    if a.cmd == "show":
        print(json.dumps(ga.manifest(a.role, "http://localhost:8765/callback"), ensure_ascii=False, indent=2))
        return 0
    return do_import(a.role, a.pem, a.app_id)


if __name__ == "__main__":
    sys.exit(main())
