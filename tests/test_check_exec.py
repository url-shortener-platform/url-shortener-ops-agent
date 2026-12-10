"""bin/check-exec.py 판정 함수 시험(3단계-7)."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
spec = importlib.util.spec_from_file_location("check_exec", ROOT / "bin/check-exec.py")
CE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CE)

VENDOR = {"/opt/hermes/.venv/x/test.pem": ["pem-private-key"]}


def live(extra=None, env=None, sock=False):
    files = dict(VENDOR)
    for p in CE.expected_creds("OPENAI_API_KEY"):
        files[p] = ["x"]
    files.update(extra or {})
    return {"files": files, "env": env or ["OPENAI_API_KEY", "SLACK_APP_TOKEN", "SLACK_BOT_TOKEN"],
            "docker_sock": sock, "sa_dir": False}


FRESH = {"files": dict(VENDOR), "env": [], "docker_sock": False, "sa_dir": False}


class Creds(unittest.TestCase):
    def test_exact_allowlist_passes(self):
        self.assertTrue(all(g for g, _ in CE.judge_creds(live(), FRESH, "OPENAI_API_KEY")))

    def test_extra_credential_fails(self):
        rows = CE.judge_creds(live({"/opt/data/home/.kube/config": ["kubeconfig"]}), FRESH, "OPENAI_API_KEY")
        self.assertFalse(rows[0][0])
        self.assertFalse(rows[-1][0], "kubeconfig는 종류로도 잡혀야 함")

    def test_docker_socket_and_extra_env_fail(self):
        self.assertFalse(all(g for g, _ in CE.judge_creds(live(sock=True), FRESH, "OPENAI_API_KEY")))
        rows = CE.judge_creds(live(env=["OPENAI_API_KEY", "SLACK_APP_TOKEN", "SLACK_BOT_TOKEN", "GH_TOKEN"]), FRESH,
                              "OPENAI_API_KEY")
        self.assertFalse(rows[1][0])


class Catalog(unittest.TestCase):
    CAT = {"playbooks": {"a": {"enabled": True, "auth": {"auto_exec": True}},
                         "b": {"enabled": True, "auth": {"roles": ["approver", "admin"]}},
                         "c": {"enabled": False, "auth": {"roles": ["admin"]}}}}

    def test_same(self):
        pbs = {"a": {"roles": ["auto_exec"]}, "b": {"roles": ["admin", "approver"]}}
        self.assertTrue(all(g for g, _ in CE.judge_catalog(self.CAT, pbs)))

    def test_role_mismatch_and_missing(self):
        self.assertFalse(all(g for g, _ in CE.judge_catalog(self.CAT, {"a": {"roles": ["auto_exec"]},
                                                                         "b": {"roles": ["auto_exec"]}})))
        self.assertFalse(CE.judge_catalog(self.CAT, {"a": {"roles": ["auto_exec"]}})[0][0])

    def test_real_hermes_playbooks_parse(self):
        self.assertIn("security-patch", CE.hermes_playbooks())


if __name__ == "__main__":
    unittest.main()
