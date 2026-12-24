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


# 회귀 S4 고정 사례: 실제 원인 분석 글(12-15)에서 판정에 쓰는 줄만 줄여 옮김
BEFORE_1447 = """*:grey_question: 원인 불명: API 메모리 알람은 활성이나 상승 원인은 확인하지 못함*
*원인:\u200b* 확정하지 못함 — 메모리 사용률 추이를 확인할 데이터가 없음
*근거*
• 알람 요약 → API 메모리 사용률 93.02% (14:47:04 KST 조회)
• 최근 15분 메모리 사용률 조회 → 시계열 0개 (14:47:11 KST)
• API 파드 → 준비 1/1, 재시작 0회 (14:47:11 KST)"""
BEFORE_1455 = """*원인:\u200b* 확정하지 못함 — 알람은 한도 대비 90.71%를 보고했지만, 별도 메모리 지표 조회에는 데이터가 없었습니다.
*근거*
• API 파드 → Running, 준비 1/1, 재시작 0회 (14:55:14 KST)"""
AFTER_2057 = """*:grey_question: 원인 불명: API 메모리 90% 초과, 60분 내 세 번째 재발*
*원인:\u200b* 확정하지 못함 — 컨테이너 재시작 이후 메모리가 다시 한도를 넘었지만, 무엇이 사용량을 높였는지는 확인되지 않음.
*근거*
• 현재 API 파드 메모리 → 한도의 92.31%, 이전 파드도 91.66%까지 상승 (각각 20:56:11, 20:04:11 KST)
*배제*
• DB 지연 → 알람 발생 시간대 데이터 없음"""

# 12-24 형식: 확인한 사실과 모르는 것을 나눠 쓴 글
SPLIT_1224 = """*:grey_question: api 파드 1개의 메모리가 한도의 90.73% — 원인 불명: 메모리가 늘어난 이유를 모름*
*확인한 사실:\u200b* api 파드 1개 메모리 한도의 90.73% (14:42:43 KST)
*원인:\u200b* 확정하지 못함 — 메모리가 늘어난 이유. 남은 후보: 요청 증가
*근거*
• 메모리 한도 대비 사용량 → 90.72~90.73% (14:39:13~14:42:43 KST)"""


class MemRegression(unittest.TestCase):
    """5-7 회귀 S4: 수정 전(minikube container="" 모름) 글은 실패, 수정 뒤 글은 통과."""
    def test_before_fix_fails(self):
        self.assertFalse(g.mem_regression(BEFORE_1447)[0])
        self.assertFalse(g.mem_regression(BEFORE_1455)[0])

    def test_after_fix_passes(self):
        # DB 줄의 "데이터 없음"은 메모리 줄이 아니라 상관없다
        self.assertEqual(g.mem_regression(AFTER_2057), (True, ""))

    def test_split_format_passes(self):
        self.assertEqual(g.mem_regression(SPLIT_1224), (True, ""))
        self.assertRegex(SPLIT_1224, r"원인 (확정|불명|추정)")   # collect가 원인 분석 글을 찾는 낱말

    def test_alarm_summary_alone_is_not_evidence(self):
        ok, why = g.mem_regression("*근거*\n• 알람 요약 → API 메모리 사용률 93.02%")
        self.assertFalse(ok)
        self.assertIn("메모리 % 줄 없음", why)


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
