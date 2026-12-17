"""AWS 실습 가드(bin/aws-guard.py). aws CLI 대신 가짜 계정 조회로 판정만 시험한다."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aws_guard", ROOT / "bin" / "aws-guard.py")
ag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ag)

ACC = "1111" + "2222" + "3333"
OTHER = "9999" + "8888" + "7777"


class AwsGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        ag.KEEP = d / "keep.json"
        ag.KEEP.write_text(json.dumps({"account": ACC, "keep": {}}))
        self.tf = d / "terraform"
        (self.tf / ".terraform").mkdir(parents=True)
        self.set_key("urlshortener/practice/terraform.tfstate")
        self.old_keep = ag.KEEP
        names = ("TF_VAR_environment", "AWS_PROFILE") + ag.ENV_KEYS
        self.old_env = {k: os.environ.get(k) for k in names}
        for k in ag.ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["TF_VAR_environment"] = "practice"
        os.environ["AWS_PROFILE"] = "p"

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        ag.KEEP = self.old_keep
        self.tmp.cleanup()

    def set_key(self, key):
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"type": "s3", "config": {"key": key}}}))

    def run_main(self, argv, account=ACC):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ag.main(argv, who=lambda p: account)
        return code, buf.getvalue()

    def test_all_practice_passes(self):
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 0, out)
        self.assertIn("판정: 통과", out)

    def test_production_backend_blocked(self):
        # 12-17 실제 상태: 플랫폼 terraform 폴더가 production key로 init돼 있다.
        self.set_key("urlshortener/production/terraform.tfstate")
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("backend.practice.hcl", out)

    def test_environment_default_blocked(self):
        os.environ.pop("TF_VAR_environment")
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("export TF_VAR_environment=practice", out)

    def test_wrong_account_blocked_without_printing_ids(self):
        code, out = self.run_main(["account", "--profile", "p"], account=OTHER)
        self.assertEqual(code, 1)
        self.assertNotIn(OTHER, out)
        self.assertNotIn(ACC, out)
        self.assertIn("…" + OTHER[-4:], out)

    def test_expired_login_is_config_error(self):
        code, out = self.run_main(["account", "--profile", "p"], account=None)
        self.assertEqual(code, 3)
        self.assertIn("aws login --profile p", out)

    def test_terraform_identity_must_match_guard(self):
        # 검토 지적: provider에 profile이 없어 terraform은 환경 키 > AWS_PROFILE > default를 쓴다.
        os.environ.pop("AWS_PROFILE")
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("export AWS_PROFILE=p", out)
        os.environ["AWS_PROFILE"] = "p"
        os.environ["AWS_ACCESS_KEY_ID"] = "x"
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("unset AWS_ACCESS_KEY_ID", out)

    def test_tfvars_environment_overrides_env_blocked(self):
        (self.tf / "practice.auto.tfvars").write_text('environment = "production"\n')
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("practice.auto.tfvars", out)

    def test_no_init_blocked(self):
        (self.tf / ".terraform/terraform.tfstate").unlink()
        code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
        self.assertEqual(code, 1)
        self.assertIn("init한 backend가 없다", out)


if __name__ == "__main__":
    unittest.main()
