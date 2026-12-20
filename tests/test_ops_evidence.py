"""철거 전 증거 반출(bin/ops-evidence.py, 6단계-3b). 가짜 kubectl로 저장·가림·판정만 시험한다."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import stat
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ops_evidence", ROOT / "bin" / "ops-evidence.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)
ACC = "1111" + "2222" + "3333"
T0 = dt.datetime(2026, 12, 20, 2, 0, tzinfo=dt.timezone.utc)
T1 = T0 + dt.timedelta(hours=4)


class MaskerTest(unittest.TestCase):
    def test_masks_arn_known_account_and_ips_stably(self):
        m = ev.Masker([ACC])
        out = m(f'arn:aws:iam::{ACC}:role/a arn:aws:iam::4444{"5555"}6666:role/b {ACC} 10.0.1.5 x 10.0.1.5 y 3.3.3.3')
        self.assertNotIn(ACC, out)
        self.assertNotIn("444455556666", out)
        self.assertEqual(out.count("<ip-1>"), 2)
        self.assertIn("<ip-2>", out)

    def test_leaves_other_12_digit_values(self):
        m = ev.Masker([ACC])
        self.assertIn("107374182400", m('{"value": "107374182400"}'))

    def test_masks_hostname_ips_with_same_alias(self):
        m = ev.Masker([])
        out = m("10.0.1.23 ip-10-0-1-23.ap-northeast-2.compute.internal ec2-3-34-1-2.ap-northeast-2.compute.amazonaws.com")
        self.assertNotIn("10-0-1-23", out)
        self.assertNotIn("3-34-1-2", out)
        self.assertEqual(out.count("<ip-1>"), 2)
        self.assertIn("ec2-<ip-2>", out)

    def test_masks_prefixed_and_encoded_hostname_ips(self):
        m = ev.Masker([])
        out = m("node-ip-10-0-1-24 a%2Fip-10-0-1-25 fe80::1:8080 zip-1-2-3-4")
        for raw in ("10-0-1-24", "10-0-1-25", "fe80"):
            self.assertNotIn(raw, out)
        self.assertIn("zip-1-2-3-4", out)

    def test_masks_ipv6_but_not_times(self):
        m = ev.Masker([])
        out = m('"fe80::1ff:fe23:4567:890a" 2001:db8:0:0:0:0:2:1 at 12:30:45 "::"')
        self.assertNotIn("fe80", out)
        self.assertNotIn("2001:db8", out)
        self.assertIn("12:30:45", out)
        self.assertIn('"::"', out)

    def test_account_needs_digit_boundary_and_other_forms(self):
        m = ev.Masker([ACC])
        self.assertIn(f"9{ACC}9", m(f"9{ACC}9"))                              # 더 긴 숫자(나노초 시각 등)는 그대로
        out = m(f"4444{'5555'}6666.dkr.ecr.ap-northeast-2.amazonaws.com arn%3Aaws%3Aiam%3A%3A7777{'8888'}9999%3Arole")
        self.assertNotIn("444455556666", out)
        self.assertNotIn("777788889999", out)

    def test_ignores_malformed_account_entries(self):
        self.assertEqual(ev.Masker(["abc", ""]).accounts, [])


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "ev"
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_ok(self, fail=()):
        def run(cmd):
            self.calls.append(cmd)
            if any(f in " ".join(cmd) for f in fail):
                return 1, "", f"error from 10.9.9.9 arn:aws:iam::{ACC}:role/x"
            return 0, json.dumps({"items": [{"ip": "192.168.0.10", "acct": ACC}]}), ""
        return run

    def test_saves_masked_files_with_index(self):
        code, lines = ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [ACC], self.run_ok())
        self.assertEqual(code, 0, lines)
        names = {p.name for p in self.out.iterdir()}
        self.assertIn("index.json", names)
        self.assertIn("loki-app.json", names)
        for p in self.out.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            self.assertNotIn(ACC, p.read_text())
            self.assertNotIn("192.168.", p.read_text())
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        idx = json.loads((self.out / "index.json").read_text())
        self.assertTrue(all(v["ok"] and len(v["sha256"]) == 64 for v in idx["items"].values()))

    def test_k8s_objects_drop_env_values_and_last_applied(self):
        pod = {"items": [{"metadata": {"annotations": {ev.LAST_APPLIED: '{"env":"pw=hunter2"}', "keep": "x"}},
                          "spec": {"containers": [{"env": [{"name": "DB_PASSWORD", "value": "hunter2"},
                                                           {"name": "TOKEN", "valueFrom": {"secretKeyRef": {"name": "s"}}}]}]}}]}

        def run(cmd):
            return 0, json.dumps(pod if "pods" in cmd else {"items": []}), ""
        code, _ = ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [], run)
        text = (self.out / "k8s-pods.json").read_text()
        self.assertEqual(code, 0)
        self.assertNotIn("hunter2", text)
        self.assertNotIn(ev.LAST_APPLIED, text)
        self.assertIn("secretKeyRef", text)
        self.assertIn("DB_PASSWORD", text)

    def test_k8s_args_headers_scrubbed_and_escaped_ips_masked(self):
        pod = {"items": [{"metadata": {"name": "api"},
                          "spec": {"containers": [{"args": ["--db-password=hunter2", "--token", "tok123", "--port=8080"],
                                                   "livenessProbe": {"httpGet": {"httpHeaders": [{"name": "Authorization",
                                                                                                   "value": "Bearer zzz"}]}}}]},
                          "status": {"message": "line1\nip-10-0-1-23.ap-northeast-2.compute.internal down"}}]}

        def run(cmd):
            return 0, json.dumps(pod if "pods" in cmd else {"items": []}), ""
        ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [], run)
        text = (self.out / "k8s-pods.json").read_text()
        for secret in ("hunter2", "tok123", "Bearer zzz", "10-0-1-23"):
            self.assertNotIn(secret, text)
        self.assertIn("--port=8080", text)

    def test_k8s_non_json_is_failure_not_saved(self):
        def run(cmd):
            return 0, "pods: DB_PASSWORD=hunter2" if "pods" in cmd else json.dumps({"items": []}), ""
        code, lines = ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [], run)
        self.assertEqual(code, 1)
        self.assertFalse((self.out / "k8s-pods.json").exists())
        self.assertTrue(any(ln.startswith("실패  k8s-pods") for ln in lines))

    def test_proxy_json_masked_per_string(self):
        body = {"data": {"result": [{"stream": {"instance": "10.0.3.4:8080"}, "values": [["1", "boom\nip-10-0-3-4 x"]]}]}}

        def run(cmd):
            return 0, json.dumps(body if "loki" in " ".join(cmd) else {"items": []}), ""
        ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [], run)
        text = (self.out / "loki-app.json").read_text()
        self.assertNotIn("10.0.3.4", text)
        self.assertNotIn("10-0-3-4", text)
        self.assertEqual(text.count("<ip-1>"), 2)

    def test_required_failure_is_code_1(self):
        code, lines = ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [ACC], self.run_ok(fail=("events",)))
        self.assertEqual(code, 1)
        self.assertTrue(any(ln.startswith("실패  k8s-events") for ln in lines))
        self.assertFalse(any(ACC in ln or "10.9.9.9" in ln for ln in lines))

    def test_optional_failure_is_warning(self):
        code, lines = ev.collect(["kubectl"], self.out, T0, T1, dict(ev.SERVICES), [ACC], self.run_ok(fail=("loki",)))
        self.assertEqual(code, 0)
        self.assertTrue(any(ln.startswith("경고  loki-app") for ln in lines))

    def test_queries_use_window_and_encoding(self):
        ev.collect(["kubectl"], self.out, T0, T1, {"prometheus": "p:9090", "alertmanager": "a:9093", "loki": "l:3100"}, [], self.run_ok())
        raw = [c[3] for c in self.calls if c[1:3] == ["get", "--raw"]]
        loki = next(r for r in raw if "/services/l:3100/proxy/loki/" in r)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(loki).query)
        self.assertEqual(q["query"], ['{namespace="url-shortener"}'])
        self.assertEqual(q["start"], [f"{int(T0.timestamp())}000000000"])
        self.assertNotIn("{", loki)
        prom = next(r for r in raw if "/services/p:9090/proxy/api/v1/query_range" in r)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(prom).query)["end"], [str(int(T1.timestamp()))])
        self.assertTrue(all(c[1] == "get" for c in self.calls))   # 읽기만


if __name__ == "__main__":
    unittest.main()
