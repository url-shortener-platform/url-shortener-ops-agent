"""GitHub App 권한표·manifest·점검 판정·JWT 서명 시험(2단계-2). 네트워크 없이 돈다."""
from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import github_apps as ga  # noqa: E402

spec = importlib.util.spec_from_file_location("check_apps_under_test", ROOT / "bin" / "check-apps.py")
ca = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ca)


class PolicyTest(unittest.TestCase):
    def test_design_table_passes(self):
        self.assertEqual(ga.policy_problems(), [])
        self.assertEqual(set(ga.ROLES), {"hermes-pr", "hermes-exec", "ops-merge", "ops-gate", "ops-approval", "ops-runner"})

    def test_workflows_or_ops_exec_code_write_rejected(self):
        bad = copy.deepcopy(ga.ROLES)
        bad["hermes-pr"]["permissions"]["workflows"] = "write"
        bad["ops-gate"]["permissions"]["contents"] = "write"
        msgs = " ".join(ga.policy_problems(bad))
        self.assertIn("hermes-pr: workflows", msgs)
        self.assertIn("ops-gate: ops-exec에 설치되므로 contents:write", msgs)

    def test_ops_approval_statuses_only(self):
        bad = copy.deepcopy(ga.ROLES)
        bad["ops-approval"]["permissions"]["checks"] = "write"
        self.assertIn("ops-approval: statuses:write·metadata:read만", " ".join(ga.policy_problems(bad)))

    def test_ops_runner_runner_registration_only(self):
        bad = copy.deepcopy(ga.ROLES)
        bad["ops-runner"]["permissions"]["administration"] = "write"
        self.assertIn("ops-runner: organization_self_hosted_runners:write", " ".join(ga.policy_problems(bad)))
        bad = copy.deepcopy(ga.ROLES)
        bad["hermes-exec"]["permissions"]["organization_self_hosted_runners"] = "write"
        self.assertIn("hermes-exec: 러너 등록 권한은 ops-runner만", " ".join(ga.policy_problems(bad)))

    def test_manifest_shape(self):
        for role in ga.ROLES:
            m = ga.manifest(role, "http://localhost:8765/callback")
            self.assertFalse(m["public"])
            self.assertFalse(m["hook_attributes"]["active"])
            self.assertEqual(m["default_events"], [])
            self.assertNotIn("workflows", m["default_permissions"])
            self.assertFalse(m["request_oauth_on_install"])
            self.assertLessEqual(len(m["name"]), 34)  # GitHub App 이름 길이 상한

    def test_public_info_drops_secrets(self):
        info = ga.public_app_info({"id": 1, "slug": "s", "pem": "X", "client_secret": "Y", "webhook_secret": "Z",
                                   "owner": {"login": ga.ORG}})
        self.assertNotIn("pem", info)
        self.assertNotIn("client_secret", info)
        self.assertNotIn("webhook_secret", info)
        self.assertEqual(info["owner"], ga.ORG)


def good(role):
    r = ga.ROLES[role]
    app = {"id": 7, "permissions": dict(r["permissions"]), "events": [], "owner": {"login": ga.ORG}}
    inst = [{"id": 9, "account": {"login": ga.ORG}, "repository_selection": "selected",
             "permissions": dict(r["permissions"])}]
    return app, inst, list(r["repos"])


class JudgeTest(unittest.TestCase):
    def test_all_good(self):
        for role in ga.ROLES:
            app, inst, repos = good(role)
            bad = [m for ok, m in ca.judge_app(role, app, inst, repos) if not ok]
            self.assertEqual(bad, [], role)

    def test_extra_permission_all_repos_extra_repo_fail(self):
        app, inst, repos = good("hermes-pr")
        app["permissions"]["workflows"] = "write"
        inst[0]["repository_selection"] = "all"
        repos.append("ops-exec")
        bad = " ".join(m for ok, m in ca.judge_app("hermes-pr", app, inst, repos) if not ok)
        self.assertIn("App 권한이 설계표와 같음", bad)
        self.assertIn("workflows 권한 없음", bad)
        self.assertIn("선택한 저장소만", bad)
        self.assertIn("설치 저장소", bad)

    def test_not_installed_and_events(self):
        app, _, _ = good("ops-gate")
        app["events"] = ["push"]
        bad = " ".join(m for ok, m in ca.judge_app("ops-gate", app, [], None) if not ok)
        self.assertIn("이벤트 구독 없음", bad)
        self.assertIn("아직 설치 안 됨", bad)


@unittest.skipUnless(shutil.which("openssl"), "openssl 없음")
class JwtTest(unittest.TestCase):
    def test_signature_verifies(self):
        with tempfile.TemporaryDirectory() as t:
            key, pub, sig = Path(t, "k.pem"), Path(t, "p.pem"), Path(t, "s.bin")
            subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
            subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
            tok = ga.app_jwt("Iv1.test", key, now=1_700_000_000)
            head, body, s = tok.split(".")
            self.assertEqual(json.loads(ga.base64.urlsafe_b64decode(body + "==")),
                             {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "Iv1.test"})
            sig.write_bytes(ga.base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
            r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig)],
                               input=f"{head}.{body}".encode(), capture_output=True)
            self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
