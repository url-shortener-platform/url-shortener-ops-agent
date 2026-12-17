"""커밋 전 토큰·개인키 검사(bin/secret-scan.py) 시험. 진짜 모양의 값은 조각을 이어 실행 중에만 만든다(이 파일이 검사에 걸리지 않게)."""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin" / "secret-scan.py"
_spec = importlib.util.spec_from_file_location("secret_scan", SCRIPT)
ss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ss)

SLACK_REAL = "xox" + "b-" + "5839201746-" + "4729105836-" + "Qw8RtZp2LmN4VbX6Kc9Jh3Fd"
GH_REAL = "gh" + "p_" + "Zt7Qw2Lm9Xc4Vb8Nr3Hj6Kd1Fs5Pg0Ya2We7"
PEM_HEAD = "-----BEGIN " + "RSA PRIVATE KEY-----"


def scan(*texts, secrets=None):
    return ss.scan_lines([("f.py", i, t) for i, t in enumerate(texts, 1)], secrets or {})


class PatternTest(unittest.TestCase):
    def test_real_shaped_tokens_blocked(self):
        out = scan(f'TOKEN = "{SLACK_REAL}"', f"gh={GH_REAL}", PEM_HEAD)
        self.assertEqual([o.split("  ")[1] for o in out], ["Slack 토큰", "GitHub 토큰", "개인키"])

    def test_value_not_printed(self):
        out = scan(SLACK_REAL)
        self.assertNotIn(SLACK_REAL, out[0])
        self.assertIn(SLACK_REAL[:4] + "…", out[0])

    def test_fixture_fakes_pass(self):
        # 시험 픽스처와 같은 모양(1234567·abcdef)과 dry-run Webhook
        fake = ["xox" + "b-1234567890-abcdefghijklmnop", "sk-" + "ant-api03-abcdefghijklmnopqrstuvwxyzjkl",
                "https://hooks.slack.com/services/T0/B0/dry"]
        self.assertEqual(scan(*fake), [])

    def test_ipv4_not_checked(self):
        self.assertEqual(scan("addr = '203.0.113.7'", "host 10.0.0.1"), [])

    def test_allow_pragma(self):
        self.assertEqual(scan(f"x = '{SLACK_REAL}'  # secret-scan: allow"), [])


class KnownSecretTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        (self.d / ".env").write_text("OPS_LLM=anthropic\nGRAFANA_TOKEN=\"q9Zr2Lm7Xc4Vb8Nr3Hj6\"\nSLACK_HOME_CHANNEL=C0123456789\n"
                                     "HC_PING_URL=Pz8Kw3Nq7Vr2Lb5Mt9Gd # heartbeat\n")
        (self.d / "oncall").mkdir()
        (self.d / "oncall/hc-api.key").write_text("Hk3Jd9Lm2Qw8Rt5Zp7Xc\n")
        (self.d / "oncall/pair.txt").write_text("Wq4Ez8Rt2Yu6Io1PaSd\nZx7Cv3Bn9Mk5Lj2HgFd\n")

    def test_inline_comment_and_multiline_values(self):
        sec = ss.known_secrets(self.d)
        self.assertEqual(sec.get("Pz8Kw3Nq7Vr2Lb5Mt9Gd"), ".env:HC_PING_URL")       # 줄 끝 주석 제거
        self.assertEqual(sec.get("Zx7Cv3Bn9Mk5Lj2HgFd"), "oncall/pair.txt")         # 여러 줄 값 파일의 둘째 줄

    def test_known_values_found_by_name_only(self):
        sec = ss.known_secrets(self.d)
        self.assertEqual(sorted(set(sec.values())), [".env:GRAFANA_TOKEN", ".env:HC_PING_URL", "oncall/hc-api.key",
                                                     "oncall/pair.txt"])
        out = scan("url = 'https://x/q9Zr2Lm7Xc4Vb8Nr3Hj6/'", "k=Hk3Jd9Lm2Qw8Rt5Zp7Xc", secrets=sec)
        self.assertEqual([o.split("  ")[-1] for o in out], [".env:GRAFANA_TOKEN", "oncall/hc-api.key"])
        self.assertFalse(any("q9Zr" in o for o in out))

    def test_ids_and_short_values_ignored(self):
        self.assertNotIn("C0123456789", ss.known_secrets(self.d))


