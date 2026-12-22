"""경계 점검(bin/check-boundary.py)의 판정 함수 시험. Docker 없이 돈다."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_boundary_under_test", ROOT / "bin" / "check-boundary.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

LIST_OK = """⚠ install out of sync
Built-in toolsets (slack):
  ✗ disabled  terminal  💻 Terminal & Processes
  ✗ disabled  file  📁 File Operations
  ✗ disabled  code_execution  ⚡ Code Execution
  ✗ disabled  browser  🌐 Browser Automation
  ✗ disabled  computer_use  🖱️  Computer Use
  ✗ disabled  delegation  👥 Task Delegation
  ✗ disabled  memory  💾 Memory
  ✗ disabled  skills  📚 Skills
  ✓ enabled  clarify  ❓ Clarifying Questions

Plugin toolsets (slack):
  ✓ enabled  ops-fake  🔌 Ops-Fake
  ✓ enabled  ops-read  🔌 Ops-Read
  ✓ enabled  ops-change  🔌 Ops-Change
"""


class ToolsetTest(unittest.TestCase):
    def test_ok(self):
        sets = cb.parse_toolsets(LIST_OK)
        self.assertEqual({k for k, v in sets.items() if v}, {"clarify", "ops-fake", "ops-read", "ops-change"})
        self.assertTrue(all(ok for ok, _ in cb.judge_toolsets(sets)))

    def test_terminal_on_fails(self):
        sets = cb.parse_toolsets(LIST_OK.replace("✗ disabled  terminal", "✓ enabled  terminal"))
        bad = [m for ok, m in cb.judge_toolsets(sets) if not ok]
        self.assertTrue(any("terminal" in m for m in bad))
        self.assertTrue(any("켜진 툴셋" in m for m in bad))

    def test_unreadable_list_fails(self):
        self.assertFalse(all(ok for ok, _ in cb.judge_toolsets({})))


class ContainerTest(unittest.TestCase):
    def test_mounts_and_ports(self):
        data = Path(tempfile.mkdtemp())
        good = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                           {"Source": "/x/people", "Destination": "/opt/people", "RW": False}],
                "HostConfig": {"PortBindings": {}},
                "Config": {"Env": ["SLACK_BOT_TOKEN=x", "ANTHROPIC_API_KEY=x", "OPS_PEOPLE_FILE=/opt/people/people.yaml"]}}
        self.assertTrue(all(ok for ok, _ in cb.judge_container(good, data)))
        sock = {"Mounts": good["Mounts"] + [{"Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}],
                "HostConfig": {"PortBindings": {"8642/tcp": [{}]}, "Privileged": True}}
        bad = [m for ok, m in cb.judge_container(sock, data) if not ok]
        self.assertGreaterEqual(len(bad), 4)

    def test_grafana_draft_key_mount(self):
        """2단계-8-5: Grafana 초안 키 폴더는 그 폴더만 읽기 전용으로. 키가 있는데 안 붙었거나 쓰기 가능이면 실패."""
        data, g = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        base = [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                {"Source": "/x/people", "Destination": "/opt/people", "RW": False}]
        env = {"HostConfig": {}, "Config": {"Env": []}}
        self.assertTrue(all(ok for ok, _ in cb.judge_container(dict(env, Mounts=base), data, None, g)), "키 파일이 없으면 연결 불필요")
        (g / "token").write_text("t")
        ro = base + [{"Source": str(g), "Destination": "/opt/grafana-draft", "RW": False}]
        self.assertTrue(all(ok for ok, _ in cb.judge_container(dict(env, Mounts=ro), data, None, g)))
        rw = base + [{"Source": str(g), "Destination": "/opt/grafana-draft", "RW": True}]
        self.assertTrue(any("Grafana" in m for ok, m in cb.judge_container(dict(env, Mounts=rw), data, None, g) if not ok))
        self.assertTrue(any("연결 안 됨" in m for ok, m in cb.judge_container(dict(env, Mounts=base), data, None, g) if not ok))
        other = base + [{"Source": str(data), "Destination": "/opt/grafana-draft", "RW": False}]
        self.assertTrue(any("Grafana" in m for ok, m in cb.judge_container(dict(env, Mounts=other), data, None, g) if not ok))

    def test_oncall_url_file_mount(self):
        """5단계-2: IRM 호출 URL은 그 파일 하나만 읽기 전용으로. 폴더째(Healthchecks 키 포함) 붙이거나 쓰기 가능이면 실패."""
        data, d = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        f = d / "irm-alertmanager.url"
        base = [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                {"Source": "/x/people", "Destination": "/opt/people", "RW": False}]
        env = {"HostConfig": {}, "Config": {"Env": []}}
        self.assertTrue(all(ok for ok, _ in cb.judge_container(dict(env, Mounts=base), data, None, None, f)), "파일이 없으면 연결 불필요")
        f.write_text("https://x/")
        ro = base + [{"Source": str(f), "Destination": cb.ONCALL_DST, "RW": False}]
        self.assertTrue(all(ok for ok, _ in cb.judge_container(dict(env, Mounts=ro), data, None, None, f)))
        rw = base + [{"Source": str(f), "Destination": cb.ONCALL_DST, "RW": True}]
        self.assertTrue(any("IRM" in m for ok, m in cb.judge_container(dict(env, Mounts=rw), data, None, None, f) if not ok))
        folder = base + [{"Source": str(d), "Destination": "/opt/oncall", "RW": False}]
        self.assertFalse(all(ok for ok, _ in cb.judge_container(dict(env, Mounts=folder), data, None, None, f)))

    def test_people_must_be_read_only_and_no_foreign_keys(self):
        data = Path(tempfile.mkdtemp())
        rw = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                         {"Source": "/x/people", "Destination": "/opt/people", "RW": True}],
              "HostConfig": {}, "Config": {"Env": ["OPS_REPORT_BOT_TOKEN=x", "AWS_ACCESS_KEY_ID=x"]}}
        bad = [m for ok, m in cb.judge_container(rw, data) if not ok]
        self.assertTrue(any("읽기 전용" in m for m in bad))
        self.assertTrue(any("남의 키" in m for m in bad))
        old = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True}], "HostConfig": {}}
        self.assertTrue(any("마운트는" in m for ok, m in cb.judge_container(old, data) if not ok), "대응표 연결이 없으면 실패")

    def test_app_key_only_hermes_pr_read_only(self):
        data, apps = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for role in ("hermes-pr", "ops-merge"):
            (apps / role).mkdir()
            (apps / role / "key.pem").write_text("x")
        base = [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                {"Source": "/x/people", "Destination": "/opt/people", "RW": False}]
        ok_app = {"Mounts": base + [{"Source": str(apps / "hermes-pr"), "Destination": "/opt/github-app", "RW": False}],
                  "HostConfig": {}, "Config": {"Env": ["OPS_GITHUB_APP_DIR=/opt/github-app"]}}
        self.assertEqual([m for ok, m in cb.judge_container(ok_app, data, apps) if not ok], [])
        missing = {"Mounts": base, "HostConfig": {}}
        self.assertTrue(any("연결 안 됨" in m for ok, m in cb.judge_container(missing, data, apps) if not ok),
                        "키가 있는데 연결 안 하면 실패")
        rw = copy.deepcopy(ok_app)
        rw["Mounts"][2]["RW"] = True
        self.assertTrue(any("hermes-pr App 키" in m for ok, m in cb.judge_container(rw, data, apps) if not ok))
        wrong = copy.deepcopy(ok_app)
        wrong["Mounts"][2]["Source"] = str(apps / "ops-merge")
        bad = [m for ok, m in cb.judge_container(wrong, data, apps) if not ok]
        self.assertTrue(any("다른 App" in m for m in bad))
        self.assertTrue(any("hermes-pr App 키" in m for m in bad))
        extra = copy.deepcopy(ok_app)
        extra["Mounts"].append({"Source": str(apps), "Destination": "/opt/all-apps", "RW": False})
        self.assertTrue(any("다른 App" in m for ok, m in cb.judge_container(extra, data, apps) if not ok))

    def test_hermes_exec_key_is_allowed_read_only(self):
        """2단계-5: hermes-exec 키도 그 폴더만 읽기 전용으로. ops-gate·ops-merge는 여전히 금지."""
        data, apps = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for role in ("hermes-pr", "hermes-exec", "ops-gate"):
            (apps / role).mkdir()
            (apps / role / "key.pem").write_text("x")
        base = [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                {"Source": "/x/people", "Destination": "/opt/people", "RW": False},
                {"Source": str(apps / "hermes-pr"), "Destination": "/opt/github-app", "RW": False}]
        ok = {"Mounts": base + [{"Source": str(apps / "hermes-exec"), "Destination": "/opt/github-app-exec", "RW": False}],
              "HostConfig": {}, "Config": {"Env": []}}
        self.assertEqual([m for good, m in cb.judge_container(ok, data, apps) if not good], [])
        self.assertTrue(any("hermes-exec" in m and "연결 안 됨" in m
                            for good, m in cb.judge_container({"Mounts": base, "HostConfig": {}}, data, apps) if not good))
        gate = copy.deepcopy(ok)
        gate["Mounts"][3]["Source"] = str(apps / "ops-gate")
        bad = [m for good, m in cb.judge_container(gate, data, apps) if not good]
        self.assertTrue(any("다른 App" in m for m in bad))

    def test_stray_keys(self):
        d = Path(tempfile.mkdtemp())
        (d / "notes.txt").write_text("평범한 글")
        self.assertEqual(cb.stray_keys([d]), [])
        (d / "rule.py").write_text('PAT = r"-----BEGIN [A-Z ]*PRIVATE KEY-----"\n')  # 가리기 규칙 코드는 키가 아님
        self.assertEqual(cb.stray_keys([d]), [])
        (d / "sub").mkdir()
        (d / "sub" / "x.txt").write_text("-----BEGIN RSA " + "PRIVATE KEY-----\n" + "QUJD" * 40 + "\n")
        self.assertEqual(len(cb.stray_keys([d])), 1)

    def test_listen(self):
        net = ("  sl  local_address rem_address   st\n"
               "   0: 0100007F:A0C3 00000000:0000 0A\n"   # 127.0.0.1:41155 생존 신호기
               "   1: 0B00007F:807B 00000000:0000 0A\n"   # Docker DNS
               "   2: 0100007F:21C2 00000000:0000 0A\n"   # 127.0.0.1:8642 API 서버
               "   3: 00000000:1F90 00000000:0000 0A\n"   # 0.0.0.0:8080
               "   4: 0100007F:1F91 0100007F:9999 01\n")  # 연결(LISTEN 아님)
        ports = cb.parse_listen(net)
        self.assertEqual(len(ports), 4)
        bad = [m for ok, m in cb.judge_listen(ports) if not ok]
        self.assertEqual(len(bad), 2)
        self.assertTrue(all(ok for ok, _ in cb.judge_listen(ports[:2])))

    def test_gateway_socket(self):
        self.assertTrue(cb.judge_gateway(0, "ok 3600\n")[0])
        self.assertTrue(cb.judge_gateway(0, "ok 60")[0])
        self.assertFalse(cb.judge_gateway(0, "ok 12\n")[0], "소켓을 연 뒤 곧 죽는 재시작 반복")
        self.assertFalse(cb.judge_gateway(0, "errno 111\n")[0])
        self.assertFalse(cb.judge_gateway(0, "no-socket\n")[0])
        self.assertFalse(cb.judge_gateway(0, "ok\n")[0])
        self.assertFalse(cb.judge_gateway(1, "Error response from daemon: container is not running")[0])
        self.assertIn("errno 98", cb.judge_gateway(0, "errno 98")[1])

    def test_same_config_ignores_hermes_version_line(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.yaml").write_text("x: 1\n")
        (d / "b.yaml").write_text("x: 1\n_config_version: 54\n")
        (d / "c.yaml").write_text("x: 2\n_config_version: 54\n")
        self.assertTrue(cb.same_config(d / "a.yaml", d / "b.yaml"))
        self.assertFalse(cb.same_config(d / "a.yaml", d / "c.yaml"))
        (d / "e.yaml").write_text("x: 1\nonboarding:\n  seen:\n    busy_input_prompt: true\n_config_version: 54\n")
        self.assertTrue(cb.same_config(d / "a.yaml", d / "e.yaml"))
        (d / "f.yaml").write_text("x: 1\nplatform_toolsets:\n  slack: [terminal]\n")
        self.assertFalse(cb.same_config(d / "a.yaml", d / "f.yaml"), "Hermes 관리 키가 아닌 변경은 잡아야 함")


PLUGINS = """⚠ install out of sync
┏━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━┓
┃ Name ┃ Status ┃ Version ┃ Description ┃ Source ┃
│ browser-firecrawl │ enabled     │ 1.0.0 │ Firecrawl │ bundled │
│                   │             │       │ backend.  │         │
│ hermes-mobile-app-connector │ not enabled │ 2.0.3 │ Mobile │ catalog:official@49283ed8 │
│ ops-fake │ enabled │ 0.1 │ 가짜 │ user │
"""


class PluginTest(unittest.TestCase):
    """12-09 재부팅 뒤 Hermes가 카탈로그 기본 플러그인을 스스로 설치한 일."""
    ENV = {"Config": {"Env": ["HERMES_DISABLE_LAZY_INSTALLS=1"]}}

    def test_ok_when_catalog_plugin_installed_but_off(self):
        p = cb.parse_plugins(PLUGINS)
        self.assertEqual(p["hermes-mobile-app-connector"], (False, "catalog:official@49283ed8"))
        self.assertTrue(all(ok for ok, _ in cb.judge_plugins(p, self.ENV)))

    def test_enabled_catalog_plugin_fails(self):
        p = cb.parse_plugins(PLUGINS.replace("│ not enabled │ 2.0.3", "│ enabled │ 2.0.3"))
        bad = [m for ok, m in cb.judge_plugins(p, self.ENV) if not ok]
        self.assertTrue(any("hermes-mobile-app-connector" in m for m in bad))

    def test_lazy_installs_env_and_unreadable(self):
        p = cb.parse_plugins(PLUGINS)
        self.assertFalse(all(ok for ok, _ in cb.judge_plugins(p, {"Config": {"Env": []}})))
        self.assertFalse(all(ok for ok, _ in cb.judge_plugins({}, self.ENV)))
        self.assertFalse(all(ok for ok, _ in cb.judge_plugins(cb.parse_plugins(PLUGINS.replace("│ ops-fake │ enabled", "│ ops-fake │ not enabled")), self.ENV)))


class EksReadTest(unittest.TestCase):
    """6단계-3f: EKS 읽기 자격 폴더·IRM 통합 연결과 RBAC 거부 목록."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.data = self.base / "hermes-data"
        self.eks = self.data / "ops-read-eks"
        self.eks.mkdir(parents=True, mode=0o700)
        self.eks.chmod(0o700)
        self.ids = "1234" + "56789012\n"
        self.irm = self.base / "irm-eks-alertmanager.url"
        self.mounts = [{"Source": str(self.data), "Destination": "/opt/data", "RW": True},
                       {"Source": "/x/people", "Destination": "/opt/people", "RW": False}]
        self.eks_mount = {"Source": str(self.eks), "Destination": "/opt/data/ops-read-eks", "RW": False}

    def cred(self, mode=0o600):
        for n in ("credentials.json", "cluster.json", "ca.crt"):
            (self.eks / n).write_text("{}")
            (self.eks / n).chmod(mode)

    def bad(self, *extra):
        ins = {"Mounts": self.mounts + list(extra), "HostConfig": {}, "Config": {"Env": []}}
        return [m for ok, m in cb.judge_container(ins, self.data, None, None, None, self.eks, self.irm) if not ok]

    def test_mount(self):
        self.assertEqual(self.bad(), [], "AWS가 꺼져 있고 옛 컨테이너면 요구하지 않는다")
        self.assertEqual(self.bad(self.eks_mount), [])
        self.cred()
        self.assertTrue(any("EKS 읽기 자격" in m and "연결 안 됨" in m for m in self.bad()))
        self.assertEqual(self.bad(self.eks_mount), [])
        self.assertTrue(self.bad(dict(self.eks_mount, RW=True)))
        self.assertTrue(self.bad(dict(self.eks_mount, Source="/elsewhere")))
        self.assertTrue(self.bad(self.eks_mount, {"Source": "/a/aws", "Destination": "/opt/aws", "RW": False}))

    def test_irm_mount(self):
        m = {"Source": str(self.irm), "Destination": "/opt/oncall/irm-eks-alertmanager.url", "RW": False}
        self.irm.write_text("u")
        self.assertTrue(any("IRM" in x for x in self.bad()))
        self.assertEqual(self.bad(m), [])
        self.assertTrue(self.bad(dict(m, RW=True)))

    def test_account_list_mount(self):
        f = self.base / "hermes-account-ids"
        f.write_text("1234" + "56789012\n")
        m = {"Source": str(f), "Destination": "/opt/ops-account-ids", "RW": False}

        def bad(*extra):
            ins = {"Mounts": self.mounts + list(extra), "HostConfig": {}, "Config": {"Env": []}}
            return [x for ok, x in cb.judge_container(ins, self.data, None, None, None, None, None, f) if not ok]
        self.assertEqual(bad(m), [])
        self.assertTrue(bad())
        self.assertTrue(bad(dict(m, RW=True)))

    def checks(self, answer="no", env=("OPS_PROD_CHANNEL_ID=C0PROD0001",)):
        self.calls = []
        ids = self.base / "ids"
        ids.write_text(self.ids)
        with mock.patch.object(cb, "EKS_DIR", self.eks), mock.patch.object(cb, "ACCOUNTS_FILE", ids), \
                mock.patch.object(cb, "sh", lambda c, *a, **k: (self.calls.append(c), (1, answer + "\n"))[1]):
            return [m for ok, m in cb.eks_read_checks({"Config": {"Env": list(env)}}) if not ok]

    def test_off_means_skip_without_calls(self):
        self.assertEqual(self.checks(), [])
        self.assertEqual(self.calls, [])

    def test_denials_modes_and_channel(self):
        self.cred()
        self.assertEqual(self.checks(), [])
        self.assertEqual(len(self.calls), len(cb.READ_DENY))
        for c in self.calls:
            self.assertEqual(c[1:3], ["--kubeconfig", str(cb.EKS_KUBECONFIG)])
            self.assertEqual(c[c.index("--as-group") + 1], "ops-agent-read")
        self.assertEqual(len(self.checks("yes")), len(cb.READ_DENY))
        self.assertEqual(len(self.checks("error: connection refused")), len(cb.READ_DENY), "조회 못 함 = 통과 아님")
        self.assertEqual(len(self.checks(env=())), 1)
        self.ids, keep = "\n", self.ids
        self.assertEqual(len(self.checks()), 1, "가릴 계정 ID를 모르면 통과 아님")
        self.ids = keep
        self.cred(0o644)
        self.assertEqual(len(self.checks()), 1)
        self.cred()
        self.eks.chmod(0o755)
        self.assertEqual(len(self.checks()), 1)

    def test_symlink_fails(self):
        link = self.base / "link"
        link.symlink_to(self.eks)
        self.eks = link
        self.assertEqual(len(self.checks()), 1)


