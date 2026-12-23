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

    def set_key(self, key, allowed=None):
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"type": "s3", "config": {"key": key, "allowed_account_ids": allowed or [ACC]}}}))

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
        self.assertIn("-backend-config=backend.new-account.practice.hcl", out)

    def test_old_account_backend_blocked(self):
        # 12-23 실제: backend.practice.hcl은 옛 계정의 저장소를 가리킨다. 안내 문구도 그 파일을 권하지 않는다.
        for allowed in ([OTHER], [ACC, OTHER]):
            self.set_key("urlshortener/practice/terraform.tfstate", allowed)
            code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
            self.assertEqual(code, 1)
            self.assertIn("허용 계정", out)
            self.assertNotIn("backend.practice.hcl", out)
            self.assertNotIn(OTHER, out)
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "x/practice/s"}}}))
        self.assertEqual(self.run_main(["tf", str(self.tf), "--profile", "p"])[0], 1)

    def cluster(self, arn, *args):
        buf, asked = io.StringIO(), []
        with redirect_stdout(buf):
            code = ag.main(["cluster", *args], arn=lambda p: (asked.append(p), arn)[1])
        out = buf.getvalue()
        for v in (ACC, OTHER, "arn:aws"):
            self.assertNotIn(v, out)
        return code, out, asked

    def test_cluster_identity(self):
        user = f"arn:aws:iam::{ACC}:user/team/ops"
        self.assertEqual(self.cluster(user)[0], 0)
        self.assertEqual(self.cluster(user)[2], [ag.K8S_PROFILE])
        self.assertEqual(self.cluster(user, "--profile", "z")[2], ["z"])
        self.assertEqual(self.cluster(f"arn:aws:sts::{ACC}:assumed-role/admin/me")[0], 0)
        code, out, _ = self.cluster(f"arn:aws:iam::{ACC}:root")
        self.assertEqual(code, 1)
        self.assertIn("root다", out)
        self.assertEqual(self.cluster(f"arn:aws:sts::{ACC}:federated-user/x")[0], 1)
        self.assertEqual(self.cluster(f"arn:aws:iam::{OTHER}:user/ops")[0], 1)
        self.assertEqual(self.cluster(None)[0], 3)
        ag.KEEP.unlink()
        self.assertEqual(self.cluster(user)[0], 3)

    def test_cluster_admin_must_be_the_same_user(self):
        user, f = f"arn:aws:iam::{ACC}:user/ops", self.tf / "terraform.tfvars"
        self.assertEqual(self.cluster(user, str(self.tf))[0], 1)                 # 값이 없으면 막는다
        for value, code in ((user, 0), (f"arn:aws:iam::{ACC}:user/admin", 1), (f"arn:aws:iam::{OTHER}:user/ops", 1),
                            (f"arn:aws:iam::{ACC}:role/ops", 1)):
            f.write_text(f'# 주석\nexpected_account_id = "{ACC}"\neks_admin_principal_arn         = "{value}"\n')
            self.assertEqual(self.cluster(user, str(self.tf))[0], code, value)
        (self.tf / "z.auto.tfvars").write_text(f'eks_admin_principal_arn = "{user}"\n')   # 뒤에 읽는 파일이 이긴다
        self.assertEqual(self.cluster(user, str(self.tf))[0], 0)

    def test_old_account_defaults_are_reported_together(self):
        # 12-23 실제: tfvars에 두 값이 없었고 variables.tf 기본값은 옛 계정이었다.
        user, f = f"arn:aws:iam::{ACC}:user/ops", self.tf / "terraform.tfvars"
        f.write_text("x = 1\n")
        code, out, _ = self.cluster(user, str(self.tf))
        self.assertEqual((code, out.count("막음: terraform 입력")), (1, 2), out)
        for head in ("", f'expected_account_id = "{OTHER}"\n'):
            for tail in (f'eks_admin_principal_arn = "{user}"\n', "enable_project_operator = true\n"):
                f.write_text(head + tail)
                code, out, _ = self.cluster(user if "eks" in tail else f"arn:aws:iam::{ACC}:user/urlshortener-operator", str(self.tf))
                self.assertEqual(code, 1, (head, tail))
                self.assertIn("expected_account_id", out)

    def test_project_operator_is_the_admin_when_enabled(self):
        # 플랫폼 project_operator.tf: 켜면 관리자는 <project_name>-operator다(eks_admin_principal_arn은 쓰지 않음).
        f = self.tf / "terraform.tfvars"
        base = f'expected_account_id = "{ACC}"\nenable_project_operator = true\neks_admin_principal_arn = "arn:aws:iam::{ACC}:user/ops"\n'
        for extra, name, code in (("", "urlshortener-operator", 0), ("", "ops", 1), ('project_name = "x"\n', "x-operator", 0),
                                  ('project_name = "x"\n', "urlshortener-operator", 1)):
            f.write_text(base + extra)
            self.assertEqual(self.cluster(f"arn:aws:iam::{ACC}:user/{name}", str(self.tf))[0], code, (extra, name))
        self.assertEqual(self.cluster(f"arn:aws:iam::{ACC}:role/x-operator", str(self.tf))[0], 1)

    def test_login_profile_is_refused_for_terraform(self):
        # 12-23 실제: AWS_PROFILE=urlshortener-new로는 S3 backend가 자격을 못 읽는다. 가드가 먼저 알려 준다.
        os.environ["AWS_PROFILE"] = "urlshortener-new"
        code, out = self.run_main(["tf", str(self.tf), "--profile", "urlshortener-new"])
        self.assertEqual(code, 1)
        self.assertIn("export AWS_PROFILE=urlshortener-terraform", out)
        os.environ["AWS_PROFILE"] = "urlshortener-terraform"
        self.assertEqual(self.run_main(["tf", str(self.tf), "--profile", "urlshortener-terraform"])[0], 0)

    def test_old_sdk_key_names_blocked(self):
        for k in ("AWS_ACCESS_KEY", "AWS_SECRET_KEY"):
            os.environ[k] = "x"
            code, out = self.run_main(["tf", str(self.tf), "--profile", "p"])
            os.environ.pop(k)
            self.assertEqual(code, 1, k)
            self.assertIn(k, out)

    def test_cluster_admin_from_environment(self):
        old = os.environ.get("TF_VAR_eks_admin_principal_arn")
        (self.tf / "terraform.tfvars").write_text(f'expected_account_id = "{ACC}"\n')
        os.environ["TF_VAR_eks_admin_principal_arn"] = f"arn:aws:iam::{ACC}:role/x/admin"
        try:
            self.assertEqual(self.cluster(f"arn:aws:sts::{ACC}:assumed-role/admin/me", str(self.tf))[0], 0)
        finally:
            os.environ.pop("TF_VAR_eks_admin_principal_arn")
            if old is not None:
                os.environ["TF_VAR_eks_admin_principal_arn"] = old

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
        code, out = self.run_main(["account", "--profile", "urlshortener-terraform"], account=None)
        self.assertIn("aws login --profile urlshortener-new", out)               # credential_process 프로필에는 로그인하지 않는다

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
