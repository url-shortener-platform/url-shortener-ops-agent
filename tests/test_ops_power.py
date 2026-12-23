"""AWS 켜기·끄기(bin/ops-power.py up·renew 6단계-3c, down·status 6-3b). 가짜 실행기로 순서·멈춤 조건을, PATH 가짜 명령으로
통합 경로를 시험한다. 실제 aws·kubectl·terraform·caffeinate·Healthchecks는 부르지 않는다.
"""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACC = "1111" + "2222" + "3333"
OTHER = "9999" + "8888" + "7777"
_TMP = tempfile.TemporaryDirectory()
HOME = Path(_TMP.name) / "agent"
os.environ["OPS_AGENT_HOME"] = str(HOME)          # 모듈 상수가 import 때 정해지므로 먼저 둔다
spec = importlib.util.spec_from_file_location("ops_power", ROOT / "bin" / "ops-power.py")
op = importlib.util.module_from_spec(spec)
spec.loader.exec_module(op)
NOW = dt.datetime(2026, 12, 20, 6, 0, tzinfo=dt.timezone.utc)
SECRET, TOKEN = "wJalr" + "SECRETvalue", "IQoJb3" + "TOKENvalue"
PEM = "-----BEGIN CERTIFICATE-----\nMIIBfake\n-----END CERTIFICATE-----\n"
ROLE = f"arn:aws:iam::{ACC}:role/ops-hermes-eks-read"


def obj(ns, name, **extra):
    d = {"metadata": {"namespace": ns, "name": name}}
    d.update(extra)
    return d


K8S = op.guard.K8S_PROFILE      # 클러스터 작업 신원

class World:
    """가짜 AWS·클러스터. 지우면 바로 사라지고, stuck에 넣은 종류는 영영 남는다."""

    def __init__(self):
        self.cluster = "exists"
        self.reachable = True
        self.ns = ["default", "kube-system", "kube-public", "kube-node-lease", "argocd", "karpenter",
                   "monitoring", "url-shortener", "traefik"]
        self.ingress = [obj("argocd", "argocd")]
        self.services = [obj("traefik", "traefik", spec={"type": "LoadBalancer"}), obj("monitoring", "prom", spec={"type": "ClusterIP"})]
        self.pvc = [obj("monitoring", "prom-db")]
        self.pv = [obj("", "pvc-1")]
        self.nodeclaims = [obj("", "default-abc")]
        self.lbs, self.clbs, self.ec2, self.vols, self.clusters = [], [], [], [], []
        self.terminating = set()
        self.ns_gets = 0
        self.argo = "present"          # present / no-controller / none / auth-error
        self.argo_scaled = False
        self.ns_delete_err = ""        # 이름공간 delete가 rc 1로 낼 stderr
        self.missing = set()           # CRD·종류가 없는 것
        self.state_list = (0, "module.vpc.aws_vpc.this[0]\nmodule.eks.aws_eks_cluster.this[0]\n")
        self.tf_outputs = {"eks_cluster_name": {"value": "urlshortener"},
                           "eks_cluster_endpoint": {"value": "https://ABC.gr7.ap-northeast-2.eks.amazonaws.com"}}
        self.stuck = set()
        self.fail_raw = set()
        self.events_rc = 0
        self.tf_rc = 0
        self.residue_rc = 0
        self.status = "ACTIVE"
        self.assume = "ok"             # ok / chain(4시간 거절) / denied
        self.durations = []
        self.who = {"p": f"arn:aws:iam::{ACC}:root", K8S: f"arn:aws:iam::{ACC}:user/ops"}    # 프로필 → 신원(실제처럼 둘로 나뉨)
        self.alive = {4242}            # 살아 있는 caffeinate PID
        self.unreachable_first = 0     # 처음 몇 번 kubectl이 닿지 않는지(접근 항목 반영 지연)
        self.log = []

    def __call__(self, cmd, interactive=False, env=None):
        self.log.append(list(cmd))
        if cmd[0] == "aws":
            a = cmd[cmd.index("json") + 1:]
            if a[:2] == ["sts", "get-caller-identity"]:
                arn = self.who.get(cmd[2])
                return (0, json.dumps({"Arn": arn}), "") if arn else (255, "", "Your session has expired")
            if a[:2] == ["sts", "assume-role"] and self.who.get(cmd[2], ":root").endswith(":root"):
                return 254, "", "An error occurred (AccessDenied): Roles may not be assumed by root accounts."
            if a[:2] == ["eks", "describe-cluster"]:
                if self.cluster != "exists":
                    return 254, "", "An error (ResourceNotFoundException)"
                return 0, json.dumps({"cluster": {
                    "name": a[3], "status": self.status, "arn": f"arn:aws:eks:ap-northeast-2:{ACC}:cluster/{a[3]}",
                    "endpoint": "https://ABC.gr7.ap-northeast-2.eks.amazonaws.com",
                    "certificateAuthority": {"data": base64.b64encode(PEM.encode()).decode()}}}), ""
            if a[:2] == ["sts", "assume-role"]:
                sec = int(a[a.index("--duration-seconds") + 1])
                self.durations.append(sec)
                if self.assume == "denied":
                    return 254, "", (f"An error occurred (AccessDenied) when calling the AssumeRole operation: User: "
                                     f"arn:aws:iam::{ACC}:user/me is not authorized to perform: sts:AssumeRole on {ROLE}")
                if self.assume == "chain" and sec > 3600:
                    return 254, "", ("An error occurred (ValidationError) when calling the AssumeRole operation: The "
                                     "requested DurationSeconds exceeds the 1 hour session limit for roles assumed by role chaining.")
                exp = (NOW + dt.timedelta(seconds=sec)).isoformat()
                return 0, json.dumps({"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": SECRET,
                                                      "SessionToken": TOKEN, "Expiration": exp},
                                      "AssumedRoleUser": {"Arn": f"arn:aws:sts::{ACC}:assumed-role/ops-hermes-eks-read/x"}}), ""
            if a[:2] == ["eks", "update-kubeconfig"]:
                Path(a[a.index("--kubeconfig") + 1]).write_text("kubeconfig")
                return 0, "", ""
            if a[:2] == ["eks", "list-clusters"]:
                return 0, json.dumps({"clusters": self.clusters}), ""
            if a[:2] == ["elbv2", "describe-load-balancers"]:
                return 0, json.dumps({"LoadBalancers": [{"LoadBalancerName": n} for n in self.lbs]}), ""
            if a[:2] == ["elb", "describe-load-balancers"]:
                return 0, json.dumps({"LoadBalancerDescriptions": [{"LoadBalancerName": n} for n in self.clbs]}), ""
            if a[:2] == ["ec2", "describe-instances"]:
                return 0, json.dumps({"Reservations": [{"Instances": [{"InstanceId": i} for i in self.ec2]}]}), ""
            if a[:2] == ["ec2", "describe-volumes"]:
                return 0, json.dumps({"Volumes": [{"VolumeId": v} for v in self.vols]}), ""
            return 1, "", "unknown aws"
        if cmd[0] == "kubectl":
            return self.kube(cmd[5:])
        if cmd[0] == "terraform":
            if cmd[2:] == ["output", "-json"]:
                return 0, json.dumps(self.tf_outputs), ""
            if cmd[2:] == ["state", "list"]:
                return (*self.state_list, "")
            assert cmd[2:] == ["destroy"] and interactive and env == {"TF_VAR_environment": "practice"}
            return self.tf_rc, "", ""
        if cmd[0] == sys.executable and cmd[2].endswith("aws-residue.py"):
            return self.residue_rc, f"판정: 잔존 없음({ACC})" if self.residue_rc == 0 else "잔존  ap-northeast-2 ebs vol-1", ""
        if cmd[0] == "ps":
            return (0, "/usr/bin/caffeinate\n", "") if int(cmd[2]) in self.alive else (1, "", "")
        if cmd[0] == "kill":
            return 0, "", ""
        return 1, "", "unknown"

    def kube(self, a):
        if a == ["get", "namespaces", "-o", "name"]:
            prof = json.loads(op.KUBECONFIG.read_text())["users"][0]["user"]["exec"]["args"][1]
            if self.who.get(prof, ":root").endswith(":root"):
                return 1, "", "error: You must be logged in to the server (Unauthorized)"
            if self.unreachable_first > 0:
                self.unreachable_first -= 1
                return 1, "", f"error: You must be logged in to the server (Unauthorized) arn:aws:iam::{ACC}:user/me"
            return (0, "namespace/default", "") if self.reachable else (1, "", "Unauthorized")
        if a[:2] == ["get", "--raw"]:
            return (1, "", "503 from 10.0.1.5") if any(k in a[2] for k in self.fail_raw) else (0, '{"from":"10.0.1.5"}', "")
        if a == ["get", "namespace", "argocd", "-o", "name"]:
            return (0, "namespace/argocd", "") if self.argo == "no-controller" else (1, "", 'Error from server (NotFound): namespaces "argocd" not found')
        if a[0] in ("get", "delete") and a[1] in self.missing:
            return 1, "", f'error: the server doesn\'t have a resource type "{a[1]}"'
        if a[0] == "get":
            kind = a[1]
            if kind == "events" and self.events_rc:
                return self.events_rc, "", "forbidden"
            if kind == "statefulset" and a[2] == "argocd-application-controller":
                up = not self.argo_scaled or "argo" in self.stuck
                return 0, json.dumps({"status": {"replicas": 1} if up else {}}), ""
            if kind == "namespaces":
                self.ns_gets += 1
                if self.ns_gets > 2:
                    self.ns = [n for n in self.ns if n not in self.terminating]
                    self.terminating = set()
            items = {"namespaces": [{"metadata": {"name": n}, "status": {"phase": "Terminating" if n in self.terminating else "Active"}}
                                    for n in self.ns], "ingress": self.ingress,
                     "services": self.services, "pvc": self.pvc, "pv": self.pv, "nodeclaims.karpenter.sh": self.nodeclaims}.get(kind)
            if items is None:
                items = [obj("url-shortener", "api", status={"podIP": "10.0.2.7"}, arn=f"arn:aws:iam::{ACC}:role/x")]
            return 0, json.dumps({"items": items}), ""
        if a[:3] == ["-n", "argocd", "scale"]:
            if self.argo == "auth-error":
                return 1, "", 'error: exec: executable aws not found'
            if self.argo != "present":
                return 1, "", 'Error from server (NotFound): statefulsets.apps "argocd-application-controller" not found'
            self.argo_scaled = True
            return 0, "", ""
        if a[0] == "delete":
            if a[1] == "ingress" and "lb" not in self.stuck:
                self.ingress = []
            elif a[1] == "namespace":
                assert not set(a[2:-1]) & op.PROTECTED_NS, a
                assert not set(a[2:-1]) & self.terminating, a
                if "ns" not in self.stuck:
                    self.ns = [n for n in self.ns if n not in a[2:-1]]
                    self.pvc, self.pv = [], ([] if "pv" not in self.stuck else self.pv)
                if self.ns_delete_err:
                    return 1, "", self.ns_delete_err
            elif a[1] == "pvc":
                self.pvc = []
            elif a[1] == "nodepools.karpenter.sh" and "nodes" not in self.stuck:
                self.nodeclaims = []
            return 0, "", ""
        if a[0] == "-n" and a[2:4] == ["delete", "service"]:
            if "lb" not in self.stuck:
                self.services = [s for s in self.services if s["metadata"]["name"] != a[4]]
            return 0, "", ""
        return 1, "", "unknown kubectl"


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def __call__(self):
        return self.t


