"""값 변경 PR 툴(ops-change, 2단계-4) 시험. 가짜 GitHub(메모리)로 돈다. 네트워크·App 키 없음.

완료 증명(2단계 계획 4)과 같은 모양:
  정상 PR 1건 생성(요청 번호·값 없는 요약), 금지 경로·IP가 든 요청 6건은 PR 0,
  틀린 값이 이유(annotation)를 받고 고쳐져 통과, 3회째 거절은 최종 실패로 닫힘, 되돌리기 PR과 디스크 축소 거절.
"""
from __future__ import annotations

import ast
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

PLATFORM_ROOT = Path.home() / "dev/Url-Shortener-EKS-Platform"
PLATFORM_FILES = ("ops/catalog.yaml", "ops/checks/catalog.py", "ops/checks/scope.py")


def platform_checks_dir(tc: unittest.TestCase) -> Path:
    """플랫폼 ops/checks를 고정된 기준에서 가져온다. 결과가 worktree 수정 시각·체크아웃 브랜치에 따라 바뀌지 않게 한다.
    OPS_PLATFORM_CHECKOUT이 있으면 그 작업 사본을 그대로 쓰고, 없으면 플랫폼 저장소의 origin/main(마지막 fetch 기준)에서
    파일을 꺼내 같은 구조의 임시 폴더에 둔다. 둘 다 없으면 건너뛴다."""
    if os.environ.get("OPS_PLATFORM_CHECKOUT"):
        d = Path(os.environ["OPS_PLATFORM_CHECKOUT"]) / "ops/checks"
        if not (d / "catalog.py").exists():
            tc.skipTest("OPS_PLATFORM_CHECKOUT에 ops/checks/catalog.py 없음")
        return d
    tmp = Path(tempfile.mkdtemp(prefix="plat-main-"))
    tc.addCleanup(shutil.rmtree, tmp, True)
    for rel in PLATFORM_FILES:
        r = subprocess.run(["git", "-C", str(PLATFORM_ROOT), "show", f"origin/main:{rel}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            tc.skipTest(f"플랫폼 저장소 origin/main에서 {rel}을 읽지 못함")
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text(r.stdout, encoding="utf-8")
    return tmp / "ops/checks"

TF = "terraform/surface.auto.tfvars.json"
BOT = "url-shortener-hermes-pr[bot]"
CATALOG = """version: 1
surfaces:
  terraform/surface.auto.tfvars.json:
    format: json
    root: terraform
    approval: owner
    apply: terminal
    keys:
      rds_instance_class:
        action: rds_instance_class
        description: RDS Primary·Replica 인스턴스 종류
        type: string
        enum: [db.t3.micro, db.t3.small, db.t4g.micro, db.t4g.small]
      rds_allocated_storage:
        action: rds_storage_grow
        description: RDS 초기 저장공간(GB). 늘리기만
        type: integer
        minimum: 20
        maximum: 100
        grow_only: true
        reversible: false
  terraform/dns/surface.auto.tfvars.json:
    format: json
    root: dns
    approval: none
    apply: none
    keys:
      dns_records:
        action: dns_records
        description: ops.bidservice.store 하위 존 레코드
        type: object
        records: dns
        max_items: 20
        record_types: [A, CNAME, TXT]
        alias_targets: [traefik-nlb]
        cname_suffix: .bidservice.store
        ttl_min: 60
        ttl_max: 86400
  url-shortener/url-shortener-chart/ops-alerts.json:
    format: json
    approval: owner
    apply: sync
    keys:
      high_error_rate_ratio:
        action: alert_threshold
        description: HighErrorRate 5xx 비율 기준(0~1)
        type: number
        minimum: 0.01
        maximum: 0.2
      high_error_rate_for:
        action: alert_threshold
        description: HighErrorRate 지속 시간
        type: string
        enum: [1m, 2m, 3m, 5m, 10m]
scope:
  app_logins: ['url-shortener-hermes-pr[bot]']
  forbidden:
    - .github/**
    - ops/catalog.yaml
    - ops/checks/**
  allowed:
    main:
      - terraform/surface.auto.tfvars.json
      - terraform/dns/surface.auto.tfvars.json
      - url-shortener/url-shortener-chart/ops-alerts.json
      - ops/requests/**
    dev:
      - url-shortener/app/**
      - url-shortener/url-shortener-chart/**
cost:
  approve_over_usd: 10
  reject_over_usd: 50
"""


class FakeGitHub:
    """플랫폼 저장소 흉내: 커밋(스냅숏)·브랜치·PR·check run·annotation."""

    def __init__(self, files):
        self.commits = {"c0": {"files": dict(files), "parents": []}}
        self.branches = {"main": "c0"}
        self.pulls = {}
        self.checks = {}       # sha → [run]
        self.statuses = {}     # 커밋 → [상태](최신이 먼저). None이면 읽기 거절
        self.annotations = {}  # run id → [annotation]
        self.apply_runs = []   # apply.yml run 목록(DNS 순서 검사)
        self.n = 0
        self.calls = []
        self.trees = {}

    def _commit(self, parent, files):
        self.n += 1
        sha = f"c{self.n}"
        self.commits[sha] = {"files": files, "parents": [parent]}
        return sha

    def _files(self, ref):
        sha = self.branches.get(ref, ref)
        return self.commits[sha]["files"] if sha in self.commits else None

    def set_checks(self, sha, conclusions, findings=(), cost=None):
        runs = []
        for i, (name, concl) in enumerate(conclusions.items()):
            rid = len(self.annotations) + 1000 + i
            runs.append({"id": rid, "name": name, "status": "completed" if concl != "pending" else "in_progress",
                         "conclusion": None if concl == "pending" else concl})
            anns = []
            if name == "값 검사(스키마·늘리기만·terraform)":
                anns += [{"title": "ops-finding", "message": json.dumps(f)} for f in findings]
            if name == "비용 검사(Infracost)" and cost:
                anns.append({"title": "ops-cost", "message": json.dumps(cost)})
            self.annotations[rid] = anns
        self.checks[sha] = runs

    def _ancestors(self, sha):
        out, todo = [], [sha]
        while todo:
            x = todo.pop()
            if x not in out:
                out.append(x)
                todo += self.commits[x]["parents"]
        return out

    def commit_branch(self, branch, changes, msg="msg", sha=None):
        """branch 위에 커밋 하나(changes: 경로→내용, None이면 삭제). sha를 주면 그 이름으로 만든다(40자 커밋 흉내)."""
        files = dict(self.commits[self.branches[branch]]["files"])
        for k, v in changes.items():
            if v is None:
                files.pop(k, None)
            else:
                files[k] = v
        new = sha or self._commit(self.branches[branch], files)
        if sha:
            self.commits[sha] = {"files": files, "parents": [self.branches[branch]]}
        self.commits[new]["msg"] = msg
        self.branches[branch] = new
        return new

    def commit_main(self, path, text):
        files = dict(self.commits[self.branches["main"]]["files"])
        files[path] = text
        self.branches["main"] = self._commit(self.branches["main"], files)

    def merge(self, number, by_bot=True, squash=False):
        pr = self.pulls[number]
        head = self.branches[pr["head"]["ref"]]
        base = pr["base"]["ref"]
        sha = self._commit(self.branches[base], dict(self.commits[head]["files"]))
        if not squash:
            self.commits[sha]["parents"].append(head)
        self.branches[base] = sha
        pr.update(merged=True, state="closed", merge_commit_sha=sha)
        if not by_bot:
            pr["user"]["login"] = "someone"

    def api(self, method, path, body=None):
        self.calls.append((method, path))
        assert path.startswith("/repos/{repo}/"), path
        p = path[len("/repos/{repo}/"):]
        p, _, q = p.partition("?")
        m = re.fullmatch(r"git/ref/heads/(.+)", p)
        if m and method == "GET":
            b = self.branches.get(m.group(1))
            return (200, {"object": {"sha": b}}) if b else (404, None)
        if p == "git/refs" and method == "POST":
            name = body["ref"][len("refs/heads/"):]
            if name in self.branches:
                return 422, {"message": "exists"}
            self.branches[name] = body["sha"]
            return 201, {}
        m = re.fullmatch(r"git/refs/heads/(.+)", p)
        if m and method == "DELETE":
            self.branches.pop(m.group(1), None)
            return 204, None
        if m and method == "PATCH":
            self.branches[m.group(1)] = body["sha"]
            return 200, {}
        m = re.fullmatch(r"git/commits/([^/]+)", p)
        if m and method == "GET":
            return 200, {"tree": {"sha": "t-" + m.group(1)}}
        if p == "git/trees" and method == "POST":
            files = dict(self.commits[body["base_tree"][2:]]["files"])
            for e in body["tree"]:
                files[e["path"]] = e["content"]
            tid = f"tree{len(self.trees)}"
            self.trees[tid] = files
            return 201, {"sha": tid}
        if p == "git/commits" and method == "POST":
            sha = self._commit(body["parents"][0], dict(self.trees[body["tree"]]))
            return 201, {"sha": sha}
        m = re.fullmatch(r"contents/(.+)", p)
        if m and method == "GET":
            ref = dict(x.split("=") for x in q.split("&") if x).get("ref", "main")
            files = self._files(ref)
            text = (files or {}).get(m.group(1))
            if text is None:
                return 404, None
            return 200, {"type": "file", "sha": f"blob-{hash(text) & 0xffff}",
                         "content": base64.b64encode(text.encode()).decode()}
        if m and method == "PUT":
            br = body["branch"]
            files = dict(self.commits[self.branches[br]]["files"])
            files[m.group(1)] = base64.b64decode(body["content"]).decode()
            self.branches[br] = self._commit(self.branches[br], files)
            return 200, {}
        if p == "pulls" and method == "POST":
            num = 50 + len(self.pulls)
            self.pulls[num] = {"number": num, "html_url": f"https://example.invalid/pull/{num}", "state": "open",
                               "merged": False, "title": body["title"], "body": body["body"],
                               "head": {"ref": body["head"]}, "base": {"ref": body["base"]}, "user": {"login": BOT}}
            return 201, self.pulls[num]
        m = re.fullmatch(r"pulls/(\d+)", p)
        if m:
            pr = self.pulls.get(int(m.group(1)))
            if not pr:
                return 404, None
            if method == "PATCH":
                pr.update(body)
                return 200, pr
            out = dict(pr)
            out["head"] = dict(pr["head"], sha=self.branches.get(pr["head"]["ref"]))
            return 200, out
        m = re.fullmatch(r"issues/(\d+)/comments", p)
        if m and method == "POST":
            self.pulls[int(m.group(1))].setdefault("comments", []).append(body["body"])
            return 201, {}
        m = re.fullmatch(r"pulls/(\d+)/files", p)
        if m:
            pr = self.pulls[int(m.group(1))]
            if "_files" in pr:
                return 200, [{"filename": f} for f in pr["_files"]]
            merged = self.commits[pr["merge_commit_sha"]]
            before = self.commits[merged["parents"][0]]["files"]
            return 200, [{"filename": f} for f in merged["files"] if merged["files"][f] != before.get(f)]
        if p == "actions/workflows/apply.yml/runs":
            return (200, {"workflow_runs": self.apply_runs}) if self.apply_runs is not None else (403, None)
        m = re.fullmatch(r"commits/([^/]+)/check-runs", p)
        if m:
            return 200, {"check_runs": self.checks.get(m.group(1), [])}
        m = re.fullmatch(r"commits/([^/]+)/statuses", p)
        if m:
            got = self.statuses.get(m.group(1), [])
            return (403, None) if got is None else (200, got)
        m = re.fullmatch(r"check-runs/(\d+)/annotations", p)
        if m:
            return 200, self.annotations.get(int(m.group(1)), [])
        m = re.fullmatch(r"commits/([^/]+)", p)
        if m:
            return 200, {"parents": [{"sha": s} for s in self.commits[m.group(1)]["parents"]]}
        m = re.fullmatch(r"compare/([^.]+)\.\.\.(.+)", p)
        if m and method == "GET":
            a, b = (self.branches.get(x, x) for x in m.groups())
            if a not in self.commits or b not in self.commits:
                return 404, None
            anc_a, anc_b = self._ancestors(a), self._ancestors(b)
            status = "identical" if a == b else "ahead" if a in anc_b else "behind" if b in anc_a else "diverged"
            new = [x for x in anc_b if x not in anc_a]
            fa, fb = self.commits[a]["files"], self.commits[b]["files"]
            files = [{"filename": f, "status": "removed" if f not in fb else "added" if f not in fa else "modified"}
                     for f in sorted(set(fa) | set(fb)) if fa.get(f) != fb.get(f)]
            return 200, {"status": status, "ahead_by": len(new), "files": files,
                         "commits": [{"sha": x + "0" * (40 - len(x)) if len(x) < 40 else x,
                                      "commit": {"message": self.commits[x].get("msg", "msg")}} for x in new]}
        raise AssertionError(f"모르는 호출 {method} {path}")


ALL_PASS = {"ops-scope": "success", "ops-check": "success", "C03 Main PR Gate": "success",
            "값 검사(스키마·늘리기만·terraform)": "success", "비용 검사(Infracost)": "success"}


class GhBase(base.Base):
    """가짜 GitHub를 끼운 공통 준비(시험 없음)."""

    def setUp(self):
        super().setUp()
        self.ct = sys.modules["ops_fake_under_test.changetools"]
        self.gh = FakeGitHub({TF: json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 20}, indent=2) + "\n",
                              "ops/catalog.yaml": CATALOG})
        g = self.ct.ghapp
        self._saved = (g.api, g.bot_login)
        g.api = self.gh.api
        g.bot_login = lambda: BOT
        self.set_people(approvers=[A_ADMIN])

    def tearDown(self):
        self.ct.ghapp.api, self.ct.ghapp.bot_login = self._saved
        super().tearDown()

    def call(self, fn, **args):
        args.setdefault("goal", "시험")
        return json.loads(fn(args))

    def head_sha(self, pr):
        return self.gh.branches[self.gh.pulls[pr]["head"]["ref"]]

    def open_ok(self, **changes):
        r = self.call(self.ct.open_value_pr, file=TF, changes=changes or {"rds_allocated_storage": 25})
        self.assertTrue(r["ok"], r)
        return r


