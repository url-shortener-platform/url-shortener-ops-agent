"""EKS Loki 볼륨 증설(I7·C3, 6단계-3h) 시험: 알람 → 증설 PR → 병합 → ops-exec 읽기 확인 → 결과 1건.
Slack·Alertmanager·IRM·플랫폼 GitHub·ops-exec를 흉내 낸다. 네트워크·키 없음."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402
import test_change_tools as tc  # noqa: E402
import test_exectools as te  # noqa: E402

PROD = "C0PROD0001"
LOKI = "ops/surface/prod/owned/loki.json"
FP, STARTS = "5b1c2d3e4f5a6b7c", "2026-12-26T01:00:00.000Z"
NAME = "OpsVolumeUsageHigh"
LABELS = {"alertname": NAME, "cluster_id": "urlshortener", "namespace": "monitoring", "persistentvolumeclaim": "storage-loki-0"}
TEXT = (f"<@UAGENT> *🚨 알람 발생: {NAME}*\n*위치:* monitoring · urlshortener\n*요약:* 볼륨 86%\n"
        f"*시작:* 10:00:00 KST\n*지문:* `{FP}`")
# 플랫폼 ops/catalog.yaml의 Loki 칸과 같은 내용(PlatformContractTest가 origin/main과 대조한다)
CATALOG = tc.CATALOG.replace("scope:\n", f"""  {LOKI}:
    format: json
    approval: owner
    apply: argocd
    keys:
      loki_volume_gib:
        action: loki_volume_grow
        description: EKS Loki 볼륨 크기(GiB)
        type: integer
        minimum: 10
        maximum: 50
        max_step: 10
        min_interval_hours: 24
        grow_only: true
        reversible: false