class AccountIdTest(unittest.TestCase):
    """AWS 계정 ID 대조(6단계 결정 8). 값은 조각을 이어 만든다."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)
        self.a1, self.a2 = "1357" + "2468" + "0975", "8642" + "1357" + "0864"
        (self.d / "aws").mkdir()
        (self.d / "aws/keep.json").write_text('{"account": "%s", "keep": {}}' % self.a1)
        (self.d / "aws/account-ids").write_text(f"{self.a2}  # 옛 계정\n짧은값\n")

    def test_both_sources_loaded(self):
        self.assertEqual(ss.known_accounts(self.d), sorted([self.a1, self.a2]))

    def test_found_in_arn_and_bucket_but_not_inside_longer_number(self):
        acc = ss.known_accounts(self.d)
        out = ss.scan_lines([("a.md", 1, f"arn:aws:iam::{self.a1}:role/x"),
                             ("b.tf", 2, f"bucket = \"urlshortener-tfstate-{self.a2}-ap-northeast-2\""),
                             ("c.txt", 3, f"id 9{self.a1}9"),
                             ("d.md", 4, "<account-id>")], {}, acc)
        self.assertEqual([o.split("  ")[0] for o in out], ["a.md:1", "b.tf:2"])
        self.assertTrue(all(self.a1 not in o and self.a2 not in o for o in out))   # 끝 4자리만
        self.assertIn("…" + self.a1[-4:], out[0])

    def test_missing_files_mean_no_accounts(self):
        self.assertEqual(ss.known_accounts(self.d / "none"), [])


class StagedTest(unittest.TestCase):
    """임시 저장소에서 --staged가 새로 들어가는 줄만 보고 막는지."""

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.git("init", "-q")
        self.env = dict(os.environ, OPS_SECRET_DIR=str(self.repo / "no-secrets"))

    def git(self, *a):
        subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)

    def run_scan(self):
        return subprocess.run([sys.executable, str(SCRIPT), "--staged"], cwd=self.repo, env=self.env,
                              capture_output=True, text=True)

    def test_clean_passes_and_token_blocks(self):
        (self.repo / "a.py").write_text("print('hi')\n")
        self.git("add", "a.py")
        self.assertEqual(self.run_scan().returncode, 0)
        (self.repo / "b.py").write_text(f"T = '{SLACK_REAL}'\n")
        self.git("add", "b.py")
        r = self.run_scan()
        self.assertEqual(r.returncode, 1)
        self.assertIn("b.py:1  Slack 토큰", r.stderr)
        self.assertNotIn(SLACK_REAL, r.stderr)

    def staged_kinds(self, name: str, data: bytes):
        (self.repo / name).write_bytes(data)
        self.git("add", name)
        rows = (x.strip().split("  ") for x in self.run_scan().stderr.splitlines() if x.startswith("  "))
        return [(r[0], r[1]) for r in rows if r[0].startswith(name + ":")]   # 앞서 스테이지한 파일은 뺀다

    def test_new_review_cases_block(self):
        """12-16 새 맥락 검토에서 재현된 통과 사례: 줄 중간 CR, '++'로 시작하는 줄, NUL이 든 파일."""
        tok = SLACK_REAL.encode()
        self.assertEqual(self.staged_kinds("cr.txt", b"a\rT=" + tok + b"\n"), [("cr.txt:1", "Slack 토큰")])
        self.assertEqual(self.staged_kinds("pp.txt", b"++ x\n++" + tok + b"\n"), [("pp.txt:2", "Slack 토큰")])
        self.assertEqual(self.staged_kinds("bin.dat", b"\x00\x01" + tok + b"\x00\n")[0][1], "Slack 토큰")

    def test_usage_error(self):
        r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
