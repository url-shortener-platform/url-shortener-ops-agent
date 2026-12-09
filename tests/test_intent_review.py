"""bin/intent-review.py 시험(설계 D2 합격: 어긋난 PR 2건 불일치, 정상 1건 통과). 네트워크 없이 모은 사실(fixture)로 판정한다."""
from __future__ import annotations

import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ir", ROOT / "bin" / "intent-review.py")
ir = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ir)
FX = ROOT / "tests" / "fixtures" / "intent-review"


def load(name):
    return json.loads((FX / f"{name}.json").read_text(encoding="utf-8"))


def verdicts(facts):
    return {r["check"]: r["verdict"] for r in ir.judge(facts)}


class DesignAcceptance(unittest.TestCase):
    def test_normal_passes(self):
        rows = ir.judge(load("normal"))
        self.assertTrue(ir.overall(rows).startswith(ir.OK))

    def test_value_mismatch_caught_even_when_pr_ledger_agree(self):
        v = verdicts(load("mismatch-value"))
        self.assertEqual(v["① 원문↔PR 변경 `rds_instance_class`"], ir.BAD)
        self.assertEqual(ir.overall(ir.judge(load("mismatch-value"))), ir.BAD)

    def test_hidden_extra_key_caught(self):
        v = verdicts(load("mismatch-hidden-key"))
        self.assertEqual(v["① 원문↔PR 변경 `rds_allocated_storage`"], ir.BAD)
        self.assertEqual(v["③ PR 요약↔diff"], ir.BAD)

    def test_fixtures_have_no_ids(self):
        for p in FX.glob("*.json"):
            text = p.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"\b[UC][A-Z0-9]{8,}\b")
            self.assertNotIn("chat_id", text)


class MoreCases(unittest.TestCase):
    def test_extra_file_breaks_scope(self):
        f = load("normal")
        f["files"] = f["files"] + [".github/workflows/x.yml"]
        self.assertEqual(verdicts(f)["② PR 범위"], ir.BAD)

    def test_requested_key_missing_from_pr(self):
        f = load("normal")
        f["request_text"] = "RDS 인스턴스 종류를 db.t4g.micro로, 저장공간은 30GB로 바꿔줘"
        self.assertEqual(verdicts(f)["① 원문↔PR 변경 `rds_allocated_storage`"], ir.BAD)

    def test_no_value_in_request_is_unknown(self):
        f = load("normal")
        f["request_text"] = "RDS 인스턴스 종류 좀 바꿔줘"
        self.assertEqual(verdicts(f)["① 원문↔PR 변경 `rds_instance_class`"], ir.UNK)

    def test_alert_sync_infra(self):
        f = {"kind": "value-pr", "request_text": "에러율 알람 지속 시간 3분으로 바꿔줘", "file": "url-shortener/url-shortener-chart/ops-alerts.json",
             "files": ["url-shortener/url-shortener-chart/ops-alerts.json"], "diff": {"high_error_rate_for": ["2m", "3m"]},
             "summary_rows": {"high_error_rate_for": ["2m", "3m"]}, "ledger_change": {"high_error_rate_for": ["2m", "3m"]},
             "apply": "sync", "merged": True, "infra": {"high_error_rate_for": "3m"}}
        self.assertEqual(ir.overall(ir.judge(f)), ir.OK)
        g = copy.deepcopy(f)
        g["infra"]["high_error_rate_for"] = "2m"   # 병합됐지만 아직 dev·배포 전
        self.assertEqual(verdicts(g)["⑤ 실제 인프라 `high_error_rate_for`"], ir.UNK)
        g["infra"]["high_error_rate_for"] = "10m"  # 다른 경로로 바뀜
        self.assertEqual(verdicts(g)["⑤ 실제 인프라 `high_error_rate_for`"], ir.BAD)
        g["merged"], g["infra"]["high_error_rate_for"] = False, "2m"
        self.assertEqual(verdicts(g)["⑤ 실제 인프라 `high_error_rate_for`"], ir.OK)

    def test_threshold_vs_duration(self):
        self.assertTrue(ir.mentions("에러율 알람 기준 3%로", "high_error_rate_ratio"))
        self.assertFalse(ir.mentions("에러율 알람 기준 3%로", "high_error_rate_for"))
        self.assertEqual(ir.values_in("에러율 알람 기준 3%로", "high_error_rate_ratio"), [0.03])
        self.assertEqual(ir.values_in("지속 시간 5m으로", "high_error_rate_for"), ["5m"])
        self.assertEqual(ir.values_in("저장공간 30GB로", "rds_allocated_storage"), [30])

    def test_mask(self):
        self.assertEqual(ir.mask("<@U0ABCDEFGH1> 10.1.2.3/32 열어줘"), "@사람 [IP 가림] 열어줘")

    def test_non_value_kind_unknown(self):
        f = load("normal")
        f["kind"] = "promote"
        self.assertEqual(verdicts(f)["① 원문↔PR 변경"], ir.UNK)


if __name__ == "__main__":
    unittest.main()
