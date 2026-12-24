"""bin/check-exec.py 판정 함수 시험(3단계-7)."""
from __future__ import annotations

import datetime as dt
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

    def test_cluster_mismatch(self):
        """Hermes만 prod를 알면 옛 ops-run이 lab을 조치한다(6단계-3g). 칸이 없으면 lab만으로 본다."""
        both = ["ops-lab", "urlshortener"]
        cat = lambda c: {"playbooks": {"a": {"enabled": True, "auth": {"auto_exec": True}, **c}}}  # noqa: E731
        ok = lambda c, h: all(g for g, _ in CE.judge_catalog(cat(c), {"a": {"roles": ["auto_exec"], **h}}))  # noqa: E731
        self.assertTrue(ok({"clusters": both}, {"clusters": both[::-1]}))
        self.assertTrue(ok({}, {"clusters": ["ops-lab"]}))
        self.assertFalse(ok({}, {"clusters": both}))
        self.assertFalse(ok({"clusters": both}, {}))

    def test_real_hermes_playbooks_parse(self):
        self.assertIn("security-patch", CE.hermes_playbooks())


class Branches(unittest.TestCase):
    def test_only_main_and_open_prs(self):
        ok = lambda b, h=(): all(g for g, _ in CE.judge_branches(b, list(h)))  # noqa: E731
        self.assertTrue(ok(["main"]))
        self.assertTrue(ok(["main", "claude/x"], ["claude/x"]))
        self.assertFalse(ok(["main", "stage5-6-cards"], ["claude/x"]))
        self.assertFalse(ok([]), "못 읽으면 통과가 아니다")
        self.assertIn("6개: b0, b1, b2, b3, b4 등", CE.judge_branches(["main"] + [f"b{i}" for i in range(6)], [])[0][1])


class Switches(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 24, 9, 0, tzinfo=dt.timezone.utc)
    GOOD = {"OPS_AUTO_MODE_LAB": "auto", "OPS_AUTO_MODE_EKS": "suggest", "OPS_AUTO_RESET_AT_LAB": "2026-12-15T13:57:57Z", "OPS_AUTO_MODE": "suggest"}

    def bad(self, **kw):
        v = {k: x for k, x in dict(self.GOOD, **kw).items() if x is not None}
        return [t for g, t in CE.judge_switches(v, self.NOW) if not g]

    def test_good_values(self):
        self.assertEqual(self.bad(), [])
        self.assertEqual(self.bad(OPS_AUTO_MODE=None, OPS_AUTO_RESET_AT_LAB=None), [])

    def test_missing_or_wrong_mode(self):
        for name in ("OPS_AUTO_MODE_LAB", "OPS_AUTO_MODE_EKS"):
            for v in (None, "", "Auto", "sugest"):
                self.assertEqual(len(self.bad(**{name: v})), 1, (name, v))
                self.assertIn(name, self.bad(**{name: v})[0])

    def test_reset_must_be_a_past_time_with_zone(self):
        for v in ("2027-12-15T13:57:57Z", "2026-12-15T13:57:57", "2026-12-15 오타"):
            self.assertEqual(len(self.bad(OPS_AUTO_RESET_AT_EKS=v)), 1, v)

    def test_old_switch_must_stay_safe_for_revert(self):
        self.assertEqual(len(self.bad(OPS_AUTO_MODE="auto")), 1)
        self.assertEqual(len(self.bad(OPS_AUTO_MODE="")), 1)


if __name__ == "__main__":
    unittest.main()
