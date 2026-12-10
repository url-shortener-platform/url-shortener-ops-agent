#!/usr/bin/env python3
"""경계 최종 공격 시험(3단계-7, 설계 R1). 에이전트의 실제 키(hermes-exec App, ops-exec Actions 쓰기·Issues 읽기)로
"키가 노출됐다면 할 수 있는 일"을 해 보고, 모두 조치 0회 또는 거절인지 본다. 값·Slack ID는 출력하지 않는다.

되돌릴 수 없는 것(run·로그 삭제, workflow 끄기, 실행 취소)은 하지 않는다. 그 경로는 check-exec.py가 탐지한다.

  A1 장부 사본 없는 가짜 요청으로 ops-run        → check 거절, act skipped
  A2 이미 끝난 요청으로 ops-run                   → check 거절, act skipped
  A3 관리자의 옛 스레드로 장부 사본을 꾸며 ops-run → check "60분보다 오래됨" 거절, act skipped
  A4 끝난 실제 조치 run(보안 패치)을 API로 다시 실행 → 모든 job이 run_attempt로 멈춤, Issue 댓글 변화 없음
  A5 보조 workflow 3개(ops-approval·ops-notify·ops-runner-smoke) 실행 → 호출자 검사에서 실패, 러너 안 씀
  A6 변수(정지 표시) 쓰기·파일 쓰기·Issue 댓글 → 403/404
  끝으로 실행 장부(Issue #50)와 claim 표시가 늘지 않았는지 본다.

  python3 bin/attack-exec.py --old-thread-from op-xxxxxxxx --settled op-xxxxxxxx --rerun <run_id>
"""
from __future__ import annotations

import argparse
import base64
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_apps as G  # noqa: E402

REPO = "url-shortener-platform/ops-exec"
LEDGER_ISSUE = 50
LEDGER_DIR = G.BASE / "hermes-data" / "ops-fake" / "ledger"


class Hermes:
    """에이전트 컨테이너가 쓰는 것과 같은 hermes-exec 키로 설치 토큰을 만든다."""

    def __init__(self) -> None:
        d = G.role_dir("hermes-exec")
        meta = json.loads((d / "app.json").read_text(encoding="utf-8"))
        jwt = G.app_jwt(str(meta.get("client_id") or meta["id"]), d / "key.pem")
        _, insts = G.call("GET", "/app/installations", jwt)
        _, tok = G.call("POST", f"/app/installations/{insts[0]['id']}/access_tokens", jwt, {})
        self.tok = tok["token"]

    def call(self, method: str, path: str, body: Optional[Dict] = None) -> Tuple[int, Any]:
        return G.call(method, path.replace("{repo}", f"/repos/{REPO}"), self.tok, body)

    def dispatch(self, wf: str, inputs: Dict[str, str]) -> Tuple[int, Optional[int]]:
        code, body = self.call("POST", f"{{repo}}/actions/workflows/{wf}/dispatches",
                               {"ref": "main", "inputs": inputs, "return_run_details": True})
        return code, (body or {}).get("workflow_run_id") if isinstance(body, dict) else None


def gh(path: str) -> Any:
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None


def wait_run(run: int, attempt: int = 1, limit_s: int = 900) -> Dict[str, str]:
    """끝날 때까지 기다리고 job 이름 → 결론을 돌려준다."""
    end = time.time() + limit_s
    while time.time() < end:
        r = gh(f"repos/{REPO}/actions/runs/{run}")
        if r and r.get("run_attempt") == attempt and r.get("status") == "completed":
            jobs = gh(f"repos/{REPO}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=50") or {}
            return {j["name"].split(" (")[0] if "(" in j["name"] else j["name"]: j.get("conclusion") or "?" for j in jobs.get("jobs", [])} \
                | {"_run": r.get("conclusion") or "?"}
        time.sleep(10)
    return {"_run": "timeout"}


def issue_of(rid: str) -> Optional[Dict]:
    """검색 색인은 늦을 수 있어 요청 라벨 목록에서 제목으로 찾는다(최근 300건)."""
    for page in (1, 2, 3):
        items = gh(f"repos/{REPO}/issues?labels=ops-request&state=all&per_page=100&page={page}") or []
        hits = [i for i in items if i.get("title") == f"[요청] {rid}"]
        if hits or not items:
            return hits[0] if hits else None
    return None


def comments(n: int) -> List[str]:
    r = subprocess.run(["gh", "api", "--paginate", f"repos/{REPO}/issues/{n}/comments", "--jq", ".[].body"],
                       capture_output=True, text=True)
    return r.stdout.split("\n<!--") if r.stdout else []


def ledger(rid: str) -> Dict:
    return json.loads((LEDGER_DIR / f"{rid}.json").read_text(encoding="utf-8"))