scope:
""", 1).replace("      - ops/requests/**\n", f"      - ops/requests/**\n      - {LOKI}\n", 1)
RUN = "9001"
OK_RUN = [te.c(f"<!-- ops-run-accept:{RUN} -->⏳ 정해진 실행 접수 · run {RUN} · x"),
          te.c(f'✅ 실행 끝: 성공 · 결과 `{{"target":"loki","size_gib":"20"}}` · 복구 검증 통과 `size=20` · run {RUN} · x')]


def values(gib):
    return json.dumps({"loki_volume_gib": gib}, indent=2) + "\n"


class Platform(tc.FakeGitHub):
    """열린 PR 목록·열린 PR의 파일·브랜치 활동 기록을 더한 플랫폼. broken에 든 말이 경로에 있으면 500이다."""

    def __init__(self, files):
        super().__init__(files)
        self.broken, self.drop_after_pr, self.on = set(), False, {}
        self.activity = [self.act("c0", "old", 400), self.act("old", "older", 900)]

    @staticmethod
    def act(after, before, hours):
        at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
        return {"after": after, "before": before, "timestamp": at.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def pushed(self, gib, hours):
        """hours시간 전에 main의 값이 gib로 바뀜."""
        old = self.branches["main"]
        self.commit_main(LOKI, values(gib))
        self.activity.insert(0, self.act(self.branches["main"], old, hours))

    def api(self, method, path, body=None):
        if any(b in f"{method} {path}" for b in self.broken):
            self.calls.append((method, path))
            return 500, None
        p, _, q = path[len("/repos/{repo}/"):].partition("?")
        if method == "GET" and p == "activity":
            return 200, list(self.activity)
        if method == "GET" and p == "pulls":
            assert "state=open" in q and "base=main" in q, q
            repo = {"repo": {"full_name": "team/platform"}}
            return 200, [dict(x, head={**repo, **x["head"]}, base={**repo, **x["base"]}) for x in self.pulls.values()
                         if x["state"] == "open" and x["base"]["ref"] == "main"]
        m = re.fullmatch(r"pulls/(\d+)/files", p)
        if method == "GET" and m and not self.pulls[int(m.group(1))].get("merged") and "_files" not in self.pulls[int(m.group(1))]:
            a, b = self._files("main"), self._files(self.pulls[int(m.group(1))]["head"]["ref"])
            return 200, [{"filename": f} for f in b if b[f] != a.get(f)]
        out = super().api(method, path, body)
        if method == "POST" and p == "pulls" and self.drop_after_pr:
            raise TimeoutError("응답을 잃음")
        return out


class VolumeBase(base.Base):
    def setUp(self):
        super().setUp()
        m = lambda n: sys.modules[f"ops_fake_under_test.{n}"]  # noqa: E731
        self.ac, self.ct, self.ex, self.ss, self.rt, self.oc, self.g, self.hk = map(
            m, ("autochain", "changetools", "exectools", "statesync", "readtools", "oncalltools", "ghapp", "hooks"))
        self.env("OPS_PROD_CHANNEL_ID", PROD)
        keydir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, keydir, True)
        (keydir / "key.pem").write_text("x")
        (keydir / "app.json").write_text("{}")
        self.env("OPS_GITHUB_EXEC_DIR", str(keydir))
        self.gh = Platform({LOKI: values(10), tc.TF: json.dumps({"rds_instance_class": "db.t3.micro", "rds_allocated_storage": 20}),
                            "ops/catalog.yaml": CATALOG})
        self.fake = te.FakeExec()
        self.pages, self.posts, self.page_code = [], [], 200
        self.keep(self.g, "api", self.gh.api)
        self.keep(self.g, "bot_login", lambda: tc.BOT)
        self.keep(self.g, "exec_api", self.exec_api)
        self.keep(self.rt, "_get", lambda path, raw=False, cluster=None: self.am)
        self.keep(self.ledger, "now", self.ledger.now)
        self.closed_issues = []
        self.ss._remote.update(at=0.0, items=[])
        self.ac.set_post(lambda ch, th, text: self.posts.append(text) or "1.2")
        self.oc.set_post(self.irm)
        self.addCleanup(self.ac.set_post, None)
        self.addCleanup(self.oc.set_post, None)
        self.am = [{"fingerprint": FP, "labels": dict(LABELS), "status": {"state": "active"}, "startsAt": STARTS}]
        self.author, self.text = base.ALERT, TEXT
        self.slackread.set_fetch(lambda ch, th: [{"ts": th, "user": self.author, "text": self.text}])
        self.turn()

    def env(self, k, v):
        old = os.environ.get(k)
        self.addCleanup(os.environ.pop, k, None) if old is None else self.addCleanup(os.environ.__setitem__, k, old)
        os.environ[k] = v

    def keep(self, mod, name, new):
        self.addCleanup(setattr, mod, name, getattr(mod, name))
        setattr(mod, name, new)

    def irm(self, body):
        if self.page_code == 200:
            self.pages.append((body["commonLabels"]["reason"], json.dumps(body, ensure_ascii=False)))
        return self.page_code, "Ok."

    def exec_api(self, method, path, body=None):
        if "state=closed" in path:
            return 200, list(self.closed_issues)
        return self.fake.api(method, path, body)

    def turn(self, ago=120, chat=PROD, actor=base.ALERT):
        """ago초 전에 올라온 스레드의 턴."""
        self.thread = f"{time.time() - ago:.6f}"
        self.rid = self.ledger.request_id(chat, self.thread)
        self.fake.issue["title"] = f"[요청] {self.rid}"
        th = self.thread
        self.context.set_provider(lambda: {"actor": actor, "chat": chat, "thread": th, "message": th, "platform": "slack"})
        return self.rid

    def later(self, minutes):
        at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)
        self.ledger.now = lambda: at

    def chain(self):
        return json.loads(self.ac.auto_chain({"goal": "1/3 자동 조치"}))

    def pr_status(self, pr):
        return json.loads(self.ct.pr_status({"pr": pr, "goal": "2/3"}))

    def run_status(self):
        return json.loads(self.ex.status(self.rid, "3/3"))

    def d(self, rid=None):
        return self.ledger.load(rid or self.rid)

    def reasons(self):
        return [r for r, _ in self.pages]

    def opened(self):
        r = self.chain()
        self.assertEqual(r.get("status"), "pr_opened", r)
        return r["pr"]

    def passed(self):
        pr = self.opened()
        self.gh.set_checks(self.gh.branches[self.gh.pulls[pr]["head"]["ref"]], tc.ALL_PASS)
        r = self.pr_status(pr)
        self.assertEqual(r["checks"], "passed", r)
        return pr

    def merged(self):
        pr = self.passed()
        self.gh.merge(pr)
        return pr

    def nothing_opened(self):
        self.assertEqual(self.gh.pulls, {})
        self.assertEqual(list(self.gh.branches), ["main"])


class FlowTest(VolumeBase):
    def test_alert_to_one_result(self):
        r = self.chain()
        self.assertEqual((r["status"], r["card"], r["paged"]), ("pr_opened", "I7", False), r)
        pr = self.gh.pulls[r["pr"]]
        files = self.gh._files(pr["head"]["ref"])
        self.assertEqual(json.loads(files[LOKI]), {"loki_volume_gib": 20})
        spec = json.loads(files[f"ops/requests/{self.rid}.json"])
        self.assertEqual(spec, {"version": 1, "request_id": self.rid, "after": "loki-volume", "playbook": "disk-grow",
                                "args": {"target": "loki"}, "until_hours": 24})
        for word in ("되돌릴 수 없음", "병합 방법", "ops-lock", "`10` | `20`", self.ct.followup_digest(spec), "Argo CD"):
            self.assertIn(word, pr["body"])
        d = self.d()
        self.assertEqual((d["requester"], d["asking"]["what"]), (base.ALERT, "checks"))
        self.assertEqual(d["exec_request"], {"playbook": "disk-grow", "args": {"target": "loki"}, "origin": "followup", "pr": r["pr"],
                                             "cluster": "urlshortener", "followup_digest": self.ct.followup_digest(spec)})
        frozen = json.dumps(d["exec_request"], sort_keys=True)

        self.gh.set_checks(self.gh.branches[pr["head"]["ref"]], tc.ALL_PASS)
        s = self.pr_status(r["pr"])
        self.assertEqual(s["checks"], "passed", s)
        self.assertIn("ops-lock", s["merge_how"])
        self.assertIn("되돌릴 수 없다", s["merge_how"])
        self.assertEqual(self.d()["asking"]["what"], "merge")

        sha = self.gh.branches[pr["head"]["ref"]]
        self.gh.statuses[sha] = [{"context": "ops-approval", "state": "failure", "description": "판정 불가: 이유",
                                  "creator": {"login": "url-shortener-ops-approval[bot]"}}]
        s = self.pr_status(r["pr"])                # 승인 검사 실패는 요청을 닫지도, 비상 호출하지도 않는다
        self.assertEqual((s["approval"], "merge_how" in s, "final" in s, "paged" in s), ("failure", False, False, False), s)

        self.gh.merge(r["pr"])
        s = self.pr_status(r["pr"])
        self.assertEqual((s["status"], s["merged"]), ("pending", True), s)
        d = self.d()
        self.assertEqual((d["asking"]["what"], d["asking"]["limit_min"], d["state"] != "settled"), ("followup", 60, True))

        self.fake.comments = list(OK_RUN)
        s = self.run_status()
        self.assertEqual((s["status"], s["final"], s.get("paged")), ("success", True, None), s)
        d = self.d()
        self.assertEqual(d["settled"]["outcome"], "success")
        for word in (f"PR #{r['pr']} 병합(10 → 20GiB)", "20GiB로 커짐", f"run {RUN}"):
            self.assertIn(word, d["settled"]["summary"])
        self.assertEqual(json.dumps(d["exec_request"], sort_keys=True), frozen, "접수 뒤 실행 요청이 바뀌면 ops-exec가 멈춘다")
        # 결과는 1건: 이어보기가 다시 와도 요청은 이미 끝났고 호출·실행·글이 늘지 않는다
        self.assertTrue(self.run_status()["final"])
        self.assertTrue(self.pr_status(r["pr"])["final"])
        self.assertEqual(self.d()["settled"], d["settled"])
        self.assertEqual((self.pages, self.posts, self.fake.run_dispatches), ([], [], []))

    def test_result_before_merge_notice(self):
        """실행 결과 이어보기가 "병합됨"보다 먼저 와도 결과까지 읽는다."""
        pr = self.merged()
        self.fake.comments = list(OK_RUN)
        self.assertEqual(self.run_status()["status"], "success")
        self.assertTrue(self.pr_status(pr)["final"])

    def test_run_notice_before_merge_changes_nothing(self):
        self.passed()
        self.fake.comments = list(OK_RUN)
        s = self.run_status()
        self.assertEqual((s["merged"], s["checks"]), (False, "passed"), s)
        self.assertNotEqual(self.d()["state"], "settled")

    def test_merge_deadline_counts_from_open(self):
        """병합 기한은 검사 통과가 아니라 PR을 연 때부터다. 24시간 뒤 병합하면 커지기만 하고 확인이 거절된다."""
        pr = self.opened()
        self.later(100)
        self.gh.set_checks(self.gh.branches[self.gh.pulls[pr]["head"]["ref"]], tc.ALL_PASS)
        self.pr_status(pr)
        a = self.d()["asking"]
        self.assertEqual(a["what"], "merge")
        self.assertIn(a["limit_min"], (24 * 60 - 20 - 100, 24 * 60 - 20 - 99))

    def test_next_value_follows_main(self):
        self.gh.pushed(30, 48)
        self.assertEqual(json.loads(self.gh._files(self.gh.pulls[self.opened()]["head"]["ref"])[LOKI]), {"loki_volume_gib": 40})


class RefuseTest(VolumeBase):
    def test_same_thread_and_same_alert_open_once(self):
        pr = self.opened()
        r = self.chain()
        self.assertEqual((r["status"], r["pr"]), ("already_requested", pr))
        first = self.rid
        self.turn(ago=60)
        r = self.chain()
        self.assertEqual((r["status"], r["first_request"]), ("duplicate", first), r)
        self.assertEqual((len(self.gh.pulls), self.pages), (1, []))

    def test_open_pr_blocks_another_even_by_human(self):
        self.gh.commit_branch("main", {}, sha="h" * 40)
        self.gh.activity.insert(0, self.gh.act("h" * 40, "c0", 300))
        self.gh.branches["human"] = self.gh.branches["main"]
        self.gh.commit_branch("human", {LOKI: values(20)})
        self.gh.pulls[7] = {"number": 7, "state": "open", "head": {"ref": "human"}, "base": {"ref": "main"}, "user": {"login": "someone"}}
        r = self.chain()
        self.assertEqual((r["status"], r["pr"], r["paged"]), ("pr_open", 7, False), r)
        self.assertEqual((len(self.gh.pulls), self.pages), (1, []))
        self.assertIsNone(self.d(), "PR을 열지 않으면 요청도 만들지 않는다")
        # 사람이 그 PR을 닫은 뒤 같은 알람이 다시 오면 새로 연다
        self.gh.pulls[7]["state"] = "closed"
        self.turn(ago=30)
        self.opened()

    def test_fork_pr_does_not_block(self):
        """공개 저장소라 누구나 포크에서 PR을 열 수 있다. 그것으로 증설을 막거나 그 PR의 승인을 권하게 하지 못한다."""
        self.gh.branches["evil"] = "c0"
        self.gh.commit_branch("evil", {LOKI: "{ }"})
        for repo in ({"full_name": "stranger/platform"}, None):
            self.gh.pulls[7] = {"number": 7, "state": "open", "head": {"ref": "evil", "repo": repo}, "base": {"ref": "main"},
                                "user": {"login": "stranger"}}
            self.assertIsNone(self.ct._loki_pr_open())
        self.assertNotEqual(self.opened(), 7)

    def test_asking_again_after_failed_open(self):
        self.gh.broken = {"POST /repos/{repo}/pulls"}
        self.page_code = 500
        self.assertFalse(self.chain()["paged"])
        self.gh.broken, self.page_code = set(), 200
        r = self.chain()
        self.assertEqual((r["status"], r["paged"], self.reasons()), ("pr_failed", True, ["action_failed"]), r)

    def test_24_hours(self):
        for hours, want in ((23.98, "volume_recent"), (24.02, "pr_opened")):
            with self.subTest(hours=hours):
                self.gh.activity = [self.gh.act("c0", "old", 400), self.gh.act("old", "older", 900)]
                self.gh.branches = {"main": "c0"}
                self.gh.pulls.clear()
                self.gh.pushed(20, hours)
                self.am[0]["startsAt"] = f"2026-12-26T01:00:{int(hours)}.000Z"
                self.turn(ago=100 + hours)
                self.pages.clear()
                r = self.chain()
                self.assertEqual(r["status"], want, r)
                self.assertEqual(self.reasons(), ["repeat_limit"] if want == "volume_recent" else [])

    def test_cap(self):
        self.gh.pushed(50, 100)
        r = self.chain()
        self.assertEqual((r["status"], r["paged"], self.reasons()), ("volume_cap", True, ["repeat_limit"]), r)
        self.assertIn("50GiB", r["reason"])
        self.nothing_opened()

    def test_near_cap_never_goes_over(self):
        self.gh.pushed(45, 100)
        self.assertEqual(self.chain()["status"], "volume_cap")
        self.nothing_opened()

    def test_40_to_50_is_allowed(self):
        self.gh.pushed(40, 100)
        self.opened()

    def test_60_minutes(self):
        self.turn(ago=3600 - 60 + 5)
        r = self.chain()
        self.assertEqual((r["status"], r["paged"], self.pages), ("too_late", False, []), r)
        self.nothing_opened()
        self.turn(ago=3600 - 60 - 30)   # 색인을 잡지 않았으므로 다음 스레드에서 열린다
        self.opened()

    def test_time_runs_out_while_opening(self):
        """GitHub가 느려 준비하는 사이 60분이 지나면 PR을 만들지 않고 호출한다."""
        self.turn(ago=3500)
        put = self.g.put_file

        def slow(*a, **k):
            self.later(5)
            return put(*a, **k)
        self.keep(self.g, "put_file", slow)
        r = self.chain()
        self.assertEqual((r["status"], self.reasons()), ("pr_failed", ["action_failed"]), r)
        self.nothing_opened()

    def test_other_cluster(self):
        # prod 채널에 lab 알람 / lab 채널의 같은 알람
        self.am[0]["labels"]["cluster_id"] = "ops-lab"
        self.assertEqual((self.chain()["status"], self.reasons()), ("cluster_mismatch", ["cluster_mismatch"]))
        self.pages.clear()
        self.text = TEXT.replace("urlshortener", "ops-lab")
        self.turn(chat=base.CHAN)
        r = self.chain()
        self.assertEqual((r["status"], self.pages), ("no_action", []), r)
        self.nothing_opened()

    def test_human_written_alert(self):
        self.author = base.A
        self.assertEqual(self.chain()["error"], "not_alert_thread")
        self.nothing_opened()
        self.assertEqual(self.pages, [])

    def test_not_active(self):
        self.am[0]["status"]["state"] = "suppressed"
        self.assertEqual(self.chain()["error"], "not_active")
        self.nothing_opened()

    def test_other_volume_pages(self):
        for k, v in (("persistentvolumeclaim", "data-postgres-0"), ("namespace", "default")):
            with self.subTest(k):
                self.pages.clear()
                self.turn(ago=200 + len(k))
                self.am[0]["labels"] = {**LABELS, k: v}
                self.assertEqual((self.chain()["status"], self.reasons()), ("pr_failed", ["action_failed"]))
                self.nothing_opened()

    def test_unreadable_pages_and_can_retry(self):
        """확인하지 못한 것은 통과가 아니다. PR 없이 호출하고, 다음 알람 글에서 다시 해 본다."""
        for i, broken in enumerate(("/activity", "/pulls?state=open", "contents/ops/catalog.yaml", f"contents/{LOKI}", "POST /repos/{repo}/pulls",
                                    "POST /repos/{repo}/git/refs", "PUT ")):
            with self.subTest(broken):
                self.pages.clear()
                self.turn(ago=300 + i)
                self.gh.broken = {broken}
                r = self.chain()
                self.assertEqual((r["status"], r["paged"], self.reasons()), ("pr_failed", True, ["action_failed"]), r)
                self.gh.broken = set()
                self.nothing_opened()
        self.turn()
        self.opened()

    def test_activity_without_base_commit_is_not_a_pass(self):
        """방금 병합한 것이 활동 기록에 아직 없으면 "24시간 안 변화 없음"으로 읽지 않는다."""
        self.gh.commit_main(LOKI, values(20))
        self.assertEqual(self.chain()["status"], "pr_failed")
        self.nothing_opened()

    def test_activity_that_does_not_reach_back(self):
        self.gh.activity = [self.gh.act("c0", "old", 3)]
        self.assertEqual(self.chain()["status"], "pr_failed")

    def test_lost_response_leaves_no_pr_branch(self):
        self.gh.drop_after_pr = True
        self.assertEqual((self.chain()["status"], self.reasons()), ("pr_failed", ["action_failed"]))
        self.assertEqual(list(self.gh.branches), ["main"], "브랜치를 지워 장부에 없는 PR이 병합되지 않게")

    def test_failed_page_is_reported(self):
        self.gh.pushed(50, 100)
        self.page_code = 500
        r = self.chain()
        self.assertFalse(r["paged"])
        self.assertTrue(r["page_note"])


class ValueRuleTest(VolumeBase):
    def test_step_over_10_is_refused_before_open(self):
        cat = self.ct.load_catalog()
        f = lambda a, b: [x["rule"] for x in self.ct.value_findings(cat, LOKI, {"loki_volume_gib": a}, {"loki_volume_gib": b})]  # noqa: E731
        self.assertEqual((f(10, 20), f(10, 21), f(20, 10)), ([], ["V4"], ["V4"]))


class HumanToolsTest(VolumeBase):
    def setUp(self):
        super().setUp()
        self.set_people(approvers=[base.A])

    def test_value_tool_refuses(self):
        self.turn(actor=base.A)
        r = json.loads(self.ct.open_value_pr({"file": LOKI, "changes": {"loki_volume_gib": 20}, "goal": "x"}))
        self.assertEqual(r["error"], "rejected", r)
        self.assertIn("자동 사슬만", r["findings"][0]["reason"])
        self.nothing_opened()

    def test_value_tool_still_opens_others(self):
        self.turn(actor=base.A)
        self.assertTrue(json.loads(self.ct.open_value_pr({"file": tc.TF, "changes": {"rds_allocated_storage": 25}, "goal": "x"}))["ok"])

    def test_revise_and_revert_refuse(self):
        pr = self.merged()
        r = json.loads(self.ct.revise_pr({"pr": pr, "changes": {"loki_volume_gib": 15}, "goal": "x"}))
        self.assertEqual(r["error"], "code_decides", r)
        self.turn(actor=base.A)
        r = json.loads(self.ct.open_revert_pr({"source_pr": pr, "goal": "x"}))
        self.assertIn("줄일 수 없음", json.dumps(r, ensure_ascii=False))
        self.assertEqual(len(self.gh.pulls), 1)

    def test_cancel_points_to_the_pr(self):
        pr = self.opened()
        r = json.loads(self.tools._dispatched_err(self.d()))
        self.assertEqual((r["error"], r["pr"]), ("close_pr_instead", pr))


class AfterOpenTest(VolumeBase):
    def test_checks_rejected_closes_and_pages(self):
        pr = self.opened()
        self.gh.set_checks(self.gh.branches[self.gh.pulls[pr]["head"]["ref"]], {**tc.ALL_PASS, "ops-check": "failure", "값 검사(스키마·늘리기만·terraform)": "failure"},
                           findings=[{"rule": "V7", "field": "loki_volume_gib", "reason": "24시간 안에 이미 늘림"}])
        r = self.pr_status(pr)
        self.assertEqual((r["final"], r["paged"], self.reasons()), ("failed", True, ["action_failed"]), r)
        self.assertEqual(self.gh.pulls[pr]["state"], "closed")
        self.assertIn("24시간 안에 이미 늘림", r["summary"], "거절 이유를 결과에 남긴다")
        self.assertIn("요청을 끝내고 PR도 닫습니다", r["summary"])
        self.pr_status(pr)
        self.assertEqual(len(self.pages), 1)

    def test_rejected_but_pr_not_closed_yet(self):
        """PR을 닫지 못해도 호출은 바로 한다. 닫기는 될 때까지 5분마다 하고, 그동안 닫았다고 말하지 않는다."""
        pr = self.opened()
        self.gh.set_checks(self.gh.branches[self.gh.pulls[pr]["head"]["ref"]], {**tc.ALL_PASS, "ops-check": "failure"})
        self.gh.broken = {"PATCH "}
        r = self.pr_status(pr)
        self.assertEqual((r["cleanup"], r["paged"], self.reasons()), ("pending", True, ["action_failed"]), r)
        self.assertIn("아직 닫지 못함", r["cleanup_note"])
        self.assertIn("cleanup_note", r["note"])
        self.assertNotIn("닫았습니다", r["summary"])
        self.ss.kick_sweep()
        self.assertEqual(self.gh.pulls[pr]["state"], "open")
        self.gh.broken = set()
        self.ss.kick_sweep()
        self.assertEqual((self.gh.pulls[pr]["state"], len(self.pages)), ("closed", 1))
        n = len(self.gh.calls)
        self.ss.kick_sweep()
        self.assertEqual(len(self.gh.calls), n, "끝난 일은 다시 하지 않는다")

    def conflict(self, pr):
        self.gh.pulls[pr].update(mergeable=False, mergeable_state="dirty")

    def test_conflict_rebuilds_or_closes_with_the_reason(self):
        pr = self.passed()
        self.conflict(pr)
        self.assertTrue(self.pr_status(pr)["rebuilt"])
        self.assertIn(f"ops/requests/{self.rid}.json", self.gh._files(self.gh.pulls[pr]["head"]["ref"]))
        self.gh.broken = {"/activity"}   # 잠깐 못 읽은 것을 "main의 값이 바뀜"이라고 하지 않는다
        r = self.pr_status(pr)
        self.assertEqual((r["final"], self.gh.pulls[pr]["state"], self.reasons()), ("failed", "closed", ["action_failed"]), r)
        self.assertIn("확인하지 못함", r["summary"])

    def test_conflict_that_cannot_be_rebuilt_is_not_silent(self):
        pr = self.passed()
        self.conflict(pr)
        self.gh.broken = {"POST /repos/{repo}/git/trees"}
        r = self.pr_status(pr)
        self.assertEqual((r["final"], self.reasons()), ("failed", ["action_failed"]), r)

    def test_human_close_does_not_page(self):
        pr = self.passed()
        self.gh.pulls[pr]["state"] = "closed"
        r = self.pr_status(pr)
        self.assertEqual((r["final"], self.pages, self.d()["settled"]["outcome"]), ("rejected", [], "rejected"), r)
        self.assertIn("다시 열어 병합하지 않는다", self.gh.pulls[pr]["comments"][-1])
        self.ss.kick_sweep()
        self.assertEqual(self.pages, [])
        # 그래도 다시 열어 병합하면: 커지는데 확인이 없으므로 한 번 부른다
        self.gh.pulls[pr]["state"] = "open"
        self.gh.merge(pr)
        r = self.pr_status(pr)
        self.assertEqual((r["status"], r["paged"], self.reasons()), ("unchecked", True, ["verify_failed"]), r)
        self.oc._save({})
        self.pr_status(pr)
        self.assertEqual(len(self.pages), 1)

    def test_bad_results_page(self):
        """확인이 통과하지 않으면(실패·못 함·거절·0회·만료) 모두 부르고, "조치는 끝났지만"이라고 쓰지 않는다."""
        sha = "a" * 40
        claim = te.c(f"<!-- ops-run-claim:{RUN} -->⚙️ 실행 시작 · run {RUN} · x")
        cases = {
            "실패": ([claim, te.c(f"❌ 실행 끝: 실패(조치 없이 확인만 함, 복구 검증 실패 `argo-not-applied`) · run {RUN} · x")],
                   "failed", "failed", ("커지지 않음", "Argo CD")),
            "못 함": ([claim, te.c(f"❌ 실행 끝: 실패(조치 없이 확인만 함, 복구 검증 못 함 `unread:pvc`) · run {RUN} · x")],
                    "failed", "failed", ("값을 읽지 못해",)),
            "거절": ([te.c(f"🚫 정해진 실행 거절: 후속 기한 지남 — 볼륨 확인만 하지 못함(PR은 병합됨). 조치 0회 · run {RUN} · x")],
                   "rejected", "partial", ("후속 기한 지남", "커졌는지 모름")),
            "멈춤": ([te.c(f"⚠️ 실행 전에 멈춤(접수 검사를 끝내지 못함). 조치 0회 · run {RUN} · x")], "rejected", "partial", ("커졌는지 모름",)),
            "0회": ([te.c(f"<!-- ops-follow:{sha}:zero -->⛔ 후속 작업 0회: 파일이 다름 · 병합 커밋 x")], "not_started", "partial", ("파일이 다름",)),
            "만료": ([te.c(f"<!-- ops-follow-expired:{sha} -->⌛ 후속 작업 만료: 24시간 안에 확인하지 못함 · x")], "not_started", "expired", ("만료",)),
        }
        for i, (name, (comments, status, outcome, words)) in enumerate(cases.items()):
            with self.subTest(name):
                self.pages.clear()
                self.gh.activity = [self.gh.act("c0", "old", 400), self.gh.act("old", "older", 900)]
                self.gh.branches = {"main": "c0"}
                self.fake.comments = []
                self.am[0]["startsAt"] = f"2026-12-26T01:0{i}:00.000Z"
                self.turn(ago=100 + i)
                pr = self.merged()
                self.assertEqual(self.pr_status(pr)["status"], "pending")
                self.fake.comments = comments
                r = self.run_status()
                self.assertEqual((r["status"], r["final"], r["paged"], self.reasons()), (status, True, True, ["verify_failed"]), r)
                got = self.d()["settled"]
                self.assertEqual(got["outcome"], outcome)
                for w in (*words, f"PR #{pr} 병합"):
                    self.assertIn(w, got["summary"])
                self.assertNotIn("조치는 끝났지만", got["summary"])
                self.assertNotIn("끝나지 못하고 닫힘", self.pages[0][1], "호출 글은 확인 결과를 말한다")
                self.run_status()
                self.assertEqual(len(self.pages), 1, "다시 읽어도 호출은 한 번")

    def bad_result(self):
        self.fake.comments = [te.c(f"<!-- ops-run-claim:{RUN} -->⚙️ 실행 시작 · run {RUN} · x"),
                              te.c(f"❌ 실행 끝: 실패(조치 없이 확인만 함, 복구 검증 실패 `argo-not-applied`) · run {RUN} · x")]

    def test_bad_result_page_is_retried(self):
        """확인 실패의 호출이 IRM 오류로 안 나갔으면 나갈 때까지 5분마다 다시 부른다."""
        self.pr_status(self.merged())
        self.bad_result()
        self.page_code = 500
        self.assertFalse(self.run_status()["paged"])
        self.assertEqual(self.pr_status(self.d()["change"]["pr"])["status"], "failed", "확인은 했고 실패였다")
        self.ss.kick_sweep()
        self.assertEqual(self.pages, [])
        self.page_code = 200
        self.ss.kick_sweep()
        self.assertEqual(self.reasons(), ["verify_failed"])
        self.oc._save({})
        self.ss.kick_sweep()
        self.assertEqual(len(self.pages), 1)

    def test_restart_between_settle_and_page(self):
        self.pr_status(self.merged())
        self.bad_result()
        cleanup, self.ct.loki_cleanup = self.ct.loki_cleanup, lambda rid: (_ for _ in ()).throw(SystemExit("꺼짐"))
        try:
            with self.assertRaises(SystemExit):
                self.run_status()
        finally:
            self.ct.loki_cleanup = cleanup
        self.assertEqual((self.d()["state"], self.pages), ("settled", []))
        self.ss.kick_sweep()
        self.assertEqual(self.reasons(), ["verify_failed"])

    def test_result_racing_with_deadline_still_pages(self):
        """결과를 읽는 사이 마감이 먼저 요청을 닫아도 호출할 일이 남는다."""
        self.pr_status(self.merged())
        self.bad_result()
        final = self.ex._final

        def racing(*a):
            self.ledger.update(self.rid, lambda d: self.ledger.settle(d, "expired", "⌛ 만료"))
            return final(*a)
        self.keep(self.ex, "_final", racing)
        self.assertTrue(self.run_status()["paged"])
        self.assertEqual((self.reasons(), self.d()["settled"]["outcome"]), (["verify_failed"], "expired"))
        self.assertEqual(self.d()["exec"]["result"], "failed", "늦은 결과도 장부에 남는다")

    def test_earlier_page_does_not_swallow_the_result(self):
        """LLM이 같은 스레드에서 먼저 불렀어도 확인 실패는 따로 울리고, 닫을 때는 함께 닫힌다."""
        self.pr_status(self.merged())
        call = lambda action: json.loads(self.oc.page_oncall({"action": action, "alertname": NAME, "reason": "unknown_cause",  # noqa: E731
                                                              "summary": "x", "goal": "x"}))
        self.assertTrue(call("trigger")["sent"])
        self.bad_result()
        self.assertEqual(self.run_status()["page_note"], "")
        self.assertEqual(self.reasons(), ["unknown_cause", "verify_failed"])
        keys = [json.loads(b)["groupKey"] for _, b in self.pages]
        self.assertEqual(len(set(keys)), 2)
        self.pages.clear()
        self.assertTrue(call("resolve")["ok"])
        self.assertEqual({(json.loads(b)["groupKey"], json.loads(b)["status"]) for _, b in self.pages}, {(k, "resolved") for k in keys})

    def test_resolve_when_only_the_separate_page_is_open(self):
        self.pr_status(self.merged())
        self.bad_result()
        self.run_status()
        self.pages.clear()
        out = json.loads(self.oc.page_oncall({"action": "resolve", "alertname": NAME, "reason": "manual", "summary": "x", "goal": "x"}))
        self.assertEqual((out["ok"], out["sent"], len(self.pages)), (True, True, 1), out)

    def test_question_does_not_touch_the_wait(self):
        """추가 질문(clarify)은 증설 요청의 기다림을 덮지 않고, 답이 없어도 요청을 닫지 않는다."""
        for i, outcome in enumerate(("timed_out", "submitted")):
            with self.subTest(outcome):
                self.am[0]["startsAt"] = f"2026-12-26T02:00:0{i}.000Z"
                for p in self.gh.pulls.values():
                    p["state"] = "closed"
                self.turn(ago=100 + i)
                self.passed()
                before = self.d()["asking"]
                self.hk.pre_tool_call("clarify", {"goal": "x"})
                self.assertEqual(self.d()["asking"], before)
                self.hk.post_tool_call("clarify", {}, json.dumps({"responses": [], "outcome": outcome}))
                self.assertEqual((self.d()["asking"], self.d()["state"]), (before, "running"))

    def test_unexpected_settle_is_caught(self):
        """이 흐름이 모르는 길로 닫혀도 PR이 열린 채 조용히 남지 않는다."""
        pr = self.passed()
        self.ledger.update(self.rid, lambda d: self.ledger.settle(d, "failed", "❌ 다른 길"))
        self.ss.kick_sweep()
        self.assertEqual((self.gh.pulls[pr]["state"], self.reasons()), ("closed", ["action_failed"]))
        self.oc._save({})
        self.ss.kick_sweep()
        self.assertEqual(len(self.pages), 1)

    def test_fake_result_comment_is_ignored(self):
        self.pr_status(self.merged())
        self.fake.comments = [te.c(x["body"], user="someone") for x in OK_RUN]
        self.assertEqual(self.run_status()["status"], "pending")


class DeadlineTest(VolumeBase):
    def expire(self, summary="⌛ 만료: 24시간 안에 병합되지 않음"):
        self.closed_issues = [{"title": f"[요청] {self.rid}", "number": 77, "labels": [], "body": "<!-- ops-state:"
                               + __import__("base64").b64encode(json.dumps({"expired": {"summary": summary}}).encode()).decode() + " -->"}]
        self.ss._remote.update(at=0.0, items=[])
        return self.ss.closed_remotely(self.d())

    def test_unmerged_24_hours_closes_the_pr(self):
        pr = self.passed()
        self.assertTrue(self.expire())
        self.assertEqual((self.gh.pulls[pr]["state"], self.d()["settled"]["outcome"]), ("closed", "expired"))
        self.assertIn("다시 열어 병합하지 않는다", self.gh.pulls[pr]["comments"][-1])
        self.assertEqual(self.pages, [], "20분 바닥 경로가 이미 불렀다")
        self.assertNotIn("cleanup", self.d()["volume"])
        self.turn(ago=30)   # 알람이 그대로면 다음 글에서 새로 연다
        self.opened()

    def test_close_failure_is_retried(self):
        pr, rid = self.passed(), self.rid
        self.gh.broken = {"PATCH "}
        self.expire()
        self.assertEqual(self.gh.pulls[pr]["state"], "open")
        self.assertIn("cleanup", self.d()["volume"])
        self.gh.broken = set()
        self.ss.kick_sweep()
        self.assertEqual(self.gh.pulls[pr]["state"], "closed")
        self.assertNotIn("cleanup", self.d(rid)["volume"])

    def test_merged_but_closed_without_result_pages(self):
        """병합 알림을 못 받은 채 마감: 볼륨은 커지는 중인데 확인 결과가 없다."""
        self.merged()
        self.expire()
        self.assertEqual(self.reasons(), ["verify_failed"])

    def test_failed_page_is_retried(self):
        self.merged()
        self.page_code = 500
        self.expire()
        self.assertIn("cleanup", self.d()["volume"])
        self.page_code = 200
        self.ss.kick_sweep()
        self.assertEqual(self.reasons(), ["verify_failed"])
        self.assertNotIn("cleanup", self.d()["volume"])

    def test_checks_never_finished_pages(self):
        pr = self.opened()
        self.expire("⌛ 만료: 검사가 끝나지 않음")
        self.assertEqual((self.gh.pulls[pr]["state"], self.reasons()), ("closed", ["action_failed"]))

    def test_late_bad_result_pages_once(self):
        pr = self.merged()
        self.pr_status(pr)
        self.expire("⌛ 만료: 확인 결과가 없음")
        self.oc._save({})   # 마감 때의 호출과 10분 안에 묶이지 않게
        self.pages.clear()
        self.fake.comments = [te.c(f"<!-- ops-run-claim:{RUN} -->⚙️ 실행 시작 · run {RUN} · x"),
                              te.c(f"❌ 실행 끝: 실패(조치 없이 확인만 함, 복구 검증 실패 `argo-not-applied`) · run {RUN} · x")]
        r = self.run_status()
        self.assertEqual((r["status"], r["late"], r["paged"]), ("failed", True, True), r)
        self.assertEqual(self.d()["settled"]["outcome"], "expired", "결과물은 이미 냈다")
        self.oc._save({})
        self.run_status()
        self.assertEqual(self.reasons(), ["verify_failed"])


def git_tree(repos, paths, tc_):
    """저장소의 origin/main(마지막 fetch 기준)에서 paths만 임시 폴더로 꺼낸다. 없으면 건너뛴다."""
    for name in repos:
        root = Path.home() / "dev" / name
        r = subprocess.run(["git", "-C", str(root), "archive", "origin/main", *paths], capture_output=True)
        if r.returncode == 0:
            tmp = Path(tempfile.mkdtemp(prefix="contract-"))
            tc_.addCleanup(shutil.rmtree, tmp, True)
            subprocess.run(["tar", "-x", "-C", str(tmp)], input=r.stdout, check=True)
            return tmp
    tc_.skipTest(f"{'·'.join(repos)}의 origin/main 없음")


# ops-exec 코드는 모듈 이름이 다른 시험(opsrun)과 겹쳐 따로 띄운 프로세스에서 부른다
CONTRACT = r"""
import json, sys, base64
sys.path.insert(0, sys.argv[1] + "/scripts")
import opsrun as R
x = json.load(sys.stdin)
class GH:
    def call(self, m, path, body=None):
        for k, v in x["get"].items():
            if path.endswith(k):
                return 200, v
        return 404, None
