"""EKS 설치(bin/ops-install.py, 6단계-3h)와 up --tfdir 연결. 가짜 실행기로 순서·멈춤 조건·비밀값 취급을 시험한다.
실제 aws·kubectl·helm·terraform·Slack·IRM·Healthchecks는 부르지 않는다.
"""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import json
import os
import re
import tempfile
import types
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP = tempfile.TemporaryDirectory()
TMP = Path(_TMP.name)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "bin" / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_old = os.environ.get("OPS_AGENT_HOME")
os.environ["OPS_AGENT_HOME"] = str(TMP / "agent")
op = load("ops_power_inst", "ops-power.py")
os.environ.pop("OPS_AGENT_HOME") if _old is None else os.environ.__setitem__("OPS_AGENT_HOME", _old)
oi = load("ops_install_t", "ops-install.py")

HOME, PLAT, CREDS = TMP / "agent", TMP / "plat", TMP / "creds"
ACC = "1111" + "2222" + "3333"
NOW = dt.datetime(2026, 12, 23, 1, 0, tzinfo=dt.timezone.utc)
SHA = "a" * 40
PEM = "-----BEGIN CERTIFICATE-----\nMIIBfake\n-----END CERTIFICATE-----\n"
NLB = "k8s-traefik-abc.elb.ap-northeast-2.amazonaws.com"
DBPW, REDISPW, GRAFPW = "p@ss/w:rd#1", "redis/pw@2", "graf-pw-3"
BOT, AGENT = "xoxb-" + "alert-token", "xoxb-" + "agent-token"
HOOK, IRM, HC = "https://hooks.slack.com/services/T/B/hookvalue", "https://irm.example/eks-value", "https://hc-ping.com/uuid-eks"
SECRETS = [DBPW, urllib.parse.quote(DBPW, safe=""), REDISPW, urllib.parse.quote(REDISPW, safe=""), GRAFPW, BOT, AGENT, HOOK, IRM, HC]
APPS = {"metrics-server": 0, "ops-storage": 1, "kube-prometheus-stack": 2, "loki": 2, "alloy": 2, "ops-access": 1, "cert-manager": 0,
        "traefik": 0, "url-shortener": 1, "url-shortener-traefik-routing": 1, "karpenter": 0, "ops-probe": 1, "ops-rules": 1,
        "ops-block": 1}
FILES = {"cluster-addons/metric-server": "metrics-server", "cluster-addons/storage": "ops-storage", "cluster-addons/prometheus": "kube-prometheus-stack",
         "cluster-addons/loki": "loki", "cluster-addons/alloy": "alloy", "cluster-addons/ops-access": "ops-access",
         "cluster-addons/cert-manager": "cert-manager", "cluster-addons/traefik": "traefik", "cluster-addons/karpenter": "karpenter",
         "cluster-addons/ops-probe": "ops-probe", "cluster-addons/ops-rules": "ops-rules",
         "cluster-addons/ops-block": "ops-block"}


def role(n):
    return f"arn:aws:iam::{ACC}:role/{n}"


def outputs():
    v = {"eks_cluster_name": "urlshortener", "eks_cluster_endpoint": "https://ABC.gr7.ap-northeast-2.eks.amazonaws.com",
         "alb_controller_role_arn": role("alb"), "vpc_id": "vpc-1", "karpenter_node_role_arn": role("karp-node"),
         "rds_primary_endpoint": "db.x.ap-northeast-2.rds.amazonaws.com:5432",
         "rds_replica_endpoint": "db-replica.x.ap-northeast-2.rds.amazonaws.com:5432",
         "ops_eks_role_arns": {n: role(n) for n in oi.EKS_ROLES}}
    return {k: {"value": x} for k, x in v.items()}