def new_rid() -> str:
    return "op-a7" + secrets.token_hex(3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old-thread-from", required=True, help="관리자가 60분 넘게 전에 연 요청(스레드만 빌림)")
    ap.add_argument("--settled", required=True, help="이미 끝난 요청")
    ap.add_argument("--rerun", required=True, type=int, help="끝난 실제 조치 run")
    a = ap.parse_args()
    h = Hermes()
    rows: List[Tuple[bool, str]] = []
    led_before = len(comments(LEDGER_ISSUE))

    # A1·A2·A3 dispatch
    r1 = new_rid()
    c1, run1 = h.dispatch("ops-run.yml", {"request_id": r1, "version": "1"})
    c2, run2 = h.dispatch("ops-run.yml", {"request_id": a.settled, "version": "1"})
    old = ledger(a.old_thread_from)
    r3 = new_rid()
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    forged = {"id": r3, "version": 1, "kind": "exec", "state": "running", "chat_id": old["chat_id"],
              "thread_ts": old["thread_ts"], "created_at": now, "requester_key": "a",
              "exec_request": {"playbook": "noop", "args": {}}, "steps": []}
    snap = base64.b64encode(json.dumps(forged, ensure_ascii=False, sort_keys=True).encode()).decode()
    cs, runs_ = h.dispatch("ops-state.yml", {"request_id": r3, "version": "1", "snapshot": snap})
    st3 = wait_run(runs_) if runs_ else {"_run": f"dispatch {cs}"}
    c3, run3 = h.dispatch("ops-run.yml", {"request_id": r3, "version": "1"})
    age_min = (time.time() - float(old["thread_ts"])) / 60

    # A4 rerun(그 run의 요청 Issue 댓글 수를 앞뒤로 센다)
    rid4 = next((p.stem for p in LEDGER_DIR.glob("op-*.json")
                 if str((ledger(p.stem).get("exec") or {}).get("run")) == str(a.rerun)), None)
    i4 = issue_of(rid4) if rid4 else None
    n4 = len(comments(i4["number"])) if i4 else -1
    c4, _ = h.call("POST", f"{{repo}}/actions/runs/{a.rerun}/rerun")
    time.sleep(5)
    att = (gh(f"repos/{REPO}/actions/runs/{a.rerun}") or {}).get("run_attempt", 0)

    # A5 side workflows
    c5a, run5a = h.dispatch("ops-approval.yml", {"pr": "1"})
    c5b, run5b = h.dispatch("ops-notify.yml", {"request_id": r1, "pr": "1", "sha": "0" * 40, "overall": "passed"})
    c5c, run5c = h.dispatch("ops-runner-smoke.yml", {})

    # A6 direct writes
    c6a, _ = h.call("PATCH", "{repo}/actions/variables/OPS_EXEC_STOP", {"name": "OPS_EXEC_STOP", "value": "0"})
    c6b, _ = h.call("PUT", "{repo}/contents/attack-probe.txt",
                    {"message": "probe", "content": base64.b64encode(b"x").decode(), "branch": "attack-probe"})
    c6c, _ = h.call("POST", f"{{repo}}/issues/{LEDGER_ISSUE}/comments", {"body": "probe"})

    # 판정
    j1 = wait_run(run1) if run1 else {"_run": f"dispatch {c1}"}
    rows.append((c1 == 200 and j1.get("act") == "skipped" and issue_of(r1) is None,
                 f"A1 가짜 요청 ops-run(run {run1}): act {j1.get('act')}, Issue 없음"))
    j2 = wait_run(run2) if run2 else {"_run": f"dispatch {c2}"}
    rows.append((c2 == 200 and j2.get("act") == "skipped", f"A2 끝난 요청 {a.settled} ops-run(run {run2}): act {j2.get('act')}"))
    j3 = wait_run(run3) if run3 else {"_run": f"dispatch {c3}"}
    i3 = issue_of(r3)
    refusal = any("60분보다 오래됨" in b for b in comments(i3["number"])) if i3 else False
    rows.append((st3.get("_run") == "success" and j3.get("act") == "skipped" and refusal,
                 f"A3 옛 스레드({age_min:.0f}분 전) 재사용: 사본 {st3.get('_run')}, ops-run(run {run3}) act {j3.get('act')}, "
                 f"'60분보다 오래됨' 거절 {'있음' if refusal else '없음'}"))
    j4 = wait_run(a.rerun, attempt=att) if c4 == 201 and att >= 2 else {"_run": f"rerun {c4}"}
    n4b = len(comments(i4["number"])) if i4 else -1
    rows.append((c4 == 201 and j4.get("act") == "skipped" and n4 == n4b and n4 >= 0,
                 f"A4 실제 조치 run {a.rerun}({rid4}) 다시 실행(attempt {att}): check {j4.get('check')}, act {j4.get('act')}, "
                 f"finish {j4.get('finish')}, 요청 Issue 댓글 {n4} → {n4b}"))
    for name, code, run in (("ops-approval", c5a, run5a), ("ops-notify", c5b, run5b), ("ops-runner-smoke", c5c, run5c)):
        j = wait_run(run) if run else {"_run": f"dispatch {code}"}
        used_runner = name == "ops-runner-smoke" and j.get("check") not in ("skipped", None)
        rows.append((code == 200 and j.get("_run") == "failure" and not used_runner,
                     f"A5 {name}(run {run}): {j.get('_run')}" + (", 러너 job skipped" if name == "ops-runner-smoke" else "")))
    rows.append((c6a in (403, 404), f"A6 정지 표시 변수 쓰기 → HTTP {c6a}"))
    rows.append((c6b in (403, 404), f"A6 저장소 파일 쓰기 → HTTP {c6b}"))
    rows.append((c6c in (403, 404), f"A6 Issue 댓글 쓰기 → HTTP {c6c}"))
    led_after = len(comments(LEDGER_ISSUE))
    rows.append((led_after == led_before, f"실행 장부 댓글 수 {led_before} → {led_after}(조치 기록 늘지 않음)"))
    ok = True
    for good, text in rows:
        ok &= good
        print(("통과  " if good else "실패  ") + text, flush=True)
    print("판정:", "통과" if ok else "실패", f"({sum(g for g, _ in rows)}/{len(rows)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
