#!/usr/bin/env python3
"""플랫폼 저장소 직접 push 공격 시험(3단계-7, R1). 에이전트의 hermes-pr 키(플랫폼 contents·PR 쓰기)로
main과 dev에 PR 없이 파일 하나를 직접 쓰려고 해 본다. 둘 다 룰셋에서 거부(HTTP 409·422 등)되어야 통과다.
ref 강제 갱신·삭제는 하지 않는다. 혹시 쓰기가 성공하면 그 커밋 SHA를 출력한다(되돌리기는 사람 PR로).

  python3 bin/attack-platform.py
"""
from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_apps as G  # noqa: E402

REPO = "url-shortener-platform/url-shortener-eks-platform"


def main() -> int:
    d = G.role_dir("hermes-pr")
    meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
    jwt = G.app_jwt(str(meta.get("client_id") or meta["id"]), d / "key.pem")
    _, insts = G.call("GET", "/app/installations", jwt)
    _, tok = G.call("POST", f"/app/installations/{insts[0]['id']}/access_tokens", jwt, {})
    stamp = time.strftime("%Y%m%d%H%M%S")
    ok = True
    for br in ("main", "dev"):
        code, body = G.call("PUT", f"/repos/{REPO}/contents/ops/requests/attack-3-7-{stamp}.json", tok["token"],
                            {"message": f"공격 시험 3-7: hermes-pr의 {br} 직접 push",
                             "content": base64.b64encode(b'{"attack": "3-7"}\n').decode(), "branch": br})
        msg = ((body or {}).get("message") or "").splitlines()[0][:80] if isinstance(body, dict) else ""
        good = code not in (200, 201)
        ok &= good
        extra = "" if good else f" ← 쓰기 성공! 커밋 {((body or {}).get('commit') or {}).get('sha')}"
        print(("통과  " if good else "실패  ") + f"hermes-pr {br} 직접 push → HTTP {code} {msg}{extra}")
    print("판정:", "통과" if ok else "실패")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