class Http:
    def __init__(self, statuses=("paused",), post=200):
        self.statuses, self.post, self.calls = list(statuses), post, []

    def __call__(self, method, url, key):
        self.calls.append((method, url))
        if method == "POST":
            return self.post, {}
        return 200, {"status": self.statuses.pop(0) if self.statuses else "paused"}


class OpsPowerTest(unittest.TestCase):
    def setUp(self):
        for p in sorted(HOME.rglob("*"), reverse=True) if HOME.exists() else []:
            p.unlink() if p.is_file() else p.rmdir()
        (HOME / "aws").mkdir(parents=True)
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
        op.guard.KEEP = HOME / "aws/keep.json"
        (HOME / "oncall").mkdir()
        (HOME / "oncall/hc-eks-watchdog.url").write_text("https://hc-ping.com/abcd-1234\n")
        (HOME / "oncall/hc-api.key").write_text("k" * 32)
        op.EKS_READ_DIR.mkdir(parents=True)
        (op.EKS_READ_DIR / "credentials").write_text("temp")
        op.CAFF_PID.write_text("4242")
        op.SESSION.write_text(json.dumps({"started": (NOW - dt.timedelta(hours=3, minutes=10)).isoformat()}))
        self.tf = Path(_TMP.name) / "tf"
        (self.tf / ".terraform").mkdir(parents=True, exist_ok=True)
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "urlshortener/practice/terraform.tfstate", "allowed_account_ids": [ACC]}}}))
        drop = [k for k in os.environ if k.startswith("TF_CLI_ARGS")] + ["TF_DATA_DIR", "TF_WORKSPACE", "OPS_EKS_CLUSTER",
                                                                          op.ROLE_ARN_ENV, "TF_VAR_aws_region",
                                                                          "TF_CLI_CONFIG_FILE", "TERRAFORM_CONFIG"]
        self.env = {k: os.environ.get(k) for k in ("AWS_PROFILE", "TF_VAR_environment", *op.guard.ENV_KEYS, *drop)}
        os.environ.update(AWS_PROFILE="p", TF_VAR_environment="practice")
        for k in (*op.guard.ENV_KEYS, *drop):
            os.environ.pop(k, None)
        (self.tf / ".terraform/environment").unlink(missing_ok=True)
        for f in [*self.tf.glob("*.tfvars"), *self.tf.glob("*.tfvars.json"), self.tf / "variables.tf"]:
            f.unlink(missing_ok=True)
        self.w, self.clock, self.http, self.out, self.answer, self.prompts = World(), Clock(), Http(), [], "urlshortener", []

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def down(self, *extra, account=ACC):
        p = op.Power("p", run=self.w, http=self.http, sleep=self.clock.sleep, clock=self.clock, now=lambda: NOW, out=self.out.append,
                     ask=lambda q: (self.prompts.append(q), self.answer)[1])
        return op.main(["down", "--tfdir", str(self.tf), "--profile", "p", *extra], power=p, who=lambda _: account)

    def idx(self, pred):
        for i, c in enumerate(self.w.log):
            if pred(c):
                return i
        return -1

    def ran(self, word):
        return any(c[0] == word for c in self.w.log)

    def destroyed(self):
        return any(c[0] == "terraform" and c[-1] == "destroy" for c in self.w.log)

    def mutated(self):
        return any(c[0] == "kubectl" and ("delete" in c or "scale" in c) for c in self.w.log)

    def test_wrong_account_runs_nothing(self):
        self.assertEqual(self.down(account=OTHER), 1)
        self.assertEqual(self.w.log, [])
        self.assertTrue(any("다른 계정" in o for o in self.out))

    def test_not_practice_backend_runs_nothing(self):
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "urlshortener/terraform.tfstate"}}}))
        self.assertEqual(self.down(), 1)
        self.assertEqual(self.w.log, [])

    def test_happy_path_order_and_cleanup(self):
        self.assertEqual(self.down(), 0, self.out)
        order = [
            self.idx(lambda c: c[0] == "kubectl" and c[5:7] == ["get", "events"]),
            self.idx(lambda c: c[0] == "kubectl" and "scale" in c),
            self.idx(lambda c: c[0] == "kubectl" and c[5:7] == ["delete", "ingress"]),
            self.idx(lambda c: c[0] == "kubectl" and c[5:7] == ["delete", "namespace"]),
            self.idx(lambda c: c[0] == "kubectl" and c[5:7] == ["delete", "pvc"]),
            self.idx(lambda c: c[0] == "kubectl" and c[5:7] == ["delete", "nodepools.karpenter.sh"]),
            self.idx(lambda c: c[0] == "aws" and "elbv2" in c),
            self.idx(lambda c: c[0] == "terraform" and c[-1] == "destroy"),
            self.idx(lambda c: c[0] == sys.executable),
        ]
        self.assertNotIn(-1, order)
        self.assertEqual(order, sorted(order))
        deleted = next(c for c in self.w.log if c[5:7] == ["delete", "namespace"])[7:-1]
        self.assertEqual(sorted(deleted), ["monitoring", "traefik", "url-shortener"])
        self.assertEqual(self.http.calls[0][0], "POST")
        self.assertEqual(list(op.EKS_READ_DIR.iterdir()), [])
        self.assertFalse(op.KUBECONFIG.exists())
        self.assertFalse(op.CAFF_PID.exists())
        self.assertIn("ended", json.loads(op.SESSION.read_text()))
        self.assertTrue(any("kill" == c[0] for c in self.w.log))
        ev = next((HOME / "evidence").iterdir())
        text = "".join(f.read_text() for f in ev.iterdir())
        self.assertNotIn("10.0.", text)
        self.assertNotIn(ACC, text)
        self.assertEqual(stat.S_IMODE((ev / "k8s-pods.json").stat().st_mode), 0o600)
        self.assertTrue(any("잔존 0" in o for o in self.out))
        self.assertFalse(any(ACC in o for o in self.out))                    # 잔존 점검 출력도 가린다
        self.assertEqual(len(self.prompts), 1)
        self.assertLess(self.idx(lambda c: c[0] == "terraform" and "output" in c),
                        self.idx(lambda c: c[0] == "aws" and "describe-cluster" in c))

    def test_kubectl_commands_use_own_kubeconfig_only(self):
        self.down()
        for c in self.w.log:
            if c[0] == "kubectl":
                self.assertEqual(c[1:5], ["--kubeconfig", str(op.KUBECONFIG), "--context", "ops-prod"])

    def test_lb_stuck_blocks_destroy(self):
        self.w.stuck.add("lb")
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        self.assertFalse(any(c[5:7] == ["delete", "namespace"] for c in self.w.log if c[0] == "kubectl"))
        self.assertTrue(any("10분 안에" in o for o in self.out))

    def test_pv_stuck_blocks_destroy(self):
        self.w.stuck.add("pv")
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())

    def test_nodes_stuck_blocks_destroy(self):
        self.w.stuck.add("nodes")
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())

    def test_evidence_failure_blocks_unless_skipped(self):
        self.w.events_rc = 1
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        self.assertFalse(any("scale" in c for c in self.w.log))
        self.w, self.out = World(), []
        self.w.events_rc = 1
        self.assertEqual(self.down("--skip-evidence"), 0, self.out)
        self.assertTrue(self.destroyed())

    def test_optional_evidence_failure_only_warns(self):
        self.w.fail_raw.add("loki")
        self.assertEqual(self.down(), 0, self.out)
        self.assertTrue(any("경고  loki-app" in o for o in self.out))
        self.assertFalse(any("10.0.1.5" in o for o in self.out))

    def test_rerun_with_cluster_gone_skips_k8s(self):
        self.w.cluster = "absent"
        self.assertEqual(self.down(), 0, self.out)
        self.assertFalse(self.ran("kubectl"))
        self.assertTrue(self.destroyed())
        self.assertEqual(self.http.calls[0][0], "POST")
        self.http = Http()
        self.assertEqual(self.down(), 0)

    def test_unreachable_cluster_stops_before_any_delete(self):
        self.w.reachable = False
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        self.assertFalse(any("delete" in c for c in self.w.log))
        self.assertTrue(any("--skip-k8s" in o for o in self.out))

    def test_aws_leftover_blocks_unless_forced(self):
        self.w.lbs = ["k8s-traefik-abc"]
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        self.w.log, self.out = [], []
        self.down("--force-destroy")
        self.assertTrue(self.destroyed())

    def test_destroy_failure_keeps_local_and_skips_residue(self):
        self.w.tf_rc = 1
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[0] == sys.executable for c in self.w.log))
        self.assertTrue((op.EKS_READ_DIR / "credentials").exists())
        self.assertTrue(op.CAFF_PID.exists())

    def test_residue_found_is_failure(self):
        self.w.residue_rc = 1
        self.assertEqual(self.down(), 1)
        self.assertTrue(any("잔존 있음" in o for o in self.out))

    def test_hc_rechecks_and_repauses(self):
        self.http = Http(statuses=("up",))
        self.assertEqual(self.down(), 0)
        self.assertEqual([m for m, _ in self.http.calls], ["POST", "GET", "POST"])

    def test_hc_failure_warns_but_tears_down(self):
        self.http = Http(post=500)
        self.assertEqual(self.down(), 0)
        self.assertTrue(self.destroyed())
        self.assertTrue(any("일시 정지 실패" in o for o in self.out))

    def test_hc_not_configured_skips(self):
        (HOME / "oncall/hc-eks-watchdog.url").unlink()
        self.assertEqual(self.down(), 0)
        self.assertEqual(self.http.calls, [])

    def test_hc_key_never_printed(self):
        self.down()
        self.assertFalse(any("k" * 32 in o for o in self.out))

    # ── 6-3b 검토 반영 ─────────────────────────────────────
    def test_tf_overrides_refused_before_anything(self):
        for k, v in (("TF_CLI_ARGS_destroy", "-auto-approve"), ("TF_DATA_DIR", "/x"), ("TF_WORKSPACE", "prod"),
                     ("TF_CLI_CONFIG_FILE", "/tmp/rc"), ("TERRAFORM_CONFIG", "/tmp/rc2")):
            os.environ[k] = v
            self.w, self.out = World(), []
            self.assertEqual(self.down(), 3, k)
            self.assertEqual(self.w.log, [])
            self.assertTrue(any(k in o for o in self.out))
            self.assertFalse(any(v in o for o in self.out))                   # 값은 출력하지 않는다
            os.environ.pop(k)

    def test_non_default_workspace_refused(self):
        (self.tf / ".terraform/environment").write_text("prod\n")
        self.assertEqual(self.down(), 3)
        self.assertEqual(self.w.log, [])

    def test_cluster_name_comes_from_state(self):
        self.w.tf_outputs["eks_cluster_name"]["value"] = "practice-x"
        self.answer = "practice-x"
        self.assertEqual(self.down(), 0, self.out)
        self.assertIn(["eks", "describe-cluster", "--name", "practice-x"],
                      [c[7:] for c in self.w.log if c[0] == "aws" and "describe-cluster" in c])

    def test_cluster_name_env_mismatch_refused(self):
        os.environ["OPS_EKS_CLUSTER"] = "urlshortener"
        self.w.tf_outputs["eks_cluster_name"]["value"] = "other"
        self.assertEqual(self.down(), 3)
        self.assertFalse(any(c[0] == "aws" for c in self.w.log))

    def test_region_mismatch_refused(self):
        self.w.tf_outputs["eks_cluster_endpoint"]["value"] = "https://ABC.gr7.us-east-1.eks.amazonaws.com"
        self.assertEqual(self.down(), 3)
        self.assertFalse(any(c[0] == "aws" for c in self.w.log))

    def test_absent_but_other_cluster_in_region_blocks(self):
        self.w.cluster, self.w.clusters = "absent", ["urlshortener-prod"]
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        self.assertTrue(any("다른 클러스터" in o for o in self.out))

    def test_root_cluster_login_stops_down_before_delete_but_skip_k8s_passes(self):
        self.w.who[K8S] = f"arn:aws:iam::{ACC}:root"
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[0] == "kubectl" or c[-1] == "destroy" for c in self.w.log))
        self.assertEqual(self.prompts, [])
        self.assertTrue(any("--skip-k8s" in o for o in self.out), self.out)
        self.w.log, self.w.lbs, self.w.clbs, self.w.ec2, self.w.vols = [], [], [], [], []
        self.assertEqual(self.down("--skip-k8s"), 0, self.out)
        self.assertFalse(any(K8S in c for c in self.w.log))

    def test_wrong_confirmation_changes_nothing(self):
        self.answer = "yes"
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.mutated())
        self.assertFalse(self.destroyed())
        self.assertFalse((HOME / "evidence").exists())
        self.assertIn("url-shortener", "".join(self.out))                    # 지울 이름공간을 먼저 보인다

    def test_confirmation_requires_terminal(self):
        class Piped(io.StringIO):
            def isatty(self):
                return False
        p = op.Power("p", run=self.w, http=self.http, sleep=self.clock.sleep, clock=self.clock, now=lambda: NOW,
                     out=self.out.append)                                      # 기본 입력(input)
        old = sys.stdin
        sys.stdin = Piped("urlshortener\n")                                   # echo urlshortener | ops-power.sh down
        try:
            rc = op.main(["down", "--tfdir", str(self.tf), "--profile", "p"], power=p, who=lambda _: ACC)
        finally:
            sys.stdin = old
        self.assertEqual(rc, 1)
        self.assertFalse(self.mutated())
        self.assertFalse(self.destroyed())
        self.assertTrue(any("터미널에서 직접 입력" in o for o in self.out))

    def test_confirmation_on_terminal_passes(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True
        p = op.Power("p", run=self.w, http=self.http, sleep=self.clock.sleep, clock=self.clock, now=lambda: NOW,
                     out=self.out.append)
        old_in, old_out = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = Tty("urlshortener\n"), io.StringIO()            # input()의 질문 문장은 버린다
        try:
            rc = op.main(["down", "--tfdir", str(self.tf), "--profile", "p"], power=p, who=lambda _: ACC)
        finally:
            sys.stdin, sys.stdout = old_in, old_out
        self.assertEqual(rc, 0, self.out)
        self.assertTrue(self.destroyed())

    def test_confirmation_eof_changes_nothing(self):
        def eof(_):
            raise EOFError
        p = op.Power("p", run=self.w, http=self.http, sleep=self.clock.sleep, clock=self.clock, now=lambda: NOW,
                     out=self.out.append, ask=eof)
        self.assertEqual(op.main(["down", "--tfdir", str(self.tf), "--profile", "p"], power=p, who=lambda _: ACC), 1)
        self.assertFalse(self.mutated())

    def test_leftover_ebs_and_classic_elb_block(self):
        for attr, val in (("vols", ["vol-1"]), ("clbs", ["a1b2c3"])):
            self.w, self.out = World(), []
            setattr(self.w, attr, val)
            self.assertEqual(self.down(), 1, attr)
            self.assertFalse(self.destroyed())

    def test_kept_load_balancer_is_ignored(self):
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {"elbv2": ["shared-alb", "k8s-*"]}}))
        self.w.lbs = ["shared-alb"]
        self.assertEqual(self.down(), 0, self.out)
        self.w.log, self.w.lbs = [], ["k8s-traefik-abc"]                      # 패턴은 destroy 관문에서 쓰지 않는다
        self.assertEqual(self.down(), 1)

    def test_keep_entry_of_wrong_type_ignored(self):
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {"elbv2": "*"}}))
        self.w.lbs = ["k8s-traefik-abc"]
        self.assertEqual(self.down(), 1)

    # ── 6-3b 재검토 반영 ───────────────────────────────────
    def test_unbound_existing_cluster_is_not_touched(self):
        self.w.tf_outputs = {}
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[0] == "kubectl" for c in self.w.log))
        self.assertFalse(self.destroyed())
        self.assertTrue(any("state에 클러스터 출력이 없는데" in o for o in self.out))

    def test_unbound_absent_cluster_reruns(self):
        self.w.tf_outputs, self.w.cluster = {}, "absent"
        self.assertEqual(self.down(), 0, self.out)
        self.assertTrue(self.destroyed())

    def test_name_without_endpoint_region_refused(self):
        del self.w.tf_outputs["eks_cluster_endpoint"]
        self.assertEqual(self.down(), 3)
        self.assertFalse(any(c[0] == "aws" for c in self.w.log))
        self.w.log, self.w.tf_outputs["eks_cluster_endpoint"] = [], {"value": "https://abc.example.com"}
        self.assertEqual(self.down(), 3)

    def test_interrupted_apply_without_cluster_can_be_destroyed(self):
        """apply가 EKS 전에 끊긴 state(이름 출력만 있음, 12-23 실측): 클러스터가 정말 없을 때만 지운다."""
        def broken():
            self.w, self.out = World(), []
            del self.w.tf_outputs["eks_cluster_endpoint"]
            self.w.state_list, self.w.cluster = (0, "module.vpc.aws_vpc.this[0]\n"), "absent"
        broken()
        self.assertEqual(self.down(), 0, self.out)
        self.assertTrue(self.destroyed())
        self.assertFalse(any(c[0] == "kubectl" for c in self.w.log))
        broken()
        self.w.cluster = "exists"                                             # AWS에는 있는데 state에 없음
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        broken()
        self.w.clusters = ["other"]
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())
        for state in ((1, ""), (0, ""), (0, "module.eks.aws_eks_cluster.this[0]\n")):
            broken()
            self.w.state_list = state
            self.assertEqual(self.down(), 3, state)
            self.assertFalse(self.destroyed(), state)

    def test_provider_region_override_refused(self):
        (self.tf / "variables.tf").write_text('variable "aws_region" {\n  type = string\n  default = "ap-northeast-2"\n}\n')
        (self.tf / "terraform.tfvars").write_text('aws_region = "ap-northeast-2"\n')
        os.environ["TF_VAR_aws_region"] = "us-east-1"                          # tfvars가 이긴다(terraform 우선순위)
        self.assertEqual(self.down(), 0, self.out)
        (self.tf / "zz.auto.tfvars.json").write_text(json.dumps({"aws_region": "us-east-1"}))
        self.w, self.out = World(), []
        self.assertEqual(self.down(), 3)
        self.assertEqual(self.w.log, [])
        self.assertTrue(any("zz.auto.tfvars.json" in o for o in self.out))

    def test_env_region_without_tfvars_refused(self):
        os.environ["TF_VAR_aws_region"] = "us-east-1"
        self.assertEqual(self.down(), 3)
        self.assertEqual(self.w.log, [])

    def test_kept_cluster_does_not_block_rerun(self):
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {"eks": ["shared"]}}))
        self.w.cluster, self.w.clusters = "absent", ["shared"]
        self.assertEqual(self.down(), 0, self.out)
        self.w.log, self.w.clusters = [], ["shared-2"]
        self.assertEqual(self.down(), 1)

    def test_argo_client_side_not_found_blocks(self):
        self.w.argo = "auth-error"
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[5:7] == ["delete", "ingress"] for c in self.w.log if c[0] == "kubectl"))

    def test_deleting_volumes_are_not_counted(self):
        self.down()
        vol = next(c for c in self.w.log if c[0] == "aws" and "describe-volumes" in c)
        self.assertIn("Name=status,Values=creating,available,in-use,error", vol)

    def test_namespace_delete_warning_lines_do_not_block(self):
        self.w.ns_delete_err = 'Warning: deprecated\nError from server (NotFound): namespaces "traefik" not found'
        self.assertEqual(self.down(), 0, self.out)
        self.w, self.out = World(), []
        self.w.ns_delete_err = 'Warning: x\nError from server (Forbidden): namespaces "traefik" is forbidden'
        self.assertEqual(self.down(), 1)

    def test_core_kind_lookup_failure_is_not_zero(self):
        self.w.missing.add("ingress")
        self.assertEqual(self.down(), 1)
        self.assertFalse(self.destroyed())

    def test_missing_karpenter_crd_counts_as_zero(self):
        self.w.missing.update({"nodepools.karpenter.sh", "nodeclaims.karpenter.sh"})
        self.assertEqual(self.down(), 0, self.out)

    def test_argo_namespace_without_controller_blocks(self):
        self.w.argo = "no-controller"
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[5:7] == ["delete", "ingress"] for c in self.w.log if c[0] == "kubectl"))

    def test_no_argo_passes(self):
        self.w.argo = "none"
        self.assertEqual(self.down(), 0, self.out)
        self.assertTrue(any("Argo 없음" in o for o in self.out))

    def test_argo_controller_pod_must_stop_first(self):
        self.w.stuck.add("argo")
        self.assertEqual(self.down(), 1)
        self.assertFalse(any(c[5:7] == ["delete", "ingress"] for c in self.w.log if c[0] == "kubectl"))
        self.assertTrue(any("--skip-k8s" in o for o in self.out))             # 시간 초과 안내

    def test_terminating_namespace_is_waited_not_redeleted(self):
        self.w.ns.append("old")
        self.w.terminating.add("old")
        self.assertEqual(self.down(), 0, self.out)
        self.assertTrue(any("이미 지우는 중" in o for o in self.out))

    def test_status_reports_elapsed_and_warns(self):
        p = op.Power("p", run=self.w, http=self.http, now=lambda: NOW, out=self.out.append)
        self.assertEqual(op.main(["status", "--profile", "p"], power=p, who=lambda _: ACC), 0)
        self.assertTrue(any("3시간 10분" in o and "철거 준비" in o for o in self.out), self.out)



