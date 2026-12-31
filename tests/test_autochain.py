"""자동 사슬 툴(autochain, 5단계-4) 시험. Slack·Alertmanager·IRM·ops-exec를 흉내 낸다."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402
import test_exectools as te  # noqa: E402

FP = "38f5a7fde662f70f"
STARTS = "2026-12-15T04:10:00.000Z"
ALERT_TEXT = (f"<@UAGENT> *🚨 알람 발생: OpsApiMemoryHigh*\n*위치:* url-shortener · ops-lab\n"
              f"*요약:* api 메모리 94%\n*시작:* 13:10:00 KST\n*지문:* `{FP}`")


class AutoChainTest(te.ExecTest):
    """ExecTest의 준비를 쓴다. 물려받은 시험은 아래에서 뺀다(알람 봇 계정으로 다시 돌지 않게)."""

    def setUp(self):
        super().setUp()
        self.ac = sys.modules["ops_fake_under_test.autochain"]
        self.rt = sys.modules["ops_fake_under_test.readtools"]
        self.oc = sys.modules["ops_fake_under_test.oncalltools"]
        self.events = []
        self.first = {"ts": base.THREAD, "user": base.ALERT, "text": ALERT_TEXT}
        self.am = [{"fingerprint": FP, "labels": {"alertname": "OpsApiMemoryHigh", "cluster_id": "ops-lab"}, "status": {"state": "active"},
                    "startsAt": STARTS}]
        self.post_fail = False
        self.slackread.set_fetch(lambda ch, th: [dict(self.first, ts=th)])
        self._get = self.rt._get
        self.rt._get = lambda path, raw=False, cluster=None: self.am

        def post(ch, th, text):
            if self.post_fail:
                raise RuntimeError("channel_not_found")
            self.events.append(("notice", text))
            return "1797308000.000200"
        self.ac.set_post(post)
        self.oc.set_post(lambda body: (self.events.append(("page", body["commonLabels"]["reason"])), (200, "Ok."))[1])
        api = self.fake.api

        def spy(method, path, body=None):
            if path.endswith("ops-run.yml/dispatches"):
                self.events.append(("dispatch", body["inputs"]["request_id"]))
            return api(method, path, body)
        self.gh.exec_api = spy
        self.actor = base.ALERT

    def tearDown(self):
        self.slackread.set_fetch(None)
        self.rt._get = self._get
        self.ac.set_post(None)
        self.oc.set_post(None)
        super().tearDown()

    def chain(self):
        out = self.ac.auto_chain({"goal": "1/3 자동 조치"})
        return json.loads(out)

    def kinds(self):
        return [k for k, _ in self.events]

    def test_notice_then_dispatch_with_alert_fields(self):
        r = self.chain()
        self.assertEqual(r["status"], "queued", r)
        self.assertEqual(self.kinds(), ["notice", "dispatch"], "알림이 조치보다 먼저")
        notice = self.events[0][1]
        for word in ("자동 조치 시작", self.rid(), FP, "OpsApiMemoryHigh", "원상 복구"):
            self.assertIn(word, notice)
        d = self.ledger.load(self.rid())
        self.assertEqual(d["requester"], base.ALERT)
        self.assertEqual(d["exec_request"], {"playbook": "rolling-restart", "args": {"target": "api"}, "origin": "auto-chain",
                                             "alertname": "OpsApiMemoryHigh", "fingerprint": FP, "starts_at": STARTS,
                                             "notice_ts": "1797308000.000200", "cluster": "ops-lab"})
        self.assertIn("*대상:* lab(dev) `ops-lab`\n", notice)

    def test_slack_stored_shortcode_form_with_drill_mark(self):
        """Slack이 돌려주는 실제 모양: 이모지는 :코드:, 훈련 표시가 멘션 뒤에 붙음(12-15 14:47 실물에서 not_firing으로 멈춘 경우)."""
        self.first["text"] = ("<@UAGENT> :test_tube: 훈련 drill-20261215-054203-mem · *:rotating_light: 알람 발생: OpsApiMemoryHigh*\n"
                              f"*위치:* url-shortener · ops-lab\n*요약:* api 메모리 93.02%\n*시작:* 14:46:43 KST\n*지문:* `{FP}`")
        self.assertEqual(self.chain()["status"], "queued")
        self.first["text"] = "*:white_check_mark: 알람 해소: OpsApiMemoryHigh*"
        self.assertEqual(json.loads(self.ac.auto_chain({"goal": "x"}))["error"], "not_firing")  # 해소 글은 조치 안 함

    def test_auto_request_waits_for_possible_suggest_mode(self):
        """제안 모드는 ops-run이 정한다. 유휴 정리가 승인 전에 닫지 않게 늘 승인 대기(50분)로 적는다."""
        self.chain()
        asking = self.ledger.load(self.rid())["asking"]
        self.assertEqual((asking["what"], asking["limit_min"]), ("approval", 50))
        self.assertIn("제안 모드", self.events[0][1])

    def test_user_written_alert_text_does_nothing(self):
        self.first = {"ts": base.THREAD, "user": base.A, "text": ALERT_TEXT}  # 관리자 계정이 알람 모양 글을 씀
        r = self.chain()
        self.assertEqual(r["error"], "not_alert_thread")
        self.assertEqual(self.events, [])
        self.assertIsNone(self.ledger.load(self.rid()))

    def test_called_from_human_reply_still_uses_alert_bot_as_requester(self):
        self.actor = base.A  # 사람 답글 턴에서 불려도 문은 같다
        self.assertEqual(self.chain()["status"], "queued")
        self.assertEqual(self.ledger.load(self.rid())["requester"], base.ALERT)

    def test_table_miss_no_action(self):
        self.first["text"] = ALERT_TEXT.replace("OpsApiMemoryHigh", "KubeJobFailed")
        r = self.chain()
        self.assertEqual(r["status"], "no_action")
        self.assertEqual(self.events, [])

    # ---- 5-6 결정 4: I9는 코드가 바로 호출 ----
    def test_api_down_pages_by_code_at_once(self):
        """준비된 api 파드 0은 재시작하지 않고 바로 부른다(6단계-3g 결정). 풀린 알람이면 부르지 않는다."""
        self.first["text"] = ALERT_TEXT.replace("OpsApiMemoryHigh", "OpsApiDown")
        self.am = [dict(self.am[0], labels={"alertname": "OpsApiDown", "cluster_id": "ops-lab"})]
        r = self.chain()
        self.assertEqual((r["status"], r["paged"], r["card"]), ("paged", True, "api 전체 다운"), r)
        self.assertEqual(self.events, [("page", "always_page")])
        self.am[0]["status"] = {"state": "resolved"}
        self.assertEqual(self.chain()["error"], "not_active")
        self.assertEqual(self.kinds(), ["page"])

    def i9(self):
        self.first["text"] = ALERT_TEXT.replace("OpsApiMemoryHigh", "HighErrorRate")
        self.am = [dict(self.am[0], labels={"alertname": "HighErrorRate"})]

    def test_i9_pages_by_code_once_without_action(self):
        self.i9()
        r = self.chain()
        self.assertEqual((r["status"], r["paged"], r["card"]), ("paged", True, "I9"), r)
        self.assertEqual(self.events, [("page", "always_page")], "조치·시작 알림 없이 호출만")
        self.assertIsNone(self.ledger.load(self.rid()))
        # 같은 지문·시작 시각이 다른 스레드에서 다시 와도(Alertmanager 반복 알림) 한 번만
        other = "1797309999.000100"
        self.context.set_provider(lambda: {"actor": base.ALERT, "chat": base.CHAN, "thread": other, "message": other,
                                           "platform": "slack"})
        self.assertEqual(self.chain()["status"], "duplicate")
        self.assertEqual(self.kinds(), ["page"])

    def test_i9_resolved_alert_no_page(self):
        self.i9()
        self.am = [dict(self.am[0], status={"state": "suppressed"})]
        self.assertEqual(self.chain()["error"], "not_active")
        self.assertEqual(self.events, [])

    def test_i9_pages_even_if_alertmanager_unreadable(self):
        self.i9()
        def boom(path, raw=False):
            raise RuntimeError("down")
        self.rt._get = boom
        self.assertEqual(self.chain()["status"], "paged")
        self.assertEqual(self.kinds(), ["page"])

    def test_i9_user_written_text_no_page(self):
        self.i9()
        self.first["user"] = base.A
        self.assertEqual(self.chain()["error"], "not_alert_thread")
        self.assertEqual(self.events, [])

    # ---- 5-6 결정 2: 60분 안 세 번째 재발은 알림·조치 없이 호출 ----
    def ledger_with(self, minutes_ago, playbook="rolling-restart", key="api", login="github-actions[bot]", **more):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        cs = []
        for i, m in enumerate(minutes_ago):
            rec = {"rid": f"op-prev{i:04d}", "run": str(100 + i), "playbook": playbook, "key": key,
                   "at": (now - dt.timedelta(minutes=m)).isoformat(), **more}
            cs.append({"user": {"login": login}, "body": f"<!-- ops-run-ledger:{json.dumps(rec)} -->x"})
        inner = self.gh.exec_api

        def api(method, path, body=None):
            if "labels=ops-run-ledger" in path:
                return 200, [{"number": 50, "title": "[ops-run 실행 장부]"}]
            if "/issues/50/comments" in path:
                self.events.append(("ledger", path.split("since=")[1][:4]))
                return 200, cs
            return inner(method, path, body)
        self.gh.exec_api = api

    def test_third_recurrence_pages_without_notice_or_action(self):
        self.ledger_with([50, 20])
        r = self.chain()
        self.assertEqual((r["status"], r["paged"]), ("recurrence_limit", True), r)
        self.assertEqual([k for k in self.kinds() if k != "ledger"], ["page"])
        self.assertEqual(self.events[-1], ("page", "repeat_limit"))
        self.assertIsNone(self.ledger.load(self.rid()))

    def test_two_recent_or_old_runs_still_act(self):
        self.ledger_with([50])
        self.assertEqual(self.chain()["status"], "queued")
        self.assertIn("dispatch", self.kinds())

    def test_old_other_or_forged_runs_do_not_count(self):
        self.ledger_with([70, 65])
        self.assertEqual(self.chain()["status"], "queued")

    def test_forged_ledger_comment_ignored(self):
        self.ledger_with([5, 6], login="someone")
        self.assertEqual(self.chain()["status"], "queued")

    def test_unreadable_ledger_falls_back_to_ops_run(self):
        inner = self.gh.exec_api
        self.gh.exec_api = lambda m, p, b=None: (500, None) if "ops-run-ledger" in p else inner(m, p, b)
        self.assertEqual(self.chain()["status"], "queued", "ops-run check가 같은 검사로 다시 거른다")

    def test_inactive_or_mismatched_alert_does_nothing(self):
        for am in ([], [dict(self.am[0], status={"state": "suppressed"})], [dict(self.am[0], fingerprint="0" * 16)],
                   [dict(self.am[0], labels={"alertname": "OpsTargetDown"})]):
            self.am = am
            self.assertEqual(self.chain()["error"], "not_active")
        self.assertEqual(self.events, [])

    def test_resolved_or_fingerprintless_text(self):
        self.first["text"] = "*✅ 알람 해소: OpsApiMemoryHigh*"
        self.assertEqual(self.chain()["error"], "not_firing")
        self.first["text"] = ALERT_TEXT.split("\n*지문")[0]
        self.assertEqual(self.chain()["error"], "no_fingerprint")
        self.assertEqual(self.events, [])

    def test_notice_failure_zero_actions_and_page(self):
        self.post_fail = True
        r = self.chain()
        self.assertEqual(r["error"], "notice_failed")
        self.assertTrue(r["paged"])
        self.assertEqual(self.kinds(), ["page"])
        self.assertEqual(self.fake.run_dispatches, [])

    def test_same_fingerprint_twice_one_action(self):
        self.assertEqual(self.chain()["status"], "queued")
        self.assertEqual(self.chain()["status"], "already_requested")  # 같은 스레드
        other = "1764640222.000100"
        self.context.set_provider(lambda: {"actor": base.ALERT, "chat": base.CHAN, "thread": other, "message": other,
                                           "platform": "slack"})
        r = self.chain()                                                   # Alertmanager 반복 알림 = 새 스레드
        self.assertEqual(r["status"], "duplicate")
        self.assertEqual(self.kinds().count("dispatch"), 1)
        self.assertEqual(self.kinds().count("notice"), 1)

    def finish(self, body):
        self.chain()
        self.fake.comments = [te.c("<!-- ops-run-claim:555 -->▶️ 실행 시작 · run 555 · x"), te.c(body + " · run 555 · x")]
        self.events.clear()
        return self.call("ops_exec_run_status", goal="3/3 결과")

    def test_verify_failure_pages_in_code(self):
        r = self.finish("❌ 실행 끝: 실패(조치는 성공, 복구 검증 실패 `alert:OpsApiMemoryHigh`)")
        self.assertEqual((r["status"], r["paged"], r["page_reason"]), ("failed", True, "verify_failed"))
        self.assertEqual(self.events, [("page", "verify_failed")])

    def test_limit_rejection_pages_repeat_limit(self):
        r = self.finish("🚫 조치 직전 검사에서 멈춤: 같은 대상(target=api) 60분 2회 상한을 넘음. 화면 승인이 필요함. 조치 0회")
        self.assertEqual((r["status"], r["page_reason"]), ("rejected", "repeat_limit"))

    def test_duplicate_rejection_and_success_do_not_page(self):
        r = self.finish(f"🚫 조치 직전 검사에서 멈춤: 같은 알람(지문 {FP})은 이미 조치함(run 554). 조치 0회")
        self.assertEqual(r["status"], "rejected")
        self.assertNotIn("paged", r)
        self.assertEqual(self.events, [])

    def test_suggest_mode_rejected_by_person_no_page_but_expiry_pages(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        self.assertIsNone(ex.page_reason("rejected", "조치 직전 검사에서 멈춤: 화면 승인 거절(aa). 조치 0회"))
        self.assertEqual(ex.page_reason("rejected", "화면 승인 만료(30분 안에 승인 없음, exec-gate run 취소)"), "action_failed")

    def test_alert_gone_before_action_does_not_page(self):
        """prod: 조치 직전에 알람이 풀려 있으면 조치 0회·호출 없음(6단계-3g). 다른 이유의 멈춤은 그대로 부른다."""
        r = self.finish("🚫 조치 직전 검사에서 멈춤: 알람이 이미 풀림(또는 묵음) — 조치할 것이 없음. 조치 0회")
        self.assertEqual(r["status"], "rejected")
        self.assertNotIn("paged", r)
        self.assertEqual(self.events, [])
        ex = sys.modules["ops_fake_under_test.exectools"]
        self.assertEqual(ex.page_reason("rejected", "시작 전 확인 결과가 없음"), "action_failed")
        self.assertEqual(ex.page_reason("failed", "실행 끝: 실패(알람이 이미 풀림)"), "action_failed", "실패는 문구와 상관없이 부른다")

    def test_success_does_not_page(self):
        r = self.finish("✅ 실행 끝: 성공 · 복구 검증 통과 `probe=60/60 alerts=0/2 samples=3/3 logs=0`")
        self.assertEqual(r["status"], "success")
        self.assertNotIn("paged", r)

    def test_human_request_failure_does_not_auto_page(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        self.assertEqual(ex._page_if_auto({"exec_request": {"playbook": "rolling-restart"}}, "failed", "x", "s"), {})



for _name in dir(te.ExecTest):
    if _name.startswith("test_") and _name not in AutoChainTest.__dict__:
        setattr(AutoChainTest, _name, None)


def ops_exec():
    """대조할 ops-exec 체크아웃(6단계-3g 작업 트리가 있으면 그쪽). 없으면 None."""
    return next((p for n in ("exec-s6-3g", "ops-exec") if (p := Path.home() / "dev" / n) and (p / "playbooks/catalog.json").exists()), None)


def catalog_text(root):
    """대조할 카탈로그. 체크아웃이 원격 main보다 뒤처지기만 했으면 원격 main 것을 읽는다: 실제로 도는 것은 main이다.
    앞서 있거나 갈라졌으면(작업 중) 체크아웃 것을 그대로 본다."""
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    behind = git("merge-base", "--is-ancestor", "HEAD", "origin/main").returncode == 0
    clean = git("diff", "--quiet", "HEAD", "--", "playbooks/catalog.json").returncode == 0
    if behind and clean:
        shown = git("show", "origin/main:playbooks/catalog.json")
        if shown.returncode == 0:
            return shown.stdout
    return (root / "playbooks/catalog.json").read_text(encoding="utf-8")


class ContractTest(unittest.TestCase):
    """Hermes가 쓴 글을 실제 ops-run 코드가 받아들이고, 다른 클러스터의 글은 거절한다."""

    def setUp(self):
        root = ops_exec()
        if not root or "first_post_problem" not in (root / "scripts/opsrun.py").read_text(encoding="utf-8"):
            self.skipTest("6단계-3g ops-exec 체크아웃 없음")
        sys.path.insert(0, str(root / "scripts"))
        self.addCleanup(sys.path.remove, str(root / "scripts"))
        import opsrun
        self.R = opsrun
        base.Base  # noqa: B018
        self.ac, self.cl = sys.modules["ops_fake_under_test.autochain"], sys.modules["ops_fake_under_test.clusters"]

    def test_notice_names_the_cluster_ops_run_checks(self):
        auto = {"notice_ts": "1.2", "fingerprint": FP}
        for name, row in self.ac.TABLE.items():
            for c in self.cl.ALL.values():
                text = self.ac.notice_text("op-0000aaaa", name, row, FP, c)
                msg = [{"ts": "1.2", "user": "UAGENT", "text": text}]
                for want in self.cl.ALL:
                    got = self.R.notice_problem(msg, auto, "UAGENT", "op-0000aaaa", want)
                    self.assertEqual(got is None, want == c.id, (name, c.id, want, got))

    def test_not_active_wording(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        why = self.R.pre_problem("urlshortener", "inactive", "", "")
        body = f"🚫 조치 직전 검사에서 멈춤: {why}. 조치 0회 · run 555 · x"
        state, got = ex.judge([{"user": {"login": ex.BOT}, "body": body}], "555")
        self.assertEqual((state, ex.page_reason(state, got)), ("rejected", None))

    def test_every_other_stop_pages(self):
        """ops-run이 조치 없이 멈추며 남기는 글마다 Hermes가 끝으로 읽고 비상 호출한다(풀림·중복·사람의 거절만 빼고)."""
        ex, R = sys.modules["ops_fake_under_test.exectools"], self.R
        whys = [R.pre_problem("urlshortener", "unknown", "", ""), "접수한 뒤 요청 내용이 바뀜", "알람 시작 시각이 스레드 첫 글과 다름"]
        notes = [f"🚫 조치 직전 검사에서 멈춤: {w}. 조치 0회" for w in whys] + [
            R.finish_plan("", "", "skipped", "", "", check="failure")[1], R.finish_plan("true", "", "skipped", "", "")[1],
            R.finish_plan("true", "", "failure", "", "")[1],
            R.finish_plan("true", "", "skipped", "", "", screen="true", gate="failure")[1]]
        for n in notes:
            body = f"{n} · run 555 · x"
            accept = {"user": {"login": ex.BOT}, "body": "<!-- ops-run-accept:555 -->⏳ 정해진 실행 접수 · run 555 · x"}
            state, got = ex.judge([accept, {"user": {"login": ex.BOT}, "body": body}], "555")
            self.assertEqual((state, ex.page_reason(state, got)), ("rejected", "action_failed"), n)

    def test_alert_start_line_is_readable(self):
        """알람 글의 시작 시각 줄(bin/target-alerts.py)을 ops-run이 읽는다. 못 읽으면 자동 조치가 모두 거절된다."""
        m = re.search(r"시작:\*.*", ALERT_TEXT)
        self.assertIsNotNone(m, ALERT_TEXT)
        self.assertIsNotNone(self.R.post_start(ALERT_TEXT, "1797308000.000200"))


class TableTest(unittest.TestCase):
    def test_matches_ops_exec_catalog_when_checked_out(self):
        root = ops_exec()
        if not root:
            self.skipTest("ops-exec 체크아웃 없음")
        book = json.loads(catalog_text(root))
        cat = book.get("auto_chain") or {}
        if not cat:
            self.skipTest("이 체크아웃에는 auto_chain 표가 아직 없음")
        base.Base  # noqa: B018  모듈을 불러 플러그인을 올린다
        ac = sys.modules["ops_fake_under_test.autochain"]
        mine = {k: (v["card"], v["playbook"], v["args"], v["revert"], sorted(v["clusters"])) for k, v in ac.TABLE.items()}
        theirs = {k: (v["card"], v["playbook"], v["args"], v["revert"], sorted(v.get("clusters", ["ops-lab"])))
                  for k, v in cat.items() if not k.startswith("_")}
        self.assertEqual(mine, theirs)
        ex = sys.modules["ops_fake_under_test.exectools"]
        where = lambda d: {k: sorted(v.get("clusters", ["ops-lab"])) for k, v in d.items() if k in ex.PLAYBOOKS}  # noqa: E731
        self.assertEqual(where(ex.PLAYBOOKS), where(book["playbooks"]))



class AlertTemplateTest(unittest.TestCase):
    def test_alert_text_carries_fingerprint_line_the_tool_reads(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("target_alerts_fp", root / "bin" / "target-alerts.py")
        ta = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ta)
        cfg = ta.config("C1", "UAGENT")
        self.assertIn("*지문:* `{{ (index (or .Alerts.Firing .Alerts) 0).Fingerprint }}`", cfg)
        self.assertNotIn("(index .Alerts 0)", cfg, "해소된 알람이 섞인 묶음에서 풀린 알람을 가리키면 조치가 빠진다")
        for k in ("title", "title_link", "text"):  # 빈 문자열은 설정을 다시 쓸 때 지워져 Slack 기본값이 되살아난다
            self.assertIn(f"\n        {k}: '{{{{ \"\" }}}}'\n", cfg)
        base.Base  # noqa: B018
        ac = sys.modules.get("ops_fake_under_test.autochain")
        if ac:
            self.assertEqual(ac.FP_RE.search(ALERT_TEXT).group(1), FP)


if __name__ == "__main__":
    unittest.main()
