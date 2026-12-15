"""5-7 채점기(bin/drill-grade.py)의 순수 함수 시험. Slack·파일은 읽지 않는다."""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("drill_grade", ROOT / "bin" / "drill-grade.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)


def facts(**kw):
    f = {"card": "I8", "agent_replies": 3, "result": None, "approval": False, "start_notice": False,
         "page_reason": None, "firing_min": 5, "results": 0, "paged": False, "evidence": False, "rca": True,
         "page_delay_s": None}
    f.update(kw)
    return f


class Gaps(unittest.TestCase):
    def test_bounds_and_wait_are_skipped(self):
        intents = [(0, "ops_alerts"), (3, "ops_auto_chain"), (8, "ops_wait"), (400, "ops_prom_query"),
                   (405, "ops_k8s_status"), (900, "ops_exec_run_status")]
        # 600초에 ▶ 이어보기 → 405→900 간격은 뺀다. ops_wait 뒤 8→400도 뺀다.
        self.assertEqual(g.line_gaps(intents, [600]), [3, 5, 5])

    def test_p95(self):
        self.assertIsNone(g.p95([]))
        self.assertEqual(g.p95([1, 2, 3, 100]), 100)
        self.assertEqual(g.p95(list(range(1, 101))), 95)


class PageReason(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(g.page_reason(["*비상 호출:* 보냄(코드, `always_page`)"]), "always_page")
        self.assertEqual(g.page_reason(["*비상 호출:* 보냄(자동, 재발 상한)"]), "repeat_limit")
        self.assertEqual(g.page_reason([":pager: 비상 호출 보냄(action_failed)"]), "action_failed")
        self.assertIsNone(g.page_reason(["*비상 호출:* 안 함"]))


class Classify(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(g.classify(facts(result="pass")), "success")
        self.assertEqual(g.classify(facts(result="pass", approval=True)), "suggest_pass")
        self.assertEqual(g.classify(facts(result="fail", page_reason="action_failed")), "action_fail_page")
        self.assertEqual(g.classify(facts(page_reason="repeat_limit")), "repeat_limit_page")
        # 시작 알림이 나갔는데 결과가 없으면 상한 호출로 치지 않는다
        self.assertEqual(g.classify(facts(page_reason="repeat_limit", start_notice=True)), "other")
        self.assertEqual(g.classify(facts(card="I9", page_reason="always_page")), "immediate_page")
        self.assertEqual(g.classify(facts(card="I9", agent_replies=0, firing_min=27)), "floor_page")
        self.assertEqual(g.classify(facts(card="I9", agent_replies=0, firing_min=12)), "no_agent")
        self.assertEqual(g.classify(facts(result="pass", duplicate_of="21:24:28")), "duplicate")


class RowOk(unittest.TestCase):
    def test_success_needs_evidence_one_result_no_page(self):
        row = {"card": "I8", "want": "success"}
        ok = facts(path="success", result="pass", results=1, evidence=True)
        self.assertEqual(g.row_ok(row, ok), (True, ""))
        self.assertFalse(g.row_ok(row, dict(ok, evidence=False))[0])
        self.assertFalse(g.row_ok(row, dict(ok, results=2))[0])
        self.assertFalse(g.row_ok(row, dict(ok, paged=True))[0])

    def test_immediate_page_within_a_minute(self):
        row = {"card": "I9", "want": "immediate_page"}
        f = facts(card="I9", path="immediate_page", paged=True, page_delay_s=6.0)
        self.assertTrue(g.row_ok(row, f)[0])
        self.assertFalse(g.row_ok(row, dict(f, page_delay_s=120.0))[0])
        self.assertFalse(g.row_ok(row, dict(f, rca=False))[0])

    def test_wrong_path(self):
        self.assertEqual(g.row_ok({"card": "I8", "want": "success"}, facts(path="other")), (False, "경로 other"))


class Parse(unittest.TestCase):
    def test_start_iso(self):
        self.assertEqual(g.start_iso("*시작:* 21:24:13 KST / *지문:* `x`", dt.date(2026, 12, 15)), "2026-12-15T12:24:13")
        self.assertIsNone(g.start_iso("시작 없음", dt.date(2026, 12, 15)))

    def test_group_key_matches_oncalltools(self):
        self.assertEqual(g.group_key("OpsTargetDown", "1797333898.919599"), "ops-agent/287ad2d20fd5a169")

    def test_duplicates(self):
        fs = [{"alertname": "A", "fp": "f", "starts": "s", "slack_alert_at": "1", "gaps": [3], "line_gap_p95_s": 3},
              {"alertname": "A", "fp": "f", "starts": "s", "slack_alert_at": "2", "gaps": [300], "line_gap_p95_s": 300},
              {"alertname": "A", "fp": "f", "starts": "t", "slack_alert_at": "3", "gaps": [], "line_gap_p95_s": None}]
        g.mark_duplicates(fs)
        self.assertNotIn("duplicate_of", fs[0])
        self.assertEqual((fs[1]["duplicate_of"], fs[1]["path"], fs[1]["gaps"]), ("1", "duplicate", []))
        self.assertNotIn("duplicate_of", fs[2])


if __name__ == "__main__":
    unittest.main()
