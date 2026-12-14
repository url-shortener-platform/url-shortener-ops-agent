"""비상 호출 점검(bin/check-oncall.py) ⑥⑦ 시험: 클러스터 Secret과 Mac 파일 일치, webhook 발송 실패. kubectl은 흉내 낸다."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IRM = "https://oncall.example.grafana.net/integrations/v1/alertmanager/abc/"
HC = "https://hc-ping.com/0f0e0d0c-0000-4000-8000-000000000001"


class FakeQ:
    CTX = "ops-lab"
    AM = "/am"

    def __init__(self, metrics):
        self.metrics = metrics

    def kraw(self, verb, path, body=b""):
        if self.metrics is None:
            raise SystemExit("Alertmanager 요청 실패: 연결 거부")
        return self.metrics


class ClusterRowsTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_oncall_under_test", ROOT / "bin" / "check-oncall.py")
        self.co = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.co)
        self.oc = {"irm-url": IRM, "hc-url": HC}
        self.ok_metrics = 'alertmanager_notifications_failed_total{integration="webhook",reason="serverError"} 0\n' \
                          'alertmanager_notifications_total{integration="webhook"} 33\n'

    def rows(self, secret, metrics):
        if isinstance(secret, BaseException):
            def boom(ctx):
                raise secret
            self.co.secret_values = boom
        else:
            self.co.secret_values = lambda ctx: secret
        return self.co.cluster_rows(None, FakeQ(metrics), self.oc)

    def test_all_same_passes(self):
        rows = self.rows({"irm-url": IRM, "hc-url": HC, "token": "x"}, self.ok_metrics)
        self.assertTrue(all(ok for ok, _ in rows), rows)
        self.assertEqual(len(rows), 3)

    def test_stale_secret_fails_without_value(self):
        rows = self.rows({"irm-url": IRM.replace("abc", "old"), "hc-url": HC}, self.ok_metrics)
        bad = [m for ok, m in rows if not ok]
        self.assertEqual(len(bad), 1)
        self.assertIn("irm-url 파일과 다름", bad[0])
        self.assertIn("target-alerts.py", bad[0])
        self.assertFalse(any("grafana.net" in m or "abc" in m or "old" in m for _, m in rows))  # 값은 출력하지 않음

    def test_missing_key_fails(self):
        rows = self.rows({"irm-url": IRM}, self.ok_metrics)
        self.assertIn("Alertmanager Secret hc-url 없음 → python3 bin/target-alerts.py로 다시 적용",
                      [m for ok, m in rows if not ok])

    def test_secret_read_failure_fails(self):
        rows = self.rows(SystemExit("Secret 조회 실패: forbidden"), self.ok_metrics)
        self.assertIn((False, "Secret 조회 실패: forbidden"), rows)

    def test_failed_webhooks_counted(self):
        m = self.ok_metrics + 'alertmanager_notifications_failed_total{integration="webhook",reason="clientError"} 2\n' \
                              'alertmanager_notifications_failed_total{integration="slack",reason="other"} 5\n'
        rows = self.rows({"irm-url": IRM, "hc-url": HC}, m)
        self.assertIn((False, "Alertmanager webhook 발송 실패 2건(시작 뒤 누적)"), rows)

    def test_metrics_unreachable_fails(self):
        rows = self.rows({"irm-url": IRM, "hc-url": HC}, None)
        self.assertFalse(rows[-1][0])
        self.assertIn("지표 조회 실패", rows[-1][1])

    def test_only_present_files_compared(self):
        self.oc = {"irm-url": IRM}
        rows = self.rows({"irm-url": IRM}, self.ok_metrics)
        self.assertFalse(any("hc-url" in m for _, m in rows))


if __name__ == "__main__":
    unittest.main()