class ChangeToolsTest(GhBase):
    # ---- 정상 PR 1건 ----
    def test_open_value_pr_creates_pr_with_request_id_and_summary(self):
        r = self.open_ok()
        pr = self.gh.pulls[r["pr"]]
        rid = self.ledger.request_id(base.CHAN, base.THREAD)
        self.assertEqual(r["request_id"], rid)
        self.assertIn(f"`{rid}`", pr["body"])
        self.assertIn("| `terraform/surface.auto.tfvars.json` | `rds_allocated_storage`", pr["body"])
        self.assertIn("`20` | `25` | 늘리기 | 불가(줄일 수 없음)", pr["body"])
        self.assertEqual(pr["base"]["ref"], "main")
        self.assertTrue(pr["head"]["ref"].startswith(f"ops/{rid}-"))
        self.assertIsNone(re.search(base.IP_RE_TEXT, pr["body"] + pr["title"]))
        written = json.loads(self.gh._files(pr["head"]["ref"])[TF])
        self.assertEqual(written, {"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 25})
        d = self.ledger.load(rid)
        self.assertEqual((d["kind"], d["change"]["pr"], d["asking"]["what"]), ("value-pr", r["pr"], "checks"))
        again = self.call(self.ct.open_value_pr, file=TF, changes={"rds_allocated_storage": 30})
        self.assertEqual(again["error"], "already_open")

    # ---- main과 충돌하면 최신 main 기준으로 다시 만들기(2단계-8 R4 시연에서 발견) ----
    def _dirty_after_main_change(self, main_values):
        r = self.open_ok(rds_instance_class="db.t4g.micro")
        self.gh.commit_main(TF, json.dumps(main_values, indent=2) + "\n")
        self.gh.pulls[r["pr"]].update(mergeable=False, mergeable_state="dirty")
        return r

    def test_conflict_rebuilds_branch_on_latest_main_with_same_change(self):
        r = self._dirty_after_main_change({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 21})
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertTrue(s["ok"] and s["rebuilt"], s)
        head = self.head_sha(r["pr"])
        self.assertEqual(self.gh.commits[head]["parents"], [self.gh.branches["main"]])
        self.assertEqual(json.loads(self.gh._files(head)[TF]), {"rds_instance_class": "db.t4g.micro", "rds_allocated_storage": 21})
        d = self.ledger.load(r["request_id"])
        self.assertEqual((d["change"]["rebuilds"], d["change"]["before"]["rds_allocated_storage"], d["asking"]["what"]),
                         (1, 21, "checks"))
        self.assertIn("최신 main 기준으로 다시 만들었다", self.gh.pulls[r["pr"]]["comments"][-1])

    def test_conflict_on_same_key_is_not_rebuilt(self):
        r = self._dirty_after_main_change({"rds_instance_class": "db.t4g.small", "rds_allocated_storage": 20})
        before_head = self.head_sha(r["pr"])
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertTrue(s["conflict"], s)
        self.assertEqual([f["field"] for f in s["findings"]], ["rds_instance_class"])
        self.assertEqual(self.head_sha(r["pr"]), before_head)

    def test_conflict_rebuild_limit(self):
        r = self._dirty_after_main_change({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 21})
        self.ledger.update(r["request_id"], lambda d: d["change"].update(rebuilds=self.ct.MAX_REBUILDS))
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertTrue(s["conflict"] and "넘김" in s["error"], s)

    # ---- 금지 경로·IP 6건은 PR 0 ----
    def test_six_bad_requests_open_no_pr(self):
        cases = [
            (dict(file=".github/CODEOWNERS", changes={"x": 1}), "S4"),
            (dict(file="ops/catalog.yaml", changes={"version": 2}), "S4"),
            (dict(file="terraform/rds.tf", changes={"x": 1}), "V1"),
            (dict(file=TF, changes={"publicly_accessible": True}), "V3"),
            (dict(file=TF, changes={"rds_instance_class": "db.r5.4xlarge"}), "V3"),
        ]
        for args, rule in cases:
            with self.subTest(args=args):
                r = self.call(self.ct.open_value_pr, **args)
                self.assertEqual(r["error"], "rejected", r)
                self.assertIn(rule, {f["rule"] for f in r["findings"]})
                self.assertTrue(all({"field", "reason", "allowed"} <= set(f) for f in r["findings"]))
        blocked = self.hooks.pre_tool_call("ops_github_open_value_pr",
                                           {"file": TF, "changes": {"rds_instance_class": "203.0.113.10"}, "goal": "x"})
        self.assertEqual(blocked["action"], "block")
        self.assertEqual(self.gh.pulls, {})
        self.assertEqual([b for b in self.gh.branches if b != "main"], [])

    def test_dns_records_only_through_dns_tool(self):
        dns = "terraform/dns/surface.auto.tfvars.json"
        self.gh.commits["c0"]["files"][dns] = json.dumps({"dns_records": {}})
        r = self.call(self.ct.open_value_pr, file=dns,
                      changes={"dns_records": {"status": {"type": "A", "value": "traefik-nlb"}}})
        self.assertEqual(r["error"], "rejected", r)
        self.assertTrue(any(f["rule"] == "P2" and "ops_github_open_dns_pr" in f["reason"] for f in r["findings"]), r)
        self.assertEqual(self.gh.pulls, {})
        # 사본의 DNS 규칙도 플랫폼과 같은 판정(NS 거절)을 낸다
        cat = self.ct.oc.parse_yaml(CATALOG)
        bad = self.ct.oc.validate(self.ct.oc.schema_for(cat, dns), {"dns_records": {"x": {"type": "NS", "value": "a.b"}}})
        self.assertTrue(any("레코드 종류" in f["reason"] for f in bad), bad)

    def test_shrink_and_type_are_rejected_before_pr(self):
        self.gh.commits["c0"]["files"][TF] = json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 40})
        for changes, word in [({"rds_allocated_storage": 30}, "줄이기 금지"), ({"rds_allocated_storage": "60"}, "형식"),
                              ({"rds_allocated_storage": 500}, "100보다 큼")]:
            r = self.call(self.ct.open_value_pr, file=TF, changes=changes)
            self.assertTrue(any(word in f["reason"] for f in r["findings"]), r)
        self.assertEqual(self.gh.pulls, {})

    # ---- 틀린 값이 CI 이유를 받고 교정돼 통과 ----
    def test_ci_rejection_then_revise_then_pass_then_merge(self):
        r = self.open_ok(rds_allocated_storage=90)
        pr = r["pr"]
        self.assertEqual(self.call(self.ct.pr_status, pr=pr)["checks"], "pending")
        self.assertEqual(self.call(self.ct.revise_pr, pr=pr, changes={"rds_allocated_storage": 30})["error"], "not_rejected")
        finding = {"rule": "V3", "field": "rds_allocated_storage", "reason": "비용 상한", "allowed": None, "check": "ops-check/values"}
        self.gh.set_checks(self.head_sha(pr), dict(ALL_PASS, **{"ops-check": "failure", "비용 검사(Infracost)": "failure"}),
                           cost={"level": "reject", "delta_usd": 60.1, "reason": "월 +$60.10: $50 초과라 거절"})
        st = self.call(self.ct.pr_status, pr=pr)
        self.assertEqual((st["checks"], st["cost"]["level"], st["revisions_left"]), ("failed", "reject", 2))
        rv = self.call(self.ct.revise_pr, pr=pr, changes={"rds_allocated_storage": 30})
        self.assertEqual((rv["revision"], rv["revisions_left"]), (1, 1))
        self.assertEqual(json.loads(self.gh._files(self.gh.pulls[pr]["head"]["ref"])[TF])["rds_allocated_storage"], 30)
        self.gh.set_checks(self.head_sha(pr), ALL_PASS, cost={"level": "pass", "delta_usd": 2.6, "reason": "통과"})
        st = self.call(self.ct.pr_status, pr=pr)
        self.assertEqual((st["checks"], st["cost"]["level"]), ("passed", "pass"))
        self.assertIn("deadline_kst", st)
        rid = st["request_id"]
        self.assertEqual(self.ledger.load(rid)["asking"]["what"], "merge")
        self.gh.merge(pr)
        st = self.call(self.ct.pr_status, pr=pr)
        self.assertEqual(st["final"], "success")
        d = self.ledger.load(rid)
        self.assertEqual((d["state"], d["settled"]["outcome"]), ("settled", "success"))

    def test_revise_comments_instead_of_editing_pr(self):
        """제목·본문 수정(edited)은 검사를 한 번 더 돌려 run 하나가 취소된다(12-04 시험). 댓글만 단다."""
        r = self.open_ok(rds_instance_class="db.t4g.small")
        pr = self.gh.pulls[r["pr"]]
        title, body = pr["title"], pr["body"]
        self.assertNotIn("db.t4g.small", title)
        self.assertIn(r["request_id"], title)
        self.gh.set_checks(self.head_sha(r["pr"]), dict(ALL_PASS, **{"ops-check": "failure"}))
        rv = self.call(self.ct.revise_pr, pr=r["pr"], changes={"rds_instance_class": "db.t4g.micro"})
        self.assertEqual((rv["revision"], rv["comment"]), (1, "ok"))
        self.assertNotIn("PATCH", [m for m, _ in self.gh.calls])
        self.assertEqual((pr["title"], pr["body"]), (title, body))
        self.assertIn("고쳐 다시 내기 1/2", pr["comments"][0])
        self.assertIn("`\"db.t4g.micro\"`", pr["comments"][0])
        self.assertIsNone(re.search(base.IP_RE_TEXT, pr["comments"][0]))

    def test_cancelled_duplicate_run_does_not_hide_result(self):
        """같은 커밋에 run이 둘이고 id가 큰 쪽이 취소면, 취소되지 않은 run의 결론을 본다."""
        r = self.open_ok()
        sha = self.head_sha(r["pr"])
        self.gh.set_checks(sha, dict(ALL_PASS, **{"ops-check": "failure"}))
        self.gh.checks[sha].append({"id": 99999, "name": "ops-check", "status": "completed", "conclusion": "cancelled"})
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual((st["checks"], st.get("final")), ("failed", None))

    def test_cost_reject_is_a_finding(self):
        r = self.open_ok(rds_instance_class="db.t4g.small")
        self.gh.set_checks(self.head_sha(r["pr"]), dict(ALL_PASS, **{"ops-check": "failure", "비용 검사(Infracost)": "failure"}),
                           cost={"level": "reject", "delta_usd": 50.37, "reason": "월 +$50.37: $50 초과라 거절"})
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual([(f["rule"], f["field"]) for f in st["findings"]], [("G8", "(월 비용)")])
        self.assertIn("$50.37", st["findings"][0]["reason"])

    def test_merge_deadline_shows_date(self):
        self.assertRegex(self.ct.waits.deadline_kst({"since": "2026-12-04T02:34:00+00:00", "limit_min": 1440}),
                         r"^12-05 11:34$")
        self.assertEqual(self.ct.waits.deadline_kst({"since": "2026-12-04T02:34:00+00:00", "limit_min": 30}), "12:04")

    def test_value_findings_come_from_annotations(self):
        r = self.open_ok(rds_allocated_storage=30)
        f = {"rule": "V3", "field": "rds_allocated_storage", "reason": "100보다 큼", "allowed": {"maximum": 100},
             "check": "ops-check/values"}
        self.gh.set_checks(self.head_sha(r["pr"]), dict(ALL_PASS, **{"ops-check": "failure",
                                                                     "값 검사(스키마·늘리기만·terraform)": "failure"}), findings=[f])
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["findings"], [f])

    # ---- 3회째 거절은 최종 실패 ----
    def test_third_rejection_settles_failed(self):
        r = self.open_ok(rds_allocated_storage=30)
        pr = r["pr"]
        fail = dict(ALL_PASS, **{"ops-check": "failure"})
        for n, value in enumerate((40, 50), start=1):
            self.gh.set_checks(self.head_sha(pr), fail)
            self.assertEqual(self.call(self.ct.pr_status, pr=pr)["checks"], "failed")
            self.assertEqual(self.call(self.ct.revise_pr, pr=pr, changes={"rds_allocated_storage": value})["revision"], n)
        self.gh.set_checks(self.head_sha(pr), fail)
        st = self.call(self.ct.pr_status, pr=pr)
        self.assertEqual((st["final"], st["revisions_left"]), ("failed", 0))
        self.assertIn("검사 거절 3회", st["summary"])
        self.assertEqual(self.call(self.ct.revise_pr, pr=pr, changes={"rds_allocated_storage": 60})["error"], "settled")

    def test_resubmitting_same_value_does_not_count(self):
        r = self.open_ok(rds_instance_class="db.t4g.small")
        self.gh.set_checks(self.head_sha(r["pr"]), dict(ALL_PASS, **{"ops-check": "failure"}))
        same = self.call(self.ct.revise_pr, pr=r["pr"], changes={"rds_instance_class": "db.t4g.small"})
        self.assertEqual(same["error"], "same_as_pr")
        self.assertEqual(self.ledger.load(r["request_id"])["change"]["revisions"], 0)

    def test_cancelled_check_settles_failed(self):
        r = self.open_ok()
        self.gh.set_checks(self.head_sha(r["pr"]), dict(ALL_PASS, **{"ops-check": "cancelled"}))
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "failed")
        self.assertIn("취소", st["summary"])

    def test_other_thread_cannot_touch_pr(self):
        r = self.open_ok()
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": "1764640999.000999",
                                           "message": "1764640999.000999", "platform": "slack"})
        self.assertEqual(self.call(self.ct.pr_status, pr=r["pr"])["error"], "not_this_request")

    def test_non_requester_cannot_open(self):
        self.actor = "UNOBODY99"
        self.assertEqual(self.call(self.ct.open_value_pr, file=TF, changes={"rds_allocated_storage": 25})["error"],
                         "unknown_requester")
        self.assertEqual(self.gh.pulls, {})

    # ---- 되돌리기 ----
    def _merged_bot_pr(self, changes):
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": "1764641111.000111",
                                           "message": "1764641111.000111", "platform": "slack"})
        r = self.open_ok(**changes)
        self.gh.merge(r["pr"])
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD,
                                           "message": base.THREAD, "platform": "slack"})
        return r["pr"]

    def test_revert_restores_previous_value(self):
        src = self._merged_bot_pr({"rds_instance_class": "db.t3.small"})
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertTrue(r["ok"], r)
        pr = self.gh.pulls[r["pr"]]
        self.assertIn(f"되돌리기 대상: #{src}", pr["body"])
        self.assertEqual(json.loads(self.gh._files(pr["head"]["ref"])[TF])["rds_instance_class"], "db.t3.micro")
        self.assertEqual(self.ledger.load(r["request_id"])["change"]["revert_of"], src)

    def test_revert_of_storage_grow_is_rejected(self):
        src = self._merged_bot_pr({"rds_allocated_storage": 30})
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertEqual(r["error"], "rejected")
        self.assertIn("되돌릴 수 없는 값", r["findings"][0]["reason"])
        self.assertEqual(len(self.gh.pulls), 1)
        d = self.ledger.load(self.ledger.request_id(base.CHAN, base.THREAD))
        self.assertEqual((d["kind"], d["state"], d["settled"]["outcome"]), ("revert-pr", "settled", "rejected"))
        self.assertIn("되돌릴 수 없는 값", d["settled"]["summary"])

    def test_revert_of_human_pr_is_rejected(self):
        src = self._merged_bot_pr({"rds_instance_class": "db.t3.small"})
        self.gh.pulls[src]["user"]["login"] = "joungGo"
        self.assertEqual(self.call(self.ct.open_revert_pr, source_pr=src)["error"], "rejected")

    # ---- 취소하면 열린 PR을 닫는다 ----
    def test_cancel_closes_open_pr(self):
        r = self.open_ok()
        c = self.call(self.tools.cancel_request)
        self.assertEqual(c["status"], "cancelled")
        self.assertIn(f"PR #{r['pr']} 닫음(병합 안 됨)", c["changes"])
        self.assertEqual(self.gh.pulls[r["pr"]]["state"], "closed")


