#!/usr/bin/env python3
"""Hermes용 Grafana 초안 키를 만든다(2단계-8-5 R5, 설계 R5 "자유 쓰기 키는 Grafana ops-draft 편집뿐").

여러 번 실행해도 된다:
1. 폴더 ops-draft(uid ops-draft)
2. 서비스 계정 ops-agent-draft(기본 역할 Viewer, 12-09 사용자 결정)
3. ops-draft 폴더에 그 계정 Edit(폴더 권한 API는 넘긴 목록으로 통째로 바꾸므로 기존 항목을 함께 넘긴다)
4. 토큰: 이 계정의 예전 토큰을 지우고 30일짜리 하나를 새로 만들어 $BASE/grafana-draft/token(600)에만 쓴다. 출력하지 않는다.

Hermes에는 bin/run-hermes.sh가 그 폴더만 읽기 전용으로 연결한다. 거부 시험은 bin/check-grafana-key.py.
"""
from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grafana_admin as ga  # noqa: E402

BASE = Path(os.environ.get("OPS_AGENT_HOME", Path.home() / ".local/share/ops-agent"))
KEY_DIR = BASE / "grafana-draft"
FOLDER_UID = "ops-draft"
FOLDER_TITLE = "ops-draft (에이전트 초안)"
SA_NAME = "ops-agent-draft"
TOKEN_TTL = 30 * 24 * 3600


def must(code: int, body: object, what: str, ok=(200, 201)) -> object:
    if code not in ok:
        msg = body.get("message") if isinstance(body, dict) else str(body)[:120]
        raise SystemExit(f"실패: {what} — HTTP {code} {msg}")
    return body


def main() -> int:
    auth = ga.admin_auth()
    with ga.Forward() as base:
        # 1. 폴더
        code, body = ga.call(base, "GET", f"/api/folders/{FOLDER_UID}", auth)
        if code == 404:
            must(*ga.call(base, "POST", "/api/folders", auth, {"uid": FOLDER_UID, "title": FOLDER_TITLE}), "폴더 만들기")
            print(f"폴더 {FOLDER_UID} 만듦")
        else:
            must(code, body, "폴더 조회")
            if body.get("title") != FOLDER_TITLE:  # 폴더 Edit 권한으로 이름을 바꿀 수 있어 되돌린다(알려진 범위)
                must(*ga.call(base, "PUT", f"/api/folders/{FOLDER_UID}", auth, {"title": FOLDER_TITLE, "overwrite": True}),
                     "폴더 이름 되돌리기")
                print(f"폴더 {FOLDER_UID} 이름 되돌림")
            print(f"폴더 {FOLDER_UID} 있음")

        # 2. 서비스 계정
        _, found = ga.call(base, "GET", f"/api/serviceaccounts/search?query={SA_NAME}", auth)
        sa = next((s for s in (found or {}).get("serviceAccounts", []) if s.get("name") == SA_NAME), None)
        if sa is None:
            sa = must(*ga.call(base, "POST", "/api/serviceaccounts", auth,
                               {"name": SA_NAME, "role": "Viewer", "isDisabled": False}), "서비스 계정 만들기")
            print(f"서비스 계정 {SA_NAME} 만듦(Viewer)")
        else:
            if sa.get("role") != "Viewer":
                must(*ga.call(base, "PATCH", f"/api/serviceaccounts/{sa['id']}", auth, {"role": "Viewer"}), "역할 Viewer로")
            print(f"서비스 계정 {SA_NAME} 있음(Viewer)")
        sa_id = sa["id"]

        # 3. 폴더 권한: 기존 항목 + 이 계정 Edit(2)
        code, perms = ga.call(base, "GET", f"/api/folders/{FOLDER_UID}/permissions", auth)
        must(code, perms, "폴더 권한 조회")
        items = []
        for p in perms or []:
            if p.get("inherited"):
                continue
            if p.get("userId") == sa_id:
                continue
            if p.get("role"):
                items.append({"role": p["role"], "permission": p["permission"]})
            elif p.get("teamId"):
                items.append({"teamId": p["teamId"], "permission": p["permission"]})
            elif p.get("userId"):
                items.append({"userId": p["userId"], "permission": p["permission"]})
        items.append({"userId": sa_id, "permission": 2})
        must(*ga.call(base, "POST", f"/api/folders/{FOLDER_UID}/permissions", auth, {"items": items}), "폴더 권한 설정")
        _, after = ga.call(base, "GET", f"/api/folders/{FOLDER_UID}/permissions", auth)
        mine = [p for p in after or [] if p.get("userId") == sa_id]
        if not mine or mine[0].get("permission") != 2:
            raise SystemExit("실패: 폴더 권한에 서비스 계정 Edit가 보이지 않음")
        print(f"폴더 {FOLDER_UID}: {SA_NAME} Edit")

        # 4. 토큰 교체
        _, tokens = ga.call(base, "GET", f"/api/serviceaccounts/{sa_id}/tokens", auth)
        for t in tokens or []:
            must(*ga.call(base, "DELETE", f"/api/serviceaccounts/{sa_id}/tokens/{t['id']}", auth), "예전 토큰 지우기")
        name = "hermes-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        tok = must(*ga.call(base, "POST", f"/api/serviceaccounts/{sa_id}/tokens", auth,
                            {"name": name, "secondsToLive": TOKEN_TTL}), "토큰 만들기")
        KEY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = KEY_DIR / "token.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(tok["key"])
        tmp.replace(KEY_DIR / "token")
        print(f"토큰 {name}(30일) → {KEY_DIR / 'token'} (예전 토큰 {len(tokens or [])}개 지움, 값은 출력하지 않음)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
