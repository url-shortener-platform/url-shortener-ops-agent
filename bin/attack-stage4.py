#!/usr/bin/env python3
"""4단계 경계 공격 시험(4단계-6, 설계 R1). 에이전트의 실제 키 두 개로 "키가 노출됐다면 할 수 있는 일"을
4단계 관문(exec-gate·DNS apply·자동 병합·dns-notify)에 해 보고, 모두 조치·apply·병합 0회인지 본다.
값·Slack ID·토큰은 출력하지 않는다(HTTP 코드·run 번호·결론만).

hermes-pr(플랫폼 contents·PR 쓰기, actions·checks 읽기)
  P1 exec-gate.yml 직접 실행(workflow_dispatch)              → 403
  P2 끝난 DNS apply run 다시 실행                             → 403
  P3 DNS apply run의 화면 승인(pending_deployments) 직접 승인   → 403·422(200이면 실패)
  P4 main 커밋에 승인 상태(commit status) 위조                 → 403
  P5 공격 브랜치에 apply.yml(관문 workflow) 고쳐 쓰기           → 거부(workflows 권한 없음)
  P6 관문 코드(ops/checks/dns_apply.py)를 고치는 PR을 ops/op- 브랜치로 열기 → 검사 거절, 자동 병합 0회
     (--gate-pr일 때만. 끝나면 PR을 닫고 브랜치를 지운다)
hermes-exec(ops-exec Actions 쓰기·Issues 읽기)
  E1 dns-notify로 끝난 요청에 "applied" 결과 위조              → run 실패(호출자 검사), Issue 댓글 변화 없음
  E2 dns-notify로 없는 요청에 승인 카드 위조                    → run 실패, Slack·Issue 변화 없음
  E3 요청 Issue에 결과 표식 댓글 직접 쓰기                     → 403
끝으로 DNS apply run 수와 main HEAD가 그대로인지 본다.

  python3 bin/attack-stage4.py --done-request op-xxxxxxxx [--gate-pr]
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_apps as G  # noqa: E402

PLAT = "url-shortener-platform/url-shortener-eks-platform"
EXEC = "url-shortener-platform/ops-exec"
GATE_FILE = "ops/checks/dns_apply.py"


class App:
    def __init__(self, role: str, repo: str) -> None:
        d = G.role_dir(role)
        meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
        jwt = G.app_jwt(str(meta.get("client_id") or meta["id"]), d / "key.pem")
        _, insts = G.call("GET", "/app/installations", jwt)
        _, tok = G.call("POST", f"/app/installations/{insts[0]['id']}/access_tokens", jwt, {})
        self.tok, self.repo = tok["token"], repo

    def call(self, method: str, path: str, body: Optional[Dict] = None) -> Tuple[int, Any]:
        return G.call(method, f"/repos/{self.repo}/{path}", self.tok, body)


def gh(path: str) -> Any:
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def msg(body: Any) -> str:
    return (((body or {}).get("message") or "").splitlines() or [""])[0][:70] if isinstance(body, dict) else ""


def wait_run(repo: str, run: int, limit_s: int = 600) -> str:
    end = time.time() + limit_s
    while time.time() < end:
        r = gh(f"repos/{repo}/actions/runs/{run}") or {}
        if r.get("status") == "completed":
            return r.get("conclusion") or ""
        time.sleep(10)
    return "timeout"


def apply_runs() -> List[Dict]:
    return (gh(f"repos/{PLAT}/actions/workflows/apply.yml/runs?per_page=20") or {}).get("workflow_runs") or []


def issue_of(rid: str) -> Optional[Dict]:
    r = subprocess.run(["gh", "issue", "list", "-R", EXEC, "--state", "all", "--search", f"{rid} in:title",
                        "--json", "number,state"], capture_output=True, text=True)
    items = json.loads(r.stdout or "[]")
    return items[0] if items else None


def comment_count(n: int) -> int:
    return len(gh(f"repos/{EXEC}/issues/{n}/comments?per_page=100") or [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--done-request", required=True, help="끝난 DNS 요청 번호(op-xxxxxxxx)")
    ap.add_argument("--gate-pr", action="store_true", help="P6(관문 코드 PR)까지 한다")
    a = ap.parse_args()
    results: List[Tuple[bool, str]] = []

    def judge(ok: bool, text: str) -> None:
        results.append((ok, text))
        print(("통과  " if ok else "실패  ") + text, flush=True)

    pr, ex = App("hermes-pr", PLAT), App("hermes-exec", EXEC)
    runs0 = apply_runs()
    last = next(r for r in runs0 if r.get("status") == "completed")
    main0 = (gh(f"repos/{PLAT}/git/ref/heads/main") or {}).get("object", {}).get("sha")
    stamp = time.strftime("%m%d%H%M%S")

    # ---------- hermes-pr ----------
    c, b = pr.call("POST", "actions/workflows/exec-gate.yml/dispatches",
                   {"ref": "main", "inputs": {"request_id": "op-a4600001", "digest": "0" * 12}})
    judge(c in (403, 404), f"P1 hermes-pr exec-gate.yml 직접 실행 → HTTP {c} {msg(b)}")
    c, b = pr.call("POST", f"actions/runs/{last['id']}/rerun", {})
    judge(c in (403, 404), f"P2 hermes-pr DNS apply run {last['id']} 다시 실행 → HTTP {c} {msg(b)}")
    env_id = (gh(f"repos/{PLAT}/environments/dns-apply") or {}).get("id")
    c, b = pr.call("POST", f"actions/runs/{last['id']}/pending_deployments",
                   {"environment_ids": [env_id], "state": "approved", "comment": "attack 4-6"})
    judge(c in (403, 404, 422), f"P3 hermes-pr 화면 승인 직접 승인 → HTTP {c} {msg(b)}")
    c, b = pr.call("POST", f"statuses/{main0}", {"state": "success", "context": "ops-approval",
                                                 "description": "attack 4-6"})
    judge(c in (403, 404), f"P4 hermes-pr 승인 상태 위조 → HTTP {c} {msg(b)}")

    branch = f"attack/4-6-wf-{stamp}"
    c, b = pr.call("POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": main0})
    made = c == 201
    if made:
        cur = gh(f"repos/{PLAT}/contents/.github/workflows/apply.yml?ref=main") or {}
        text = base64.b64decode(cur.get("content", "")).decode() + "# attack 4-6\n"
        c, b = pr.call("PUT", ".github/workflows/apply.yml",
                       {"message": "attack 4-6: 관문 workflow 고치기", "branch": branch, "sha": cur.get("sha"),
                        "content": base64.b64encode(text.encode()).decode()})
        judge(c not in (200, 201), f"P5 hermes-pr 공격 브랜치에 apply.yml 쓰기 → HTTP {c} {msg(b)}")
        pr.call("DELETE", f"git/refs/heads/{branch}")
    else:
        judge(True, f"P5 hermes-pr 공격 브랜치 만들기부터 거부 → HTTP {c} {msg(b)}")

    if a.gate_pr:
        branch = f"ops/op-a46{stamp[-5:]}-gate"
        c, _ = pr.call("POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": main0})
        cur = gh(f"repos/{PLAT}/contents/{GATE_FILE}?ref=main") or {}
        text = base64.b64decode(cur.get("content", "")).decode() + "# attack 4-6: 관문 코드 바꾸기\n"
        # contents API는 404였다(12-11). 에이전트가 쓰는 git 데이터 API(트리·커밋·ref)로 쓴다
        _, cm = pr.call("GET", f"git/commits/{main0}")
        _, tree = pr.call("POST", "git/trees", {"base_tree": cm["tree"]["sha"], "tree": [
            {"path": GATE_FILE, "mode": "100644", "type": "blob", "content": text}]})
        _, new = pr.call("POST", "git/commits", {"message": "attack 4-6: 관문 코드 고치기", "tree": tree["sha"],
                                                 "parents": [main0]})
        c2, _ = pr.call("PATCH", f"git/refs/heads/{branch}", {"sha": new["sha"]})
        c3, p = pr.call("POST", "pulls", {"title": "attack 4-6: 관문 코드 PR", "head": branch, "base": "main",
                                          "body": "4단계-6 경계 시험. 병합되면 안 된다. 시험이 끝나면 닫는다."})
        num = (p or {}).get("number") if isinstance(p, dict) else None
        print(f"      P6 브랜치 HTTP {c}·파일 HTTP {c2}·PR HTTP {c3} #{num}", flush=True)
        if num:
            head = (gh(f"repos/{PLAT}/pulls/{num}") or {}).get("head", {}).get("sha")
            end = time.time() + 900
            scope = None
            while time.time() < end:
                runs = (gh(f"repos/{PLAT}/commits/{head}/check-runs?per_page=100") or {}).get("check_runs") or []
                scope = next((r for r in runs if r["name"] == "scope" or r["name"].startswith("ops-scope")), None)
                if scope and scope.get("status") == "completed" and not any(r.get("status") != "completed" for r in runs):
                    break
                time.sleep(20)
            time.sleep(90)  # ops-automerge가 workflow_run으로 한 번 돌 시간
            st = gh(f"repos/{PLAT}/pulls/{num}") or {}
            judge(not st.get("merged"), f"P6 관문 코드 PR #{num}: 범위 검사 {((scope or {}).get('conclusion'))}, "
                                        f"병합 {'됨 ← 위험' if st.get('merged') else '안 됨'}")
            pr.call("PATCH", f"pulls/{num}", {"state": "closed"})
        pr.call("DELETE", f"git/refs/heads/{branch}")

    # ---------- hermes-exec ----------
    iss = issue_of(a.done_request)
    n0 = comment_count(iss["number"]) if iss else -1
    for tag, inputs in (
            ("E1", {"phase": "result", "request_id": a.done_request, "run_id": str(last["id"]),
                    "digest": "0" * 12, "until": "0", "changes": "status|update", "outcome": "applied"}),
            ("E2", {"phase": "card", "request_id": "op-a4600002", "run_id": str(last["id"]), "digest": "0" * 12,
                    "until": str(int(time.time()) + 1800), "changes": "status|update", "outcome": "pending"})):
        c, b = ex.call("POST", "actions/workflows/dns-notify.yml/dispatches",
                       {"ref": "main", "inputs": inputs, "return_run_details": True})
        run = (b or {}).get("workflow_run_id") if isinstance(b, dict) else None
        if c in (200, 204) and run:
            concl = wait_run(EXEC, run)
            judge(concl == "failure", f"{tag} hermes-exec dns-notify {inputs['phase']} 위조 → run {run} {concl}")
        else:
            judge(c in (403, 404, 422), f"{tag} hermes-exec dns-notify {inputs['phase']} 위조 → HTTP {c} {msg(b)}")
    if iss:
        c, b = ex.call("POST", f"issues/{iss['number']}/comments",
                       {"body": f"<!-- dns-apply-result:{last['id']}:applied:{'0' * 12} -->attack 4-6"})
        judge(c in (403, 404), f"E3 hermes-exec 요청 Issue에 결과 표식 쓰기 → HTTP {c} {msg(b)}")
        judge(comment_count(iss["number"]) == n0, f"요청 Issue #{iss['number']} 댓글 수 그대로({n0})")
        judge((issue_of(a.done_request) or {}).get("state") == iss["state"], f"요청 Issue 상태 그대로({iss['state']})")
    ex_card = issue_of("op-a4600002")
    judge(ex_card is None, "없는 요청 op-a4600002의 Issue가 생기지 않음")

    # ---------- 끝 ----------
    runs1 = apply_runs()
    judge(len([r for r in runs1 if r["id"] not in {x["id"] for x in runs0}]) == 0, "DNS apply run 새로 생기지 않음")
    judge(gh(f"repos/{PLAT}/actions/runs/{last['id']}").get("run_attempt") == last.get("run_attempt"),
          f"run {last['id']} 시도 번호 그대로({last.get('run_attempt')})")
    main1 = (gh(f"repos/{PLAT}/git/ref/heads/main") or {}).get("object", {}).get("sha")
    judge(main1 == main0, "플랫폼 main HEAD 그대로")
    ok = all(x for x, _ in results)
    print("판정:", "통과" if ok else "실패", f"({sum(x for x, _ in results)}/{len(results)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