class CheckEnvTest(unittest.TestCase):
    """bin/check-env.py: prod 채널은 선택이지만, 있으면 모양과 lab 채널과 다른지 본다(run-hermes.sh가 실패로 멈춤)."""

    def run_with(self, *extra):
        spec = importlib.util.spec_from_file_location("check_env_under_test", ROOT / "bin" / "check-env.py")
        ce = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(ce)
        f = Path(tempfile.mkdtemp()) / "env"
        f.write_text("\n".join(("SLACK_BOT_TOKEN=xoxb-t", "OPS_LAB_CHANNEL_ID=C0LAB00001") + extra))
        f.chmod(0o600)
        out = io.StringIO()
        with mock.patch.object(ce, "ENV", f), mock.patch.dict(ce.NEEDS, {"hermes": ["SLACK_BOT_TOKEN"]}), \
                mock.patch.object(sys, "argv", ["x", "--need", "hermes"]), contextlib.redirect_stdout(out):
            return ce.main(), out.getvalue()

    def test_prod_channel(self):
        self.assertEqual(self.run_with()[0], 0)
        code, out = self.run_with("OPS_PROD_CHANNEL_ID=C0PROD0001")
        self.assertEqual(code, 0)
        self.assertNotIn("C0PROD0001", out, "값은 출력하지 않는다")
        self.assertEqual(self.run_with("OPS_PROD_CHANNEL_ID=C0LAB00001")[0], 1)
        self.assertEqual(self.run_with("OPS_PROD_CHANNEL_ID=#ops-prod")[0], 1)


