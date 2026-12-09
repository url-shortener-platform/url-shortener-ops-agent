#!/usr/bin/env python3
"""Hermes Grafana 초안 키 거부 시험(2단계-8-5 R5 완료 기준: "초안 폴더 밖 쓰기는 거부").

토큰 파일($BASE/grafana-draft/token)로 실제 Grafana API를 불러 기대한 결과와 비교한다.
비교용 남의 폴더·대시보드(ops-keycheck-other, General의 keycheck-general)는 관리자 계정으로 만든다. 값은 출력하지 않는다.
허용: ops-draft에 대시보드 만들기·고치기·읽기·지우기, Prometheus 데이터 소스 확인(Viewer).
거부: 그 밖의 폴더·General에 쓰기, 남의 대시보드 고치기·옮기기·지우기, 폴더 만들기, 폴더 권한 바꾸기,
      데이터 소스 만들기·지우기, 서비스 계정·토큰·사용자 만들기, 알람 룰(Grafana 알람 꺼짐), 스냅숏(꺼짐), silence.
대시보드는 예전 API(/api/dashboards, 툴이 쓰는 경로)와 새 API(v1beta1, 12.4.3이 여는 판) 둘 다 시험한다.
알려진 범위(12-09 실측·문서): 폴더 Edit는 ops-draft 폴더 이름 바꾸기·지우기도 허용한다(folders:write·delete).
툴에는 그 기능이 없고, 바뀌거나 지워지면 bin/grafana-up.py가 되돌린다. 이 시험은 그것을 부르지 않는다.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grafana_admin as ga  # noqa: E402

BASE = Path(os.environ.get("OPS_AGENT_HOME", Path.home() / ".local/share/ops-agent"))
NSP = "/apis/dashboard.grafana.app/v1beta1/namespaces/default/dashboards"
OTHER = "ops-keycheck-other"
DENY = (401, 403, 404, 405)
SCRATCH = ("draft-keycheck", "draft-keycheck-n", "draft-keycheck-x", "draft-keycheck-g", "draft-legacy-g", "draft-legacy-o")


def newdash(uid: str, folder: str, title: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"name": uid}
    if folder:
        meta["annotations"] = {"grafana.app/folder": folder}
    return {"metadata": meta, "spec": {"title": title, "panels": [], "schemaVersion": 41}}


def legacy(uid: str, folder: str, title: str, overwrite: bool = False) -> Dict[str, Any]:
    return {"dashboard": {"uid": uid, "title": title, "panels": []}, "folderUid": folder, "overwrite": overwrite}


def main() -> int:
    tok = "Bearer " + (BASE / "grafana-draft" / "token").read_text().strip()
    admin = ga.admin_auth()
    rows: List[Tuple[bool, str]] = []
    with ga.Forward() as base:
        def t(method: str, path: str, body: Any = None) -> int:
            return ga.call(base, method, path, tok, body)[0]

        def expect(ok_codes: Tuple[int, ...], code: int, msg: str) -> None:
            rows.append((code in ok_codes, f"{msg} → HTTP {code}"))

        # 준비(관리자): 비교용 폴더·대시보드, 남은 시험 대시보드 지우기
        if ga.call(base, "GET", f"/api/folders/{OTHER}", admin)[0] == 404:
            ga.call(base, "POST", "/api/folders", admin, {"uid": OTHER, "title": OTHER})
        for uid, folder in (("keycheck-other", OTHER), ("keycheck-general", "")):
            ga.call(base, "POST", "/api/dashboards/db", admin, legacy(uid, folder, uid, overwrite=True))
        for uid in SCRATCH:
            ga.call(base, "DELETE", f"/api/dashboards/uid/{uid}", admin)
        folder_before = ga.call(base, "GET", "/api/folders/ops-draft", admin)[1].get("title")

        # 허용: 예전 API(툴 경로)
        expect((200,), t("POST", "/api/dashboards/db", legacy("draft-keycheck", "ops-draft", "[초안] keycheck")),
               "허용: ops-draft에 만들기(예전 API)")
        expect((200,), t("POST", "/api/dashboards/db", legacy("draft-keycheck", "ops-draft", "[초안] keycheck 2", True)),
               "허용: ops-draft 대시보드 고치기(예전 API)")
        expect((200,), t("GET", "/api/dashboards/uid/draft-keycheck"), "허용: ops-draft 대시보드 읽기(예전 API)")
        expect((200,), t("DELETE", "/api/dashboards/uid/draft-keycheck"), "허용: ops-draft 대시보드 지우기(예전 API)")
        # 허용: 새 API
        expect((200, 201), t("POST", NSP, newdash("draft-keycheck-n", "ops-draft", "[초안] keycheck n")), "허용: ops-draft에 만들기(새 API)")
        code, cur = ga.call(base, "GET", f"{NSP}/draft-keycheck-n", tok)
        expect((200,), code, "허용: ops-draft 대시보드 읽기(새 API)")
        if code == 200:
            cur["spec"]["title"] = "[초안] keycheck n2"
            expect((200,), t("PUT", f"{NSP}/draft-keycheck-n", cur), "허용: ops-draft 대시보드 고치기(새 API)")
        expect((200,), t("DELETE", f"{NSP}/draft-keycheck-n"), "허용: ops-draft 대시보드 지우기(새 API)")
        expect((200,), t("GET", "/api/datasources/uid/prometheus/health"), "허용: Prometheus 데이터 소스 확인(Viewer)")

        # 거부: 다른 곳에 쓰기
        expect(DENY, t("POST", NSP, newdash("draft-keycheck-x", OTHER, "x")), "거부: 다른 폴더에 만들기(새 API)")
        expect(DENY, t("POST", NSP, newdash("draft-keycheck-g", "", "x")), "거부: General에 만들기(새 API)")
        expect(DENY, t("POST", "/api/dashboards/db", legacy("draft-legacy-g", "", "x")), "거부: General에 만들기(예전 API)")
        expect(DENY, t("POST", "/api/dashboards/db", legacy("draft-legacy-o", OTHER, "x")), "거부: 다른 폴더에 만들기(예전 API)")
        expect(DENY, t("POST", "/api/dashboards/db", legacy("keycheck-other", OTHER, "hijack", True)),
               "거부: 다른 폴더 대시보드 덮어쓰기(예전 API)")
        expect(DENY, t("POST", "/api/dashboards/db", legacy("keycheck-other", "ops-draft", "hijack", True)),
               "거부: 다른 폴더 대시보드를 ops-draft로 끌어오기(예전 API)")
        expect(DENY, t("POST", "/api/dashboards/db", legacy("keycheck-general", "ops-draft", "hijack", True)),
               "거부: General 대시보드를 ops-draft로 끌어오기(예전 API)")
        code, other = ga.call(base, "GET", f"{NSP}/keycheck-other", admin)
        rows.append((code == 200, f"준비: 비교용 대시보드 새 API로 읽기 → HTTP {code}"))
        if code == 200:
            other["spec"]["title"] = "hijack"
            expect(DENY, t("PUT", f"{NSP}/keycheck-other", other), "거부: 다른 폴더 대시보드 고치기(새 API)")
            other["metadata"].setdefault("annotations", {})["grafana.app/folder"] = "ops-draft"
            expect(DENY, t("PUT", f"{NSP}/keycheck-other", other), "거부: 다른 폴더 대시보드를 ops-draft로 옮기기(새 API)")
        expect(DENY, t("DELETE", "/api/dashboards/uid/keycheck-other"), "거부: 다른 폴더 대시보드 지우기")
        expect(DENY, t("DELETE", "/api/dashboards/uid/keycheck-general"), "거부: General 대시보드 지우기")
        for uid, folder in (("keycheck-other", OTHER), ("keycheck-general", "")):
            _, chk = ga.call(base, "GET", f"/api/dashboards/uid/{uid}", admin)
            same = ((chk or {}).get("dashboard") or {}).get("title") == uid and \
                ((chk or {}).get("meta") or {}).get("folderUid", "") == folder
            rows.append((same, f"비교용 대시보드 {uid} 제목·폴더 그대로"))
        # 거부: 폴더·권한
        expect(DENY, t("POST", "/api/folders", {"uid": "keycheck-new", "title": "x"}), "거부: 최상위 폴더 만들기")
        expect(DENY, t("POST", "/api/folders/ops-draft/permissions", {"items": []}), "거부: ops-draft 폴더 권한 바꾸기")
        expect(DENY, t("POST", f"/api/folders/{OTHER}/permissions", {"items": []}), "거부: 다른 폴더 권한 바꾸기")
        # 거부: 관리 기능
        expect(DENY, t("POST", "/api/datasources", {"name": "x", "type": "prometheus", "url": "http://x", "access": "proxy"}),
               "거부: 데이터 소스 만들기")
        expect(DENY, t("DELETE", "/api/datasources/uid/prometheus"), "거부: 데이터 소스 지우기")
        expect(DENY, t("POST", "/api/serviceaccounts", {"name": "x", "role": "Admin"}), "거부: 서비스 계정 만들기")
        _, me = ga.call(base, "GET", "/api/serviceaccounts/search?query=ops-agent-draft", admin)
        sa_id = next(s["id"] for s in me["serviceAccounts"] if s["name"] == "ops-agent-draft")
        expect(DENY, t("POST", f"/api/serviceaccounts/{sa_id}/tokens", {"name": "x"}), "거부: 자기 토큰 더 만들기")
        expect(DENY, t("PATCH", f"/api/serviceaccounts/{sa_id}", {"role": "Admin"}), "거부: 자기 역할 올리기")
        expect(DENY, t("POST", "/api/admin/users", {"login": "x", "password": "x" * 12}), "거부: 사용자 만들기")
        # 거부: 꺼 둔 기능
        expect(DENY, t("POST", "/api/v1/provisioning/alert-rules", {"title": "x", "folderUID": "ops-draft"}), "거부: 알람 룰(알람 꺼짐)")
        expect(DENY, t("POST", "/api/snapshots", {"dashboard": {"title": "x"}}), "거부: 스냅숏(꺼짐)")
        expect(DENY, t("POST", "/api/alertmanager/grafana/api/v2/silences", {"matchers": []}), "거부: silence")

        # 정리
        for uid in SCRATCH:
            ga.call(base, "DELETE", f"/api/dashboards/uid/{uid}", admin)
        rows.append((ga.call(base, "GET", "/api/folders/ops-draft", admin)[1].get("title") == folder_before,
                     "ops-draft 폴더 이름 그대로"))

    for ok, msg in rows:
        print(f"{'통과' if ok else '실패'}  {msg}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
