"""LLM 상한·장애 때 비상 호출(5단계-8, hermes/plugins/ops-fake/llmguard.py). Hermes 없이 훅 함수를 직접 부른다."""
from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

ALARM_TEXT = "<@UHERMES> 🧪 *🚨 알람 발생: OpsApiMemoryHigh*\n시작 13:45:00 KST · api 메모리 90% 초과"


class LlmGuardTest(base.Base):
    def setUp(self):
        super().setUp()
        self.g = sys.modules["ops_fake_under_test.llmguard"]
        self.oc = sys.modules["ops_fake_under_test.oncalltools"]
        self.sent = []
        self.oc.set_post(lambda body: (self.sent.append(body), (200, "ok"))[1])
        self.usd = 1.0
        self.g.set_spend(lambda: self.usd)
        self.actor = base.ALERT  # 알람 봇이 시작한 턴

    def tearDown(self):
        self.g.OUTAGE_SEC, self.g.EXTEND_MAX = 90.0, 3
        self.oc.set_post(None)
        self.g.set_spend(None)
        super().tearDown()

    def pages(self):
        return [(b["commonLabels"]["alertname"], b["commonLabels"]["reason"], b["commonAnnotations"]["summary"])
                for b in self.sent if b["status"] == "firing"]

    # 상한
    def test_under_cap_passes(self):
        self.assertIsNone(self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1"))
        self.assertEqual(self.sent, [])

    def test_cap_reached_blocks_and_pages_alarm_turn(self):
        self.usd = 10.2
        r = self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.assertEqual(r["action"], "block")
        self.assertIn("상한", r["message"])
        p = self.pages()
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0][:2], ("OpsApiMemoryHigh", "llm_unavailable"))
        self.assertEqual(self.sent[0]["groupKey"], self.oc.group_key("OpsApiMemoryHigh", base.THREAD))  # 같은 스레드·알람 그룹
        self.g.post_llm_call(turn_id="t1")  # 막힌 턴이 끝나도 두 번 부르지 않는다
        self.assertEqual(len(self.pages()), 1)

    def test_cap_reached_on_resolved_post_blocks_without_page(self):
        self.usd = 10.5
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t0")  # 같은 스레드 알람(호출 1)
        r = self.g.pre_llm_call(user_message="🧪 *✅ 알람 해소: OpsApiMemoryHigh*", turn_id="t1")
        self.assertEqual(r["action"], "block")
        self.assertEqual(len(self.pages()), 1)

    def test_cap_reached_human_turn_blocks_without_page(self):
        self.usd = 11
        self.actor = base.A
        self.assertEqual(self.g.pre_llm_call(user_message="앱 정상이야?", turn_id="t1")["action"], "block")
        self.assertEqual(self.sent, [])

    def test_spend_unreadable_does_not_block(self):
        self.g.set_spend(lambda: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
        self.assertIsNone(self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1"))

    def test_cap_env(self):
        import os
        os.environ["OPS_LLM_CAP_USD"] = "1"
        try:
            self.usd = 1.5
            self.assertEqual(self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")["action"], "block")
        finally:
            os.environ.pop("OPS_LLM_CAP_USD")

    def test_spend_reads_state_db_like_llm_spend(self):
        import os
        db = Path(self.tmp) / "state.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE sessions (started_at REAL, estimated_cost_usd REAL)")
        import datetime as dt
        start = dt.datetime(2026, 12, 11, tzinfo=dt.timezone(dt.timedelta(hours=9))).timestamp()
        con.executemany("INSERT INTO sessions VALUES (?, ?)", [(start - 10, 5.0), (start + 10, 1.25), (start + 99, None), (start + 20, 0.5)])
        con.commit()
        con.close()
        os.environ["OPS_LLM_STATE_DB"] = str(db)
        try:
            self.g.set_spend(None)
            self.assertAlmostEqual(self.g.spend(), 1.75)
        finally:
            os.environ.pop("OPS_LLM_STATE_DB")

    # 장애
    def wait_pages(self, n, timeout=2.0):
        import time
        t0 = time.time()
        while len(self.pages()) < n and time.time() - t0 < timeout:
            time.sleep(0.02)
        return self.pages()

    def test_retry_then_success_no_page(self):
        self.g.OUTAGE_SEC = 0.1
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="server_error", retryable=True, retry_count=0, max_retries=3)
        self.g.post_api_request(turn_id="t1")
        import time
        time.sleep(0.3)
        self.g.post_llm_call(turn_id="t1")
        self.assertEqual(self.sent, [])

    def test_exhausted_retries_page_without_turn_end(self):
        """재시도 소진으로 턴이 끝나면 post_llm_call이 안 불린다(v0.23.5 early_result). 타이머가 부른다."""
        self.g.OUTAGE_SEC = 0.1
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        for i in range(3):
            self.g.api_request_error(turn_id="t1", reason="overloaded", retryable=True, retry_count=i, max_retries=3)
        self.assertEqual(self.sent, [])  # 재시도 중에는 부르지 않는다
        p = self.wait_pages(1)
        self.assertEqual(len(p), 1)
        self.assertIn("overloaded", p[0][2])
        self.assertEqual(p[0][:2], ("OpsApiMemoryHigh", "llm_unavailable"))
        import time
        time.sleep(0.2)
        self.assertEqual(len(self.pages()), 1)

    def test_error_after_success_starts_new_watch(self):
        self.g.OUTAGE_SEC = 0.1
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="timeout")
        self.g.post_api_request(turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="auth")
        self.assertEqual(len(self.wait_pages(1)), 1)

    def test_slow_retry_in_flight_extends_then_succeeds(self):
        import time
        self.g.OUTAGE_SEC = 0.1
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="overloaded")
        self.g.pre_api_request(turn_id="t1")  # 느린 재시도 시작
        time.sleep(0.25)
        self.assertEqual(self.sent, [])
        self.g.post_api_request(turn_id="t1")
        time.sleep(0.3)
        self.assertEqual(self.sent, [])

    def test_stuck_request_pages_after_extend_limit(self):
        self.g.OUTAGE_SEC, self.g.EXTEND_MAX = 0.05, 2
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="timeout")
        self.g.pre_api_request(turn_id="t1")  # 끝나지 않는 요청
        self.assertEqual(len(self.wait_pages(1)), 1)

    def test_turn_end_with_unresolved_error_pages_now(self):
        self.g.OUTAGE_SEC = 60
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="billing", retryable=False)
        self.g.post_llm_call(turn_id="t1")
        self.assertEqual(len(self.pages()), 1)

    def test_followup_turn_in_alarm_thread_keeps_alertname(self):
        """같은 알람 스레드의 다음 턴(알람 봇 해소 글 등)은 글에 이름이 없어도 처음 이름으로 부른다."""
        self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.g.post_llm_call(turn_id="t1")
        self.g.pre_llm_call(user_message="추가 정보", turn_id="t2")
        self.g.api_request_error(turn_id="t2", reason="billing", retryable=False)
        self.g.post_llm_call(turn_id="t2")
        self.assertEqual(self.pages()[0][0], "OpsApiMemoryHigh")

    def test_page_failure_is_said_in_block_message(self):
        self.oc.set_post(lambda body: (403, "forbidden"))
        self.usd = 10.5
        r = self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.assertIn("비상 호출도 실패", r["message"])

    def test_human_turn_error_no_page(self):
        self.actor = base.A
        self.g.pre_llm_call(user_message="앱 정상이야?", turn_id="t1")
        self.g.api_request_error(turn_id="t1", reason="billing", retryable=False)
        self.g.post_llm_call(turn_id="t1")
        self.assertEqual(self.sent, [])

    def test_hooks_never_raise(self):
        self.oc.set_post(lambda body: (_ for _ in ()).throw(RuntimeError("down")))
        self.usd = 99
        r = self.g.pre_llm_call(user_message=ALARM_TEXT, turn_id="t1")
        self.assertEqual(r["action"], "block")
        self.assertIn("실패", r["message"])
        self.g.api_request_error(turn_id="t1", reason="billing", retryable=False)
        self.g.post_llm_call(turn_id="t1")
        self.g.post_llm_call(turn_id=None)

    # 80% 알림
    def test_budget_note_once_a_day(self):
        self.usd = 7.9
        self.assertIsNone(self.hooks.transform_llm_output(response_text="분석 끝"))
        self.usd = 8.1
        g = sys.modules["ops_fake_under_test.llmguard"]
        g._spend_cache.update(at=0.0)
        out = self.hooks.transform_llm_output(response_text="분석 끝")
        self.assertIn("$8.10 / 상한 $10(81%)", out)
        g._spend_cache.update(at=0.0)
        self.assertIsNone(self.hooks.transform_llm_output(response_text="분석 끝"))  # 오늘은 한 번만
        (Path(self.tmp) / "llm-note.json").unlink()
        g._spend_cache.update(at=0.0)
        self.assertIsNone(self.hooks.transform_llm_output(response_text=g.BLOCK_HEAD + "(추정 $10)"))  # 막기 글에는 안 붙임


if __name__ == "__main__":
    unittest.main()
