"""쉬는 시간 묵음(bin/oncall-quiet.py, 5단계-2) 시험. Alertmanager·Healthchecks를 흉내 내고 네트워크·kubectl은 쓰지 않는다.

12-12 결함 회귀: 깨어 있을 때 on을 켜면 Watchdog 핑이 pause를 풀었다 → Watchdog silence를 pause보다 먼저 만든다.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UUID = "0f0e0d0c-0000-4000-8000-000000000001"


class FakeWorld:
    """Alertmanager silence 목록과 Healthchecks 체크 하나. calls에 순서대로 남긴다."""

    def __init__(self):
        self.calls = []
        self.silences = []
        self.hc_status = "up"
        self.ping_after_pause = False  # pause 직후 이미 떠난 핑 1회가 pause를 푸는 경우
        self.pause_code = 200

    def amtool(self, *args):
        self.calls.append(("amtool",) + args)
        if args[:2] == ("silence", "add"):
            sid = f"sid-{len(self.silences) + 1}"
            author = next(a[len("--author="):] for a in args if a.startswith("--author="))
            self.silences.append({"id": sid, "createdBy": author,
                                  "matchers": [{"name": args[2].split("=")[0], "value": args[2].split("=")[1]}],
                                  "status": {"state": "active"}, "endsAt": "2026-12-14T14:00:00Z"})
            return sid
        if args[:2] == ("silence", "expire"):
            s = next(s for s in self.silences if s["id"] == args[2])
            if s["status"]["state"] == "expired":
                raise SystemExit("amtool 실패: silence already expired")
            s["status"]["state"] = "expired"
            return ""
        return ""

    def kraw(self, verb, path, body=b""):
        self.calls.append(("kraw", verb, path))
        return json.dumps(self.silences)

    def hc(self, method, path):
        self.calls.append(("hc", method, path))
        if method == "POST" and path.endswith("/pause"):
            if self.pause_code == 200:
                self.hc_status = "paused"
                if self.ping_after_pause:
                    self.ping_after_pause = False
                    self.hc_status = "up"
            return self.pause_code, {}
        return 200, {"status": self.hc_status, "last_ping": "2026-12-14T12:30:00+00:00"}

    def hc_ping(self):
        self.calls.append(("ping",))
        self.hc_status = "up"
        return 200


class QuietTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OPS_AGENT_HOME"] = self.tmp.name
        spec = importlib.util.spec_from_file_location("oncall_quiet_under_test", ROOT / "bin" / "oncall-quiet.py")
        self.q = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.q)
        oc = Path(self.tmp.name) / "oncall"
        oc.mkdir(mode=0o700)
        (oc / "hc-watchdog.url").write_text(f"https://hc-ping.com/{UUID}\n", encoding="utf-8")
        (oc / "hc-api.key").write_text("not-a-real-key\n", encoding="utf-8")
        self.w = FakeWorld()
        self.q.amtool, self.q.kraw, self.q.hc, self.q.hc_ping = self.w.amtool, self.w.kraw, self.w.hc, self.w.hc_ping
        self.q.RECHECK_SECONDS = 0

    def tearDown(self):
        os.environ.pop("OPS_AGENT_HOME", None)
        self.tmp.cleanup()

    def run_cmd(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.q.main(list(argv))
        return code, buf.getvalue()

    def index(self, pred):
        return next(i for i, c in enumerate(self.w.calls) if pred(c))

    def test_watchdog_silenced_before_pause(self):
        code, out = self.run_cmd("on", "--hours", "12")
        self.assertEqual(code, 0, out)
        wd = self.index(lambda c: c[:3] == ("amtool", "silence", "add") and c[3] == "alertname=Watchdog")
        ai = self.index(lambda c: c[:3] == ("amtool", "silence", "add") and c[3] == "ai_ops=enabled")
        pause = self.index(lambda c: c[:2] == ("hc", "POST") and c[2].endswith("/pause"))
        self.assertLess(wd, ai)
        self.assertLess(ai, pause)  # pause는 핑을 멈춘 뒤에
        adds = [c for c in self.w.calls if c[:3] == ("amtool", "silence", "add")]
        self.assertTrue(all("--duration=12h" in c and "--author=ops-agent oncall-quiet" in c for c in adds))
        st = json.loads(self.q.STATE.read_text(encoding="utf-8"))
        self.assertEqual(st["silences"], ["sid-1", "sid-2"])
        self.assertEqual(self.w.hc_status, "paused")
        self.assertNotIn("not-a-real-key", out)

    def test_repause_when_ping_slipped_in(self):
        self.w.ping_after_pause = True
        code, out = self.run_cmd("on")
        self.assertEqual(code, 0, out)
        self.assertIn("pause(재시도)", out)
        self.assertEqual(sum(1 for c in self.w.calls if c[:2] == ("hc", "POST")), 2)
        self.assertEqual(self.w.hc_status, "paused")

    def test_pause_failure_is_loud_and_off_cleans(self):
        self.w.pause_code = 401
        code, out = self.run_cmd("on")
        self.assertEqual(code, 1)
        self.assertIn("실패 HTTP 401", out)
        code, out = self.run_cmd("off")
        self.assertEqual(code, 0)
        self.assertTrue(all(s["status"]["state"] == "expired" for s in self.w.silences))

    def test_hours_range(self):
        for h in ("0", "13"):
            with self.assertRaises(SystemExit):
                self.run_cmd("on", "--hours", h)
        self.assertFalse(any(c[0] in ("amtool", "hc") for c in self.w.calls))

    def test_on_refused_while_quiet(self):
        self.run_cmd("on")
        n = len(self.w.calls)
        with self.assertRaises(SystemExit) as e:
            self.run_cmd("on")
        self.assertIn("off 먼저", str(e.exception))
        self.assertFalse(any(c[:3] == ("amtool", "silence", "add") for c in self.w.calls[n:]))

    def test_off_ends_both_and_pings(self):
        self.run_cmd("on")
        code, out = self.run_cmd("off")
        self.assertEqual(code, 0)
        self.assertIn("silence 2개 끝", out)
        self.assertTrue(all(s["status"]["state"] == "expired" for s in self.w.silences))
        self.assertEqual(self.w.calls[-1], ("ping",))
        self.assertFalse(self.q.STATE.exists())
        self.assertEqual(self.w.hc_status, "up")

    def test_off_skips_already_expired_old_format(self):
        # 12-14 실물: 12-12 형식 기록({"silence": id})이 남고 silence는 12-13에 이미 끝남 → expire를 부르지 않는다
        self.w.silences.append({"id": "old", "createdBy": "ops-agent oncall-quiet", "matchers": [],
                                "status": {"state": "expired"}, "endsAt": "2026-12-13T01:34:00Z"})
        self.q.ONCALL.mkdir(exist_ok=True)
        self.q.STATE.write_text(json.dumps({"silence": "old", "ends": "2026-12-13T01:34:00+00:00"}), encoding="utf-8")
        code, out = self.run_cmd("off")
        self.assertEqual(code, 0)
        self.assertIn("이미 끝남", out)
        self.assertFalse(any(c[:3] == ("amtool", "silence", "expire") for c in self.w.calls))
        self.assertFalse(self.q.STATE.exists())
        self.assertEqual(self.w.calls[-1], ("ping",))

    def test_off_without_record_still_ends_ours_only(self):
        self.run_cmd("on")
        self.q.STATE.unlink()
        self.w.silences.append({"id": "human", "createdBy": "someone", "matchers": [],
                                "status": {"state": "active"}, "endsAt": "2026-12-14T14:00:00Z"})
        code, out = self.run_cmd("off")
        self.assertIn("silence 2개 끝", out)
        self.assertEqual(next(s for s in self.w.silences if s["id"] == "human")["status"]["state"], "active")

    def test_status_names_what_is_quiet(self):
        self.run_cmd("on")
        code, out = self.run_cmd("status")
        self.assertEqual(code, 0)
        self.assertIn("Healthchecks: paused", out)
        self.assertIn("alertname=Watchdog", out)
        self.assertIn("ai_ops=enabled", out)


if __name__ == "__main__":
    unittest.main()