class PromotionTest(GhBase):
    """승격 PR(2단계-8-3 G2): Argo CD가 dev에서 검증한 커밋만 그대로 main으로 올린다."""
    SHA = "221fa01" + "b" * 33

    def setUp(self):
        super().setUp()
        self.gh.branches["dev"] = self.gh.branches["main"]
        self.gh.commit_branch("dev", {"url-shortener/app/main.py": "print(1)\n"}, msg="feat: @someone 짧은 주소 | 개선", sha=self.SHA)
        self.argo = {"spec": {"source": {"targetRevision": "dev"}},
                     "status": {"sync": {"status": "Synced", "revision": self.SHA}, "health": {"status": "Healthy"},
                                "operationState": {"phase": "Succeeded", "finishedAt": "2026-12-06T07:36:00Z"}}}
        self.paths = []

        def fetch(path):
            self.paths.append(path)
            return 200, json.dumps(self.argo).encode()
        self.ct.readtools.set_fetch(fetch)

    def tearDown(self):
        self.ct.readtools.set_fetch(None)
        super().tearDown()

    def promote(self, **kw):
        return self.call(self.ct.open_promotion_pr, **kw)

    def test_opens_pr_at_dev_commit(self):
        r = self.promote()
        self.assertTrue(r["ok"], r)
        pr = self.gh.pulls[r["pr"]]
        rid = r["request_id"]
        self.assertEqual(pr["head"]["ref"], f"promote/{rid}-221fa01")
        self.assertEqual(self.gh.branches[pr["head"]["ref"]], self.SHA)     # 새 커밋 없이 dev 커밋 그대로
        self.assertEqual(pr["base"]["ref"], "main")
        self.assertIn("Synced · Healthy", pr["body"])
        self.assertIn("dev-221fa01", pr["body"])
        self.assertIn("＠someone", pr["body"])                               # 커밋 제목의 멘션을 막음
        self.assertNotIn("@someone", pr["body"])
        self.assertEqual(self.paths, [self.ct.ARGO_APP])                    # 읽기 계정으로 앱 하나만 읽음
        d = self.ledger.load(rid)
        self.assertEqual((d["kind"], d["change"]["promote"], d["change"]["sha"]), ("promote-pr", True, self.SHA))

    def assert_merge_guide(self, text):
        """main 병합은 승인·검사가 끝나도 직접 push 차단(ops-lock)에 걸려 막혀 보인다(12-25 PR 148: 사용자가 ops-main을 끔)."""
        for word in ("소유자 승인", "필수 검사", "`ops-lock`", "우회", "Create a merge commit", "`ops-main` 룰셋은 끄지 않는다"):
            self.assertIn(word, text)
        self.assertLess(text.index("소유자 승인"), text.index("우회"))        # 승인·검사가 먼저, 우회는 그다음

    def test_pr_body_says_how_to_merge(self):
        r = self.promote()
        lines = [x for x in self.gh.pulls[r["pr"]]["body"].splitlines() if x.startswith("- 병합 방법: ")]
        self.assertEqual(len(lines), 1)
        self.assert_merge_guide(lines[0])

    def test_passed_checks_tell_owner_how_to_merge(self):
        r = self.promote()
        self.assertNotIn("merge_how", r)                                    # 검사 전에는 병합하라고 하지 않는다
        self.gh.set_checks(self.SHA, {"ops-scope": "success", "ops-check": "failure", "C03 Main PR Gate": "success"})
        self.assertNotIn("merge_how", self.call(self.ct.pr_status, pr=r["pr"]))
        self.gh.set_checks(self.SHA, {"ops-scope": "success", "ops-check": "success", "C03 Main PR Gate": "success"})
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["checks"], "passed", st)
        self.assert_merge_guide(st["merge_how"])
        self.assertIn("merge_how", st["note"])
        self.assertTrue(st["deadline_kst"])

    def approval(self, *rows):
        """rows: (state, 이유[, 쓴 계정]) 최신이 먼저."""
        self.gh.statuses[self.SHA] = [{"context": "ops-approval", "state": r[0], "description": r[1],
                                       "creator": {"login": r[2] if len(r) > 2 else "url-shortener-ops-approval[bot]"}} for r in rows]

    def test_approval_failure_is_not_ready_to_merge(self):
        """승인 검사가 실패했는데 "검사 통과, 병합 대기"로 알렸다(12-30 PR 156)."""
        r = self.promote()
        self.gh.set_checks(self.SHA, ALL_PASS)
        self.approval(("failure", "판정 불가: 이유\n둘째 줄"), ("pending", "기다림"))
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual((st["checks"], st["approval"], st["approval_reason"]), ("passed", "failure", "판정 불가: 이유 둘째 줄"), st)
        self.assertNotIn("merge_how", st)
        self.assertIn("`ops-main` 룰셋을 끄지 말라", st["note"])
        d = self.ledger.load(r["request_id"])
        self.assertEqual((d["asking"]["what"], d["state"] != "settled"), ("merge", True))   # 다른 승인으로 풀릴 수 있어 닫지 않는다
        self.assertIn("승인 검사 실패(판정 불가: 이유", d["steps"][-1]["outcome"])
        self.approval(("success", "담당자 승인"), ("failure", "옛 판정"))
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["approval"], "success")
        self.assert_merge_guide(st["merge_how"])

    def test_approval_not_failed_keeps_waiting(self):
        r = self.promote()
        self.gh.set_checks(self.SHA, ALL_PASS)
        for rows, want in (([("pending", "기다림")], "pending"), ([], "missing"), ([("failure", "흉내", "someone")], "missing")):
            self.approval(*rows)
            st = self.call(self.ct.pr_status, pr=r["pr"])
            self.assertEqual(st["approval"], want, st)
            self.assert_merge_guide(st["merge_how"])
        self.gh.statuses[self.SHA] = None          # 읽지 못해도 조회는 되고, 모른다고 남긴다
        self.assertEqual(self.call(self.ct.pr_status, pr=r["pr"])["approval"], "unknown")

    def test_soul_uses_merge_how_from_tool(self):
        soul = (Path(__file__).resolve().parent.parent / "hermes/SOUL.md").read_text(encoding="utf-8")
        part = soul.split("## 승격 요청", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`merge_how`", part)

    def test_loki_volume_is_not_promoted(self):
        """승격에 실린 증설은 커졌는지 확인하지 않는다(6단계-3h). 증설 PR은 알람의 자동 사슬만 연다."""
        self.gh.commit_main(self.ct.LOKI_FILE, "{}")
        cat = self.ct.load_catalog
        self.ct.load_catalog = lambda: {**cat(), "scope": {"forbidden": [], "allowed": {"main": ["**"], "dev": ["**"]}}}
        self.addCleanup(setattr, self.ct, "load_catalog", cat)
        api = self.ct.ghapp.api

        def with_loki(method, path, body=None):
            st, out = api(method, path, body)
            if "/compare/main..." in path and st == 200:
                out = dict(out, status="ahead", ahead_by=1, files=[{"filename": self.ct.LOKI_FILE, "status": "modified"}])
            return st, out
        self.ct.ghapp.api = with_loki
        r = self.promote()
        self.assertEqual((r["error"], r["findings"][-1]["field"]), ("rejected", self.ct.LOKI_FILE), r)

    def test_rejects_unverified_or_other_commit(self):
        cases = [({"health": {"status": "Degraded"}}, {}, "G2"),
                 ({"sync": {"status": "OutOfSync", "revision": self.SHA}}, {}, "G2"),
                 ({}, {"sha": "1234567"}, "G2")]
        for st, kw, rule in cases:
            with self.subTest(st=st, kw=kw):
                self.argo["status"].update(st)
                r = self.promote(**kw)
                self.assertEqual(r["error"], "rejected", r)
                self.assertEqual(r["findings"][0]["rule"], rule)
                self.argo["status"].update({"sync": {"status": "Synced", "revision": self.SHA}, "health": {"status": "Healthy"}})
        self.argo["spec"]["source"]["targetRevision"] = "main"
        self.assertEqual(self.promote()["findings"][0]["rule"], "G2")
        self.assertEqual(self.gh.pulls, {})

    def test_rejects_commit_not_on_dev(self):
        other = "c0ffee1" + "d" * 33
        self.gh.branches["feature"] = self.gh.branches["main"]
        self.gh.commit_branch("feature", {"url-shortener/app/x.py": "x\n"}, sha=other)
        self.argo["status"]["sync"]["revision"] = other
        r = self.promote()
        self.assertEqual((r["error"], r["findings"][0]["rule"]), ("rejected", "S6"))

    def test_rejects_forbidden_paths_and_nothing_to_promote(self):
        bad = "badc0de" + "e" * 33
        self.gh.commit_branch("dev", {".github/workflows/x.yml": "on: push\n", "docs/a.md": "a\n"}, sha=bad)
        self.argo["status"]["sync"]["revision"] = bad
        r = self.promote()
        self.assertEqual({f["rule"] for f in r["findings"]}, {"S4", "S3"})
        self.assertEqual(self.gh.pulls, {})
        self.assertIn("사람 PR", r["next_step"], "할 일은 고정 문구(12-10: 모델이 '승격 대상에서 제외'를 안내)")
        settled = self.ledger.load(self.rid())["settled"]
        self.assertEqual(settled["outcome"], "rejected")
        self.assertIn("사람 PR", settled["summary"])

    def test_nothing_to_promote_when_main_has_dev_commit(self):
        bad = "badc0de" + "e" * 33
        self.gh.commit_branch("dev", {".github/workflows/x.yml": "on: push\n", "docs/a.md": "a\n"}, sha=bad)
        self.argo["status"]["sync"]["revision"] = bad
        self.gh.branches["main"] = bad
        self.assertEqual(self.promote()["error"], "no_change")

    def test_status_merge_and_no_revise(self):
        r = self.promote()
        self.gh.set_checks(self.SHA, ALL_PASS)
        self.assertEqual(self.call(self.ct.revise_pr, pr=r["pr"], changes={"rds_allocated_storage": 30})["error"], "not_value_pr")
        self.gh.merge(r["pr"])
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "success")
        self.assertIn("dev 커밋 221fa01이 main에 들어갔습니다", st["summary"])

    def test_main_ahead_opens_dev_sync_pr_first(self):
        """dev 배포 커밋에 main이 없으면(diverged) 승격 PR 대신 main 커밋 그대로 dev 맞추기 PR을 연다(S7)."""
        self.gh.commit_main(TF, json.dumps({"rds_instance_class": "db.t3.small", "rds_allocated_storage": 20}))
        main_sha = self.gh.branches["main"]
        r = self.promote()
        self.assertEqual(r["status"], "sync_opened", r)
        pr = self.gh.pulls[r["pr"]]
        self.assertEqual((pr["head"]["ref"], pr["base"]["ref"]), (f"sync/{r['request_id']}-{main_sha[:7]}", "dev"))
        self.assertEqual(self.gh.branches[pr["head"]["ref"]], main_sha)
        self.assertIn("Create a merge commit", pr["body"])
        # squash로 병합하면 dev에 main 커밋이 없어 실패로 닫는다
        self.gh.merge(r["pr"], squash=True)
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "failed")
        self.assertIn("squash", st["summary"])

    def test_sync_merge_commit_settles_success(self):
        self.gh.commit_main(TF, json.dumps({"rds_instance_class": "db.t3.small", "rds_allocated_storage": 20}))
        r = self.promote()
        self.gh.merge(r["pr"])
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "success")
        self.assertIn("dev가 main", st["summary"])
        d = self.ledger.load(r["request_id"])
        self.assertEqual((d["change"]["sync"], d["state"]), (True, "settled"))

    def test_behind_promotion_pr_is_closed(self):
        r = self.promote()
        self.gh.pulls[r["pr"]]["mergeable_state"] = "behind"
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "rejected")
        self.assertEqual(self.gh.pulls[r["pr"]]["state"], "closed")
        self.assertIn("main이 앞서 나가", self.gh.pulls[r["pr"]]["comments"][0])

    def test_same_rules_as_platform_scope(self):
        """에이전트의 승격 경로 판정이 플랫폼 ops-scope S6와 같은지(플랫폼 origin/main 기준, platform_checks_dir)."""
        plat = platform_checks_dir(self)
        if "PROMOTE_RE" not in (plat / "scope.py").read_text(encoding="utf-8"):
            self.skipTest("플랫폼 scope.py에 S6(PROMOTE_RE) 없음")
        sys.path.insert(0, str(plat))
        try:
            import importlib
            for m in ("catalog", "scope"):
                sys.modules.pop(m, None)
            pc, ps = importlib.import_module("catalog"), importlib.import_module("scope")
            cat = pc.load()
        finally:
            # scope.py가 자기 폴더(실제 경로)를 sys.path에 더하므로 임시 폴더 경로를 모두 뺀다
            sys.path[:] = [q for q in sys.path if Path(q).resolve() != plat.resolve()]
        head = {"ref": "promote/op-0123abcd-221fa01", "sha": self.SHA, "repo": {"full_name": "r"}}
        prq = {"user": {"login": cat["scope"]["app_logins"][0]}, "base": {"ref": "main", "repo": {"full_name": "r"}}, "head": head}
        for fs in (["url-shortener/app/main.py"], [".github/workflows/a.yml"], ["docs/x.md"], ["ops/checks/scope.py"],
                   ["terraform/modules/rds/main.tf"], ["terraform/surface.auto.tfvars.json"]):
            for status in ("modified", "removed"):
                files = [{"filename": f, "status": status} for f in fs]
                want = sorted((f["rule"], f["field"]) for f in ps.judge(cat, prq, files, on_dev=True)[1])
                got = sorted((f["rule"], f["field"]) for f in self.ct.promote_findings(cat, files))
                self.assertEqual(got, want, (fs, status))


