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
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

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
      - ops/requests/**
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
        self.annotations = {}  # run id → [annotation]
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

    def commit_main(self, path, text):
        files = dict(self.commits[self.branches["main"]]["files"])
        files[path] = text
        self.branches["main"] = self._commit(self.branches["main"], files)

    def merge(self, number, by_bot=True):
        pr = self.pulls[number]
        head = self.branches[pr["head"]["ref"]]
        sha = self._commit(self.branches["main"], dict(self.commits[head]["files"]))
        self.branches["main"] = sha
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
            merged = self.commits[pr["merge_commit_sha"]]
            before = self.commits[merged["parents"][0]]["files"]
            return 200, [{"filename": f} for f in merged["files"] if merged["files"][f] != before.get(f)]
        m = re.fullmatch(r"commits/([^/]+)/check-runs", p)
        if m:
            return 200, {"check_runs": self.checks.get(m.group(1), [])}
        m = re.fullmatch(r"check-runs/(\d+)/annotations", p)
        if m:
            return 200, self.annotations.get(int(m.group(1)), [])
        m = re.fullmatch(r"commits/([^/]+)", p)
        if m:
            return 200, {"parents": [{"sha": s} for s in self.commits[m.group(1)]["parents"]]}
        raise AssertionError(f"모르는 호출 {method} {path}")


ALL_PASS = {"ops-scope": "success", "ops-check": "success", "C03 Main PR Gate": "success",
            "값 검사(스키마·늘리기만·terraform)": "success", "비용 검사(Infracost)": "success"}


class ChangeToolsTest(base.Base):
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

    def test_dns_records_are_not_opened_until_stage4(self):
        dns = "terraform/dns/surface.auto.tfvars.json"
        self.gh.commits["c0"]["files"][dns] = json.dumps({"dns_records": {}})
        r = self.call(self.ct.open_value_pr, file=dns,
                      changes={"dns_records": {"status": {"type": "A", "value": "traefik-nlb"}}})
        self.assertEqual(r["error"], "rejected", r)
        self.assertTrue(any(f["rule"] == "P2" and "4단계" in f["reason"] for f in r["findings"]), r)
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


A_ADMIN = base.A


class VendoredCatalogTest(unittest.TestCase):
    """opscatalog.py의 함수가 플랫폼 ops/checks/catalog.py와 같은지(플랫폼 작업 사본이 있을 때만)."""

    def test_functions_match_platform(self):
        root = Path.home() / "dev/Url-Shortener-EKS-Platform"
        cands = [Path(os.environ["OPS_PLATFORM_CHECKOUT"])] if os.environ.get("OPS_PLATFORM_CHECKOUT") else \
            sorted(root.glob(".worktrees/*"), key=lambda q: q.stat().st_mtime, reverse=True) + [root]
        plat = next((q / "ops/checks/catalog.py" for q in cands if (q / "ops/checks/catalog.py").exists()), None)
        if plat is None:
            self.skipTest("플랫폼 작업 사본 없음")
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
