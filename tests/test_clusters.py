"""클러스터 구분·EKS 토큰·계정 ID 가림(6단계-3f) 시험. AWS·클러스터에 닿지 않는다(자격은 모두 가짜)."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import re
import ssl
import sys
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_autochain as tac  # noqa: E402
import test_exectools as te  # noqa: E402
import test_ops_fake as base  # noqa: E402

PROD = "C0PROD0001"
ACCT = "1234" + "56789012"
UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 22, 12, 45, 26, tzinfo=UTC)
KEY = "ASIA" + "EXAMPLEEXAMPLE00"
SECRET = "wJalrXUtnFEMI/K7MDENG+" + "bPxRfiCYEXAMPLEKEY"
SESSION = "FwoGZXIvYXdzEXAMPLE//+token/with=signs=="
ENDPOINT = "https://ABCDEF0123456789.gr7.ap-northeast-2.eks.amazonaws.com"
PEM = "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n"


class ProdBase(base.Base):
    """prod 채널의 턴. EKS 자격 파일을 임시 HERMES_HOME에 둔다."""

    def setUp(self):
        super().setUp()
        self.use_prod()

    def use_prod(self):
        self.m = {n: sys.modules[f"ops_fake_under_test.{n}"] for n in
                  ("clusters", "ekstoken", "readtools", "guard", "oncalltools", "hooks", "autochain", "exectools", "llmguard")}
        self.chat = PROD
        self.context.set_provider(lambda: {"actor": self.actor, "chat": self.chat, "thread": base.THREAD,
                                           "message": base.THREAD, "platform": "slack"})
        # 바꾼 변수만 되돌린다. patch.dict는 환경 전체를 되돌려, 다른 시험의 tearDown이 지운 변수를 되살린다
        for k, v in {"OPS_PROD_CHANNEL_ID": PROD, "HERMES_HOME": self.tmp, "OPS_K8S_API": "https://lab.invalid:8443",
                     "OPS_ACCOUNT_IDS_FILE": ""}.items():
            old = os.environ.get(k)
            self.addCleanup(os.environ.pop, k, None) if old is None else self.addCleanup(os.environ.__setitem__, k, old)
            os.environ[k] = v
        self.d = Path(self.tmp) / "ops-read-eks"
        self.d.mkdir()
        self.write()

    def know_account(self):
        f = Path(self.tmp) / "ids"
        f.write_text(ACCT + "\n")
        os.environ["OPS_ACCOUNT_IDS_FILE"] = str(f)

    def write(self, exp=None, **cluster):
        exp = exp or dt.datetime.now(UTC) + dt.timedelta(hours=4)
        (self.d / "credentials.json").write_text(json.dumps(
            {"AccessKeyId": KEY, "SecretAccessKey": SECRET, "SessionToken": SESSION, "Expiration": exp.isoformat()}))
        (self.d / "cluster.json").write_text(json.dumps(
            {"cluster": "urlshortener", "region": "ap-northeast-2", "endpoint": ENDPOINT, "context": "ops-prod", **cluster}))
        (self.d / "ca.crt").write_text(PEM)


def decode(token):
    raw = token[len("k8s-aws-v1."):]
    return urllib.parse.urlsplit(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())


class TokenTest(ProdBase):
    CRED = {"AccessKeyId": KEY, "SecretAccessKey": SECRET, "SessionToken": SESSION}

    def test_same_signature_as_aws_cli(self):
        # aws-cli 2.34.15 `aws eks get-token`이 같은 가짜 자격·시각으로 이 Mac 안에서 만든 값(12-22 대조)
        t = self.m["ekstoken"].make_token(self.CRED, "urlshortener", "ap-northeast-2", NOW)
        self.assertTrue(t.startswith("k8s-aws-v1."))
        self.assertNotIn("=", t)
        u = decode(t)
        q = dict(urllib.parse.parse_qsl(u.query))
        self.assertEqual((u.scheme, u.netloc, u.path), ("https", "sts.ap-northeast-2.amazonaws.com", "/"))
        self.assertEqual((q["X-Amz-Expires"], q["X-Amz-SignedHeaders"], q["X-Amz-Date"]),
                         ("60", "host;x-k8s-aws-id", "20261222T124526Z"))
        self.assertEqual(q["X-Amz-Signature"], "0bb4a9143176c1963c550972969480c50551d0a9547b6090d949c85d455746de")

    def test_aws_document_example(self):
        # AWS SigV4 문서 예제(IAM ListUsers, 20150830T123600Z)
        ek = self.m["ekstoken"]
        sig = ek.signature("wJalrXUtnFEMI/K7MDENG+" + "bPxRfiCYEXAMPLEKEY", "GET", "/",
                           ek.canonical_query([("Version", "2010-05-08"), ("Action", "ListUsers")]),
                           {"Host": "iam.amazonaws.com", "X-Amz-Date": "20150830T123600Z",
                            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
                           ek.EMPTY_SHA256, "20150830T123600Z", "us-east-1", "iam")
        self.assertEqual(sig, "5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7")

    def test_cache_ten_minutes_and_renewed_credentials(self):
        ek = self.m["ekstoken"]
        now = dt.datetime.now(UTC)
        t1 = ek.connection(now)[1]
        self.assertEqual(ek.connection(now + dt.timedelta(seconds=599))[1], t1)
        self.assertNotEqual(ek.connection(now + dt.timedelta(seconds=600))[1], t1)
        c = json.loads((self.d / "credentials.json").read_text())
        (self.d / "credentials.json").write_text(json.dumps(dict(c, SessionToken="renewed")))
        q = dict(urllib.parse.parse_qsl(decode(ek.connection(now + dt.timedelta(seconds=601))[1]).query))
        self.assertEqual(q["X-Amz-Security-Token"], "renewed", "renew한 자격을 바로 쓴다")

    def test_cached_token_not_used_after_expiry_or_down(self):
        ek = self.m["ekstoken"]
        now = dt.datetime.now(UTC)
        self.write(exp=now + dt.timedelta(minutes=5))
        ek.connection(now)
        with self.assertRaises(ek.EksUnavailable) as e:
            ek.connection(now + dt.timedelta(minutes=5))
        self.assertIn("만료", str(e.exception))
        self.write()
        ek.connection(now)
        (self.d / "credentials.json").unlink()  # ops-power.sh down
        with self.assertRaises(ek.EksUnavailable):
            ek.connection(now)

    def test_refuses_other_hosts_names_and_shapes(self):
        ek = self.m["ekstoken"]
        for bad in ({"endpoint": "https://evil.example.com"}, {"endpoint": ENDPOINT + ".evil.example.com"},
                    {"endpoint": ENDPOINT + "@evil.example.com"}, {"endpoint": ENDPOINT.replace("https", "http")},
                    {"endpoint": ENDPOINT + "/x"}, {"endpoint": ENDPOINT.replace("ap-northeast-2", "us-east-1")},
                    {"endpoint": ENDPOINT + "\n"}, {"region": "x.evil.com/ap-northeast-2"}, {"cluster": "other"}):
            self.write(**bad)
            with self.assertRaises(ek.EksUnavailable, msg=bad):
                ek.connection()
        self.write()
        for name, text in (("credentials.json", "[]"), ("credentials.json", "{"), ("credentials.json", "{}"),
                           ("credentials.json", json.dumps(dict(self.CRED, Expiration="2099-01-01T00:00:00"))),
                           ("credentials.json", json.dumps(dict(self.CRED, SessionToken="", Expiration="2099-01-01T00:00:00Z"))),
                           ("cluster.json", "nope"), ("ca.crt", "x")):
            self.write()
            (self.d / name).write_text(text)
            with self.assertRaises(ek.EksUnavailable, msg=(name, text)) as e:
                ek.connection()
            for v in (KEY, SECRET, SESSION):
                self.assertNotIn(v, str(e.exception))


class ReadClusterTest(ProdBase):
    def setUp(self):
        super().setUp()
        self.rt = self.m["readtools"]
        self.lab, self.eks = [], []
        self.reply = (200, {"items": []})
        self.rt.set_fetch(lambda p: (self.lab.append(p), (200, b'{"items": []}'))[1])
        self.rt.set_fetch(lambda p: (self.eks.append(p), (self.reply[0], json.dumps(self.reply[1]).encode()))[1], "urlshortener")
        self.addCleanup(self.rt.set_fetch, None)
        self.addCleanup(self.rt.set_fetch, None, "urlshortener")

    def run_tool(self, name, **a):
        return json.loads({n: h for n, _s, h, _e in self.rt.TOOLS}[name](dict(a, goal="x")))

    def every_tool(self):
        return [self.run_tool("ops_k8s_status", kind="pods"), self.run_tool("ops_k8s_pod_logs", pod="api-1"),
                self.run_tool("ops_prom_query", promql="up"), self.run_tool("ops_loki_query", logql='{a="b"}'),
                self.run_tool("ops_alerts"), self.run_tool("ops_prom_targets"), self.run_tool("ops_app_health")]

    def test_channel_picks_cluster_for_every_tool(self):
        self.every_tool()
        self.assertTrue(len(self.eks) >= 7 and not self.lab, "prod 채널은 EKS만 읽는다")
        self.assertFalse([p for p in self.eks if "kps-" in p or "loki:3100" in p], "lab 서비스 이름을 쓰지 않는다")
        self.assertEqual(self.run_tool("ops_k8s_status", kind="pods")["cluster"], "urlshortener")
        self.eks.clear()
        for self.chat in (base.CHAN, "D0DIRECT01", PROD.lower()):
            self.every_tool()
        self.assertTrue(self.lab and not self.eks, "그 밖의 채널은 lab만 읽는다")
        self.assertEqual(self.run_tool("ops_k8s_status", kind="pods")["cluster"], "ops-lab")

    def probe(self, total, good, codes=(200, 200), slow=0.03):
        """Prometheus가 확인 파드 지표를 이렇게 돌려줄 때 ops_app_health의 결과."""
        def reply(path):
            q = dict(urllib.parse.parse_qsl(path.partition("?")[2]))["query"]
            self.asked.append(q)
            vals = {"count_over": total, "sum_over": good, "probe_http": codes, "max_over": (slow,)}
            got = next(v for k, v in vals.items() if k in q)
            got = got if isinstance(got, tuple) else () if got is None else (got,)
            return 200, json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {}, "value": [1, str(v)]} for v in got]}}).encode()
        self.asked = []
        self.rt.set_fetch(reply, "urlshortener")
        return self.run_tool("ops_app_health")

    def test_prod_app_health_reads_probe_not_app(self):
        r = self.probe(60, 60)
        self.assertEqual((r["ok"], r["state"], r["ok_count"], r["total"], r["last_status_codes"], r["slowest_seconds"]),
                         (True, "응답함", 60, 60, [200], 0.03))
        self.assertNotIn("note", r)
        self.assertEqual((len(self.asked), [q for q in self.asked if 'job="ops-probe",namespace="monitoring"' not in q]), (4, []))
        self.assertTrue(all("[2m]" in q for q in self.asked if "over_time" in q))
        r = self.probe(60, 41, (200, 503))
        self.assertEqual((r["state"], r["last_status_codes"]), ("일부 실패", [200, 503]))
        self.assertIn("ops_k8s_status", r["note"])
        self.assertEqual(self.probe(60, 0, (0, 0))["state"], "모두 실패")

    def test_prod_without_probe_record_is_unknown_not_down(self):
        for total in (None, 0):
            r = self.probe(total, None, ())
            self.assertEqual((r["ok"], r["state"]), (True, "모름"))
            self.assertIn("앱 고장이라는 뜻이 아니다", r["note"])
            self.assertEqual(len(self.asked), 1)
        self.reply = (200, {"status": "error", "error": "x"})
        self.rt.set_fetch(lambda p: (self.reply[0], json.dumps(self.reply[1]).encode()), "urlshortener")
        self.assertFalse(self.run_tool("ops_app_health")["ok"])
        self.reply = (401, {})
        self.assertEqual(self.run_tool("ops_app_health")["error"], "cluster_unavailable")

    def test_lab_app_health_still_asks_the_app(self):
        self.chat = base.CHAN
        r = self.run_tool("ops_app_health")
        self.assertEqual(set(r["checks"]), {"/healthz", "/readyz"})
        self.assertEqual([p.split("/proxy")[1] for p in self.lab], ["/healthz", "/readyz"])
        self.assertTrue(all("url-shortener-svc:80" in p for p in self.lab))

    def test_unknown_channel_is_refused_not_guessed(self):
        for self.chat in ("", None):
            for r in self.every_tool():
                self.assertEqual(r["error"], "cluster_unavailable", r)
            self.assertTrue(self.m["clusters"].strict_here())
            r = json.loads(self.m["exectools"].request("op-00000000", {"actor": base.A, "chat": self.chat}, "noop", "x", None, {}))
            self.assertEqual(r["error"], "cluster_no_exec")
        self.assertEqual((self.lab, self.eks), ([], []))

    def test_node_alias_round_trip(self):
        name = self.m["guard"].mask("ip-10-0-1-23.ap-northeast-2.compute.internal", True)
        self.assertNotIn("10-0-1-23", name)
        self.run_tool("ops_prom_query", promql=f'up{{node="{name}"}}')
        self.run_tool("ops_loki_query", logql=f'{{node="{name}"}}')
        for path in self.eks:
            self.assertIn("ip-10-0-1-23.ap-northeast-2", urllib.parse.unquote_plus(path))
        self.assertEqual(self.m["guard"].unmask_nodes("ip-[노드 9999]"), "ip-[노드 9999]")

    def test_no_prod_channel_configured_means_lab(self):
        os.environ["OPS_PROD_CHANNEL_ID"] = ""
        for self.chat in (PROD, ""):
            self.every_tool()
        self.assertFalse(self.eks)

    def test_model_cannot_choose_cluster(self):
        for _n, schema, _h, _e in self.rt.TOOLS + self.m["oncalltools"].TOOLS + self.m["autochain"].TOOLS:
            self.assertFalse([k for k in schema["parameters"]["properties"] if "cluster" in k or "channel" in k], schema["name"])
            self.assertFalse(schema["parameters"]["additionalProperties"])
        self.run_tool("ops_k8s_status", kind="pods", cluster="ops-lab")
        self.assertFalse(self.lab)

    def test_eks_namespaces(self):
        self.assertEqual(self.run_tool("ops_k8s_status", kind="pods", namespace="ops-agent")["error"], "bad_request")
        self.assertEqual(self.eks, [])

    def test_lab_only_features_stay_on_lab(self):
        sys.modules["ops_fake_under_test.changetools"].argo_view()
        sys.modules["ops_fake_under_test.draftboard"]._check_promql("up")
        self.assertEqual((len(self.lab), self.eks), (2, []), "승격 근거·초안 대시보드는 채널과 상관없이 lab")

    def test_unavailable_is_loud_and_never_falls_back(self):
        self.rt.set_fetch(None, "urlshortener")
        self.write(exp=dt.datetime.now(UTC) - dt.timedelta(seconds=1))
        for r in self.every_tool():
            self.assertEqual(r["error"], "cluster_unavailable", r)
            self.assertIn("만료", r["message"])
        for f in self.d.iterdir():
            f.unlink()
        for r in self.every_tool():
            self.assertEqual(r["error"], "cluster_unavailable", r)
            self.assertIn("연결 없음", r["message"])
        self.assertEqual(self.lab, [], "lab으로 바꿔 읽지 않는다")

    def test_401_forgets_token(self):
        ek = self.m["ekstoken"]
        now = dt.datetime.now(UTC)
        ek.connection(now)
        self.reply = (401, {})
        r = self.run_tool("ops_k8s_status", kind="pods")
        self.assertEqual(r["error"], "cluster_unavailable")
        self.assertIn("401", r["message"])
        self.assertFalse(ek._cache)

    def test_results_carry_no_account_id_or_node_ip(self):
        role = f"arn:aws:iam::{ACCT}:role/karpenter"
        self.reply = (200, {"items": [
            {"lastTimestamp": "2026-12-22T04:01:00Z", "reason": "Failed", "involvedObject": {"kind": "Node", "name": "ip-10-0-1-23.ap-northeast-2.compute.internal"},
             "message": f"assume {role}, bucket tfstate-{ACCT}, image {ACCT}.dkr.ecr.ap-northeast-2.amazonaws.com/api, 10.0.1.23"},
            {"lastTimestamp": "2026-12-22T04:00:00Z", "reason": "Ready", "involvedObject": {"kind": "Node", "name": "ip-10-0-1-23.ap-northeast-2.compute.internal"},
             "message": "node ip-10-0-2-7 joined"}]})
        r = self.run_tool("ops_k8s_status", kind="events")
        text = json.dumps(r, ensure_ascii=False)
        self.assertNotIn(ACCT, text)
        self.assertNotRegex(text, r"10[.-]0[.-]1[.-]23|10-0-2-7")
        self.assertEqual(r["rows"][0]["object"], r["rows"][1]["object"], "같은 노드는 같은 이름으로 보인다")
        self.assertNotIn(r["rows"][0]["object"].split("[")[1][:5], r["rows"][1]["message"], "다른 노드는 구분된다")

    def test_big_metric_values_survive_account_masking(self):
        self.reply = (200, {"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {"account_id": ACCT, "x": "a"}, "value": [1, "107374182400"]}, {"metric": {}, "value": [1, "0.05"]},
            {"metric": {}, "value": [1, "NaN"]}]}})
        r = self.run_tool("ops_prom_query", promql="kubelet_volume_stats_capacity_bytes")
        self.assertEqual([s["value"] for s in r["series"]], [107374182400, 0.05, "NaN"])
        self.assertNotIn(ACCT, json.dumps(r))


class TlsTest(ProdBase):
    def test_only_eks_drops_strict_flag_and_keeps_other_checks(self):
        real, asked = ssl.create_default_context, []

        def make(cafile=None):
            asked.append(cafile)
            ctx = real()
            ctx.verify_flags |= ssl.VERIFY_X509_STRICT  # Python 3.13부터의 기본값
            return ctx
        rt, cl = self.m["readtools"], self.m["clusters"]
        with mock.patch.object(ssl, "create_default_context", make):
            eks, lab = rt._tls("eks-ca", cl.EKS), rt._tls("lab-ca", cl.LAB)
        self.assertEqual(asked, ["eks-ca", "lab-ca"])
        self.assertFalse(eks.verify_flags & ssl.VERIFY_X509_STRICT)
        self.assertTrue(lab.verify_flags & ssl.VERIFY_X509_STRICT)
        for c in (eks, lab):
            self.assertEqual((c.verify_mode, c.check_hostname), (ssl.CERT_REQUIRED, True))


class HttpTest(ProdBase):
    """실제 소켓: 토큰이 EKS 주소로만 가고, 다른 곳으로 넘기는 응답을 따라가지 않는다."""

    def test_redirect_not_followed(self):
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                seen.append((self.path, self.headers.get("Authorization", "")))
                self.send_response(302 if self.path == "/a" else 200)
                self.send_header("Location", "/stolen")
                self.end_headers()

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        rt = self.m["readtools"]
        with mock.patch.object(self.m["ekstoken"], "connection", lambda: (f"http://127.0.0.1:{srv.server_port}", "tok", "ca")), \
                mock.patch.object(rt, "_tls", lambda ca, cluster: None):
            with self.assertRaises(RuntimeError):
                rt._get("/a", cluster=self.m["clusters"].EKS)
        self.assertEqual(seen, [("/a", "Bearer tok")])


class GuardAccountTest(ProdBase):
    def test_context_patterns_everywhere(self):
        g = self.m["guard"]
        for s in (f"arn:aws:iam::{ACCT}:role/x", f"arn:aws:sts::{ACCT}:assumed-role/x/y", f"arn%3Aaws%3Aiam%3A%3A{ACCT}%3Arole",
                  f"{ACCT}.dkr.ecr.ap-northeast-2.amazonaws.com/a:1", f"https://sqs.ap-northeast-2.amazonaws.com/{ACCT}/q",
                  f"https://{ACCT}.signin.aws.amazon.com", f'"accountId": "{ACCT}"', f"account_id={ACCT}", f"Account: {ACCT}",
                  f'{{\\"account\\":\\"{ACCT}\\"}}', f"OwnerId={ACCT}"):
            self.assertNotIn(ACCT, g.mask(s), s)
        self.assertEqual(g.mask("free 107374182400 bytes"), "free 107374182400 bytes", "lab에서는 맥락 없는 수를 두고")

    def test_known_account_masked_in_every_channel_and_shape(self):
        self.know_account()
        g, dashed = self.m["guard"], f"{ACCT[:4]}-{ACCT[4:8]}-{ACCT[8:]}"
        for s in (f"arn:aws:s3:::tfstate-{ACCT}/x", f"registry with id '{ACCT}'", f'"Principal":{{"AWS":"{ACCT}"}}',
                  f'allowed_account_ids = ["{ACCT}"]', f"s3://tfstate-{ACCT}", dashed, dashed.replace("-", " "),
                  f"%22{ACCT}%22", f"account%20{ACCT}", f"\\u0022{ACCT}", f"run {ACCT}", f"v2.{ACCT}", f"/runs/{ACCT}"):
            for strict in (False, True):
                out = g.mask(s, strict)
                self.assertNotIn(ACCT, out, s)
                self.assertNotIn(dashed, out, s)
        for s in ("용량 107374182400 바이트", "snap-202612221245"):
            self.assertEqual(g.mask(s, True), s, "우리 계정 ID를 알면 다른 12자리 수는 두고 정확히 가린다")
        for body in ({ACCT: 1}, {"n": int(ACCT)}, [ACCT]):
            for self.chat in (PROD, base.CHAN):
                self.assertNotIn(ACCT, self.m["hooks"].transform_tool_result(tool_name="x", result=json.dumps(body)))

    def test_strict_bare_numbers(self):
        g = self.m["guard"]
        for s in (f"tfstate-{ACCT}", f"x_{ACCT}_y", ACCT, f"계정은 {ACCT}.", "1234-5678-9012"):
            self.assertNotRegex(g.mask(s, True), r"\d{12}|\d{4}-\d{4}-\d{4}", s)
        for s in ("https://github.com/o/r/actions/runs/151056850116/job/157643919518", "run 151056850116", "1797942674.012",
                  "1766407526123", "2026-12-22 21:45:26", "0123456789abcdef", "1234-5678-9012-3456"):
            self.assertEqual(g.mask(s, True), s)

    def test_temporary_credentials_and_tokens(self):
        g = self.m["guard"]
        tok = self.m["ekstoken"].make_token(TokenTest.CRED, "urlshortener", "ap-northeast-2", NOW)
        for s in (KEY, tok, f"X-Amz-Security-Token={SESSION}", f'"SecretAccessKey": "{SECRET}"', f"aws_session_token = {SESSION}",
                  f'{{\\"SecretAccessKey\\":\\"{SECRET}\\"}}'):
            out = g.mask("x " + s)
            for v in (KEY, SECRET, SESSION, tok):
                self.assertNotIn(v, out, s)

    def test_hook_masks_other_tools(self):
        h = self.m["hooks"].transform_tool_result
        plan = json.dumps({"ok": True, "size": 107374182400, "plan": f"arn:aws:iam::{ACCT}:role/x tfstate-{ACCT}"})
        out = json.loads(h(tool_name="ops_github_pr_status", result=plan))
        self.assertNotIn(ACCT, json.dumps(out))
        self.assertEqual(out["size"], 107374182400)
        self.assertNotIn(ACCT, h(tool_name="x", result=f"글 {ACCT}"))
        self.assertIsNone(h(tool_name="x", result='{"ok": true}'))
        self.chat = base.CHAN
        self.assertNotIn(f"::{ACCT}", h(tool_name="x", result=plan))

    def test_hook_drops_result_when_masking_breaks(self):
        with mock.patch.object(self.m["guard"], "mask_accounts_obj", side_effect=RuntimeError("x")):
            out = self.m["hooks"].transform_tool_result(tool_name="x", result=json.dumps({"a": ACCT}))
        self.assertNotIn(ACCT, out)
        self.assertEqual(json.loads(out)["error"], "mask_failed")

    def test_incoming_text_and_final_answer(self):
        hooks = self.m["hooks"]
        import types
        self.people.set_table(None)
        self.set_people(approvers=[base.A])
        for chat, gone in ((PROD, True), (base.CHAN, False)):
            ev = types.SimpleNamespace(source=types.SimpleNamespace(platform="slack", user_id=base.A, chat_id=chat, thread_id="1.1"),
                                       text=f"버킷 tfstate-{ACCT}", channel_context=f"이전 글 tfstate-{ACCT}")
            out = hooks.pre_gateway_dispatch(ev)
            self.assertEqual(ACCT not in (out or {}).get("text", ev.text), gone, chat)
            self.assertEqual(ACCT not in ev.channel_context, gone, chat)
        self.assertNotIn(ACCT, hooks.transform_llm_output(f"답 {ACCT}"))

    def test_quoted_text_and_attachments(self):
        import types
        self.set_people(approvers=[base.A])
        for chat, dropped in ((PROD, True), (base.CHAN, False)):
            ev = types.SimpleNamespace(source=types.SimpleNamespace(platform="slack", user_id=base.A, chat_id=chat, thread_id="1.1"),
                                       text="이거 봐줘", channel_context=None, reply_to_text=f"arn:aws:iam::{ACCT}:role/x 10.0.1.23",
                                       media_urls=["/opt/data/cache/console.png"], media_types=["image/png"], media_filenames=["console.png"])
            out = self.m["hooks"].pre_gateway_dispatch(ev)
            self.assertNotRegex(ev.reply_to_text, ACCT + r"|10\.0\.1\.23")
            self.assertEqual(ev.media_urls == [] and ev.media_types == [] and ev.media_filenames == [], dropped, chat)
            self.assertEqual("첨부 파일 뺌" in (out or {}).get("text", ""), dropped, chat)


class PagingTest(ProdBase):
    def setUp(self):
        super().setUp()
        self.oc, self.sent = self.m["oncalltools"], []
        self.oc.set_post(lambda b: (self.sent.append(b), (200, "Ok."))[1])
        self.addCleanup(self.oc.set_post, None)
        self.actor = base.ALERT

    def page(self):
        return json.loads(self.oc.page_oncall({"alertname": "X", "reason": "unknown_cause", "summary": f"s {ACCT}", "goal": "x"}))

    def test_label_follows_channel(self):
        self.assertEqual(self.page()["cluster_id"], "urlshortener")
        self.assertEqual(self.sent[0]["commonLabels"]["cluster_id"], "urlshortener")
        self.assertNotIn(ACCT, json.dumps(self.sent[0]))
        self.chat = base.CHAN
        self.page()
        self.assertEqual(self.sent[1]["commonLabels"]["cluster_id"], "ops-lab")
        self.assertNotEqual(self.sent[0]["groupKey"], self.sent[1]["groupKey"])
        old = "ops-agent/" + hashlib.sha256(f"X|{base.THREAD}".encode()).hexdigest()[:16]
        self.assertEqual(self.sent[1]["groupKey"], old, "lab 그룹 키는 예전 그대로")

    def test_url_per_cluster_and_fallback(self):
        c, d = self.m["clusters"], Path(self.tmp) / "oncall"
        d.mkdir()
        with mock.patch.dict(os.environ, {"OPS_ONCALL_DIR": str(d)}):
            with self.assertRaises(RuntimeError):
                self.oc._url(c.EKS)
            (d / "irm-alertmanager.url").write_text("https://lab.invalid/")
            for broken in (None, "", "eks.invalid/KEY123/", "http://eks.invalid/KEY123/", "https://"):
                if broken is not None:
                    (d / "irm-eks-alertmanager.url").write_text(broken)
                url, note, name = self.oc._url(c.EKS)
                self.assertEqual((url, name), ("https://lab.invalid/", "irm-alertmanager.url"), broken)
                self.assertIn("irm-alertmanager.url 통합으로 보냄", note)
            (d / "irm-eks-alertmanager.url").write_text("https://eks.invalid/\n")
            self.assertEqual(self.oc._url(c.EKS), ("https://eks.invalid/", "", "irm-eks-alertmanager.url"))
            self.assertEqual(self.oc._url(c.LAB), ("https://lab.invalid/", "", "irm-alertmanager.url"))
            for n in ("irm-alertmanager.url", "irm-eks-alertmanager.url"):
                (d / n).write_text("oncall.invalid/KEY123/")
            self.oc.set_post(None)
            r = self.page()
            self.assertFalse(r["ok"])
            self.assertNotIn("KEY123", json.dumps(r), "오류 글에 통합 키를 넣지 않는다")

    def test_resolve_goes_where_it_was_opened(self):
        d, posts = Path(self.tmp) / "oncall", []
        d.mkdir()
        (d / "irm-alertmanager.url").write_text("https://lab.invalid/")
        self.oc.set_post(None)
        with mock.patch.dict(os.environ, {"OPS_ONCALL_DIR": str(d)}), \
                mock.patch.object(self.oc, "_http_post", lambda b, u: (posts.append((u, b["status"])), (200, "Ok."))[1]):
            self.assertIn("irm-alertmanager.url", self.page()["note"])
            (d / "irm-eks-alertmanager.url").write_text("https://eks.invalid/")
            self.oc.page_oncall({"action": "resolve", "alertname": "X", "reason": "manual", "goal": "x"})
            self.page()
        self.assertEqual(posts, [("https://lab.invalid/", "firing"), ("https://lab.invalid/", "resolved"),
                                 ("https://eks.invalid/", "firing")])

    def test_unknown_channel_still_pages(self):
        self.chat = ""
        self.assertTrue(self.page()["ok"])
        lg = self.m["llmguard"]
        self.assertTrue(lg._page(lg._alarm_turn("🚨 알람 발생: Y"), "요약"))
        self.assertEqual(len(self.sent), 2)

    def test_model_cannot_use_code_only_reason(self):
        r = json.loads(self.oc.page_oncall({"alertname": "X", "reason": "cluster_mismatch", "summary": "s", "goal": "x"}))
        self.assertFalse(r["ok"])
        self.assertFalse(self.sent)

    def test_llm_outage_page_uses_turn_channel(self):
        lg = self.m["llmguard"]
        self.assertTrue(lg._page(lg._alarm_turn("🚨 알람 발생: X"), "요약"))
        self.chat = base.CHAN  # 타이머가 도는 동안 맥락이 바뀌어도 턴 때 정한 클러스터로 간다
        self.assertEqual(self.sent[0]["commonLabels"]["cluster_id"], "urlshortener")


class ChainClusterTest(tac.AutoChainTest):
    """자동 사슬: 채널과 알람의 클러스터가 어긋나면 조치 0회·호출."""

    def setUp(self):
        super().setUp()
        ProdBase.use_prod(self)
        self.asked = []
        self.rt._get = lambda path, raw=False, cluster=None: (self.asked.append((cluster.id, path)), self.am)[1]

    write = ProdBase.write

    def text(self, cluster, name="OpsApiMemoryHigh"):
        self.first["text"] = tac.ALERT_TEXT.replace("· ops-lab", f"· {cluster}").replace("OpsApiMemoryHigh", name)
        self.am[0]["labels"].update(cluster_id=cluster, alertname=name)

    def assert_paged_only(self, r, seen):
        self.assertEqual((r["status"], r["alert_cluster"], r["paged"]), ("cluster_mismatch", seen, True), r)
        self.assertEqual(self.events, [("page", "cluster_mismatch")], "시작 알림·조치 0회, 호출 1회")

    def test_lab_alert_in_prod_channel(self):
        self.assert_paged_only(self.chain(), "ops-lab")
        self.assertEqual(self.asked, [])

    def test_eks_alert_in_lab_channel(self):
        self.chat = base.CHAN
        self.text("urlshortener")
        self.assert_paged_only(self.chain(), "urlshortener")

    def test_label_disagrees_with_text(self):
        self.chat = base.CHAN
        for label in ("urlshortener", ""):
            self.events.clear()
            self.am[0]["labels"]["cluster_id"] = label
            r = self.chain()
            self.assertEqual((r["status"], r["paged"]), ("cluster_mismatch", True), r)
            self.assertNotIn("dispatch", self.kinds())
            self.assertNotIn("notice", self.kinds())

    def test_prod_memory_alert_asks_for_prod_only(self):
        """요청·시작 알림이 prod를 가리킨다. ops-run이 이 칸으로 prod job을 고르므로 lab은 조치되지 않는다(6단계-3g)."""
        self.text("urlshortener")
        r = self.chain()
        self.assertEqual(r["status"], "queued", r)
        self.assertEqual(self.kinds(), ["notice", "dispatch"])
        self.assertIn("*대상:* 🔴 *prod* EKS `urlshortener`\n", self.events[0][1])
        d = self.ledger.load(r["request_id"])
        self.assertEqual((d["exec_request"]["cluster"], d["exec_request"]["origin"], d["chat_id"]), ("urlshortener", "auto-chain", PROD))
        self.assertEqual((d["asking"]["what"], d["asking"]["limit_min"]), ("approval", 90))
        self.assertEqual({c for c, _p in self.asked}, {"urlshortener"})

    def test_cluster_comes_from_channel_not_from_caller(self):
        ex = self.m["exectools"]
        auto = {"origin": "auto-chain", "alertname": "OpsApiMemoryHigh", "fingerprint": tac.FP, "starts_at": tac.STARTS,
                "notice_ts": "1.2", "cluster": "ops-lab"}
        ctx = {"actor": base.ALERT, "chat": PROD, "thread": base.THREAD}
        json.loads(ex.request(self.rid(), ctx, "rolling-restart", "x", self.ac._opener(), {"target": "api"}, auto=auto))
        self.assertEqual(self.ledger.load(self.rid())["exec_request"]["cluster"], "urlshortener")

    def test_other_prod_alerts_have_no_action(self):
        self.text("urlshortener", "OpsTargetDown")
        r = self.chain()
        self.assertEqual((r["status"], r["channel_cluster"]), ("no_action", "urlshortener"))
        self.assertEqual(self.events, [])

    def test_recurrence_counts_only_this_cluster(self):
        self.text("urlshortener")
        self.ledger_with([50, 20])                               # cluster 칸 없음 = lab 기록
        self.assertEqual(self.chain()["status"], "queued")

    def test_third_prod_recurrence_pages(self):
        self.text("urlshortener")
        self.ledger_with([50, 20], cluster="urlshortener")
        self.assertEqual(self.chain()["status"], "recurrence_limit")
        self.assertNotIn("dispatch", self.kinds())

    def test_prod_records_do_not_count_for_lab(self):
        self.chat = base.CHAN
        self.ledger_with([50, 20], cluster="urlshortener")
        self.assertEqual(self.chain()["status"], "queued")

    def test_prod_i9_pages_eks_after_checking_eks_alertmanager(self):
        self.text("urlshortener", "HighErrorRate")
        r = self.chain()
        self.assertEqual((r["status"], r["paged"]), ("paged", True), r)
        self.assertEqual([c for c, _p in self.asked], ["urlshortener"])
        self.assertIn("/kube-prometheus-stack-alertmanager:9093/", self.asked[0][1])

    def other_thread(self, ts):
        self.first["ts"] = ts
        self.context.set_provider(lambda: {"actor": self.actor, "chat": self.chat, "thread": ts, "message": ts, "platform": "slack"})

    def test_i9_pages_every_time_while_eks_is_unreadable(self):
        self.text("urlshortener", "HighErrorRate")

        def boom(*_a, **_k):
            raise self.m["ekstoken"].EksUnavailable("만료")
        self.rt._get = boom
        for i in range(3):  # 못 읽는 동안 온 알람은 서로 다른 장애일 수 있다
            self.other_thread(f"179794267{i}.000100")
            r = self.chain()
            self.assertEqual((r["status"], r["paged"]), ("paged", True), r)
        self.assertEqual(self.kinds(), ["page"] * 3)

    def test_i9_failed_page_does_not_silence_next_thread(self):
        self.text("urlshortener", "HighErrorRate")
        oc, answers = self.m["oncalltools"], [(500, "x"), (200, "Ok."), (200, "Ok.")]
        oc.set_post(lambda b: (self.events.append(("page", "x")), answers.pop(0))[1])
        seen = []
        for i in range(3):
            self.other_thread(f"179794268{i}.000100")
            r = self.chain()
            seen.append((r["status"], r.get("paged")))
        self.assertEqual(seen, [("paged", False), ("paged", True), ("duplicate", None)])

    def test_dns_followup_refused_in_prod_channel(self):
        ct = sys.modules["ops_fake_under_test.changetools"]
        with mock.patch.object(ct, "followup_enabled", lambda: True):
            spec, bad = ct.followup_spec(self.rid(), {"playbook": "noop"}, base.A)
            self.assertIsNone(spec)
            self.assertIn("lab 채널", json.dumps(bad, ensure_ascii=False))
            self.chat = base.CHAN
            self.assertIsNotNone(ct.followup_spec(self.rid(), {"playbook": "noop"}, base.A)[0])

    def test_lab_still_works(self):
        self.chat = base.CHAN
        self.assertEqual(self.chain()["status"], "queued")
        self.assertEqual(self.kinds(), ["notice", "dispatch"])
        self.assertEqual({c for c, _p in self.asked}, {"ops-lab"})

    def test_person_in_prod_channel_cannot_run_lab_playbooks(self):
        ex = self.m["exectools"]
        for pb, args in (("rolling-restart", {}), ("monitoring-agents", {"target": "bastion"}), ("noop", {}),
                         ("security-patch", {"host": "dev-bastion"}), ("rds-temp-user", {"env": "dev"})):
            r = json.loads(ex.request(self.rid(), {"actor": base.A, "chat": PROD, "thread": base.THREAD}, pb, "x", None, args))
            self.assertEqual(r["error"], "cluster_no_exec", pb)
        self.assertEqual(self.events, [])
        self.assertIsNone(self.ledger.load(self.rid()), "장부도 열지 않는다")


for _n in [n for n in dir(tac.AutoChainTest) if n.startswith("test")]:
    if _n not in ChainClusterTest.__dict__:
        setattr(ChainClusterTest, _n, None)


class PlatformTest(ProdBase):
    def test_eks_services_match_platform_rbac(self):
        """프록시로 여는 서비스가 플랫폼 RBAC resourceNames와 정확히 같다(체크아웃이 있을 때만)."""
        rel = "cluster-addons/ops-access/manifests/rbac.yaml"
        f = next((p for r in ("plat-s6-3d", "Url-Shortener-EKS-Platform") if (p := Path.home() / "dev" / r / rel).exists()), None)
        if not f:
            self.skipTest("플랫폼 ops-access 체크아웃 없음")
        block = re.findall(r"resources: \[services/proxy\]\n\s+resourceNames:((?:\n\s+- .*)+|\s*\[.*\])", f.read_text())
        want = set(re.findall(r'"([a-z-]+:\d+)"', "".join(block)))
        c = self.m["clusters"].EKS
        self.assertEqual({p.split("/services/")[1].split("/")[0] for p in (c.prom, c.am, c.loki)}, want)
        self.assertEqual(c.app, "", "prod 앱에는 직접 묻지 않는다")

    def test_only_memory_restart_and_ip_block_reach_prod(self):
        prod = lambda d: {k for k, v in d.items() if "urlshortener" in v.get("clusters", ())}  # noqa: E731
        self.assertEqual(prod(self.m["autochain"].TABLE), {"OpsApiMemoryHigh"})
        self.assertEqual(prod(self.m["exectools"].PLAYBOOKS), {"rolling-restart", "ip-block"})
        human = {k for k, v in self.m["exectools"].PLAYBOOKS.items() if v.get("human_prod")}
        self.assertEqual(human, {"ip-block"}, "prod에서 사람 요청을 받는 것은 IP 차단 하나(7단계 결정 10)")


if __name__ == "__main__":
    unittest.main()