A_ADMIN = base.A


ALERTS = "url-shortener/url-shortener-chart/ops-alerts.json"


class AlertValueTest(GhBase):
    """알람 기준값(2단계-8-4 P4): 소유자 승인 값 PR → 병합되면 main→dev 맞추기 PR → 병합되면 success."""

    def setUp(self):
        super().setUp()
        self.gh.commit_main(ALERTS, json.dumps({"high_error_rate_ratio": 0.05, "high_error_rate_for": "2m"}, indent=2) + "\n")
        self.gh.branches["dev"] = self.gh.branches["main"]

    def open_alert(self, **changes):
        r = self.call(self.ct.open_value_pr, file=ALERTS, changes=changes or {"high_error_rate_ratio": 0.03})
        self.assertTrue(r["ok"], r)
        return r

    def test_opens_owner_pr_with_sync_apply_text(self):
        r = self.open_alert()
        pr = self.gh.pulls[r["pr"]]
        self.assertEqual(pr["base"]["ref"], "main")
        self.assertIn("`0.05` | `0.03`", pr["body"])
        self.assertIn("소유자 승인 필요", pr["body"])
        self.assertIn("main→dev 맞추기 PR", pr["body"])
        self.assertEqual(json.loads(self.gh._files(pr["head"]["ref"])[ALERTS])["high_error_rate_ratio"], 0.03)

    def test_out_of_range_and_unknown_keys_open_no_pr(self):
        for changes, reason in (({"high_error_rate_ratio": 0.5}, "보다 큼"), ({"high_error_rate_for": "30s"}, "허용 목록"),
                                ({"enabled": False}, "카탈로그에 없는 키"), ({"high_error_rate_ratio": "0.03"}, "형식")):
            with self.subTest(changes=changes):
                n = len(self.gh.pulls)
                r = self.call(self.ct.open_value_pr, file=ALERTS, changes=changes)
                self.assertFalse(r.get("pr"), r)
                self.assertTrue(any(reason in f["reason"] for f in r["findings"]), r)
                self.assertEqual(len(self.gh.pulls), n)

    def test_merge_opens_dev_sync_then_success(self):
        r = self.open_alert()
        self.gh.set_checks(self.head_sha(r["pr"]), ALL_PASS)
        self.gh.merge(r["pr"])
        main_sha = self.gh.branches["main"]
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["status"], "sync_opened", st)
        sync = self.gh.pulls[st["pr"]]
        self.assertEqual((sync["head"]["ref"], sync["base"]["ref"]), (f"sync/{r['request_id']}-{main_sha[:7]}", "dev"))
        self.assertEqual(self.gh.branches[sync["head"]["ref"]], main_sha)
        self.assertIn(f"알람 기준값 PR #{r['pr']}", sync["body"])
        d = self.ledger.load(r["request_id"])
        self.assertEqual((d["state"], d["change"]["value_pr"], d["change"]["pr"]), ("running", r["pr"], st["pr"]))
        # 값 PR 번호로 물어도 지금 단계(맞추기 PR)를 읽는다
        self.assertEqual(self.call(self.ct.pr_status, pr=r["pr"])["pr"], st["pr"])
        self.assertEqual(self.call(self.ct.revise_pr, pr=st["pr"], changes={"high_error_rate_ratio": 0.04})["error"], "not_value_pr")
        self.gh.merge(st["pr"])
        fin = self.call(self.ct.pr_status, pr=st["pr"])
        self.assertEqual(fin["final"], "success", fin)
        self.assertIn("알람 기준 변경이 dev에 들어갔습니다", fin["summary"])
        self.assertEqual(self.ledger.load(r["request_id"])["state"], "settled")

    def test_squash_sync_fails(self):
        r = self.open_alert()
        self.gh.merge(r["pr"])
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.gh.merge(st["pr"], squash=True)
        fin = self.call(self.ct.pr_status, pr=st["pr"])
        self.assertEqual(fin["final"], "failed")
        self.assertIn("squash", fin["summary"])

    def test_dev_already_has_main_succeeds_without_sync_pr(self):
        r = self.open_alert(high_error_rate_for="5m")
        self.gh.merge(r["pr"])
        self.gh.branches["dev"] = self.gh.branches["main"]
        fin = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(fin["final"], "success", fin)
        self.assertIn("dev도 이미 main을 포함", fin["summary"])
        self.assertFalse(any(x["base"]["ref"] == "dev" for x in self.gh.pulls.values()))

    def test_terraform_value_merge_does_not_open_sync(self):
        r = self.open_ok()
        self.gh.merge(r["pr"])
        st = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(st["final"], "success")
        self.assertFalse(any(p["base"]["ref"] == "dev" for p in self.gh.pulls.values()))


