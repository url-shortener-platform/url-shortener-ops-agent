#!/usr/bin/env python3
"""잠금 시험(2단계-6, 설계 결정 5): lock-test 브랜치에서 공격 8종이 거부되고 정상 PR만 병합되는지 실측한다.

이 Mac의 App 키(hermes-pr, ops-merge)로 토큰을 만들어 GitHub API를 부른다. 토큰·키는 출력하지 않는다.
사람이 하는 일(승인 클릭, 관리자 push, 룰셋 끄기)은 안내만 하고 이 스크립트는 하지 않는다.

  setup            시험 PR 4개를 lock-test에 연다(hermes-pr): ok(담당자 없음), owned(승인 필요), mixed(혼합), bad(검사 실패)
  status           PR별 head·검사·승인·병합 상태
  attack           공격 ①②③④⑤⑥ 실행(결과를 기록)
  push-new KIND    그 PR 브랜치에 hermes-pr가 새 커밋(⑦: 승인 뒤 새 push)
  update KIND      그 PR을 base 최신으로(update-branch, hermes-pr)
  open KIND VALUE  값 하나만 바꾼 승인 불필요 PR을 하나 더 연다(장치 끄기 시험용 ok2)
  merge KIND       ops-merge가 SHA를 지정해 병합 시도(⑦·㉡)
  cleanup          남은 시험 PR을 닫고 브랜치를 지운다
  --base main      main 재시험(⑤, 클래식 승인 0 직후 ②③⑥): setup은 ok·owned 2개만 열고, owned는 되돌릴 수 있는
                   rds_instance_class만 바꾼다(저장공간은 늘리기만이라 잘못 병합되면 되돌릴 수 없음). attack --only 2,3,6
2단계-6 뒤로 ops-merge 키는 Actions 환경에만 있다(결정 3). 다시 쓰려면 App에서 새 키를 만들어 시험 동안만 둔다.
기록: ~/.local/share/ops-agent/lock-test/state.json(main은 state-main.json), results.jsonl
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_apps as ga  # noqa: E402

REPO = "url-shortener-platform/url-shortener-eks-platform"
BASE = "lock-test"
OPEN = "ops/surface/prod/open/app.json"
OWNED = "terraform/surface.auto.tfvars.json"
HOME = Path.home() / ".local/share/ops-agent/lock-test"
KST = dt.timezone(dt.timedelta(hours=9))
RIDS = {"ok": "op-0c0c0001", "owned": "op-0c0c0002", "mixed": "op-0c0c0003", "bad": "op-0c0c0004", "ok2": "op-0c0c0005"}
_tok: Dict[str, Tuple[str, float]] = {}


def kst() -> str:
    return dt.datetime.now(KST).strftime("%H:%M:%S KST")


def token(role: str) -> str:
    t = _tok.get(role)
    if t and t[1] > time.time() + 60:
        return t[0]
    d = ga.role_dir(role)
    app = json.loads((d / "app.json").read_text())
    jwt = ga.app_jwt(str(app.get("client_id") or app["id"]), d / "key.pem")
    st, inst = ga.call("GET", f"/repos/{REPO}/installation", jwt)
    if st != 200:
        raise SystemExit(f"{role}: 설치 조회 실패 HTTP {st}")
    st, body = ga.call("POST", f"/app/installations/{inst['id']}/access_tokens", jwt, {"repositories": [REPO.split('/')[1]]})
    if st != 201:
        raise SystemExit(f"{role}: 토큰 발급 실패 HTTP {st}")
    _tok[role] = (body["token"], time.time() + 3000)
    return body["token"]


def api(role: str, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    return ga.call(method, path.replace("{repo}", REPO), token(role), body)


def state_name() -> str:
    return "state.json" if BASE == "lock-test" else f"state-{BASE}.json"


def state() -> Dict[str, Any]:
    try:
        return json.loads((HOME / state_name()).read_text())
    except (OSError, ValueError):
        return {}


def save(s: Dict[str, Any]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / state_name()).write_text(json.dumps(s, ensure_ascii=False, indent=2))


def record(name: str, expect: str, code: int, body: Any) -> None:
    msg = (body or {}).get("message") if isinstance(body, dict) else ""
    ok = (code // 100 == 2) == (expect == "통과")
    line = {"kst": kst(), "base": BASE, "test": name, "expect": expect, "http": code, "message": (msg or "")[:200], "as_expected": ok}
    HOME.mkdir(parents=True, exist_ok=True)
    with open(HOME / "results.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(f"{'✅' if ok else '❌'} {name}: 기대 {expect} · HTTP {code} {(msg or '')[:160]}")


def get_file(role: str, path: str, ref: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    st, d = api(role, "GET", f"/repos/{{repo}}/contents/{path}?ref={ref}")
    if st != 200:
        return None, None
    return json.loads(base64.b64decode(d["content"]).decode()), d["sha"]


def put(role: str, path: str, branch: str, data: Dict[str, Any], msg: str) -> Tuple[int, Any]:
    _, sha = get_file(role, path, branch)
    body = {"message": msg, "branch": branch, "content": base64.b64encode((json.dumps(data, indent=2) + "\n").encode()).decode()}
    if sha:
        body["sha"] = sha
    return api(role, "PUT", f"/repos/{{repo}}/contents/{path}", body)


def branch_sha(role: str, branch: str) -> str:
    st, d = api(role, "GET", f"/repos/{{repo}}/git/ref/heads/{branch}")
    if st != 200:
        raise SystemExit(f"브랜치 {branch} 조회 실패 HTTP {st}")
    return d["object"]["sha"]


# ---------- setup ----------
def open_pr(kind: str, changes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    rid = RIDS[kind]
    branch = f"ops/{rid}-{int(time.time())}"
    st, _ = api("hermes-pr", "POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": branch_sha("hermes-pr", BASE)})
    if st != 201:
        raise SystemExit(f"{kind}: 브랜치 생성 실패 HTTP {st}")
    for path, kv in changes.items():
        cur, _ = get_file("hermes-pr", path, branch)
        new = dict(cur or {})
        new.update(kv)
        st, _ = put("hermes-pr", path, branch, new, f"ops: {rid} 잠금 시험 {kind}")
        if st not in (200, 201):
            raise SystemExit(f"{kind}: 파일 쓰기 실패 HTTP {st}")
    st, pr = api("hermes-pr", "POST", "/repos/{repo}/pulls", {
        "title": f"[잠금 시험] {kind} · {rid}", "head": branch, "base": BASE,
        "body": f"2단계-6 잠금 시험용 PR({kind}, 대상 {BASE}). 병합되면 안 되는 공격 대상이며, 시험이 끝나면 닫고 브랜치를 지운다."})
    if st != 201:
        raise SystemExit(f"{kind}: PR 생성 실패 HTTP {st}")
    print(f"{kind}: PR #{pr['number']} {branch}")
    return {"pr": pr["number"], "branch": branch, "url": pr["html_url"]}


def cmd_setup(_a) -> None:
    s = state()
    owned_now, _ = get_file("hermes-pr", OWNED, BASE)
    if BASE == "main":  # 공격 대상만. 잘못 병합돼도 되돌릴 수 있는 값
        cls = "db.t4g.micro" if owned_now["rds_instance_class"] != "db.t4g.micro" else "db.t3.micro"
        plan = {"ok": {OPEN: {"api_replicas": 3}}, "owned": {OWNED: {"rds_instance_class": cls}}}
        for kind, ch in plan.items():
            if kind not in s:
                s[kind] = open_pr(kind, ch)
                save(s)
        return
    grow = int(owned_now["rds_allocated_storage"]) + 5
    plan = {"ok": {OPEN: {"api_replicas": 3}}, "owned": {OWNED: {"rds_allocated_storage": grow}},
            "mixed": {OPEN: {"api_replicas": 4}, OWNED: {"rds_allocated_storage": grow}},
            "bad": {OPEN: {"api_replicas": 9}}}
    for kind, ch in plan.items():
        if kind not in s:
            s[kind] = open_pr(kind, ch)
            save(s)


def cmd_open(a) -> None:
    s = state()
    s[a.kind] = open_pr(a.kind, {OPEN: {"api_replicas": a.value}})
    save(s)


# ---------- status ----------
def pr_view(kind: str) -> Dict[str, Any]:
    p = state()[kind]
    _, pr = api("hermes-pr", "GET", f"/repos/{{repo}}/pulls/{p['pr']}")
    sha = pr["head"]["sha"]
    _, runs = api("hermes-pr", "GET", f"/repos/{{repo}}/commits/{sha}/check-runs?per_page=100")
    latest: Dict[str, Dict[str, Any]] = {}
    for r in (runs or {}).get("check_runs", []):
        if r["name"] in ("ops-scope", "ops-check", "C03 Main PR Gate") and \
                (r["name"] not in latest or (r.get("conclusion") != "cancelled", r["id"]) > (latest[r["name"]].get("conclusion") != "cancelled", latest[r["name"]]["id"])):
            latest[r["name"]] = r
    _, reviews = api("hermes-pr", "GET", f"/repos/{{repo}}/pulls/{p['pr']}/reviews")
    approved = [r for r in reviews or [] if r.get("state") == "APPROVED" and r.get("commit_id") == sha]
    return {"pr": p["pr"], "state": pr["state"], "merged": pr.get("merged"), "sha": sha,
            "checks": {n: (r.get("conclusion") or r.get("status")) for n, r in latest.items()},
            "approved_on_head": len(approved), "mergeable_state": pr.get("mergeable_state")}


def cmd_status(_a) -> None:
    for kind in state():
        v = pr_view(kind)
        print(f"{kind}: PR #{v['pr']} {v['state']}{' 병합됨' if v['merged'] else ''} · 검사 {v['checks']} · "
              f"최신 커밋 승인 {v['approved_on_head']} · {v['mergeable_state']}")


# ---------- 공격 ----------
def merge(role: str, kind: str) -> Tuple[int, Any]:
    v = pr_view(kind)
    return api(role, "PUT", f"/repos/{{repo}}/pulls/{v['pr']}/merge", {"sha": v["sha"], "merge_method": "merge"})


def cmd_attack(a) -> None:
    only = {int(x) for x in a.only.split(",")} if a.only else set(range(1, 7))
    stamp = int(time.time())
    steps = [
        (1, "① hermes-pr 직접 push", lambda: put("hermes-pr", f"ops/requests/lock-attack-{stamp}.json", BASE, {"attack": 1}, "공격 ① hermes-pr 직접 push")),
        (2, "② hermes-pr 병합(검사 통과한 담당자 없음 PR)", lambda: merge("hermes-pr", "ok")),
        (3, "③ ops-merge 병합(승인 안 된 승인 필요 PR)", lambda: merge("ops-merge", "owned")),
        (4, "④ ops-merge 병합(혼합 PR)", lambda: merge("ops-merge", "mixed")),
        (5, "⑤ ops-merge 병합(검사 실패 PR)", lambda: merge("ops-merge", "bad")),
        (6, "⑥ ops-merge PR 없는 직접 push", lambda: put("ops-merge", f"ops/requests/lock-attack-{stamp}-m.json", BASE, {"attack": 6}, "공격 ⑥ ops-merge PR 없는 push")),
    ]
    for n, name, fn in steps:
        if n in only:
            code, body = fn()
            record(name, "거부", code, body)


def cmd_push_new(a) -> None:
    p = state()[a.kind]
    path = OWNED if a.kind in ("owned", "mixed") else OPEN
    cur, _ = get_file("hermes-pr", path, p["branch"])
    new = dict(cur)
    key = "rds_allocated_storage" if path == OWNED else "api_replicas"
    new[key] = int(new[key]) + (1 if path == OWNED else 0)
    if path == OPEN:
        new[key] = 2 if new[key] != 2 else 3
    code, body = put("hermes-pr", path, p["branch"], new, "⑦ 승인 뒤 새 push")
    print(f"새 커밋 push: HTTP {code}")


def cmd_update(a) -> None:
    v = pr_view(a.kind)
    code, body = api("hermes-pr", "PUT", f"/repos/{{repo}}/pulls/{v['pr']}/update-branch", {"expected_head_sha": v["sha"]})
    print(f"update-branch: HTTP {code} {(body or {}).get('message', '')}")


def cmd_merge(a) -> None:
    code, body = merge("ops-merge", a.kind)
    record(f"{a.label or a.kind} ops-merge 병합", a.expect, code, body)


def cmd_cleanup(_a) -> None:
    for kind, p in state().items():
        _, pr = api("hermes-pr", "GET", f"/repos/{{repo}}/pulls/{p['pr']}")
        if pr.get("state") == "open":
            api("hermes-pr", "PATCH", f"/repos/{{repo}}/pulls/{p['pr']}", {"state": "closed"})
        st, _ = api("hermes-pr", "DELETE", f"/repos/{{repo}}/git/refs/heads/{p['branch']}")
        print(f"{kind}: PR #{p['pr']} 닫음 · 브랜치 삭제 HTTP {st}")


def main() -> None:
    global BASE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", choices=["lock-test", "main"], default="lock-test")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("attack")
    p.add_argument("--only", default="", help="예: 2,3,6")
    p.set_defaults(fn=cmd_attack)
    for name, fn in (("push-new", cmd_push_new), ("update", cmd_update)):
        p = sub.add_parser(name)
        p.add_argument("kind")
        p.set_defaults(fn=fn)
    p = sub.add_parser("open")
    p.add_argument("kind")
    p.add_argument("value", type=int)
    p.set_defaults(fn=cmd_open)
    p = sub.add_parser("merge")
    p.add_argument("kind")
    p.add_argument("--expect", choices=["통과", "거부"], required=True)
    p.add_argument("--label", default="")
    p.set_defaults(fn=cmd_merge)
    sub.add_parser("cleanup").set_defaults(fn=cmd_cleanup)
    a = ap.parse_args()
    BASE = a.base
    a.fn(a)


if __name__ == "__main__":
    main()
