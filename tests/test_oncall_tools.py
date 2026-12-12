"""비상 호출 툴(oncalltools, 5단계-2)·Alertmanager 비상 호출 경로(target-alerts) 시험. 네트워크 없이 IRM 응답을 흉내 낸다."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class OncallToolTest(base.Base):
    def setUp(self):
        super().setUp()
        self.oc = sys.modules["ops_fake_under_test.oncalltools"]
        self.sent = []
        self.reply = (200, "Ok.")
        self.oc.set_post(lambda body: (self.sent.append(body), self.reply)[1])

    def tearDown(self):
        self.oc.set_post(None)
        super().tearDown()

    def page(self, **kw):
        args = {"action": "trigger", "alertname": "HighErrorRate", "reason": "always_page",
                "summary": "5xx 100% · /items", "goal": "비상 호출"}
        args.update(kw)
        return json.loads(self.oc.page_oncall(args))

    def test_alert_thread_can_page_and_repeat_groups(self):
        self.actor = base.ALERT
        r1 = self.page()
        self.assertTrue(r1["ok"] and r1["sent"], r1)
        r2 = self.page()                       # 10분 안 반복은 보내지 않음
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["sent"])
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0]
        self.assertEqual(body["status"], "firing")
        self.assertTrue(body["groupKey"].startswith("ops-agent/"))
        self.assertEqual(body["alerts"][0]["labels"]["reason"], "always_page")

    def test_resolve_uses_same_group(self):
        self.actor = base.ALERT
        self.page()
        r = self.page(action="resolve")
        self.assertTrue(r["sent"], r)
        self.assertEqual(self.sent[0]["groupKey"], self.sent[1]["groupKey"])
        self.assertEqual(self.sent[1]["status"], "resolved")
        self.assertEqual(self.sent[0]["alerts"][0]["startsAt"], self.sent[1]["alerts"][0]["startsAt"])

    def test_other_thread_other_group(self):
        self.actor = base.ALERT
        self.page()
        self.context.set_provider(lambda: {"actor": base.ALERT, "chat": base.CHAN, "thread": "1764640000.999999",
                                           "message": "1764640000.999999", "platform": "slack"})
        self.page()
        self.assertNotEqual(self.sent[0]["groupKey"], self.sent[1]["groupKey"])

    def test_plain_requester_refused(self):
        self.actor = base.B                    # requester만
        r = self.page(alertname="OpsManualPage", reason="manual")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "forbidden")
        self.assertEqual(self.sent, [])

    def test_admin_manual_page(self):
        self.actor = base.A                    # admin
        self.assertTrue(self.page(alertname="OpsManualPage", reason="manual")["sent"])

    def test_wrong_key_is_loud(self):
        self.actor = base.ALERT
        self.reply = (403, "Integration key was not found. Permission denied.")
        r = self.page()
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "bad_key")
        r2 = self.page()                       # 실패는 기록하지 않으므로 다시 시도한다
        self.assertEqual(len(self.sent), 2)

    def test_input_checks_and_masking(self):
        self.actor = base.ALERT
        self.assertEqual(self.page(alertname="x y")["error"], "bad_request")
        self.assertEqual(self.page(reason="whatever")["error"], "bad_request")
        self.assertEqual(self.page(summary="")["error"], "bad_request")
        self.page(summary="원인 IP 203.0.113.10")
        self.assertNotIn("203.0.113.10", json.dumps(self.sent[-1]))


class AlertmanagerRoutesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OPS_AGENT_HOME"] = self.tmp.name
        spec = importlib.util.spec_from_file_location("target_alerts_oncall", ROOT / "bin" / "target-alerts.py")
        self.ta = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ta)

    def tearDown(self):
        os.environ.pop("OPS_AGENT_HOME", None)
        self.tmp.cleanup()

    def test_no_files_no_routes(self):
        self.assertEqual(self.ta.oncall_files(), {})
        cfg = self.ta.config("C0", "U0")
        self.assertNotIn("irm-oncall", cfg)
        self.assertNotIn("continue: true", cfg)

    def test_irm_route_waits_20m_and_slack_continues(self):
        cfg = self.ta.config("C0", "U0", irm=True)
        slack = cfg.index("- receiver: slack-ops")
        irm = cfg.index("- receiver: irm-oncall")
        self.assertLess(slack, irm)
        self.assertIn("continue: true", cfg[slack:irm])
        self.assertIn("group_wait: 20m", cfg[irm:])
        self.assertIn("url_file: /etc/alertmanager/secrets/alert-sender/irm-url", cfg)
        self.assertNotIn("https://", cfg.split("receivers:")[1].split("slack-ops")[0])  # URL 값은 설정에 없음

    def test_watchdog_route_first(self):
        cfg = self.ta.config("C0", "U0", irm=True, hc=True)
        self.assertLess(cfg.index("receiver: hc-watchdog"), cfg.index("receiver: slack-ops"))
        self.assertIn("repeat_interval: 1m", cfg)

    def test_bad_url_file_refused(self):
        d = Path(self.tmp.name) / "oncall"
        d.mkdir()
        (d / "hc-watchdog.url").write_text("https://example.com/x\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.ta.oncall_files()


if __name__ == "__main__":
    unittest.main()