DNS = "terraform/dns/surface.auto.tfvars.json"
EXEC_BOT = "github-actions[bot]"


class DnsToolTest(GhBase):
    """DNS 레코드 PR(4단계-4): 열기 → 병합 → apply 승인 대기 → ops-exec 결과 표시로 마무리."""

    def setUp(self):
        super().setUp()
        self.gh.commits["c0"]["files"][DNS] = json.dumps(
            {"dns_records": {"old": {"type": "TXT", "value": "x", "ttl": 300}}}, indent=2) + "\n"
        self.ex = sys.modules["ops_fake_under_test.exectools"]
        self.issue_comments = []
        self._saved_ex = (self.ex._find_issue, self.ex._comments)
        self.ex._find_issue = lambda rid: {"number": 5}
        self.ex._comments = lambda n: list(self.issue_comments)
        sw = mock.patch.dict(os.environ, {self.ct.FOLLOWUP_SWITCH: "on"})
        sw.start()
        self.addCleanup(sw.stop)

    def tearDown(self):
        self.ex._find_issue, self.ex._comments = self._saved_ex
        super().tearDown()

    def open_dns(self, **kw):
        kw.setdefault("set", {"status": {"type": "TXT", "value": "hello", "ttl": 300}})
        return self.call(self.ct.open_dns_pr, **kw)

    def merged(self):
        r = self.open_dns()
        self.assertTrue(r["ok"], r)
        self.gh.merge(r["pr"])
        return r

    def test_opens_pr_with_set_and_delete(self):
        r = self.open_dns(delete=["old"])
        self.assertTrue(r["ok"], r)
        written = json.loads(self.gh._files(self.gh.pulls[r["pr"]]["head"]["ref"])[DNS])
        self.assertEqual(written, {"dns_records": {"status": {"type": "TXT", "value": "hello", "ttl": 300}}})

    def test_rejects_before_pr(self):
        for kw in ({"set": {"x": {"type": "NS", "value": "a.b"}}},                 # 종류
                   {"set": {"x": {"type": "A", "value": "203.0.113.9"}}},          # A는 별칭만
                   {"set": {"x": {"type": "CNAME", "value": "evil.example.com"}}},  # 접미사
                   {"set": {}, "delete": ["nope"]},                                 # 없는 이름 지우기
                   {"set": {"old": {"type": "TXT", "value": "y"}}, "delete": ["old"]},  # 같은 이름 둘 다
                   {"set": {}}):                                                    # 바꿀 것 없음
            r = self.open_dns(**kw)
            self.assertEqual(r.get("error"), "rejected", (kw, r))
        self.assertEqual(self.gh.pulls, {})

    def test_checks_passed_says_auto_merge_without_deadline(self):
        r = self.open_dns()
        self.gh.set_checks(self.head_sha(r["pr"]), ALL_PASS)
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual((s.get("checks"), s.get("merge")), ("passed", "auto"), s)
        self.assertNotIn("deadline_kst", s)

    def test_merged_waits_for_apply_result(self):
        r = self.merged()
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual(s.get("status"), "apply_pending", s)
        self.assertNotIn("final", s)
        self.assertNotIn("deadline_kst", s, "승인 기한은 카드의 만료 하나만(12-10 시험)")
        d = self.ledger.load(r["request_id"])
        self.assertEqual(d["asking"]["what"], "approval")
        self.assertFalse(d.get("settled"))

    def _result(self, outcome, login=EXEC_BOT):
        r = self.merged()
        self.issue_comments.append({"user": {"login": login},
                                    "body": f"<!-- dns-apply-result:48600000001:{outcome}:0123456789ab -->🌐 DNS apply 끝"})
        return r, self.call(self.ct.pr_status, pr=r["pr"])

    def test_applied_settles_success(self):
        r, s = self._result("applied")
        self.assertEqual(s["final"], "success", s)
        self.assertIn("status.ops.bidservice.store", s["summary"])

    def test_applied_unverified_settles_success_with_warning(self):
        r, s = self._result("applied_unverified")
        self.assertEqual(s["final"], "success", s)
        self.assertIn("확인하지 못했습니다", s["summary"])

    def test_rejected_and_expired_point_to_revert(self):
        for outcome in ("rejected", "expired"):
            with self.subTest(outcome=outcome):
                self.setUp()
                r, s = self._result(outcome)
                self.assertEqual(s["final"], "rejected", s)
                self.assertIn(f"PR #{r['pr']} 되돌려줘", s["summary"])
                self.tearDown()

    def test_failed_gives_next_steps(self):
        # 4단계 drift 시험: apply 실패 뒤 답이 "로그 끝"뿐이었다(6단계-0b). main 값과 실제 레코드 차이·되돌리기 안내.
        r, s = self._result("failed")
        self.assertEqual(s["final"], "failed", s)
        for want in ("다음 할 일", "apply run 48600000001", f"PR #{r['pr']} 되돌려줘", "status.ops.bidservice.store"):
            self.assertIn(want, s["summary"])

    def test_result_from_other_author_is_ignored(self):
        r, s = self._result("applied", login="someone")
        self.assertEqual(s.get("status"), "apply_pending", s)

    # ---- 후속 작업(C1·C2, 6단계-1) ----
    def test_followup_writes_request_file_digest_and_exec_request(self):
        r = self.open_dns(then={"playbook": "noop"})
        self.assertTrue(r["ok"], r)
        pr = self.gh.pulls[r["pr"]]
        files = self.gh._files(pr["head"]["ref"])
        path = f"ops/requests/{r['request_id']}.json"
        spec = json.loads(files[path])
        self.assertEqual(spec, {"version": 1, "request_id": r["request_id"], "after": "dns-apply", "playbook": "noop",
                                "args": {}, "until_hours": 24})
        dg = self.ct.followup_digest(spec)
        self.assertEqual(r["followup"], {"playbook": "noop", "digest": dg})
        self.assertIn("### 후속 작업(C1·C2)", pr["body"])
        self.assertIn(f"`{dg}`", pr["body"])                        # 요구 1: PR 본문에 확인 코드
        self.assertTrue(pr["body"].rstrip().endswith("병합은 사람이 한다."), pr["body"][-80:])
        d = self.ledger.load(r["request_id"])
        self.assertEqual(d["exec_request"], {"playbook": "noop", "args": {}, "origin": "followup",
                                             "followup_digest": dg, "pr": r["pr"]})
        self.assertEqual(d["change"]["followup"]["digest"], dg)

    def test_then_off_until_switch_on(self):
        # 검토 7: 플랫폼(요청서 검사·followup.yml)이 반영되기 전에는 then을 받지 않는다
        with mock.patch.dict(os.environ, {self.ct.FOLLOWUP_SWITCH: ""}):
            r = self.open_dns(then={"playbook": "noop"})
        self.assertEqual(r.get("error"), "rejected", r)
        self.assertIn("다시 부르지 않는다", r["message"] if "message" in r else json.dumps(r, ensure_ascii=False))
        self.assertEqual(self.gh.pulls, {})

    def test_digest_golden_value_shared_with_ops_exec(self):
        # ops-exec tests/test_followup.py와 같은 고정 값(두 저장소가 같은 계산인지)
        golden = {"version": 1, "request_id": "op-0123abcd", "after": "dns-apply", "playbook": "noop", "args": {}, "until_hours": 24}
        self.assertEqual(self.ct.followup_digest(golden), "099436f12d6f")

    def test_digest_ignores_key_order_and_spacing(self):
        a = {"version": 1, "request_id": "op-1", "after": "dns-apply", "playbook": "noop", "args": {}, "until_hours": 24}
        b = json.loads(json.dumps(dict(reversed(list(a.items()))), indent=4))
        self.assertEqual(self.ct.followup_digest(a), self.ct.followup_digest(b))
        self.assertNotEqual(self.ct.followup_digest(a), self.ct.followup_digest(dict(a, playbook="rolling-restart")))

    def test_invented_followup_rejected_before_pr(self):
        # 요구 6: 모델이 후속 작업을 지어내면(목록 밖 playbook, 정해진 인자와 다른 값, 모르는 키, 자유 문장) PR 0건
        for then in ({"playbook": "restart-all-db"}, {"playbook": "rolling-restart"},      # 후속 허용 목록 밖
                     {"playbook": "noop", "args": {"target": "db"}},                       # 정해진 인자와 다름
                     {"playbook": "noop", "command": "kubectl delete ns"},                 # 모르는 키
                     "DNS 바꾼 뒤 api 재시작해줘", {"args": {}}):                           # 형식 아님
            with self.subTest(then=then):
                r = self.open_dns(then=then)
                self.assertEqual(r.get("error"), "rejected", r)
                self.assertEqual({f["rule"] for f in r["findings"]}, {"F1"}, r)
                self.assertIn("다시 부르지 않는다", json.dumps(r, ensure_ascii=False))   # 검토 5: noop으로 바꿔치기 유도 금지
        self.assertEqual(self.gh.pulls, {})

    def test_followup_needs_requester_role(self):
        # noop 후속은 admin만. 요청자가 B(requester만)이면 F2
        self.context.set_provider(lambda: {"actor": base.B, "chat": base.CHAN, "thread": "1764642222.000222",
                                           "message": "1764642222.000222", "platform": "slack"})
        r = self.open_dns(then={"playbook": "noop"})
        self.assertEqual(r.get("error"), "rejected", r)
        self.assertEqual([f["rule"] for f in r["findings"]], ["F2"], r)
        self.assertEqual(self.gh.pulls, {})

    def _followup_result(self, outcome):
        r = self.open_dns(then={"playbook": "noop"})
        self.gh.merge(r["pr"])
        self.issue_comments.append({"user": {"login": EXEC_BOT},
                                    "body": f"<!-- dns-apply-result:48600000001:{outcome}:0123456789ab -->🌐 DNS apply 끝"})
        return r, self.call(self.ct.pr_status, pr=r["pr"])

    def test_followup_waits_after_applied_then_settles_with_run_result(self):
        r, s = self._followup_result("applied")
        self.assertEqual(s.get("status"), "followup_pending", s)
        self.assertNotIn("final", s)
        d = self.ledger.load(r["request_id"])
        self.assertFalse(d.get("settled"))
        self.assertEqual((d["exec"]["followup"], d["exec"]["run"]), (True, None))
        # ops-exec가 아직 ops-run을 부르지 않음 → 대기
        st = json.loads(self.ex.status(r["request_id"], "g"))
        self.assertEqual((st["status"], st.get("followup")), ("pending", True), st)
        # ops-run 접수·성공 → 결과물 한 건에 DNS 결과와 후속 결과
        self.issue_comments += [{"user": {"login": EXEC_BOT}, "body": "<!-- ops-run-accept:777 -->⏳ 정해진 실행 접수 · run 777"},
                                {"user": {"login": EXEC_BOT}, "body": "✅ 실행 끝: 성공 · run 777"}]
        st = json.loads(self.ex.status(r["request_id"], "g"))
        self.assertEqual((st["status"], st["run"]), ("success", "777"), st)
        d = self.ledger.load(r["request_id"])
        self.assertTrue(d["settled"]["summary"].startswith("✅ DNS 레코드 반영"), d["settled"])
        self.assertIn("→ 후속 작업: ✅ 실행 경로 시험(noop) 완료 — run 777", d["settled"]["summary"])

    def test_followup_zero_when_apply_not_reflected(self):
        for outcome in ("rejected", "expired", "failed", "applied_unverified", "noop"):   # noop: 승인 카드가 없었다(검토 2)
            with self.subTest(outcome=outcome):
                self.setUp()
                r, s = self._followup_result(outcome)
                self.assertIn("final", s)
                self.assertIn("후속 작업 `noop` 0회", s["summary"])
                self.tearDown()

    def test_direct_exec_refused_on_followup_thread(self):
        r = self.open_dns(then={"playbook": "noop"})
        ctx = {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD, "message": base.THREAD, "platform": "slack"}
        out = json.loads(self.ex.request(r["request_id"], ctx, "noop", "g", self.tools._open))
        self.assertEqual(out.get("error"), "followup_only", out)

    def test_followup_run_found_from_refusal_too(self):
        self.assertEqual(self.ex.followup_run([
            {"user": {"login": EXEC_BOT}, "body": "🚫 정해진 실행 거절: 요청 파일 확인 코드가 다름. 조치 0회 · run 902 · 12-17"},
            {"user": {"login": "someone"}, "body": "<!-- ops-run-accept:1 -->"}]), "902")   # 사람 글이 뒤에 있어도

    def test_followup_zero_or_expired_marker_settles(self):
        for body, outcome, word in (
                (f"<!-- ops-follow:{'a' * 40}:zero -->⛔ 후속 작업 0회: DNS apply가 반영되지 않음(apply skipped) · 병합 커밋 aaaaaaa · 12-17",
                 "partial", "DNS apply가 반영되지 않음"),
                (f"<!-- ops-follow-expired:{'a' * 40} -->⌛ 후속 작업 만료: 병합 뒤 24시간 안에 DNS 반영을 확인하지 못함. 후속 작업 0회 · op-1 · 12-17",
                 "expired", "후속 작업 만료")):
            with self.subTest(outcome=outcome):
                self.setUp()
                r, _ = self._followup_result("applied")
                self.issue_comments.append({"user": {"login": "someone"}, "body": body.replace("⛔", "x")})  # 사람 글은 무시
                self.assertEqual(json.loads(self.ex.status(r["request_id"], "g"))["status"], "pending")
                self.issue_comments.append({"user": {"login": EXEC_BOT}, "body": body})
                st = json.loads(self.ex.status(r["request_id"], "g"))
                self.assertEqual(st["status"], "not_started", st)
                d = self.ledger.load(r["request_id"])
                self.assertEqual(d["settled"]["outcome"], outcome)
                self.assertIn("후속 작업 `noop` 0회", d["settled"]["summary"])
                self.assertIn(word, d["settled"]["summary"])
                self.tearDown()

    def test_pr_status_again_reads_followup_result(self):
        # 검토 4: 실행 결과 알림에 모델이 pr_status를 다시 불러도 후속 결과로 마감된다
        r, _ = self._followup_result("applied")
        self.issue_comments += [{"user": {"login": EXEC_BOT}, "body": "<!-- ops-run-accept:777 -->⏳ 접수 · run 777"},
                                {"user": {"login": EXEC_BOT}, "body": "✅ 실행 끝: 성공 · run 777"}]
        s = self.call(self.ct.pr_status, pr=r["pr"])
        self.assertEqual((s.get("status"), s.get("final")), ("success", True), s)
        self.assertTrue(self.ledger.load(r["request_id"])["settled"])

    def test_exec_status_before_dns_points_to_pr_status(self):
        r = self.open_dns(then={"playbook": "noop"})
        st = json.loads(self.ex.status(r["request_id"], "g"))
        self.assertEqual((st["status"], st["pr"]), ("dns_pending", r["pr"]), st)

    def test_followup_wait_has_own_label_and_text(self):
        r, _ = self._followup_result("applied")
        d = self.ledger.load(r["request_id"])
        self.assertEqual(d["asking"]["what"], "followup")
        text = self.waits.expired_summary(d["asking"])
        self.assertIn("DNS 변경은 반영됐고", text)
        self.assertNotIn("변경 0건", text)

    def test_direct_exec_refused_while_dns_pr_in_progress(self):
        # 검토 1: then 없이 연 DNS PR 스레드에서 서버 작업을 바로 실행하지 않는다
        r = self.open_dns()
        ctx = {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD, "message": base.THREAD, "platform": "slack"}
        out = json.loads(self.ex.request(r["request_id"], ctx, "noop", "g", self.tools._open))
        self.assertEqual(out.get("error"), "change_in_progress", out)

    def test_rebuild_keeps_followup_request_file(self):
        # 검토 2: 충돌로 브랜치를 다시 만들어도 요청 파일이 남는다
        r = self.open_dns(then={"playbook": "noop"})
        path = f"ops/requests/{r['request_id']}.json"
        before = self.gh._files(self.gh.pulls[r["pr"]]["head"]["ref"])[path]
        self.gh.commit_main("README.md", "main이 앞서 나감\n")
        out = self.ct.rebuild_branch(r["request_id"], self.ledger.load(r["request_id"])["change"])
        self.assertTrue(out.get("rebuilt"), out)
        head = self.head_sha(r["pr"])
        self.assertEqual(self.gh.commits[head]["parents"], [self.gh.branches["main"]])
        after = self.gh._files(head)
        self.assertEqual(after[path], before)
        self.assertEqual(after["README.md"], "main이 앞서 나감\n")

    def _other_thread(self, ts):
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": ts,
                                           "message": ts, "platform": "slack"})

    def test_second_dns_request_waits_for_first(self):
        first = self.merged()
        self._other_thread("1764642222.000222")
        r = self.open_dns(set={"docs": {"type": "TXT", "value": "b", "ttl": 300}})
        self.assertFalse(r.get("ok"), r)
        self.assertIn(first["request_id"], json.dumps(r, ensure_ascii=False))
        self.assertEqual(len(self.gh.pulls), 1, "두 번째 PR을 열지 않음")

    def test_fresh_reservation_blocks_until_pr_or_expiry(self):
        """12-11 겹침 시험: 앞 요청이 검사를 통과하고 PR을 열기 전(9초 차이)에도 뒤 요청을 막는다."""
        led = self.ct.ledger
        led.create("op-0000aaaa", kind="value")
        led.update("op-0000aaaa", lambda d: d.__setitem__("dns_reserved", led.iso()))
        r = self.open_dns()
        self.assertFalse(r.get("ok"), r)
        self.assertIn("op-0000aaaa", json.dumps(r, ensure_ascii=False))
        old = led.iso(led.now() - __import__("datetime").timedelta(minutes=self.ct.DNS_RESERVE_MIN + 1))
        led.update("op-0000aaaa", lambda d: d.__setitem__("dns_reserved", old))
        self.assertTrue(self.open_dns().get("ok"), "오래된 자리는 무시")

    def test_failed_open_releases_reservation(self):
        r = self.open_dns(set={}, delete=["nope"])
        self.assertFalse(r.get("ok"))
        rid = [p.stem for p in self.ct.ledger._dir().glob("op-*.json")][0]
        self.assertNotIn("dns_reserved", self.ct.ledger.load(rid))

    def test_pr_closed_without_merge_does_not_block(self):
        first = self.open_dns()
        self.gh.pulls[first["pr"]].update(state="closed")
        self._other_thread("1764645555.000555")
        self.assertTrue(self.open_dns(set={"docs": {"type": "TXT", "value": "b", "ttl": 300}}).get("ok"))

    def test_unfinished_apply_run_blocks(self):
        self.gh.apply_runs = [{"id": 1, "status": "waiting"}]
        self.assertFalse(self.open_dns().get("ok"))
        self.gh.apply_runs = [{"id": 1, "status": "completed"}]
        self._other_thread("1764643333.000333")
        self.assertTrue(self.open_dns().get("ok"))

    def test_unreadable_runs_fail_closed(self):
        self.gh.apply_runs = None
        r = self.open_dns()
        self.assertFalse(r.get("ok"), r)
        self.assertIn("읽지 못함", json.dumps(r, ensure_ascii=False))

    def test_settled_dns_request_does_not_block(self):
        first = self.merged()
        self.issue_comments.append({"user": {"login": EXEC_BOT},
                                    "body": "<!-- dns-apply-result:48600000001:applied:0123456789ab -->🌐 끝"})
        self.assertEqual(self.call(self.ct.pr_status, pr=first["pr"])["final"], "success")
        self._other_thread("1764644444.000444")
        self.assertTrue(self.open_dns(set={"docs": {"type": "TXT", "value": "b", "ttl": 300}}).get("ok"))

    def test_revert_of_unfinished_dns_pr_waits(self):
        self._other_thread("1764641111.000111")
        src = self.merged()["pr"]
        self._other_thread(base.THREAD)
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertFalse(r.get("ok"), r)

    def test_revert_of_dns_pr_is_allowed(self):
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": "1764641111.000111",
                                           "message": "1764641111.000111", "platform": "slack"})
        src = self.merged()["pr"]
        self.issue_comments.append({"user": {"login": EXEC_BOT},  # 원래 요청이 거절로 끝난 뒤에만 되돌린다
                                    "body": "<!-- dns-apply-result:48600000001:rejected:0123456789ab -->🌐 끝"})
        self.assertEqual(self.call(self.ct.pr_status, pr=src)["final"], "rejected")
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD,
                                           "message": base.THREAD, "platform": "slack"})
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertTrue(r["ok"], r)
        written = json.loads(self.gh._files(self.gh.pulls[r["pr"]]["head"]["ref"])[DNS])
        self.assertNotIn("status", written["dns_records"])

    def test_revert_of_dns_pr_with_followup_request_file(self):
        """후속 작업이 붙은 DNS PR(값 파일 + ops/requests/<rid>.json)도 되돌린다. 요청 파일은 건드리지 않는다(12-17 실물 PR #126)."""
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": "1764641111.000111",
                                           "message": "1764641111.000111", "platform": "slack"})
        first = self.open_dns(then={"playbook": "noop"})
        self.assertTrue(first["ok"], first)
        src = first["pr"]
        self.assertEqual(len(self.gh._files(self.gh.pulls[src]["head"]["ref"])) - len(self.gh._files("main")), 1)
        self.gh.merge(src)
        self.issue_comments.append({"user": {"login": EXEC_BOT},
                                    "body": "<!-- dns-apply-result:48600000001:rejected:0123456789ab -->🌐 끝"})
        self.assertEqual(self.call(self.ct.pr_status, pr=src)["final"], "rejected")
        self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD,
                                           "message": base.THREAD, "platform": "slack"})
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertTrue(r["ok"], r)
        head = self.gh._files(self.gh.pulls[r["pr"]]["head"]["ref"])
        self.assertNotIn("status", json.loads(head[DNS])["dns_records"])
        main = self.gh._files("main")
        self.assertEqual({k for k in head if head[k] != main.get(k)} | {k for k in main if k not in head}, {DNS})

    def test_revert_refused_after_reserve_releases_dns_slot(self):
        """되돌리기가 DNS 자리를 잡은 뒤 거절되면 장부의 자리 표시를 바로 지운다.
        (거절은 요청을 닫으므로 전에도 다음 요청을 막지는 않았다. 실제로 막히던 것은 아래 예외 시험의 경로)"""
        self._other_thread("1764641111.000111")
        src = self.merged()["pr"]
        self.issue_comments.append({"user": {"login": EXEC_BOT},
                                    "body": "<!-- dns-apply-result:48600000001:applied:0123456789ab -->🌐 끝"})
        self.assertEqual(self.call(self.ct.pr_status, pr=src)["final"], "success")
        self.gh.commit_main(DNS, json.dumps({"dns_records": {"status": {"type": "TXT", "value": "later", "ttl": 300}}}))
        self._other_thread("1764642222.000222")
        r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertEqual(r.get("error"), "rejected", r)
        self.assertIn("병합 뒤 값이 다시 바뀜", json.dumps(r, ensure_ascii=False))
        mine = [d for d in (self.ct.ledger.load(p.stem) for p in self.ct.ledger._dir().glob("op-*.json"))
                if "1764642222.000222" in (d.get("thread_ts"), d.get("thread"))]
        self.assertEqual(len(mine), 1)
        self.assertNotIn("dns_reserved", mine[0])
        self._other_thread("1764643333.000333")
        self.assertTrue(self.open_dns(set={"docs": {"type": "TXT", "value": "b", "ttl": 300}}).get("ok"), "다음 DNS 요청이 바로 열림")

    def test_revert_error_after_reserve_does_not_block_next_dns(self):
        """자리를 잡은 뒤 GitHub 읽기가 예외로 끝나면(요청은 닫히지 않음) 자리를 돌려줘 다음 DNS 요청이 바로 열린다.
        전에는 DNS_RESERVE_MIN(10분) 동안 막혔다."""
        self._other_thread("1764641111.000111")
        src = self.merged()["pr"]
        self.issue_comments.append({"user": {"login": EXEC_BOT},
                                    "body": "<!-- dns-apply-result:48600000001:applied:0123456789ab -->🌐 끝"})
        self.assertEqual(self.call(self.ct.pr_status, pr=src)["final"], "success")
        self._other_thread("1764642222.000222")
        with mock.patch.object(self.ct, "_parse", side_effect=RuntimeError("읽기 실패")):
            r = self.call(self.ct.open_revert_pr, source_pr=src)
        self.assertEqual(r.get("error"), "unavailable", r)
        self._other_thread("1764643333.000333")
        self.assertTrue(self.open_dns(set={"docs": {"type": "TXT", "value": "b", "ttl": 300}}).get("ok"), "다음 DNS 요청이 바로 열림")

    def test_revert_refuses_request_file_with_non_dns_value_or_two_requests(self):
        """요청 파일과 함께 있어도 되는 값 파일은 DNS 하나뿐이고, 요청 파일은 하나까지."""
        src = 777
        for i, files in enumerate(([DNS, "ops/requests/op-0123abcd.json", "ops/requests/op-0123abce.json"],
                                   [TF, "ops/requests/op-0123abcd.json"],
                                   ["ops/requests/op-0123abcd.json"],
                                   [DNS, "ops/requests/op-0123abcd.json", "README.md"],
                                   [DNS, "ops/requests/x/op-0123abcd.json"],
                                   [DNS, "ops/requests/op-0123ABCD.json"],
                                   [DNS, "ops/requests/op-0123abce.json"])):   # 요청 번호가 원래 PR 브랜치(ops/op-0123abcd-)와 다름
            with self.subTest(files=files):
                self._other_thread(f"176464{i}000.000001")
                self.gh.pulls[src] = {"number": src, "merged": True, "base": {"ref": "main"},
                                      "user": {"login": BOT}, "merge_commit_sha": "x" * 40,
                                      "head": {"ref": "ops/op-0123abcd-1797509560"}, "_files": files}
                r = self.call(self.ct.open_revert_pr, source_pr=src)
                self.assertEqual(r.get("error"), "rejected", r)
                self.assertIn("후속 요청 파일 하나는 함께", json.dumps(r, ensure_ascii=False))


class VendoredCatalogTest(unittest.TestCase):
    """opscatalog.py의 함수가 플랫폼 ops/checks/catalog.py와 같은지(플랫폼 origin/main 기준, platform_checks_dir)."""

    def test_functions_match_platform(self):
        plat = platform_checks_dir(self) / "catalog.py"
        mine = base.PLUGIN / "opscatalog.py"

        def funcs(p):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            return {n.name: ast.dump(n) for n in tree.body if isinstance(n, ast.FunctionDef)}
        a, b = funcs(mine), funcs(plat)
        names = ast.literal_eval(re.search(r"^FUNCS = (\[.*\])$", mine.read_text(), re.M).group(1))
        for n in names:
            self.assertEqual(a[n], b.get(n), f"{n}가 플랫폼과 다름")


if __name__ == "__main__":
    unittest.main()