class VerifyAccountTest(unittest.TestCase):
    """5단계-3 복구 검증 계정: dev-wait는 세 곳 GET만, 나머지는 막힘."""
    OK = {**{f"wait {ns}/{svc}": True for ns, svc, _ in cb.VERIFY_OPEN},
          **{f"{'act' if sa == cb.ACT_SA else 'wait'} {ns}/{svc}": False for sa, ns, svc, _ in cb.VERIFY_SHUT}}
    NO = {"monitoring": "no", "url-shortener": "no"}

    def test_all_pass(self):
        rows = cb.judge_verify(self.OK, self.NO)
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(ok for ok, _ in rows))

    def test_alertmanager_open_fails(self):
        bad = dict(self.OK, **{"wait monitoring/kps-kube-prometheus-stack-alertmanager:9093": True})
        self.assertEqual([m for ok, m in cb.judge_verify(bad, self.NO) if not ok],
                         ["복구 검증: dev-wait monitoring/kps-kube-prometheus-stack-alertmanager:9093 프록시 거부"])

    def test_dev_act_proxy_fails(self):
        bad = dict(self.OK, **{"act monitoring/kps-kube-prometheus-stack-prometheus:9090": True})
        self.assertFalse(all(ok for ok, _ in cb.judge_verify(bad, self.NO)))

    def test_missing_read_or_post_allowed_fails(self):
        self.assertFalse(all(ok for ok, _ in cb.judge_verify({}, self.NO)))  # 조회 못 함 = 통과 아님
        self.assertFalse(all(ok for ok, _ in cb.judge_verify(self.OK, {"monitoring": "yes", "url-shortener": "no"})))


if __name__ == "__main__":
    unittest.main()