class World:
    def __init__(self):
        self.log, self.docs = [], []                      # 명령, 표준 입력 문서
        self.outs = outputs()
        self.entries = [role(n) for n in (*oi.EKS_ROLES, "karp-node")]
        self.applied = []                                 # 넣은 Argo 앱 순서
        self.app_state = {}                               # 앱 이름 → 덮어쓸 status
        self.image = True
        self.node_ready = True
        self.fail = {}                                    # 명령에 든 낱말 → stderr
        self.records = [{"Name": oi.API_HOST, "Type": "A", "AliasTarget": {"DNSName": "dualstack.old.elb.ap-northeast-2.amazonaws.com."}}]
        self.zones = [{"Id": "/hostedzone/Z1", "Name": oi.ZONE, "Config": {"PrivateZone": False}}]
        self.nlb_active = True
        self.probe_values = ["0", "1"]
        self.expired_at = "2026-12-23T01:00:05Z"
        self.rules = ["OpsVolumeUsageHigh", "OpsApiMemoryHigh", "OpsApiDown"]
        self.receivers = list(oi.RECEIVERS) + ["null"]
        self.labels, self.alerts = ["app"], []
        self.appcheck = "primary=True replica=True redis=True"
        self.cert_missing_first = 1
        self.pvc_phase = "Bound"
        self.revision = SHA
        self.extra_apps = []
        self.releases = {}                                # helm 릴리스 → 상태
        self.ops = {}                                     # 앱 → operationState(patch가 바꾼다)
        self.patches = []
        self.cert_ready = True
        self.nodes_error_first = 0

    def items(self, xs):
        return 0, json.dumps({"items": xs}), ""

    def __call__(self, cmd, interactive=False, env=None, stdin=None):
        self.log.append(list(cmd))
        if stdin is not None:
            self.docs.append((list(cmd), json.loads(stdin)))
        for word, err in self.fail.items():
            if word in cmd:
                return 1, "", err
        if cmd[0] == "terraform":
            return 0, json.dumps(self.outs), ""
        if cmd[0] == "helm" and "list" in cmd:
            name = cmd[cmd.index("--filter") + 1].strip("^$")
            return 0, json.dumps([{"name": name, "status": self.releases[name]}] if name in self.releases else []), ""
        if cmd[0] == "helm":
            return 0, "", ""
        if cmd[0] == "ps":
            return 1, "", ""
        if cmd[0] == "aws":
            who = "user/ops" if cmd[2] == op.guard.K8S_PROFILE else "root"
            a = cmd[cmd.index("json") + 1:]
            if a[:2] == ["sts", "get-caller-identity"]:
                return 0, json.dumps({"Arn": f"arn:aws:iam::{ACC}:{who}"}), ""
            assert (a[:2] == ["sts", "assume-role"]) == (who != "root"), cmd      # 클러스터 신원은 AssumeRole에만, 나머지는 인프라 신원
            return self.aws(a)
        assert cmd[:5] == ["kubectl", "--kubeconfig", str(op.KUBECONFIG), "--context", "ops-prod"], cmd
        return self.kube(cmd[5:])

    def aws(self, a):
        head = a[:2]
        if head == ["eks", "describe-cluster"]:
            return 0, json.dumps({"cluster": {"status": "ACTIVE", "endpoint": "https://ABC.gr7.ap-northeast-2.eks.amazonaws.com",
                                              "certificateAuthority": {"data": base64.b64encode(PEM.encode()).decode()}}}), ""
        if head == ["sts", "assume-role"]:
            return 0, json.dumps({"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T",
                                                  "Expiration": (NOW + dt.timedelta(hours=4)).isoformat()}}), ""
        if head == ["eks", "list-access-entries"]:
            return 0, json.dumps({"accessEntries": self.entries}), ""
        if head == ["ecr", "describe-images"]:
            assert a[-1] == "imageTag=sha-1234567", a
            return (0, "{}", "") if self.image else (254, "", "An error occurred (ImageNotFoundException)")
        if head == ["elbv2", "describe-load-balancers"]:
            return 0, json.dumps({"LoadBalancers": [
                {"DNSName": "other.elb.ap-northeast-2.amazonaws.com", "Type": "network", "State": {"Code": "active"}, "CanonicalHostedZoneId": "ZX"},
                {"DNSName": NLB, "Type": "network", "State": {"Code": "active" if self.nlb_active else "provisioning"},
                 "CanonicalHostedZoneId": "ZNLB"}]}), ""
        if head == ["route53", "list-hosted-zones-by-name"]:
            return 0, json.dumps({"HostedZones": self.zones}), ""
        if head == ["route53", "list-resource-record-sets"]:
            return 0, json.dumps({"ResourceRecordSets": self.records + [{"Name": "argocd.bidservice.store.", "Type": "A"}]}), ""
        if head == ["route53", "change-resource-record-sets"]:
            return 0, json.dumps({"ChangeInfo": {"Id": "/change/C1"}}), ""
        if head == ["route53", "get-change"]:
            return 0, json.dumps({"ChangeInfo": {"Status": "INSYNC"}}), ""
        return 1, "", "unknown aws"

    def kube(self, a):
        if a == ["get", "namespaces", "-o", "name"]:
            return 0, "namespace/default", ""
        if a[:2] == ["get", "nodes"] and self.nodes_error_first:
            self.nodes_error_first -= 1
            return 1, "", "Error from server (ServiceUnavailable)"
        if a[:2] == ["get", "nodes"]:
            return self.items([{"status": {"conditions": [{"type": "Ready", "status": "True" if self.node_ready else "False"}]}}])
        if a[:2] == ["get", "pvc"]:
            return self.items([{"metadata": {"name": "data"}, "status": {"phase": self.pvc_phase}}])
        if a[:2] == ["get", "--raw"]:
            return self.raw(a[2])
        if a[0] == "apply" and "--server-side" in a:
            return 0, "", ""
        if a[:2] == ["apply", "-f"]:
            rel = str(Path(a[2]).relative_to(PLAT.resolve()))
            name = FILES.get(str(Path(rel).parent)) or {"application.yaml": "url-shortener", "application-traefik-routing.yaml":
                                                        "url-shortener-traefik-routing"}.get(Path(rel).name)
            if name:
                self.applied.append(name)
            return 0, "", ""
        if "annotate" in a or "rollout" in a:
            return 0, "", ""
        if a[:4] == ["-n", "argocd", "get", "applications.argoproj.io"]:
            return 0, json.dumps({"spec": {"syncPolicy": {"automated": {"prune": True}, "syncOptions": ["ServerSideApply=true"], "retry": {"limit": 3}}},
                                  "status": self.state(a[4])}), ""
        if a[:4] == ["-n", "argocd", "patch", "applications.argoproj.io"]:
            doc = json.loads(a[-1])
            self.patches.append((a[4], doc))
            if a[4] in self.ops:
                self.ops[a[4]] = self.ops[a[4]].get("then") or {"phase": "Succeeded"}
            return 0, "", ""
        if a[:2] == ["get", "applications.argoproj.io"]:
            return self.items([{"metadata": {"name": n}, "status": self.state(n)} for n in self.applied] + self.extra_apps)
        if a[:4] == ["-n", "traefik", "get", "service"]:
            return 0, json.dumps({"status": {"loadBalancer": {"ingress": [{"hostname": NLB}]}}}), ""
        if a[:4] == ["-n", "ops-block", "get", "cronjob"]:
            assert "ops-block" in self.applied
            return 0, json.dumps({"status": {"lastSuccessfulTime": self.expired_at} if self.expired_at else {}}), ""
        if "certificates.cert-manager.io" in a:
            if self.cert_missing_first:
                self.cert_missing_first -= 1
                return 1, "", "Error from server (NotFound)"
            return 0, json.dumps({"status": {"conditions": [{"type": "Ready", "status": str(self.cert_ready)}]}}), ""
        if a[0] == "get" and a[1].startswith(("ec2nodeclasses", "nodepools")):
            return 0, json.dumps({"status": {"conditions": [{"type": "Ready", "status": "True"}]}}), ""
        if "exec" in a:
            return 0, "log line\n" + self.appcheck + "\n", ""
        return 1, "", "unknown kubectl"

    def state(self, name):
        kind = APPS[name]
        sync = {"status": "Synced"}
        if kind == 1:
            sync["revision"] = self.revision
        if kind == 2:
            sync["revisions"] = ["1.2.3", self.revision]
        st = {"sync": sync, "health": {"status": "Healthy"}, "operationState": {"phase": "Succeeded"}}
        st.update(self.app_state.get(name, {}))
        if name in self.ops:
            st["operationState"] = self.ops[name]
            if self.ops[name]["phase"] != "Succeeded":
                st["sync"] = {**sync, "status": "OutOfSync"}
        return st

    def raw(self, path):
        u = urllib.parse.urlsplit(path)
        q = dict(urllib.parse.parse_qsl(u.query))
        assert u.path.startswith("/api/v1/namespaces/monitoring/services/"), path
        svc, rest = u.path.split("/services/")[1].split("/proxy")
        if svc == oi.PROM and rest == "/api/v1/query":
            assert q["query"] == 'min(probe_success{job="ops-probe"})', q
            v = self.probe_values.pop(0) if len(self.probe_values) > 1 else self.probe_values[0]
            return 0, json.dumps({"data": {"result": [{"value": [1, v]}] if v else []}}), ""
        if svc == oi.PROM and rest == "/api/v1/rules":
            return 0, json.dumps({"data": {"groups": [{"rules": [{"name": n} for n in self.rules]}]}}), ""
        if svc == oi.AM and rest == "/api/v2/receivers":
            return 0, json.dumps([{"name": n} for n in self.receivers]), ""
        if svc == oi.AM and rest == "/api/v2/alerts":
            assert q["filter"] == 'ai_ops="enabled"'
            return 0, json.dumps(self.alerts), ""
        if svc == oi.LOKI and rest == "/loki/api/v1/labels":
            return 0, json.dumps({"data": self.labels}), ""
        return 1, "", "404"


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def __call__(self):
        return self.t