cat = R.load_catalog()
people = [{"key": "alert-sender", "slack_id": "UALERT0004", "kind": "bot", "roles": ["alert", "auto_exec"]}]
out = {"cluster": R.cluster_problem(x["st"], cat, x["prod"]), "request": R.request_problem(x["st"], 1, cat, people, "UALERT0004", x["now"])[0]}
out["followup"] = R.followup_problem(x["st"], x["rid"], GH(), [], x["now"])
try:
    out["want"] = R.grow_target(x["st"], x["rid"], GH())["want"]
except R.Refuse as e:
    out["want"] = str(e)
print(json.dumps(out, ensure_ascii=False))
"""


class ContractTest(VolumeBase):
    """Hermes가 만든 장부·요청서·PR을 실제 ops-exec 코드가 받아들인다."""

    def ask(self, pr, created_after=180, merged_after=3600, **ledger):
        root = git_tree(("exec-s6-3h", "ops-exec"), ("scripts", "playbooks"), self)
        if "loki-volume" not in (root / "scripts/opsrun.py").read_text(encoding="utf-8"):
            self.skipTest("ops-exec origin/main에 loki-volume 없음")
        p, t0 = self.gh.pulls[pr], float(self.thread)
        iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        sha = "b" * 40
        files = self.gh._files("main")
        body = lambda text: {"type": "file", "encoding": "base64", "content": __import__("base64").b64encode(text.encode()).decode()}  # noqa: E731
        get = {f"/pulls/{pr}": dict(p, merge_commit_sha=sha, created_at=iso(t0 + created_after), merged_at=iso(t0 + created_after + merged_after)),
               f"/compare/{sha}...main": {"status": "identical"}}
        for f in (LOKI, f"ops/requests/{self.rid}.json"):
            for ref in (sha, "main"):
                get[f"/contents/{f}?ref={ref}"] = body(files[f])
        d = self.d()
        st = self.ss.snapshot(d)   # ops-exec가 실제로 읽는 사본(Issue에 두는 칸만)
        st["exec_request"].update(ledger)
        r = subprocess.run([sys.executable, "-W", "ignore", "-c", CONTRACT, str(root)], capture_output=True, text=True, timeout=50,
                           input=json.dumps({"st": st, "rid": self.rid, "prod": PROD, "now": t0 + created_after + merged_after + 60, "get": get}))
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        return json.loads(r.stdout)

    def test_ops_exec_accepts(self):
        pr = self.merged()
        self.pr_status(pr)
        got = self.ask(pr)
        self.assertEqual(got, {"cluster": [None, "urlshortener"], "request": None, "followup": None, "want": 20})

    def test_time_limits_are_the_same(self):
        pr = self.merged()
        self.pr_status(pr)
        self.assertIsNone(self.ask(pr, created_after=self.ct.LOKI_OPEN_S - self.ct.LOKI_OPEN_MARGIN_S,
                                   merged_after=self.ct.LOKI_MERGE_MIN * 60)["followup"])
        self.assertIn("60분", self.ask(pr, created_after=self.ct.LOKI_OPEN_S + 5)["followup"])
        self.assertIn("24시간", self.ask(pr, merged_after=24 * 3600 + 5)["followup"])

    def test_without_cluster_is_refused(self):
        pr = self.merged()
        self.assertIsNotNone(self.ask(pr, cluster="ops-lab")["cluster"][0])


class PlatformContractTest(VolumeBase):
    def test_same_catalog_rules(self):
        root = git_tree(("plat-loki-disk", "Url-Shortener-EKS-Platform"), ("ops/catalog.yaml",), self)
        real = self.ct.oc.parse_yaml((root / "ops/catalog.yaml").read_text(encoding="utf-8"))
        if LOKI not in real["surfaces"]:
            self.skipTest("플랫폼 origin/main에 loki.json 없음")
        mine, theirs = self.ct.oc.parse_yaml(CATALOG)["surfaces"][LOKI], real["surfaces"][LOKI]
        for k in ("minimum", "maximum", "max_step", "min_interval_hours", "grow_only", "reversible", "action", "type"):
            self.assertEqual(mine["keys"]["loki_volume_gib"][k], theirs["keys"]["loki_volume_gib"][k], k)
        self.assertEqual((mine["approval"], mine["apply"]), (theirs["approval"], theirs["apply"]))
        self.assertEqual(theirs["keys"]["loki_volume_gib"]["max_step"], self.ct.LOKI_STEP)
        self.assertEqual(self.ct.path_findings(real, LOKI, loki=True), [])
        self.assertIn(theirs["apply"], self.ct.APPLY_TEXT)


    def test_platform_check_accepts_the_request_file(self):
        """요청서를 플랫폼의 실제 검사(ops-check V6)에 넣는다. 작업 이름을 바꾸면 거절하는 것도 본다."""
        root = git_tree(("plat-loki-disk", "Url-Shortener-EKS-Platform"), ("ops/catalog.yaml", "ops/checks"), self)
        pr = self.opened()
        name = f"ops/requests/{self.rid}.json"
        text = self.gh._files(self.gh.pulls[pr]["head"]["ref"])[name]
        code = ("import json, sys; sys.path.insert(0, sys.argv[1] + '/ops/checks'); import check_surface as cs, catalog as c; from pathlib import Path\n"
                "x = json.load(sys.stdin); cat = c.parse_yaml(Path(sys.argv[1], 'ops/catalog.yaml').read_text(encoding='utf-8'))\n"
                "f = {'filename': x['name'], 'status': 'added'}\n"
                "print(json.dumps([e['rule'] + e['field'] for e in cs.followup_errors(cat, f, lambda p: x['text'], {x['name'], x['loki']})]))")
        for body, want in ((text, []), (text.replace("disk-grow", "rolling-restart"), [f"V6{name}:playbook"])):
            r = subprocess.run([sys.executable, "-W", "ignore", "-c", code, str(root)], capture_output=True, text=True, timeout=50,
                               input=json.dumps({"name": name, "text": body, "loki": LOKI}))
            self.assertEqual(r.returncode, 0, r.stderr[-600:])
            self.assertEqual(json.loads(r.stdout), want)


class SoulTest(unittest.TestCase):
    def test_every_status_has_a_rule(self):
        soul = (Path(__file__).resolve().parent.parent / "hermes/SOUL.md").read_text(encoding="utf-8")
        part = soul.split("## 자동 사슬", 1)[1].split("\n## ", 1)[0]
        for word in ("OpsVolumeUsageHigh", "`pr_opened`", "`pr_open`", "`too_late`", "`volume_cap`", "`volume_recent`", "`pr_failed`", "merge_how",
                     "`duplicate`·`already_requested`", "status=unchecked", "cleanup_note"):
            self.assertIn(word, part)


if __name__ == "__main__":
    unittest.main()
