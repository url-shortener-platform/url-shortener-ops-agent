"""자동 사슬 툴(autochain, 5단계-4) 시험. Slack·Alertmanager·IRM·ops-exec를 흉내 낸다."""
from __future__ import annotations

import json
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
        self.am = [{"fingerprint": FP, "labels": {"alertname": "OpsApiMemoryHigh"}, "status": {"state": "active"},
                    "startsAt": STARTS}]
        self.post_fail = False
        self.slackread.set_fetch(lambda ch, th: [dict(self.first, ts=th)])
        self._get = self.rt._get
        self.rt._get = lambda path, raw=False: self.am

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
                                             "notice_ts": "1797308000.000200"})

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
        self.first["text"] = ALERT_TEXT.replace("OpsApiMemoryHigh", "HighErrorRate")
        r = self.chain()
        self.assertEqual(r["status"], "no_action")
        self.assertEqual(self.events, [])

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


class TableTest(unittest.TestCase):
    def test_matches_ops_exec_catalog_when_checked_out(self):
        path = Path.home() / "dev" / "ops-exec" / "playbooks" / "catalog.json"
        if not path.exists():
            self.skipTest("ops-exec 체크아웃 없음")
        cat = json.loads(path.read_text(encoding="utf-8")).get("auto_chain") or {}
        if not cat:
            self.skipTest("이 체크아웃에는 auto_chain 표가 아직 없음")
        base.Base  # noqa: B018  모듈을 불러 플러그인을 올린다
        ac = sys.modules["ops_fake_under_test.autochain"]
        mine = {k: (v["card"], v["playbook"], v["args"], v["revert"]) for k, v in ac.TABLE.items()}
        theirs = {k: (v["card"], v["playbook"], v["args"], v["revert"]) for k, v in cat.items() if not k.startswith("_")}
        self.assertEqual(mine, theirs)



class AlertTemplateTest(unittest.TestCase):
    def test_alert_text_carries_fingerprint_line_the_tool_reads(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("target_alerts_fp", root / "bin" / "target-alerts.py")
        ta = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ta)
        cfg = ta.config("C1", "UAGENT")
        self.assertIn("*지문:* `{{ (index .Alerts 0).Fingerprint }}`", cfg)
        base.Base  # noqa: B018
        ac = sys.modules.get("ops_fake_under_test.autochain")
        if ac:
            self.assertEqual(ac.FP_RE.search(ALERT_TEXT).group(1), FP)


if __name__ == "__main__":
    unittest.main()