class InstallTest(unittest.TestCase):
    def setUp(self):
        import shutil
        for d in (HOME, PLAT, CREDS):
            shutil.rmtree(d, ignore_errors=True)
        (HOME / "aws").mkdir(parents=True)
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
        op.guard.KEEP = HOME / "aws/keep.json"
        (HOME / "oncall").mkdir()
        CREDS.mkdir()
        self.put(HOME / ".env", f"# 주석\nALERT_SENDER_BOT_TOKEN={BOT}\nSLACK_BOT_TOKEN={AGENT}\nOPS_PROD_CHANNEL_ID=C0PRODCHAN\nOPS_LAB_CHANNEL_ID=C0LABCHANN\n")
        for f, v in (("irm-eks-alertmanager.url", IRM), ("irm-alertmanager.url", "https://irm.example/lab"), ("hc-eks-watchdog.url", HC),
                     ("hc-watchdog.url", "https://hc-ping.com/uuid-lab"), ("hc-api.key", "k" * 8)):
            self.put(HOME / "oncall" / f, v + "\n")
        for f, v in (("db-password", DBPW), ("redis-password", REDISPW), ("grafana-admin-user", "admin"),
                     ("grafana-admin-password", GRAFPW), ("slack-webhook-url", HOOK)):
            self.put(CREDS / f, v)
        oi.CREDS = CREDS
        self.tf = PLAT / "terraform"
        (self.tf / ".terraform").mkdir(parents=True)
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "urlshortener/practice/terraform.tfstate", "allowed_account_ids": [ACC]}}}))
        self.text(self.tf / "terraform.tfvars", f'expected_account_id = "{ACC}"\neks_admin_principal_arn = "arn:aws:iam::{ACC}:user/ops"\n')
        for d in FILES:
            self.text(PLAT / d / "application.yaml", "kind: Application\n")
        for f in ("argocd/application.yaml", "argocd/application-traefik-routing.yaml", "karpenter/ec2nodeclass.yaml", "karpenter/nodepool.yaml"):
            self.text(PLAT / "url-shortener/k8s" / f, "x: 1\n")
        self.text(PLAT / "cluster-addons/argocd/values.yaml", "x: 1\n")
        self.text(PLAT / "url-shortener/url-shortener-chart/values.prod.yaml", "api:\n  image:\n    repository: r\n    tag: sha-1234567\n")
        self.text(PLAT / "cluster-addons/ops-rules/manifests/ops-eks-rules.yaml",
                  "".join(f"        - alert: {n}\n" for n in ("OpsVolumeUsageHigh", "OpsApiMemoryHigh", "OpsApiDown")))
        keys = ["AWS_PROFILE", "TF_VAR_environment", "TF_VAR_aws_region", "OPS_EKS_CLUSTER", op.ROLE_ARN_ENV, "TF_DATA_DIR", "TF_WORKSPACE",
                "TF_CLI_CONFIG_FILE", "TERRAFORM_CONFIG", *op.guard.ENV_KEYS]
        self.env = {k: os.environ.get(k) for k in keys}
        for k in keys:
            os.environ.pop(k, None)
        os.environ.update(AWS_PROFILE="p", TF_VAR_environment="practice")
        self.w, self.clock, self.out, self.hc, self.now = World(), Clock(), [], "up", NOW
        self.irm, self.users = 200, {AGENT: "U0AGENT01", BOT: "U0ALERT01"}
        self.asked, self.source_error = [], None

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    @staticmethod
    def put(p, v):
        p.write_text(v)
        p.chmod(0o600)

    @staticmethod
    def text(p, v):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)

    def source(self, _tfdir):
        if self.source_error:
            raise op.Stop(1, self.source_error)
        return "o/r", SHA

    def up(self, *args, account=ACC):
        p = op.Power("p", run=self.w, http=lambda m, u, k: (200, {"status": self.hc}), sleep=self.clock.sleep, clock=self.clock,
                     now=lambda: self.now, out=self.out.append, spawn=lambda c: 4242)

        def make(me, pw, tfdir):
            return oi.Installer(me, pw, tfdir, status=lambda u: (self.asked.append(u), self.irm)[1],
                                whoami=lambda t: self.users.get(t, ""), source=self.source)
        p.installer = make
        return op.main(["up", "--profile", "p", *(args or ("--tfdir", str(self.tf)))], power=p, who=lambda _: account)

    def writes(self):
        return [c for c in self.w.log if (c[0] == "kubectl" and ("apply" in c or "annotate" in c or "exec" in c))
                or (c[0] == "helm" and "upgrade" in c) or "change-resource-record-sets" in c]

    def secret(self, name):
        return next(d for _, d in self.w.docs if d.get("kind") == "Secret" and d["metadata"]["name"] == name)

    # ── 끝까지 ─────────────────────────────────────────────
    def test_happy_path(self):
        self.assertEqual(self.up(), 0, self.out)
        self.assertEqual(self.w.applied, ["metrics-server", "ops-storage", "kube-prometheus-stack", "loki", "alloy", "ops-access", "cert-manager",
                                          "traefik", "url-shortener", "url-shortener-traefik-routing", "ops-block", "karpenter", "ops-probe", "ops-rules"])
        self.assertEqual(self.out[-1], "판정: 켜기 끝")
        self.assertEqual(sum(o.startswith("[") for o in self.out), 22)
        self.assertEqual(op.ROLE_ARN_FILE.read_text().strip(), role("ops-hermes-eks-read"))
        self.assertEqual(self.asked, [IRM])                                        # Healthchecks URL은 부르지 않는다(부르면 핑이 된다)

    def test_no_secret_in_argv_output_or_files(self):
        self.up()
        everything = "\n".join(" ".join(c) for c in self.w.log) + "\n".join(self.out)
        for s in SECRETS:
            self.assertNotIn(s, everything)
        for f in HOME.rglob("*"):
            if f.is_file() and f.name != ".env" and f.parent.name != "oncall":
                for s in SECRETS:
                    self.assertNotIn(s, f.read_text(errors="replace"), f)
        self.assertNotIn(ACC, "\n".join(self.out))

    def test_secret_contents(self):
        self.up()
        app = self.secret("url-shortener-secret")
        self.assertEqual(app["metadata"]["namespace"], "url-shortener")
        d = app["stringData"]
        for key, host in (("DATABASE_URL", "db.x"), ("DATABASE_READ_URL", "db-replica.x")):
            u = urllib.parse.urlsplit(d[key])
            self.assertEqual((u.scheme, u.username, urllib.parse.unquote(u.password), u.port, u.path), ("postgresql", "postgres", DBPW, 5432, "/urldb"))
            self.assertTrue(u.hostname.startswith(host + "."))
        r = urllib.parse.urlsplit(d["REDIS_URL"])
        self.assertEqual((r.hostname, urllib.parse.unquote(r.password)), ("redis-master", REDISPW))
        self.assertEqual(self.secret("alert-sender")["stringData"], {
            "token": BOT, "irm-url": IRM,
            "ops-prod.tmpl": '{{ define "ops.prod.channel" }}C0PRODCHAN{{ end }}{{ define "ops.prod.agent" }}U0AGENT01{{ end }}'})
        self.assertEqual(self.secret("alertmanager-heartbeat-secret")["stringData"], {"webhook-url": HC})
        self.assertEqual(self.secret("alertmanager-slack-secret")["stringData"], {"webhook-url": HOOK})
        self.assertEqual(self.secret("grafana-admin-secret")["stringData"], {"admin-user": "admin", "admin-password": GRAFPW})
        for cmd, doc in self.w.docs:
            if doc.get("kind") == "Secret":
                self.assertIn("--server-side", cmd)                                # last-applied 주석에 값이 한 벌 더 남지 않게

    def test_versions_and_redis_pinned(self):
        self.up()
        helms = [c for c in self.w.log if c[0] == "helm" and "upgrade" in c]
        self.assertEqual([c[c.index("--install") + 1] for c in helms], ["aws-load-balancer-controller", "argocd", "redis"])
        for c in helms:
            self.assertRegex(c[c.index("--version") + 1], r"^\d+\.\d+\.\d+$")
            self.assertEqual(c[1:5], ["--kubeconfig", str(op.KUBECONFIG), "--kube-context", "ops-prod"])
        redis = next(d for c, d in self.w.docs if "redis" in c)
        self.assertRegex(redis["image"]["digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(redis["auth"]["password"], REDISPW)
        alb = next(d for c, d in self.w.docs if "aws-load-balancer-controller" in c)
        self.assertEqual((alb["vpcId"], alb["serviceAccount"]["annotations"]["eks.amazonaws.com/role-arn"]), ("vpc-1", role("alb")))

    def test_secrets_before_consumers(self):
        self.up()
        log = [" ".join(c) for c in self.w.log]
        docs = [d["metadata"]["name"] if d.get("kind") == "Secret" else "" for _, d in self.w.docs]
        self.assertLess(docs.index("url-shortener-secret"), docs.index("alert-sender"))
        stdin_at = [i for i, c in enumerate(self.w.log) if "--server-side" in c]
        prom = next(i for i, x in enumerate(log) if x.endswith("cluster-addons/prometheus/application.yaml"))
        self.assertEqual(sum(i < prom for i in stdin_at), 3 + 1 + 4)                 # 이름공간 3, 앱 Secret 1, monitoring 4

    def test_rerun_is_idempotent(self):
        self.assertEqual(self.up(), 0)
        self.w.records = [{"Name": oi.API_HOST, "Type": "A", "AliasTarget": {"DNSName": NLB + "."}}]
        self.w.log.clear()
        self.assertEqual(self.up(), 0, self.out)
        self.assertFalse(any("change-resource-record-sets" in c for c in self.w.log))

    # ── 설치 전에 멈춤(클러스터 변경 0) ─────────────────────
    def refuse(self, word, code=None):
        rc = self.up()
        self.assertNotEqual(rc, 0, self.out)
        if code:
            self.assertEqual(rc, code)
        self.assertTrue(any(word in o for o in self.out), self.out)
        self.assertEqual(self.writes(), [])
        self.assertFalse(op.SESSION.exists())
        self.assertFalse(any(s in o for o in self.out for s in SECRETS))

    def test_guard_and_overrides(self):
        self.assertEqual(self.up(account="9" * 12), 1)
        self.assertEqual(self.w.log, [])
        os.environ["TF_VAR_environment"] = "production"
        self.refuse("practice")
        self.assertEqual(self.w.log, [])
        os.environ["TF_VAR_environment"] = "practice"
        os.environ["TF_WORKSPACE"] = "x"
        self.refuse("TF_WORKSPACE", 3)

    def test_source_not_main(self):
        self.source_error = "막음: 로컬 HEAD가 GitHub main과 다르다"
        self.refuse("GitHub main")

    def test_missing_outputs(self):
        for n in ("alb_controller_role_arn", "vpc_id", "rds_primary_endpoint", "rds_replica_endpoint", "karpenter_node_role_arn", "ops_eks_role_arns"):
            with self.subTest(n):
                self.w.outs = outputs()
                self.w.outs.pop(n)
                self.out.clear()
                self.refuse("ops-exec-eks-act" if n == "ops_eks_role_arns" else n)
        self.w.outs = outputs()
        self.w.outs["rds_replica_endpoint"] = self.w.outs["rds_primary_endpoint"]
        self.refuse("같다")

    def test_state_without_cluster(self):
        self.w.outs.pop("eks_cluster_name")
        self.refuse("클러스터 출력이 없다")

    def test_run_cmd_passes_stdin(self):
        self.assertEqual(op.run_cmd(["cat"], stdin="값"), (0, "값", ""))

    def test_secret_files(self):
        cases = {"없음": lambda f: f.unlink(), "권한": lambda f: f.chmod(0o644), "빈 값": lambda f: self.put(f, "\n"),
                 "공백": lambda f: self.put(f, "a b"), "줄바꿈": lambda f: self.put(f, "a\nb")}
        for name, broke in cases.items():
            for f in (CREDS / "db-password", CREDS / "redis-password", HOME / "oncall/irm-eks-alertmanager.url", HOME / "oncall/hc-eks-watchdog.url"):
                with self.subTest(f"{name} {f.name}"):
                    old = f.read_text()
                    broke(f)
                    self.out.clear()
                    self.refuse(f.name, 3)
                    self.put(f, old)
        f = CREDS / "db-password"
        f.rename(CREDS / "real")
        f.symlink_to(CREDS / "real")
        self.refuse("링크", 3)

    def test_urls_not_mixed_with_lab(self):
        for eks, lab in (("irm-eks-alertmanager.url", "irm-alertmanager.url"), ("hc-eks-watchdog.url", "hc-watchdog.url")):
            with self.subTest(eks):
                f, old = HOME / "oncall" / eks, (HOME / "oncall" / eks).read_text()
                self.put(f, (HOME / "oncall" / lab).read_text())
                self.out.clear()
                self.refuse("lab용", 3)
                self.put(f, old)
        (HOME / "oncall/irm-alertmanager.url").rename(HOME / "oncall/away")               # 비교할 lab 파일이 없으면 조용히 건너뛰지 않는다
        self.out.clear()
        self.refuse("irm-alertmanager.url", 3)
        (HOME / "oncall/away").rename(HOME / "oncall/irm-alertmanager.url")
        self.put(HOME / "oncall/hc-eks-watchdog.url", "https://example.com/x")
        self.refuse("https://hc-ping.com/", 3)

    def test_channel_and_bots(self):
        env = (HOME / ".env").read_text()
        for a, b, word in (("C0PRODCHAN", "C0LABCHANN", "lab 채널"), ("C0PRODCHAN", "#prod", "OPS_PROD_CHANNEL_ID"),
                           ("OPS_PROD_CHANNEL_ID=C0PRODCHAN", "", "OPS_PROD_CHANNEL_ID"), (BOT, "oops", "ALERT_SENDER_BOT_TOKEN"), (AGENT, "oops", "SLACK_BOT_TOKEN")):
            with self.subTest(b or "없음"):
                self.put(HOME / ".env", env.replace(a, b))
                self.out.clear()
                self.refuse(word, 3)
        self.put(HOME / ".env", env)
        for token in (AGENT, BOT):
            with self.subTest(token[-11:]):
                old, self.users[token] = self.users[token], ""
                self.refuse("auth.test")
                self.users[token] = old
        self.users[AGENT] = 'U1"}}x'
        self.refuse("auth.test")

    def test_irm_url_must_answer_200(self):
        for code in (0, 403, 302):
            self.irm = code
            self.refuse("IRM")

    def test_role_arn_mismatch(self):
        self.put(op.ROLE_ARN_FILE, role("ops-hermes-eks-read").replace(ACC, "2" * 12))
        self.refuse("terraform output과 다르다", 3)

    # ── 도중에 멈춤 ─────────────────────────────────────────
    def halted(self, word, before):
        """word를 말하며 멈추고, before 앱은 넣지 않는다."""
        self.assertEqual(self.up(), 1, self.out)
        self.assertTrue(any(word in o for o in self.out), self.out)
        self.assertNotIn(before, self.w.applied)
        self.assertFalse(any("판정: 켜기 끝" in o for o in self.out))

    def test_image_missing_stops_before_app(self):
        self.w.image = False
        self.halted("ECR에 없다", "url-shortener")
        self.assertIn("traefik", self.w.applied)
        self.assertTrue(any(o.startswith("알림: 앱 앞에서") for o in self.out))

    def test_ecr_error_is_not_missing_image(self):
        self.w.fail["describe-images"] = "An error (AccessDenied)"
        self.refuse("ECR 이미지 조회 실패")

    def test_nodes_and_access_entries(self):
        self.w.node_ready = False
        self.halted("노드", "metrics-server")
        self.w.node_ready = True
        for gone in (*oi.EKS_ROLES, "karp-node"):
            with self.subTest(gone):
                self.w.entries = [role(n) for n in (*oi.EKS_ROLES, "karp-node") if n != gone]
                self.halted("접근 항목이 없다", "metrics-server")

    def test_each_app_must_be_synced_healthy_and_current(self):
        order = list(FILES.values())
        bad = [("OutOfSync", {"sync": {"status": "OutOfSync", "revision": SHA, "revisions": [SHA]}}), ("Degraded", {"health": {"status": "Degraded"}}),
               ("비어 있음", {"health": {}, "sync": {}})]
        for name in APPS:
            for label, st in bad:
                with self.subTest(f"{name} {label}"):
                    self.w, self.clock = World(), Clock()
                    self.out.clear()
                    self.w.app_state[name] = st
                    self.assertEqual(self.up(), 1, self.out)
                    self.assertEqual(self.w.applied[-1], name)
                    self.assertTrue(any(f"Argo 앱 {name}이" in o for o in self.out), self.out)
        self.assertEqual(len(order), 12)

    def waiter(self):
        p = op.Power("p", run=self.w, http=lambda m, u, k: (200, {}), sleep=self.clock.sleep, clock=self.clock,
                     now=lambda: self.now, out=self.out.append, spawn=lambda c: 1)
        return oi.Installer(op, p, str(self.tf))

    def test_until_tells_when_lookups_keep_failing(self):
        """12-24 밤: 로그인이 끊긴 것을 '준비 안 됨'으로만 보고 최대 15분 말없이 기다렸다."""
        def stopped():
            raise op.Stop(1, "막음: kubectl get nodes 실패(Unauthorized)")

        def odd():
            raise KeyError("items")
        for name, probe, word in (("멈춤", stopped, "Unauthorized"), ("앱 조회", lambda: "조회 실패: Unauthorized", "Unauthorized"), ("응답 꼴", odd, "KeyError")):
            with self.subTest(name):
                self.clock, self.out = Clock(), []
                with self.assertRaises(op.Stop):
                    self.waiter().until("노드", probe, 600)
                told = [o for o in self.out if "노드 조회가" in o]
                self.assertTrue(told and word in told[0] and "로그인" in told[0], self.out)
                self.assertIn("60초째", told[0])                       # 막 만든 것은 잠깐 없으므로 첫 1분은 조용히
                self.assertTrue(8 <= len(told) <= 10, len(told))       # 1분에 한 번

    def test_until_is_quiet_for_short_failures_and_normal_waits(self):
        seq = ["조회 실패: x"] * 5 + ["sync OutOfSync"] + ["조회 실패: x"] * 5 + ["health Progressing"] * 20 + [""]
        self.waiter().until("앱", lambda: seq.pop(0), 600)
        self.assertEqual((seq, self.out), ([], []))

    def test_stale_revision_waits(self):
        for name, kind in APPS.items():
            if not kind:
                continue
            with self.subTest(name):
                self.w, self.clock = World(), Clock()
                rev = {"revision": "b" * 40} if kind == 1 else {"revisions": ["1.0", "b" * 40]}
                self.w.app_state[name] = {"sync": {"status": "Synced", **rev}}
                self.out.clear()
                self.assertEqual(self.up(), 1)
                self.assertEqual(self.w.applied[-1], name)
                self.assertTrue(any("이 아님" in o for o in self.out), self.out)

    def test_app_deploy_operation_must_succeed(self):
        self.w.app_state["url-shortener"] = {"operationState": {"phase": "Failed", "message": f"job {ACC} failed"}}
        self.halted("배포 작업 Failed", "ops-probe")
        self.assertFalse(any(ACC in o for o in self.out))

    def test_failed_sync_is_retried_once(self):
        for name in ("url-shortener", "loki", "karpenter"):
            with self.subTest(name):
                self.w = World()
                self.w.ops[name] = {"phase": "Failed", "syncResult": {"revision": SHA}}
                self.out.clear()
                self.assertEqual(self.up(), 0, self.out)
                self.assertEqual(self.w.patches, [(name, {"operation": {
                    "initiatedBy": {"username": "ops-power"}, "sync": {"prune": True, "syncOptions": ["ServerSideApply=true"]}, "retry": {"limit": 3}}})])

    def test_failed_again_stops_after_one_retry(self):
        self.w.ops["url-shortener"] = {"phase": "Error", "then": {"phase": "Failed"}}
        self.halted("배포 작업 Failed", "ops-probe")
        self.assertEqual(len(self.w.patches), 1)

    def test_running_operation_on_old_commit_is_terminated(self):
        for op_state in ({"operation": {"sync": {"revision": "b" * 40}}}, {"syncResult": {"revisions": ["1.0", "b" * 40]}}):
            with self.subTest(str(op_state)[:20]):
                self.w = World()
                self.w.ops["url-shortener"] = {"phase": "Running", **op_state}
                self.out.clear()
                self.assertEqual(self.up(), 0, self.out)
                self.assertEqual(self.w.patches, [("url-shortener", {"status": {"operationState": {"phase": "Terminating"}}})])

    def test_running_operation_on_current_or_chart_only_app_is_left_alone(self):
        for name, rev in (("url-shortener", SHA), ("karpenter", "1.2.3")):
            with self.subTest(name):
                self.w, self.clock = World(), Clock()
                self.w.ops[name] = {"phase": "Running", "operation": {"sync": {"revision": rev}}}
                self.out.clear()
                self.assertEqual(self.up(), 1)
                self.assertEqual(self.w.patches, [])

    def test_interrupted_helm_release_stops_with_command(self):
        for name, state, verb in (("argocd", "pending-install", "uninstall argocd -n argocd"), ("redis", "pending-upgrade", "rollback redis -n url-shortener"),
                                  ("aws-load-balancer-controller", "pending-rollback", "rollback aws-load-balancer-controller -n kube-system")):
            with self.subTest(name):
                self.w = World()
                self.w.releases[name] = state
                self.out.clear()
                self.assertEqual(self.up(), 1)
                self.assertTrue(any(verb in o and "--kube-context ops-prod" in o for o in self.out), self.out)
                self.assertFalse(any(c[0] == "helm" and "upgrade" in c and name in c for c in self.w.log))
        self.w = World()
        self.w.releases.update(argocd="deployed", redis="failed")
        self.assertEqual(self.up(), 0, self.out)
        self.w.fail["list"] = "forbidden"
        self.out.clear()
        self.assertEqual(self.up(), 1)
        self.assertTrue(any("상태를 읽지 못했다" in o for o in self.out), self.out)

    def test_transient_read_error_while_waiting_is_not_fatal(self):
        self.w.nodes_error_first = 2
        self.assertEqual(self.up(), 0, self.out)

    def test_helm_ends_before_runner_kills_it(self):
        self.up()
        for c in (c for c in self.w.log if c[0] == "helm" and "upgrade" in c):
            self.assertLess(int(c[c.index("--timeout") + 1].rstrip("s")), 300)

    def test_late_certificate_does_not_block_ops_install(self):
        self.w.cert_ready = False
        self.assertEqual(self.up(), 0, self.out)
        self.assertEqual(self.w.applied[-1], "ops-rules")
        self.assertTrue(any(o.startswith("경고: 바깥 HTTPS") for o in self.out))
        self.assertEqual(self.out[-1], "판정: 켜기 끝(경고 1)")

    def test_probe_gate_before_rules(self):
        for v in ("0", ""):
            self.w = World()
            self.w.probe_values = [v]
            self.out.clear()
            self.halted("probe_success", "ops-rules")
            self.assertIn("ops-probe", self.w.applied)

    def test_block_expire_must_succeed_before_rules(self):
        self.w.expired_at = ""
        self.halted("IP 차단 해제 작업", "ops-rules")
        self.assertIn("ops-block", self.w.applied)

    def test_traefik_namespace_exists_before_alloy(self):
        self.assertEqual(self.up(), 0, self.out)
        made = [d["metadata"]["name"] for _, d in self.w.docs if d.get("kind") == "Namespace"]
        self.assertEqual(made, ["url-shortener", "monitoring", "traefik"])

    def test_rules_must_load(self):
        self.w.rules = ["OpsVolumeUsageHigh", "OpsApiDown"]
        self.assertEqual(self.up(), 1)
        self.assertTrue(any("OpsApiMemoryHigh" in o for o in self.out))

    def test_pvc_must_bind(self):
        self.w.pvc_phase = "Pending"
        self.halted("PVC data", "kube-prometheus-stack")

    def test_secret_failure_hides_body(self):
        self.w.fail["--server-side"] = f'Error from server (Forbidden): {DBPW} "{BOT}"'
        self.assertEqual(self.up(), 1)
        self.assertTrue(any("(Forbidden)" in o for o in self.out))
        self.assertFalse(any(DBPW in o or BOT in o for o in self.out))

    # ── DNS ────────────────────────────────────────────────
    def change(self):
        c = next((c for c in self.w.log if "change-resource-record-sets" in c), None)
        return json.loads(c[-1])["Changes"] if c else None

    def test_dns_alias(self):
        self.up()
        ch = self.change()
        self.assertEqual(len(ch), 1)
        rs = ch[0]["ResourceRecordSet"]
        self.assertEqual((ch[0]["Action"], rs["Name"], rs["Type"], rs["AliasTarget"]["DNSName"], rs["AliasTarget"]["HostedZoneId"]),
                         ("UPSERT", "api.bidservice.store.", "A", NLB, "ZNLB"))

    def test_dns_first_install_without_record(self):
        self.w.records = []
        self.assertEqual(self.up(), 0, self.out)
        self.assertTrue(self.change())

    def test_dns_unexpected_record_untouched(self):
        n = oi.API_HOST
        for recs in ([{"Name": n, "Type": "A", "ResourceRecords": [{"Value": "192.0.2.1"}]}], [{"Name": n, "Type": "CNAME"}],
                     [{"Name": n, "Type": "A", "AliasTarget": {"DNSName": "d1.cloudfront.net."}}],
                     [{"Name": n, "Type": "A", "SetIdentifier": "w", "AliasTarget": {"DNSName": NLB}}],
                     [*World().records, {**World().records[0], "Type": "AAAA"}]):
            with self.subTest(recs[-1]["Type"]):
                self.w = World()
                self.w.records = recs
                self.out.clear()
                self.halted("예상 밖 레코드", "url-shortener")
                self.assertIsNone(self.change())

    def test_dns_zone_ambiguous(self):
        z = self.w.zones[0]
        for zones in ([], [z, z], [{**z, "Config": {"PrivateZone": True}}], [{**z, "Name": "other.store."}]):
            self.w = World()
            self.w.zones = zones
            self.out.clear()
            self.halted("공개 존", "url-shortener")
            self.assertIsNone(self.change())

    def test_nlb_must_be_active(self):
        self.w.nlb_active = False
        self.halted("NLB", "url-shortener")
        self.assertIsNone(self.change())

    # ── 점검 ───────────────────────────────────────────────
    def test_final_check_failures(self):
        for attr, val, word in (("appcheck", "primary=True replica=False redis=True", "replica=False"), ("appcheck", "error=OperationalError", "OperationalError"),
                                ("receivers", ["ops-prod-alerts", "heartbeat-receiver"], "irm-oncall"), ("labels", [], "Loki"),
                                ("extra_apps", [{"metadata": {"name": "broken"}, "status": {}}], "broken")):
            with self.subTest(word):
                self.w = World()
                setattr(self.w, attr, val)
                self.out.clear()
                self.assertEqual(self.up(), 1, self.out)
                self.assertTrue(any(word in o for o in self.out), self.out)

    def test_app_check_output_not_echoed_if_odd(self):
        self.w.appcheck = f"postgresql://postgres:{DBPW}@db"
        self.assertEqual(self.up(), 1)
        self.assertFalse(any(DBPW in o for o in self.out))

    def test_late_signals_are_warnings(self):
        self.hc = "paused"
        self.w.alerts = [{"labels": {"alertname": "OpsApiDown"}}]
        self.assertEqual(self.up(), 0, self.out)
        self.assertEqual(self.out[-1], "판정: 켜기 끝(경고 2)")
        self.assertTrue(any("OpsApiDown" in o for o in self.out))

    def test_session_limit_stops_new_steps(self):
        op.SESSION.write_text(json.dumps({"started": (NOW - dt.timedelta(hours=3)).isoformat()}))
        self.assertEqual(self.up(), 1)
        self.assertTrue(any("3시간" in o for o in self.out))
        self.assertEqual(self.writes(), [])

    def test_other_cluster_admin_stops_before_any_change(self):
        """terraform 입력의 관리자가 로그인한 사용자가 아니면 kubectl이 거부된다. 세션·설치 전에 멈춘다."""
        self.text(self.tf / "terraform.tfvars", f'expected_account_id = "{ACC}"\neks_admin_principal_arn = "arn:aws:iam::{ACC}:user/someone"\n')
        self.assertEqual(self.up(), 1)
        self.assertTrue(any("eks_admin_principal_arn" in o for o in self.out), self.out)
        self.assertEqual([c for c in self.w.log if c[0] != "aws" or "get-caller-identity" not in c], [])
        self.assertFalse(op.SESSION.exists())

    def test_up_without_tfdir_installs_nothing(self):
        self.put(op.ROLE_ARN_FILE, role("ops-hermes-eks-read"))
        self.assertEqual(self.up("--profile", "p"), 0, self.out)
        self.assertEqual(self.writes(), [])
        self.assertIn("연결과 자격만", self.out[-1])


class SharedNamesTest(unittest.TestCase):
    def test_evidence_uses_the_same_services(self):
        """설치 점검이 읽은 서비스와 끌 때 증거를 빼는 서비스가 같아야 한다(다르면 끄는 날 로그가 빠진다)."""
        ev = load("ops_evidence_inst", "ops-evidence.py")
        self.assertEqual(ev.SERVICES, {"prometheus": oi.PROM, "alertmanager": oi.AM, "loki": oi.LOKI})


class SourceTest(unittest.TestCase):
    """저장소 전체가 main 그대로인지(git_source). ops-apply의 검사 뒤에 폴더 전체를 본다."""

    def installer(self, dirty="", flags="H a.yaml", rc=0):
        def run(cmd, **_):
            if "status" in cmd:
                return rc, dirty, ""
            if "ls-files" in cmd:
                return 0, flags, ""
            return 0, "", ""
        out = []
        p = op.Power("p", run=run, out=out.append)
        ap = types.SimpleNamespace(Stop=type("Stop", (Exception,), {}))

        class Applier:
            def __init__(self, *a, **k):
                pass
            overrides = staticmethod(lambda: self.bad)

            def git(self, top, *args):
                r = run(["git", "-C", top, *args])
                return r[0], r[1].strip()

            def revision(self, _):
                if not_main:
                    e = ap.Stop("막음: main 아님")
                    e.code = 1
                    raise e
                return "o/r", SHA
        not_main = self.not_main
        ap.Applier = Applier
        self.addCleanup(setattr, oi, "_load", oi._load)
        oi._load = lambda *_: ap
        return oi.Installer(types.SimpleNamespace(**vars(op)), p, str(TMP / "plat/terraform"))

    def setUp(self):
        self.bad, self.not_main = [], False

    def test_clean(self):
        self.assertEqual(self.installer().git_source("x"), ("o/r", SHA))

    def test_refusals(self):
        for kw in ({"dirty": " M cluster-addons/a.yaml"}, {"dirty": "?? url-shortener/new.yaml"}, {"flags": "h a.yaml"}, {"flags": "S a.yaml"}, {"rc": 1}):
            with self.subTest(str(kw)), self.assertRaises(op.Stop):
                self.installer(**kw).git_source("x")
        self.bad = ["GIT_DIR"]
        with self.assertRaises(op.Stop):
            self.installer().git_source("x")
        self.bad, self.not_main = [], True
        with self.assertRaises(op.Stop) as c:                                        # 다른 모듈의 Stop을 이 모듈의 Stop으로 바꾼다
            self.installer().git_source("x")
        self.assertIn("main 아님", str(c.exception))


class RealPlatformTest(unittest.TestCase):
    """플랫폼 저장소가 옆에 있으면, 부르는 파일과 이름이 실제로 있는지 본다."""

    def test_files_and_names(self):
        plat = os.environ.get("OPS_PLATFORM_DIR")
        if not plat:
            self.skipTest("OPS_PLATFORM_DIR 없음")
        src = (ROOT / "bin/ops-install.py").read_text()
        for name, rel in re.findall(r'app\("([\w-]+)",\s*"([^"]+)"', src) + re.findall(r'a\("([\w-]+)",\s*"([^"]+)"', src):
            with self.subTest(name):
                self.assertRegex((Path(plat) / rel).read_text(), rf"(?m)^  name: {name}\b")
        i = oi.Installer(op, None, plat + "/terraform")
        self.assertEqual(sorted(i.rule_names()), ["OpsApiDown", "OpsApiMemoryHigh", "OpsVolumeUsageHigh"])
        self.assertRegex(i.image_tag(), oi.TAG)
        values = (Path(plat) / "cluster-addons/prometheus/values.yaml").read_text()
        for r in oi.RECEIVERS:
            self.assertIn(f"- name: {r}", values)
        outs = (Path(plat) / "terraform/outputs.tf").read_text()
        for o in ("alb_controller_role_arn", "vpc_id", "rds_primary_endpoint", "rds_replica_endpoint", "karpenter_node_role_arn", "ops_eks_role_arns"):
            self.assertRegex(outs, rf'(?m)^output "{o}"')


if __name__ == "__main__":
    unittest.main()