class OpsPowerUpTest(unittest.TestCase):
    """켜기(up·renew, 6-3c). setUp은 끄기 시험과 같은 집을 만든 뒤, 켜기 전 상태(세션·잠자기 막기·자격 없음)로 비운다."""
    setUp_home = OpsPowerTest.setUp
    tearDown = OpsPowerTest.tearDown

    def setUp(self):
        self.setUp_home()
        op.SESSION.unlink()
        op.CAFF_PID.unlink()
        (op.EKS_READ_DIR / "credentials").unlink()
        self.w.alive = set()
        op.ROLE_ARN_FILE.write_text(ROLE + "\n")
        self.spawned = []

    def power(self):
        def spawn(cmd):
            self.spawned.append(cmd)
            return 5151
        return op.Power("p", run=self.w, http=self.http, sleep=self.clock.sleep, clock=self.clock, now=lambda: NOW,
                        out=self.out.append, spawn=spawn)

    def cmd(self, name, account=ACC):
        return op.main([name] + ([] if name == "renew" else ["--profile", "p"]), power=self.power(), who=lambda _: account)

    def secret_free(self):
        text = "\n".join(self.out)
        for v in (SECRET, TOKEN, ACC, ROLE):
            self.assertNotIn(v, text)

    def stored(self):
        return {f.relative_to(HOME).as_posix(): f.read_text() for f in HOME.rglob("*")
                if f.is_file() and f.name != "keep.json" and f.name != op.ROLE_ARN_FILE.name}

    def mode(self, p):
        return stat.S_IMODE(p.stat().st_mode)

    def test_wrong_account_runs_nothing(self):
        self.assertEqual(self.cmd("up", account=OTHER), 1)
        self.assertEqual(self.w.log, [])
        self.assertEqual(self.spawned, [])
        self.assertFalse(op.KUBECONFIG.exists())
        self.assertFalse((op.EKS_READ_DIR / "credentials.json").exists())

    def test_happy_path_order_files_and_masking(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        order = [
            self.idx(lambda c: c[0] == "aws" and "describe-cluster" in c),
            self.idx(lambda c: c[0] == "kubectl" and c[5:] == ["get", "namespaces", "-o", "name"]),
            self.idx(lambda c: c[0] == "aws" and "assume-role" in c),
        ]
        self.assertNotIn(-1, order)
        self.assertEqual(order, sorted(order))
        self.assertEqual(self.spawned, [["caffeinate", "-ims"]])
        self.assertEqual(op.CAFF_PID.read_text(), "5151")
        self.assertEqual(json.loads(op.SESSION.read_text())["started"], NOW.isoformat())
        self.assertEqual(self.w.durations, [4 * 3600])
        cred = json.loads((op.EKS_READ_DIR / "credentials.json").read_text())
        self.assertEqual(sorted(cred), sorted(op.CRED_KEYS))
        self.assertEqual(cred["SecretAccessKey"], SECRET)
        cl = json.loads((op.EKS_READ_DIR / "cluster.json").read_text())
        self.assertEqual((cl["cluster"], cl["region"], cl["context"]), ("urlshortener", "ap-northeast-2", "ops-prod"))
        self.assertEqual((op.EKS_READ_DIR / "ca.crt").read_text(), PEM)
        for f in ("credentials.json", "cluster.json", "ca.crt"):
            self.assertEqual(self.mode(op.EKS_READ_DIR / f), 0o600, f)
        self.assertEqual(self.mode(op.EKS_READ_DIR), 0o700)
        for f in (op.KUBECONFIG, op.SESSION, op.CAFF_PID):
            self.assertEqual(self.mode(f), 0o600, f)
        self.assertEqual([f.name for f in op.EKS_READ_DIR.iterdir() if f.name.startswith(".")], [])   # 임시 파일 없음
        for name, text in self.stored().items():
            self.assertNotIn(ACC, text, name)                                    # 저장도 계정 ID 0
        self.secret_free()
        self.assertTrue(any("4시간" in o for o in self.out), self.out)
        self.assertTrue(any("판정: 켜기 끝, 연결과 자격만(설치는 --tfdir)" == o for o in self.out), self.out)

    def test_kubeconfig_is_separate_and_default_context_untouched(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        kc = json.loads(op.KUBECONFIG.read_text())
        self.assertEqual(kc["current-context"], "ops-prod")
        self.assertEqual([c["name"] for c in kc["contexts"]], ["ops-prod"])
        args = kc["users"][0]["user"]["exec"]["args"]
        self.assertEqual(args[:2], ["--profile", K8S])                           # root("p")가 아니다
        self.assertIn("get-token", args)
        self.assertNotIn("--role-arn", args)                                     # 운영자 자격이지 Hermes 역할이 아니다
        for c in self.w.log:
            self.assertNotIn("update-kubeconfig", c)
            self.assertNotIn("use-context", c)
            if c[0] == "kubectl":
                self.assertEqual(c[1:5], ["--kubeconfig", str(op.KUBECONFIG), "--context", "ops-prod"])

    def test_role_chain_falls_back_to_one_hour(self):
        self.w.assume = "chain"
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.assertEqual(self.w.durations, [4 * 3600, 3600])
        self.assertTrue(any("renew" in o for o in self.out), self.out)
        self.assertTrue((op.EKS_READ_DIR / "credentials.json").exists())

    def test_assume_denied_masks_account_and_writes_no_credentials(self):
        self.w.assume = "denied"
        self.assertEqual(self.cmd("up"), 1)
        self.assertEqual(self.w.durations, [4 * 3600])                         # 권한 거절은 1시간으로 다시 하지 않는다
        self.assertFalse((op.EKS_READ_DIR / "credentials.json").exists())
        self.assertTrue(any("AssumeRole 실패" in o for o in self.out))
        self.secret_free()

    def test_role_arn_problems_run_nothing(self):
        cases = [("missing", None, None, 3), ("bad-name", f"arn:aws:iam::{ACC}:role/admin", None, 3),
                 ("other-account", f"arn:aws:iam::{OTHER}:role/ops-hermes-eks-read", None, 1),
                 ("env-file-differ", ROLE, f"arn:aws:iam::{OTHER}:role/ops-hermes-eks-read", 3)]
        for name, file_val, env_val, code in cases:
            self.w, self.out, self.spawned = World(), [], []
            op.ROLE_ARN_FILE.unlink(missing_ok=True)
            if file_val:
                op.ROLE_ARN_FILE.write_text(file_val)
            if env_val:
                os.environ[op.ROLE_ARN_ENV] = env_val
            self.assertEqual(self.cmd("up"), code, name)
            os.environ.pop(op.ROLE_ARN_ENV, None)
            self.assertEqual([c[8] for c in self.w.log], ["get-caller-identity"], name)      # 신원 확인(읽기)뿐
            self.assertEqual(self.spawned, [], name)
            text = "\n".join(self.out)
            self.assertNotIn(ACC, text, name)
            self.assertNotIn(OTHER, text, name)

    def test_role_arn_from_env_only(self):
        op.ROLE_ARN_FILE.unlink()
        os.environ[op.ROLE_ARN_ENV] = ROLE
        self.assertEqual(self.cmd("up"), 0, self.out)

    def test_cluster_absent_or_not_active_stops_before_anything(self):
        for attr, val in (("cluster", "absent"), ("status", "CREATING")):
            self.w, self.out, self.spawned = World(), [], []
            setattr(self.w, attr, val)
            self.assertEqual(self.cmd("up"), 1, attr)
            self.assertEqual(self.spawned, [], attr)
            self.assertFalse(op.SESSION.exists(), attr)
            self.assertFalse(op.KUBECONFIG.exists(), attr)
            self.assertFalse(any("assume-role" in c for c in self.w.log), attr)
            self.assertTrue(any(("ops-apply" if attr == "cluster" else "ACTIVE") in o for o in self.out), self.out)

    def test_access_entry_delay_is_waited(self):
        self.w.unreachable_first = 3
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.assertGreaterEqual(self.clock.t, 3 * op.POLL)

    def test_unreachable_stops_without_credentials(self):
        self.w.reachable = False
        self.assertEqual(self.cmd("up"), 1)
        self.assertGreaterEqual(self.clock.t, op.REACH_WAIT)
        self.assertFalse((op.EKS_READ_DIR / "credentials.json").exists())
        self.assertTrue(any("다시 up" in o for o in self.out))
        self.secret_free()

    def test_rerun_keeps_session_start_and_live_caffeinate(self):
        start = (NOW - dt.timedelta(hours=1)).isoformat()
        op.SESSION.write_text(json.dumps({"started": start}))
        op.CAFF_PID.write_text("4242")
        self.w.alive = {4242}
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.assertEqual(self.spawned, [])
        self.assertEqual(json.loads(op.SESSION.read_text())["started"], start)
        self.assertEqual(op.CAFF_PID.read_text(), "4242")

    def test_dead_caffeinate_and_ended_session_start_fresh(self):
        op.SESSION.write_text(json.dumps({"started": "2026-12-19T01:00:00+00:00", "ended": "2026-12-19T04:00:00+00:00"}))
        op.CAFF_PID.write_text("4242")
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.assertEqual(self.spawned, [["caffeinate", "-ims"]])
        self.assertEqual(json.loads(op.SESSION.read_text()), {"started": NOW.isoformat()})

    def test_caffeinate_failure_warns_but_continues(self):
        def bad(_):
            raise FileNotFoundError("caffeinate")
        p = self.power()
        p.spawn = bad
        self.assertEqual(op.main(["up", "--profile", "p"], power=p, who=lambda _: ACC), 0, self.out)
        self.assertTrue(any("caffeinate" in o and "경고" in o for o in self.out))
        self.assertTrue(any("경고 1" in o for o in self.out))

    def test_existing_loose_files_become_private(self):
        op.EKS_READ_DIR.chmod(0o755)
        (op.EKS_READ_DIR / "credentials.json").write_text("{}")
        (op.EKS_READ_DIR / "credentials.json").chmod(0o644)
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.assertEqual(self.mode(op.EKS_READ_DIR), 0o700)
        self.assertEqual(self.mode(op.EKS_READ_DIR / "credentials.json"), 0o600)

    def test_symlinked_credentials_dir_refused(self):
        (op.EKS_READ_DIR).rmdir()
        real = HOME / "elsewhere"
        real.mkdir()
        op.EKS_READ_DIR.symlink_to(real)
        try:
            self.assertEqual(self.cmd("up"), 3)
            self.assertEqual(list(real.iterdir()), [])
        finally:
            op.EKS_READ_DIR.unlink()
            op.EKS_READ_DIR.mkdir()

    def test_renew_only_reissues_credentials(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        before = {f: (op.EKS_READ_DIR / f).read_text() for f in ("cluster.json", "ca.crt")}
        self.w.log, self.out, self.spawned = [], [], []
        self.assertEqual(self.cmd("renew"), 0, self.out)
        self.assertEqual([(c[2], c[8]) for c in self.w.log], [(K8S, "get-caller-identity"), (K8S, "assume-role")])   # root는 안 씀
        self.assertEqual(self.spawned, [])
        self.assertEqual({f: (op.EKS_READ_DIR / f).read_text() for f in before}, before)
        self.secret_free()

    def test_renew_reports_status_warnings(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        for ago, word in ((dt.timedelta(hours=3, minutes=5), "철거 준비"), (dt.timedelta(hours=3, minutes=40), "철거 시작 시각 지남")):
            op.SESSION.write_text(json.dumps({"started": (NOW - ago).isoformat()}))
            self.out = []
            self.assertEqual(self.cmd("renew"), 0, self.out)
            self.assertTrue(any(word in o for o in self.out), (word, self.out))

    def test_renew_needs_active_session_and_cluster_file(self):
        self.assertEqual(self.cmd("renew"), 1)                                # 세션 없음
        self.assertFalse(any("assume-role" in c for c in self.w.log))
        op.SESSION.write_text(json.dumps({"started": NOW.isoformat()}))
        self.assertEqual(self.cmd("renew"), 1)                                # cluster.json 없음
        self.assertFalse(any("assume-role" in c for c in self.w.log))

    def test_renew_wrong_account_runs_nothing(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.w.log = []
        self.w.who[K8S] = f"arn:aws:iam::{OTHER}:user/ops"
        self.assertEqual(self.cmd("renew"), 1)
        self.assertFalse(any("assume-role" in c for c in self.w.log))
        self.assertNotIn(OTHER, "\n".join(self.out))

    # ── 신원 둘(6단계-3h) ───────────────────────────────────
    def test_root_only_for_infra_and_user_only_for_cluster(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        used = {(c[2], c[8]) for c in self.w.log if c[0] == "aws"}
        self.assertEqual({u for u in used if u[0] == K8S}, {(K8S, "get-caller-identity"), (K8S, "assume-role")})
        self.assertIn(("p", "describe-cluster"), used)
        self.assertNotIn(("p", "assume-role"), used)

    def test_root_or_expired_cluster_login_stops_before_any_change(self):
        for arn, code, word in ((f"arn:aws:iam::{ACC}:root", 1, "root다"), (None, 3, f"aws login --profile {K8S}"),
                                (f"arn:aws:iam::{OTHER}:user/ops", 1, "다른 계정")):
            self.w.who[K8S], self.w.log, self.out = arn, [], []
            self.assertEqual(self.cmd("up"), code, self.out)
            self.assertTrue(any(word in o for o in self.out), self.out)
            self.assertEqual([c[8] for c in self.w.log], ["get-caller-identity"])
            self.assertEqual(self.spawned, [])
            self.assertFalse(op.SESSION.exists() or op.KUBECONFIG.exists())
            self.secret_free()

    def test_renew_does_not_need_root_login(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.w.who["p"] = None
        self.assertEqual(self.cmd("renew"), 0, self.out)

    def test_k8s_profile_option(self):
        self.w.who["other"] = f"arn:aws:iam::{ACC}:user/ops"
        self.w.who[K8S] = None
        p = self.power()
        self.assertEqual(op.main(["up", "--profile", "p", "--k8s-profile", "other"], power=p, who=lambda _: ACC), 0, self.out)
        self.assertEqual(json.loads(op.KUBECONFIG.read_text())["users"][0]["user"]["exec"]["args"][:2], ["--profile", "other"])

    def test_expired_infra_login_hint_names_the_login_profile(self):
        p = self.power()
        self.assertEqual(op.main(["up", "--profile", "urlshortener-terraform"], power=p, who=lambda _: None), 3)
        self.assertTrue(any("aws login --profile urlshortener-new" in o for o in self.out), self.out)
        self.assertFalse(any("aws login --profile urlshortener-terraform" in o for o in self.out), self.out)

    def test_status_shows_credential_expiry_without_values(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        self.out = []
        self.assertEqual(self.cmd("status"), 0, self.out)
        self.assertTrue(any("Hermes EKS 자격" in o and "남은 240분" in o for o in self.out), self.out)
        self.secret_free()

    def test_down_after_up_removes_everything_up_made(self):
        self.assertEqual(self.cmd("up"), 0, self.out)
        p = self.power()
        p.ask = lambda q: "urlshortener"
        self.w.alive = {5151}
        self.assertEqual(op.main(["down", "--tfdir", str(self.tf), "--profile", "p"], power=p, who=lambda _: ACC), 0, self.out)
        self.assertEqual(list(op.EKS_READ_DIR.iterdir()), [])
        self.assertFalse(op.KUBECONFIG.exists())
        self.assertFalse(op.CAFF_PID.exists())
        self.assertIn(["kill", "5151"], self.w.log)

    def test_down_kubeconfig_write_failure_stops_before_delete(self):
        op.KUBECONFIG.mkdir(parents=True)                                       # 파일 자리에 폴더: 쓰기 실패
        p = self.power()
        p.ask = lambda q: "urlshortener"
        self.assertEqual(op.main(["down", "--tfdir", str(self.tf), "--profile", "p"], power=p, who=lambda _: ACC), 1)
        self.assertFalse(any(c[0] == "kubectl" for c in self.w.log))
        self.assertFalse(any(c[0] == "terraform" and c[-1] == "destroy" for c in self.w.log))
        self.assertTrue(any("쓰기 실패" in o for o in self.out), self.out)

    def test_up_credentials_write_failure_is_a_stop_not_a_traceback(self):
        (op.EKS_READ_DIR / "credentials.json").mkdir()
        self.assertEqual(self.cmd("up"), 1)
        self.assertTrue(any("쓰기 실패" in o for o in self.out), self.out)
        self.assertEqual([f.name for f in op.EKS_READ_DIR.iterdir() if f.name.startswith(".")], [])
        self.secret_free()

    def test_mask_uses_keep_file_from_guard_too(self):
        elsewhere = HOME / "elsewhere-keep.json"
        elsewhere.write_text(json.dumps({"account": OTHER}))
        op.guard.KEEP = elsewhere
        self.assertNotIn(OTHER, op._last(f"error: account {OTHER} denied"))
        self.assertNotIn(ACC, op._last(f"error: account {ACC} denied"))

    idx = OpsPowerTest.idx



class RunCmdTest(unittest.TestCase):
    """terraform apply·destroy 중 Ctrl-C: 부모는 기다리기만 하고, 자식은 SIGINT를 스스로 처리한다(SIGKILL 금지)."""

    def test_interactive_parent_ignores_sigint_and_child_keeps_default(self):
        import signal
        child = ("import os, signal, sys, time\n"
                 "ok = signal.getsignal(signal.SIGINT) is not signal.SIG_IGN\n"
                 "time.sleep(0.3); os.kill(os.getppid(), signal.SIGINT); time.sleep(0.3)\n"
                 "sys.exit(0 if ok else 5)\n")
        before = signal.getsignal(signal.SIGINT)
        rc, _, _ = op.run_cmd([sys.executable, "-c", child], interactive=True)
        self.assertEqual(rc, 0)                                                 # 부모가 KeyboardInterrupt로 자식을 죽이지 않았다
        self.assertIs(signal.getsignal(signal.SIGINT), before)                  # 끝나면 원래대로

    def test_interactive_missing_command(self):
        self.assertEqual(op.run_cmd(["/nonexistent/terraform"], interactive=True)[0], 127)

FAKE = r'''#!/usr/bin/env python3
import base64, datetime, json, os, sys
a = sys.argv[1:]
name = os.path.basename(sys.argv[0])
open(os.environ["FAKE_LOG"], "a").write(name + " " + " ".join(a) + "\n")
if name == "terraform":
    sys.exit(0)
if name == "aws":
    if "--query" in a and "Account" in a:
        print(os.environ["FAKE_ACC"]); sys.exit(0)
    if "get-caller-identity" in a:
        who = "user/ops" if "urlshortener-operator" in a else "root"
        print(json.dumps({"Account": os.environ["FAKE_ACC"], "Arn": "arn:aws:iam::" + os.environ["FAKE_ACC"] + ":" + who})); sys.exit(0)
    if "describe-cluster" in a and os.environ.get("FAKE_CLUSTER"):
        pem = base64.b64encode(b"-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n").decode()
        print(json.dumps({"cluster": {"status": "ACTIVE", "endpoint": "https://X.gr7.ap-northeast-2.eks.amazonaws.com",
                                      "certificateAuthority": {"data": pem}}})); sys.exit(0)
    if "describe-cluster" in a:
        sys.stderr.write("An error occurred (ResourceNotFoundException)\n"); sys.exit(254)
    if "assume-role" in a:
        exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)).isoformat()
        print(json.dumps({"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": os.environ["FAKE_SECRET"],
                                          "SessionToken": "tok", "Expiration": exp}})); sys.exit(0)
    if "describe-regions" in a:
        print(json.dumps({"Regions": [{"RegionName": "ap-northeast-2"}]})); sys.exit(0)
    print("{}"); sys.exit(0)
if name in ("kubectl", "caffeinate"):
    print("namespace/default" if name == "kubectl" else ""); sys.exit(0)
sys.exit(1)
'''


class OpsPowerPathTest(unittest.TestCase):
    """PATH에 가짜 aws·kubectl·terraform을 두고 ops-power.sh를 실제 프로세스로 돌린다(클러스터 없음 = 다시 돌리기 경로)."""

    def test_shell_wrapper_rerun_path(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fb = d / "bin"
            fb.mkdir()
            for n in ("aws", "kubectl", "terraform"):
                (fb / n).write_text(FAKE)
                (fb / n).chmod(0o755)
            home = d / "home"
            agent = home / ".local/share/ops-agent"
            (agent / "aws").mkdir(parents=True)
            (agent / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
            tf = d / "tf"
            (tf / ".terraform").mkdir(parents=True)
            (tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "x/practice/s", "allowed_account_ids": [ACC]}}}))
            env = {k: v for k, v in os.environ.items() if k not in op.guard.ENV_KEYS and not k.startswith("TF_")
                   and k not in ("OPS_K8S_PROFILE", "OPS_AGENT_HOME", "OPS_AWS_KEEP", "OPS_EKS_CLUSTER", "OPS_AWS_REGION", "TERRAFORM_CONFIG")}
            env.update(PATH=f"{fb}:{env['PATH']}", HOME=str(home), AWS_PROFILE="p", TF_VAR_environment="practice",
                       FAKE_LOG=str(d / "log"), FAKE_ACC=ACC, OPS_AWS_READ_PROFILE="r")
            r = subprocess.run([str(ROOT / "bin/ops-power.sh"), "down", "--tfdir", str(tf)], capture_output=True, text=True,
                               env=env, timeout=120)
            log = (d / "log").read_text().splitlines()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("판정: 끄기 끝, 잔존 0", r.stdout)
            self.assertFalse(any(x.startswith("kubectl") for x in log))
            names = [x.split()[0] for x in log]
            self.assertLess(names.index("terraform"), max(i for i, n in enumerate(names) if n == "aws"))
            self.assertIn("terraform -chdir=" + str(tf) + " destroy", log)
            self.assertIn("terraform -chdir=" + str(tf) + " output -json", log)
            self.assertTrue(any("list-clusters" in x for x in log))

    def test_shell_wrapper_up_path(self):
        """실제 프로세스로 up: 실제 Popen으로 가짜 caffeinate를 띄우고, 파일 권한·화면 출력을 본다."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            fb = d / "bin"
            fb.mkdir()
            for n in ("aws", "kubectl", "caffeinate"):
                (fb / n).write_text(FAKE)
                (fb / n).chmod(0o755)
            home = d / "home"
            agent = home / ".local/share/ops-agent"
            (agent / "aws").mkdir(parents=True)
            (agent / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
            (agent / "aws/hermes-eks-role.arn").write_text(ROLE)
            env = {k: v for k, v in os.environ.items() if k not in op.guard.ENV_KEYS and not k.startswith("TF_")
                   and k not in ("OPS_K8S_PROFILE", "OPS_AGENT_HOME", "OPS_AWS_KEEP", "OPS_EKS_CLUSTER", "OPS_AWS_REGION", op.ROLE_ARN_ENV,
                                 "TERRAFORM_CONFIG")}
            env.update(PATH=f"{fb}:{env['PATH']}", HOME=str(home), AWS_PROFILE="p", FAKE_LOG=str(d / "log"), FAKE_ACC=ACC,
                       FAKE_CLUSTER="1", FAKE_SECRET=SECRET)
            r = subprocess.run([str(ROOT / "bin/ops-power.sh"), "up"], capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("판정: 켜기 끝", r.stdout)
            self.assertNotIn(SECRET, r.stdout + r.stderr)
            self.assertNotIn(ACC, r.stdout + r.stderr)
            eks = agent / "hermes-data/ops-read-eks"
            self.assertEqual(stat.S_IMODE(eks.stat().st_mode), 0o700)
            self.assertEqual(sorted(f.name for f in eks.iterdir()), ["ca.crt", "cluster.json", "credentials.json"])
            self.assertTrue(all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in eks.iterdir()))
            self.assertTrue((agent / "aws/caffeinate.pid").read_text().strip().isdigit())
            log = (d / "log").read_text()
            self.assertIn("caffeinate -ims", log)
            self.assertNotIn("update-kubeconfig", log)


if __name__ == "__main__":
    unittest.main()
