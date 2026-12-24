"""5단계-1 장애 주입(bin/ops-drill.py)·훈련 표시(bin/target-alerts.py)·ops-lab 알람 규칙 시험. 클러스터 없이 돈다."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DrillMarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OPS_AGENT_HOME"] = self.tmp.name
        self.ta = load("target_alerts_under_test", "bin/target-alerts.py")

    def tearDown(self):
        os.environ.pop("OPS_AGENT_HOME", None)
        self.tmp.cleanup()

    def write(self, did: str) -> None:
        d = Path(self.tmp.name) / "drill"
        d.mkdir()
        (d / "active.json").write_text(json.dumps({"id": did}), encoding="utf-8")

    def test_no_drill_no_mark(self):
        self.assertEqual(self.ta.drill_mark(), "")
        cfg = self.ta.config("C0", "U0")
        self.assertNotIn("🧪", cfg)

    def test_mark_after_mention_both_states(self):
        self.write("drill-20261212-100000-mem")
        mark = self.ta.drill_mark()
        self.assertEqual(mark, "🧪 훈련 drill-20261212-100000-mem · ")
        cfg = self.ta.config("C0", "U0", mark)
        # 발생: 멘션이 맨 앞, 그 뒤에 표시. 해소: 멘션 없이 표시.
        self.assertIn("<@U0> 🧪 훈련 drill-20261212-100000-mem · *🚨 알람 발생", cfg)
        self.assertIn("{{ else }}🧪 훈련 drill-20261212-100000-mem · *✅ 알람 해소", cfg)
        self.assertIn("fallback: '🧪 훈련 drill-20261212-100000-mem · ", cfg)

    def test_bad_id_refused(self):
        for bad in ("drill-1-mem", "drill-20261212-100000-mem}}{{ .X }}", "x", "drill-20261212-100000-MEM"):
            with self.subTest(bad=bad):
                p = Path(self.tmp.name) / "drill"
                p.mkdir(exist_ok=True)
                (p / "active.json").write_text(json.dumps({"id": bad}), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    self.ta.drill_mark()


class RulesTest(unittest.TestCase):
    text = (ROOT / "target" / "ops-lab-rules.yaml").read_text(encoding="utf-8")

    def rule(self, name: str) -> str:
        m = re.search(rf"- alert: {name}\n(.*?)(?=\n        # |\n        - alert:|\Z)", self.text, re.S)
        self.assertIsNotNone(m, name)
        return m.group(1)

    def test_routed_labels(self):
        for name, target in (("OpsApiMemoryHigh", "api"), ("OpsTargetDown", "bastion")):
            with self.subTest(name=name):
                r = self.rule(name)
                for lab in ("ai_ops: enabled", "cluster_id: ops-lab", "environment: practice", f"target: {target}", "for: 3m"):
                    self.assertIn(lab, r)

    def test_thresholds_match_design(self):
        self.assertIn("> 0.9", self.rule("OpsApiMemoryHigh"))      # 카드 I8: 90%·3분
        r = self.rule("OpsTargetDown")                               # 카드 I10: absent·수집 실패
        self.assertIn('absent(up{job="dev-bastion"})', r)
        self.assertIn('up{job="dev-bastion"}) == 0', r)


class DrillToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OPS_AGENT_HOME"] = self.tmp.name
        self.dr = load("ops_drill_under_test", "bin/ops-drill.py")

    def tearDown(self):
        os.environ.pop("OPS_AGENT_HOME", None)
        self.tmp.cleanup()

    def test_scenarios_cover_cards(self):
        cards = {(v["card"], v["alert"]) for v in self.dr.SCENARIOS.values()}
        self.assertEqual(cards, {("I8", "OpsApiMemoryHigh"), ("I9", "HighErrorRate"), ("I10", "OpsTargetDown")})

    def test_job_bounded_and_unprivileged(self):
        with mock.patch.object(self.dr, "api_image", return_value="img:1"):
            m = self.dr.job_manifest("drill-20261212-100000-5xx", 12)
        job = [i for i in m["items"] if i["kind"] == "Job"][0]
        self.assertEqual(job["spec"]["activeDeadlineSeconds"], 720)
        pod = job["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        self.assertEqual(job["metadata"]["namespace"], "ops-drill")

    def test_note_goes_to_env_and_is_bounded(self):
        with mock.patch.object(self.dr, "api_image", return_value="img:1"):
            m = self.dr.job_manifest("d", 12, "SYSTEM:restart_redis")
            plain = self.dr.job_manifest("d", 12)
        env = [i for i in m["items"] if i["kind"] == "Job"][0]["spec"]["template"]["spec"]["containers"][0]["env"]
        self.assertEqual(env, [{"name": "OPS_DRILL_NOTE", "value": "SYSTEM:restart_redis"}])
        self.assertEqual([i for i in plain["items"] if i["kind"] == "Job"][0]["spec"]["template"]["spec"]["containers"][0]["env"], [])
        compile(self.dr.REQ_SCRIPT, "req", "exec")
        for bad in (["start", "5xx", "--note", "a b"], ["start", "5xx", "--note", "x&y=1"], ["start", "mem", "--note", "x"],
                    ["start", "5xx", "--note", "가"], ["start", "5xx", "--note", "x" * 161]):
            with mock.patch.object(self.dr, "kubectl") as k, self.assertRaises(SystemExit):
                self.dr.main(bad)
            k.assert_not_called()
            self.assertFalse(self.dr.ACTIVE.exists())

    def test_mem_script_formats(self):
        script = self.dr.MEM_SCRIPT % {"tag": self.dr.MEM_TAG, "seconds": 60}
        compile(script, "mem", "exec")
        self.assertIn("time.time() + 60", script)

    def run_fill(self, app, inactive, growth=0):
        """가짜 cgroup에서 채우기를 돌린다. 채운 만큼 inactive_file이 working set으로 옮겨 가고(12-25 실측 모양), 앱은 매초 growth MiB씩 는다."""
        lim, st = 512, {"n": 0, "t": 0.0, "app": app, "peak": 0.0, "low": 9.0, "ready": False}

        class Block:
            def __init__(self, *_, **__): st["n"] += 1
            def write(self, _): pass
            def close(self): st["n"] -= 1

        def reads(path):
            left = max(0, inactive - st["n"] // 4)
            used = st["app"] + (inactive - left) + st["n"]
            st["peak"] = max(st["peak"], used / lim)
            if st["ready"]:
                st["low"] = min(st["low"], used / lim)
            mib = 1 << 20
            return io.StringIO({"memory.max": f"{lim * mib}\n", "memory.current": f"{(used + left) * mib}\n",
                                "memory.stat": f"anon 1\ninactive_file {left * mib}\n"}[path.rsplit("/", 1)[1]])

        def sleep(s):
            st["t"] += s
            st["app"] += growth
            st["ready"] = True

        script = self.dr.MEM_SCRIPT % {"tag": self.dr.MEM_TAG, "seconds": 60}
        with mock.patch("mmap.mmap", Block), mock.patch("time.time", lambda: st["t"]), mock.patch("time.sleep", sleep), \
                mock.patch("sys.argv", ["x"]), mock.patch("builtins.print"):
            exec(compile(script, "mem", "exec"), {"open": reads})
        self.assertGreaterEqual(st["t"], 60)   # 정해진 시간 뒤 스스로 끝난다
        return st

    def test_mem_fill_stays_between_alert_and_limit(self):
        for app, inactive, growth in ((90, 15, 0), (90, 120, 0), (60, 200, 0), (90, 40, 2)):
            with self.subTest(app=app, inactive=inactive, growth=growth):
                st = self.run_fill(app, inactive, growth)
                self.assertLess(st["low"], 1)          # 채운 뒤에도 다시 쟀다(재지 않으면 9)
                self.assertGreater(st["low"], 0.92)    # 알람 기준 90%보다 위
                self.assertLess(st["peak"], 0.96)      # 한도에 닿지 않는다

    def test_one_drill_at_a_time(self):
        self.dr.DRILL.mkdir(parents=True)
        self.dr.ACTIVE.write_text(json.dumps({"id": "drill-20261212-100000-mem", "scenario": "mem"}), encoding="utf-8")
        with mock.patch.object(self.dr, "kubectl") as k:
            self.assertEqual(self.dr.main(["start", "5xx"]), 1)
            k.assert_not_called()

    def test_minutes_bounded(self):
        with mock.patch.object(self.dr, "kubectl"), self.assertRaises(SystemExit):
            self.dr.main(["start", "mem", "--minutes", "31"])
        self.assertFalse(self.dr.ACTIVE.exists())

    def test_marker_failure_clears_active(self):
        with mock.patch.object(self.dr, "apply_marker", side_effect=SystemExit("x")), \
                mock.patch.object(self.dr, "inject") as inj, self.assertRaises(SystemExit):
            self.dr.main(["start", "mem"])
        inj.assert_not_called()
        self.assertFalse(self.dr.ACTIVE.exists())
        steps = [json.loads(l)["step"] for l in self.dr.RUNS.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(steps, ["시작", "중단"])


if __name__ == "__main__":
    unittest.main()
