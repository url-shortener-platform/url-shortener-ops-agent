"""핵심 인프라 apply(bin/ops-apply.py, 6단계-3c). 가짜 실행기로 순서·멈춤 조건을, PATH 가짜 명령과 실제 git 저장소로 통합 경로를 시험한다.

실제 terraform·gh·aws·caffeinate는 부르지 않는다.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import pty
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACC = "1111" + "2222" + "3333"
OTHER = "9999" + "8888" + "7777"
SECRET = "rds-" + "PASSWORDvalue"
SHA1, SHA2 = "a" * 40, "b" * 40
_TMP = tempfile.TemporaryDirectory()
HOME = Path(_TMP.name) / "agent"
os.environ["OPS_AGENT_HOME"] = str(HOME)          # 모듈 상수가 import 때 정해지므로 먼저 둔다
spec = importlib.util.spec_from_file_location("ops_apply", ROOT / "bin" / "ops-apply.py")
oa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oa)
NOW = dt.datetime(2026, 12, 20, 6, 0, tzinfo=dt.timezone.utc)
PRACTICE = {"TF_VAR_environment": "practice"}


ADMIN = f'expected_account_id = "{ACC}"\neks_admin_principal_arn = "arn:aws:iam::{ACC}:user/ops"\n'      # 클러스터 신원과 같은 관리자


class Repo:
    """가짜 git·gh·terraform. 기본은 '병합된 PR의 main SHA, 깨끗한 작업 트리, 변경 있는 plan'."""

    def __init__(self, top: Path):
        self.top = str(top)
        self.remote = "https://github.com/url-shortener-platform/url-shortener-eks-platform.git"
        self.branch, self.dirty, self.head, self.main = "main", "", SHA1, SHA1
        self.flags = "H terraform/main.tf\nH terraform/outputs.tf"
        self.ignored = "terraform/.terraform/\nterraform/terraform.tfvars\nterraform/terraform.tfstate"
        self.pr = {"number": 42, "merged": True, "merge_commit_sha": SHA1, "merged_by": {"type": "User"}}
        self.state_after = None        # 두 번째 state pull(apply 직전) 결과를 바꿀 때
        self.pulls_n = 0
        self.head_after_plan = None
        self.pulls = [{"number": 42, "merged_at": "2026-12-20T01:00:00Z", "merge_commit_sha": SHA1, "base": {"ref": "main"}}]
        self.state = json.dumps({"version": 4, "serial": 7, "lineage": "lin-1",
                                 "resources": [{"type": "aws_db_instance", "password": SECRET}]})
        self.state_rc, self.plan_rc, self.apply_rc, self.status_rc, self.show_rc = 0, 2, 0, 0, 0
        self.changes = [{"address": "module.eks.aws_eks_cluster.this[0]", "change": {"actions": ["create"]}},
                        {"address": "aws_security_group_rule.x", "change": {"actions": ["update"]}},
                        {"address": f"aws_iam_role.r[\"arn:aws:iam::{ACC}:role/x\"]", "change": {"actions": ["delete", "create"]}},
                        {"address": "aws_db_instance.old", "change": {"actions": ["delete"]}},
                        {"address": "data.aws_caller_identity.me", "change": {"actions": ["read"]}}]
        self.log, self.calls = [], []

    def __call__(self, cmd, interactive=False, env=None):
        self.log.append(list(cmd))
        self.calls.append((list(cmd), interactive, env))
        if cmd[0] == "git":
            a = cmd[3:]
            out = {("rev-parse", "--show-toplevel"): self.top, ("remote", "get-url", "origin"): self.remote,
                   ("rev-parse", "--abbrev-ref", "HEAD"): self.branch, ("rev-parse", "HEAD"): self.head}.get(tuple(a))
            if out is not None:
                return 0, out + "\n", ""
            if a[:2] == ["status", "--porcelain"]:
                return 0, self.dirty, ""
            if a[:2] == ["ls-files", "-v"]:
                return 0, self.flags, ""
            if a[:2] == ["ls-files", "--others"]:
                return 0, self.ignored, ""
        if cmd[0] == "gh":
            if cmd[2:4] == ["-X", "POST"]:
                return (0, json.dumps({"creator": {"login": "owner"}}), "") if self.status_rc == 0 else (1, "", "HTTP 403: Resource not accessible")
            if cmd[2].endswith("/commits/main"):
                return 0, json.dumps({"sha": self.main}), ""
            if cmd[2].endswith("/pulls"):
                return 0, json.dumps(self.pulls), ""
            if "/pulls/" in cmd[2]:
                return 0, json.dumps(self.pr), ""
        if cmd[0] == "terraform":
            a = cmd[2:]
            if a == ["state", "pull"]:
                self.pulls_n += 1
                if self.state_rc:
                    return 1, "", f"Error: AccessDenied arn:aws:iam::{ACC}:user/me"
                return 0, (self.state_after if self.pulls_n > 1 and self.state_after is not None else self.state), ""
            if a[0] == "plan":
                assert interactive and env == PRACTICE, (interactive, env)
                if self.plan_rc in (0, 2):
                    Path(a[-1].split("=", 1)[1]).write_text("PLAN " + SECRET)
                if self.head_after_plan:
                    self.head = self.head_after_plan
                return self.plan_rc, "", ""
            if a[:2] == ["show", "-json"]:
                return (0, json.dumps({"resource_changes": self.changes}), "") if self.show_rc == 0 else (1, "", "Error")
            if a[0] == "apply":
                assert interactive and env == PRACTICE and "-auto-approve" not in a, (a, interactive, env)
                assert Path(a[-1]).exists()
                return self.apply_rc, "", ""
        return 1, "", "unknown"


class OpsApplyTest(unittest.TestCase):
    def setUp(self):
        for p in sorted(HOME.rglob("*"), reverse=True) if HOME.exists() else []:
            p.unlink() if p.is_file() or p.is_symlink() else p.rmdir()
        (HOME / "aws").mkdir(parents=True)
        (HOME / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
        oa.guard.KEEP = HOME / "aws/keep.json"
        self.top = Path(_TMP.name) / "platform"
        self.tf = self.top / "terraform"
        (self.tf / ".terraform").mkdir(parents=True, exist_ok=True)
        (self.tf / ".terraform/terraform.tfstate").write_text(
            json.dumps({"backend": {"config": {"key": "urlshortener/practice/terraform.tfstate", "allowed_account_ids": [ACC]}}}))
        (self.tf / ".terraform/environment").unlink(missing_ok=True)
        (self.tf / "terraform.tfvars").write_text(ADMIN)
        drop = [k for k in os.environ if k.startswith("TF_CLI_ARGS")] + ["TF_DATA_DIR", "TF_WORKSPACE", "TF_CLI_CONFIG_FILE",
                                                                          "TERRAFORM_CONFIG"]
        self.env = {k: os.environ.get(k) for k in ("AWS_PROFILE", "TF_VAR_environment", *oa.guard.ENV_KEYS, *drop)}
        os.environ.update(AWS_PROFILE="p", TF_VAR_environment="practice")
        for k in (*oa.guard.ENV_KEYS, *drop):
            os.environ.pop(k, None)
        self.r, self.out, self.answer, self.prompts, self.spawned = Repo(self.top), [], "yes", [], []
        self.arns = {oa.guard.K8S_PROFILE: f"arn:aws:iam::{ACC}:user/ops", "p": f"arn:aws:iam::{ACC}:root"}

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def apply(self, *extra, account=ACC, ask=None):
        def spawn(cmd):
            self.spawned.append(cmd)
            return 6161
        a = oa.Applier("p", run=self.r, out=self.out.append, now=lambda: NOW, spawn=spawn,
                       ask=ask or (lambda q: (self.prompts.append(q), self.answer)[1]))
        return oa.main(["--tfdir", str(self.tf), "--profile", "p", *extra], applier=a, who=lambda _: account, arn=lambda p: self.arns.get(p))

    def idx(self, pred):
        for i, c in enumerate(self.r.log):
            if pred(c):
                return i
        return -1

    def tf_ran(self, word):
        return any(c[0] == "terraform" and word in c[2:3] for c in self.r.log)

    def applied(self):
        return self.tf_ran("apply")

    def posted(self):
        return [c for c in self.r.log if c[0] == "gh" and "POST" in c]

    def snapshots(self):
        d = HOME / "aws/tf-snapshots"
        return sorted(d.iterdir()) if d.exists() else []

    def clean_output(self):
        text = "\n".join(self.out)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(ACC, text)

    # ── 가드 ───────────────────────────────────────────────
    def test_wrong_account_runs_nothing(self):
        self.assertEqual(self.apply(account=OTHER), 1)
        self.assertEqual(self.r.log, [])
        self.assertEqual(self.spawned, [])

    def test_cluster_identity_is_checked_before_any_cost(self):
        """만든 뒤에야 kubectl이 거부되는 일을 막는다: root·만료·다른 관리자면 git·terraform 명령 0."""
        k = oa.guard.K8S_PROFILE
        for arn, code in ((f"arn:aws:iam::{ACC}:root", 1), (None, 3), (f"arn:aws:iam::{ACC}:user/someone", 1)):
            self.arns[k], self.r, self.out = arn, Repo(self.top), []
            self.assertEqual(self.apply(), code, arn)
            self.assertEqual((self.r.log, self.spawned, self.prompts), ([], [], []))
            self.assertNotIn(ACC, "\n".join(self.out))

    def test_not_practice_backend_runs_nothing(self):
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "urlshortener/terraform.tfstate"}}}))
        self.assertEqual(self.apply(), 1)
        self.assertEqual(self.r.log, [])

    def test_environment_not_practice_runs_nothing(self):
        os.environ["TF_VAR_environment"] = "production"
        self.assertEqual(self.apply(), 1)
        self.assertEqual(self.r.log, [])

    def test_tf_overrides_refused_before_anything(self):
        for k, v in (("TF_CLI_ARGS_apply", "-auto-approve"), ("TF_CLI_ARGS", "-lock=false"), ("TF_DATA_DIR", "/x"),
                     ("TF_WORKSPACE", "prod")):
            os.environ[k] = v
            self.r, self.out = Repo(self.top), []
            self.assertEqual(self.apply(), 3, k)
            self.assertEqual(self.r.log, [])
            self.assertFalse(any(v in o for o in self.out))
            os.environ.pop(k)
        (self.tf / ".terraform/environment").write_text("prod\n")
        self.assertEqual(self.apply(), 3)

    # ── 순서 ───────────────────────────────────────────────
    def test_happy_path_order(self):
        self.assertEqual(self.apply(), 0, self.out)
        order = [
            self.idx(lambda c: c[0] == "git" and c[3:] == ["rev-parse", "HEAD"]),
            self.idx(lambda c: c[0] == "gh" and c[2].endswith("/commits/main")),
            self.idx(lambda c: c[0] == "gh" and c[2].endswith("/pulls")),
            self.idx(lambda c: c[0] == "terraform" and c[2:4] == ["state", "pull"]),
            self.idx(lambda c: c[0] == "terraform" and c[2] == "plan"),
            self.idx(lambda c: c[0] == "terraform" and c[2:4] == ["show", "-json"]),
            self.idx(lambda c: c[0] == "terraform" and c[2] == "apply"),
            self.idx(lambda c: c[0] == "gh" and "POST" in c),
        ]
        self.assertNotIn(-1, order)
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(self.prompts), 1)
        post = self.posted()[0]
        self.assertEqual(post[4], f"repos/url-shortener-platform/url-shortener-eks-platform/statuses/{SHA1}")
        self.assertIn("state=success", post)
        self.assertIn("context=ops-apply/core", post)
        self.assertTrue(any(o == "판정: apply 끝" for o in self.out))

    def test_snapshot_is_private_and_matches_state(self):
        self.assertEqual(self.apply(), 0, self.out)
        snaps = self.snapshots()
        self.assertEqual(len(snaps), 1)
        self.assertTrue(snaps[0].name.endswith(f"-{SHA1[:12]}-s7.tfstate"), snaps[0].name)
        self.assertEqual(snaps[0].read_text(), self.r.state)
        self.assertEqual(stat.S_IMODE(snaps[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(snaps[0].parent.stat().st_mode), 0o700)
        self.clean_output()

    def test_apply_uses_saved_plan_and_removes_it(self):
        self.assertEqual(self.apply(), 0, self.out)
        cmd, interactive, env = next(x for x in self.r.calls if x[0][0] == "terraform" and x[0][2] == "apply")
        plan = Path(cmd[-1])
        self.assertEqual(plan.parent, HOME / "aws/tf-plans")
        self.assertNotIn("-auto-approve", cmd)
        self.assertFalse(plan.exists())                                          # 비밀값이 든 plan 파일은 지운다
        self.assertEqual(stat.S_IMODE(plan.parent.stat().st_mode), 0o700)

    def test_summary_counts_and_lists_destructive_changes(self):
        self.assertEqual(self.apply(), 0, self.out)
        self.assertIn("plan 요약: 생성 1 · 변경 1 · 교체 1 · 삭제 1", self.out)
        warn = next(o for o in self.out if o.startswith("주의:"))
        self.assertIn("aws_db_instance.old", warn)
        self.assertIn("(교체)", warn)
        self.assertNotIn(ACC, warn)                                              # 주소 속 ARN도 가린다

    def test_keep_awake_during_apply_and_session_started(self):
        self.assertEqual(self.apply(), 0, self.out)
        self.assertEqual(self.spawned, [["caffeinate", "-ims", "-w", str(os.getpid())]])
        self.assertEqual(json.loads(oa.power.SESSION.read_text()), {"started": NOW.isoformat()})

    def test_active_session_start_is_kept(self):
        oa.power.SESSION.write_text(json.dumps({"started": "2026-12-20T05:00:00+00:00"}))
        self.assertEqual(self.apply(), 0, self.out)
        self.assertEqual(json.loads(oa.power.SESSION.read_text())["started"], "2026-12-20T05:00:00+00:00")

    # ── SHA 멈춤 ───────────────────────────────────────────
    def assert_nothing_changed(self, label=""):
        self.assertFalse(self.tf_ran("state"), label)
        self.assertFalse(self.tf_ran("plan"), label)
        self.assertFalse(self.applied(), label)
        self.assertEqual(self.posted(), [], label)
        self.assertEqual(self.snapshots(), [], label)

    def test_head_differs_from_github_main_stops(self):
        self.r.main = SHA2
        self.assertEqual(self.apply(), 1)
        self.assert_nothing_changed()
        self.assertTrue(any("GitHub main" in o for o in self.out))

    def test_not_merged_pr_sha_stops(self):
        cases = {"no-pr": [], "unmerged": [dict(self.r.pulls[0], merged_at=None)],
                 "other-merge-sha": [dict(self.r.pulls[0], merge_commit_sha=SHA2)],
                 "other-base": [dict(self.r.pulls[0], base={"ref": "dev"})]}
        for name, pulls in cases.items():
            self.r, self.out = Repo(self.top), []
            self.r.pulls = pulls
            self.assertEqual(self.apply(), 1, name)
            self.assert_nothing_changed(name)

    def test_dirty_tree_or_branch_stops(self):
        for attr, val in (("dirty", " M terraform/main.tf\n?? terraform/extra.tf\n"), ("branch", "feature/x")):
            self.r, self.out = Repo(self.top), []
            setattr(self.r, attr, val)
            self.assertEqual(self.apply(), 1, attr)
            self.assert_nothing_changed(attr)
            self.assertFalse(any(c[0] == "gh" for c in self.r.log), attr)

    def test_dirty_check_is_scoped_to_terraform_dir(self):
        self.assertEqual(self.apply(), 0, self.out)
        st = next(c for c in self.r.log if c[0] == "git" and c[3] == "status")
        self.assertEqual(st[-2:], ["--", str(self.tf.resolve())])
        self.assertIn("--untracked-files=all", st)

    def test_wrong_folder_or_repo_refused(self):
        other = self.top / "terraform-dns"
        (other / ".terraform").mkdir(parents=True, exist_ok=True)
        (other / ".terraform/terraform.tfstate").write_text((self.tf / ".terraform/terraform.tfstate").read_text())
        (other / "terraform.tfvars").write_text(ADMIN)
        a = oa.Applier("p", run=self.r, out=self.out.append, now=lambda: NOW, spawn=lambda c: 1, ask=lambda q: "yes")
        self.assertEqual(oa.main(["--tfdir", str(other), "--profile", "p"], applier=a, who=lambda _: ACC, arn=lambda p: self.arns.get(p)), 3)
        self.assert_nothing_changed()
        for url in ("https://github.com/url-shortener-platform/other-repo.git",
                    "https://gitlab.com/url-shortener-platform/url-shortener-eks-platform.git",
                    "https://github.com/someone/url-shortener-eks-platform.git",                     # 포크
                    "https://x.example/github.com/url-shortener-platform/url-shortener-eks-platform",   # 앞이 고정 안 됨
                    "git@github.com:url-shortener-platform/url-shortener-eks-platform.git.evil"):
            self.r, self.out = Repo(self.top), []
            self.r.remote = url
            self.assertEqual(self.apply(), 3, url)
            self.assert_nothing_changed(url)

    # ── 스냅샷 멈춤 ────────────────────────────────────────
    def test_state_pull_failure_stops_before_plan(self):
        self.r.state_rc = 1
        self.assertEqual(self.apply(), 1)
        self.assertFalse(self.tf_ran("plan"))
        self.assertFalse(self.applied())
        self.assertEqual(self.posted(), [])
        self.clean_output()

    def test_empty_or_invalid_state_stops_unless_new_state(self):
        for state in ("", "not json", json.dumps({"serial": 1})):
            self.r, self.out = Repo(self.top), []
            self.r.state = state
            self.assertEqual(self.apply(), 1, repr(state))
            self.assertFalse(self.tf_ran("plan"), repr(state))
        self.r, self.out = Repo(self.top), []
        self.r.state = ""
        self.assertEqual(self.apply("--new-state"), 0, self.out)
        self.assertTrue(any(s.name.endswith("-empty.tfstate") for s in self.snapshots()))

    # Terraform 1.14.7 + S3 backend에서 state 객체가 없을 때 state pull이 내는 틀(12-23 실측)
    BLANK = {"version": 4, "terraform_version": "1.14.7", "serial": 0, "lineage": "", "outputs": {}, "resources": [],
             "check_results": None}

    def test_missing_state_object_is_empty_state(self):
        self.r.state = json.dumps(self.BLANK)
        self.assertEqual(self.apply(), 1)
        self.assertTrue(any("state가 비었다" in ln for ln in self.out), self.out)
        self.assertFalse(self.tf_ran("plan"))
        self.r, self.out = Repo(self.top), []
        self.r.state = json.dumps(self.BLANK)
        self.assertEqual(self.apply("--new-state"), 0, self.out)
        self.assertTrue(any(s.name.endswith("-empty.tfstate") for s in self.snapshots()))

    def test_blank_lineage_with_content_stops_even_with_new_state(self):
        for diff in ({"serial": 1}, {"resources": [{"type": "x"}]}, {"outputs": {"a": {"value": 1}}},
                     {"resources": None}, {"outputs": None}):
            self.r, self.out = Repo(self.top), []
            self.r.state = json.dumps({**self.BLANK, **diff})
            self.assertEqual(self.apply("--new-state"), 1, diff)
            self.assertFalse(self.tf_ran("plan"), diff)

    def test_state_created_after_empty_snapshot_stops(self):
        self.r.state = json.dumps(self.BLANK)
        self.r.state_after = json.dumps({**self.BLANK, "serial": 1, "lineage": "other"})
        self.assertEqual(self.apply("--new-state"), 1)
        self.assertFalse(self.applied())

    def test_snapshot_write_failure_stops(self):
        (HOME / "aws/tf-snapshots").write_text("not a folder")
        self.assertEqual(self.apply(), 3)
        self.assertFalse(self.tf_ran("plan"))
        self.assertFalse(self.applied())
        self.assertTrue(any("폴더가 아니다" in o for o in self.out), self.out)

    # ── 확인·apply·상태 ────────────────────────────────────
    def test_no_yes_changes_nothing(self):
        for ans in ("no", "y", "YES ", ""):
            self.r, self.out, self.answer = Repo(self.top), [], ans
            oa.power.SESSION.unlink(missing_ok=True)
            self.assertEqual(self.apply(), 1, ans)
            self.assertFalse(self.applied(), ans)
            self.assertEqual(self.posted(), [], ans)
            self.assertFalse(oa.power.SESSION.exists(), ans)
            self.assertEqual(list((HOME / "aws/tf-plans").iterdir()), [], ans)

    def test_eof_at_confirmation_changes_nothing(self):
        def eof(_):
            raise EOFError
        self.assertEqual(self.apply(ask=eof), 1)
        self.assertFalse(self.applied())

    def test_no_changes_records_status_without_asking(self):
        self.r.plan_rc = 0
        self.assertEqual(self.apply(), 0, self.out)
        self.assertEqual(self.prompts, [])
        self.assertFalse(self.applied())
        self.assertFalse(self.tf_ran("show"))
        self.assertEqual(len(self.posted()), 1)
        self.assertFalse(oa.power.SESSION.exists())                            # 만든 것이 없으면 세션도 시작하지 않는다

    def test_plan_failure_stops(self):
        self.r.plan_rc = 1
        self.assertEqual(self.apply(), 1)
        self.assertFalse(self.applied())
        self.assertEqual(self.posted(), [])

    def test_summary_failure_stops(self):
        self.r.show_rc = 1
        self.assertEqual(self.apply(), 1)
        self.assertFalse(self.applied())
        self.assertEqual(self.prompts, [])

    def test_apply_failure_records_no_status_and_keeps_snapshot(self):
        self.r.apply_rc = 1
        self.assertEqual(self.apply(), 1)
        self.assertEqual(self.posted(), [])
        self.assertEqual(len(self.snapshots()), 1)
        self.assertTrue(any("apply 전 state" in o for o in self.out))
        self.assertEqual(list((HOME / "aws/tf-plans").iterdir()), [])

    def test_status_failure_is_reported_with_rerun_hint(self):
        self.r.status_rc = 1
        self.assertEqual(self.apply(), 1)
        self.assertTrue(self.applied())
        self.assertTrue(any("다시 돌리면" in o for o in self.out))
        self.r, self.out = Repo(self.top), []                                 # 다시 돌리기: 변경 없음 → 상태만
        self.r.plan_rc = 0
        self.assertEqual(self.apply(), 0, self.out)
        self.assertEqual(len(self.posted()), 1)

    def test_tfvars_note(self):
        (self.tf / "terraform.tfvars").write_text(ADMIN + 'project_name = "x"\n')
        self.assertEqual(self.apply(), 0, self.out)
        self.assertTrue(any("terraform.tfvars" in o and "git 밖" in o for o in self.out))

    def test_output_never_has_state_or_account(self):
        self.r.status_rc = 1
        self.apply()
        self.clean_output()

    # ── 검토 반영(6-3c) ────────────────────────────────────
    def test_git_and_tf_config_env_refused_before_anything(self):
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                  "TF_CLI_CONFIG_FILE", "TERRAFORM_CONFIG"):
            os.environ[k] = "/tmp/x-value"
            self.r, self.out = Repo(self.top), []
            try:
                self.assertEqual(self.apply(), 3, k)
            finally:
                os.environ.pop(k)
            self.assertEqual(self.r.log, [], k)
            self.assertFalse(any("/tmp/x-value" in o for o in self.out), k)

    def test_other_tf_vars_are_named_not_valued(self):
        os.environ["TF_VAR_project_name"] = "secret-ish-value"
        try:
            self.assertEqual(self.apply(), 0, self.out)
        finally:
            os.environ.pop("TF_VAR_project_name")
        self.assertTrue(any("TF_VAR_project_name" in o for o in self.out))
        self.assertFalse(any("secret-ish-value" in o for o in self.out))

    def test_hidden_index_flags_stop(self):
        for flags in ("h terraform/main.tf", "S terraform/main.tf", "s terraform/main.tf"):
            self.r, self.out = Repo(self.top), []
            self.r.flags = "H terraform/outputs.tf\n" + flags
            self.assertEqual(self.apply(), 1, flags)
            self.assert_nothing_changed(flags)

    def test_ignored_tf_file_at_root_stops_but_ignored_tfvars_passes(self):
        self.r.ignored += "\nterraform/override.tf"
        self.assertEqual(self.apply(), 1)
        self.assert_nothing_changed()
        self.assertTrue(any("override.tf" in o for o in self.out))
        self.r, self.out = Repo(self.top), []
        self.r.ignored += "\nterraform/ai-ops-registry/x.tf\nterraform/.terraform/"         # 하위 폴더는 terraform이 읽지 않는다
        self.assertEqual(self.apply(), 0, self.out)

    def test_pr_must_be_merged_by_a_person(self):
        for name, pr in (("bot", dict(self.r.pr, merged_by={"type": "Bot"})), ("no-merger", dict(self.r.pr, merged_by=None)),
                         ("other-sha", dict(self.r.pr, merge_commit_sha=SHA2)), ("not-merged", dict(self.r.pr, merged=False))):
            self.r, self.out = Repo(self.top), []
            self.r.pr = pr
            self.assertEqual(self.apply(), 1, name)
            self.assert_nothing_changed(name)

    def test_head_moving_during_plan_stops_before_confirm(self):
        self.r.head_after_plan = SHA2
        self.assertEqual(self.apply(), 1)
        self.assertEqual(self.prompts, [])
        self.assertFalse(self.applied())
        self.assertEqual(self.posted(), [])

    def test_state_changed_after_snapshot_stops(self):
        self.r.state_after = json.dumps({"version": 4, "serial": 8, "lineage": "lin-1", "resources": []})
        self.assertEqual(self.apply(), 1)
        self.assertFalse(self.applied())
        self.assertEqual(self.posted(), [])
        self.assertTrue(any("state가 바뀌었다" in o for o in self.out))
        self.assertFalse(oa.power.SESSION.exists())

    def test_plan_file_changed_after_confirm_stops(self):
        def ask(q):
            plan = next((HOME / "aws/tf-plans").glob("*.tfplan"))
            plan.write_text("other plan")
            return "yes"
        self.assertEqual(self.apply(ask=ask), 1)
        self.assertFalse(self.applied())

    def test_plan_name_is_per_run_and_dead_runs_are_cleaned(self):
        d = HOME / "aws/tf-plans"
        d.mkdir(parents=True)
        dead = d / f"{SHA1[:12]}-999999.tfplan"
        legacy = d / f"{SHA1[:12]}.tfplan"
        live = d / f"{SHA1[:12]}-1.tfplan"                                     # PID 1(launchd·init)은 살아 있다
        for f in (dead, legacy, live):
            f.write_text("old " + SECRET)
        self.assertEqual(self.apply(), 0, self.out)
        cmd = next(c for c in self.r.log if c[0] == "terraform" and c[2] == "plan")
        self.assertTrue(cmd[-1].endswith(f"-{os.getpid()}.tfplan"), cmd)
        self.assertEqual(sorted(f.name for f in d.iterdir()), [live.name])

    def test_plan_dir_symlink_refused(self):
        real = HOME / "synced"
        real.mkdir()
        (HOME / "aws/tf-plans").symlink_to(real)
        self.assertEqual(self.apply(), 3)
        self.assertFalse(self.tf_ran("plan"))
        self.assertEqual(list(real.iterdir()), [])

    def test_snapshots_keep_latest_ten(self):
        d = HOME / "aws/tf-snapshots"
        d.mkdir(parents=True)
        for i in range(12):
            (d / f"202612{i:02d}T000000Z-old-s{i}.tfstate").write_text("{}")
        self.assertEqual(self.apply(), 0, self.out)
        names = sorted(f.name for f in d.iterdir())
        self.assertEqual(len(names), oa.SNAP_KEEP)
        self.assertTrue(names[-1].startswith("20261220T060000Z-"))
        self.assertTrue(any("오래된 스냅샷 3개 지움" in o for o in self.out), self.out)

    def test_summary_counts_forget_import_move(self):
        self.r.changes = [{"address": "aws_s3_bucket.logs", "change": {"actions": ["forget"]}},
                          {"address": "aws_iam_role.imp", "change": {"actions": ["no-op"], "importing": {"id": "x"}}},
                          {"address": "module.n.aws_vpc.this", "previous_address": "aws_vpc.this",
                           "change": {"actions": ["no-op"]}}]
        self.assertEqual(self.apply(), 0, self.out)
        self.assertIn("plan 요약: 생성 0 · 변경 0 · 교체 0 · 삭제 0 · state에서 뺌 1 · 가져옴 1 · 옮김 1", self.out)
        self.assertTrue(any("aws_s3_bucket.logs(state에서만 뺌)" in o for o in self.out))

    def test_tty_input_refuses_pipe(self):
        old = sys.stdin
        sys.stdin = io.StringIO("yes\n")
        try:
            with self.assertRaises(oa.Stop):
                oa.tty_input("q")
        finally:
            sys.stdin = old

    def test_default_applier_refuses_piped_yes(self):
        a = oa.Applier("p", run=self.r, out=self.out.append, now=lambda: NOW, spawn=lambda c: 1)
        old = sys.stdin
        sys.stdin = io.StringIO("yes\n")
        try:
            code = oa.main(["--tfdir", str(self.tf), "--profile", "p"], applier=a, who=lambda _: ACC, arn=lambda p: self.arns.get(p))
        finally:
            sys.stdin = old
        self.assertEqual(code, 1)
        self.assertFalse(self.applied())
        self.assertTrue(any("TTY" in o for o in self.out))


FAKE = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
name = os.path.basename(sys.argv[0])
open(os.environ["FAKE_LOG"], "a").write(name + " " + " ".join(a) + "\n")
sha = os.environ["FAKE_SHA"]
if name == "aws":
    print("arn:aws:iam::" + os.environ["FAKE_ACC"] + ":user/ops" if "Arn" in a else os.environ["FAKE_ACC"]); sys.exit(0)
if name == "caffeinate":
    sys.exit(0)
if name == "gh":
    if a[:3] == ["api", "-X", "POST"]:
        print("{}"); sys.exit(0)
    if a[1].endswith("/commits/main"):
        print(json.dumps({"sha": sha})); sys.exit(0)
    if "/pulls/" in a[1]:
        print(json.dumps({"number": 7, "merged": True, "merge_commit_sha": sha, "merged_by": {"type": "User"}})); sys.exit(0)
    if a[1].endswith("/pulls"):
        print(json.dumps([{"number": 7, "merged_at": "x", "merge_commit_sha": sha, "base": {"ref": "main"}}])); sys.exit(0)
if name == "terraform":
    b = a[1:]
    if b == ["state", "pull"]:
        print(json.dumps({"version": 4, "serial": 3, "lineage": "l", "resources": [{"password": os.environ["FAKE_SECRET"]}]}))
        sys.exit(0)
    if b[0] == "plan":
        open(b[-1].split("=", 1)[1], "w").write("plan"); sys.exit(2)
    if b[:2] == ["show", "-json"]:
        print(json.dumps({"resource_changes": [{"address": "aws_vpc.this", "change": {"actions": ["create"]}}]})); sys.exit(0)
    if b[0] == "apply":
        sys.exit(0)
sys.exit(1)
'''


class OpsApplyPathTest(unittest.TestCase):
    """PATH에 가짜 terraform·gh·aws·caffeinate를 두고, 실제 git 저장소에서 ops-apply.sh를 실제 프로세스로 돌린다."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        d = self.d = Path(self._d.name)
        fb = d / "bin"
        fb.mkdir()
        for n in ("aws", "gh", "terraform", "caffeinate"):
            (fb / n).write_text(FAKE)
            (fb / n).chmod(0o755)
        self.agent = d / "home/.local/share/ops-agent"
        (self.agent / "aws").mkdir(parents=True)
        (self.agent / "aws/keep.json").write_text(json.dumps({"account": ACC, "keep": {}}))
        top = d / "url-shortener-eks-platform"
        self.tf = top / "terraform"
        (self.tf / ".terraform").mkdir(parents=True)
        (self.tf / ".terraform/terraform.tfstate").write_text(json.dumps({"backend": {"config": {"key": "x/practice/s", "allowed_account_ids": [ACC]}}}))
        (self.tf / "main.tf").write_text("# core\n")
        (top / ".gitignore").write_text(".terraform/\nterraform.tfvars\n")
        (self.tf / "terraform.tfvars").write_text(ADMIN)
        git = ["git", "-C", str(top), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        genv = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["init", "-q"], ["checkout", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "c"],
                     ["remote", "add", "origin", "https://github.com/url-shortener-platform/url-shortener-eks-platform.git"]):
            subprocess.run(git + args, check=True, capture_output=True, env=genv)
        self.sha = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=genv).stdout.strip()
        self.env = {k: v for k, v in genv.items() if k not in oa.guard.ENV_KEYS and not k.startswith("TF_")
                    and k not in ("OPS_AGENT_HOME", "OPS_AWS_KEEP", "TERRAFORM_CONFIG")}
        self.env.update(PATH=f"{fb}:{self.env['PATH']}", HOME=str(d / "home"), AWS_PROFILE="p", TF_VAR_environment="practice",
                        FAKE_LOG=str(d / "log"), FAKE_ACC=ACC, FAKE_SHA=self.sha, FAKE_SECRET=SECRET)
        self.cmd = [str(ROOT / "bin/ops-apply.sh"), "--tfdir", str(self.tf)]

    def tearDown(self):
        self._d.cleanup()

    def log(self):
        return (self.d / "log").read_text().splitlines()

    def test_shell_wrapper_happy_path_on_a_terminal(self):
        master, slave = pty.openpty()                                          # yes는 사람 터미널(TTY)로만 받는다
        try:
            proc = subprocess.Popen(self.cmd, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    env=self.env)
            os.close(slave)
            os.write(master, b"yes\n")
            out, err = proc.communicate(timeout=120)
        finally:
            os.close(master)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertIn("판정: apply 끝", out)
        self.assertNotIn(SECRET, out + err)
        self.assertNotIn(ACC, out + err)
        log = self.log()
        names = [x.split()[0] for x in log]
        self.assertLess(log.index(f"terraform -chdir={self.tf} state pull"), names.index("caffeinate"))
        self.assertIn(f"gh api -X POST repos/url-shortener-platform/url-shortener-eks-platform/statuses/{self.sha} "
                      f"-f state=success -f context=ops-apply/core", " ".join(log))
        self.assertTrue(any(x.startswith(f"terraform -chdir={self.tf} apply -input=false ") for x in log))
        self.assertFalse(any("-auto-approve" in x for x in log))
        snaps = list((self.agent / "aws/tf-snapshots").iterdir())
        self.assertEqual(len(snaps), 1)
        self.assertIn(SECRET, snaps[0].read_text())                            # 스냅샷은 원본 그대로(로컬 600)
        self.assertEqual(list((self.agent / "aws/tf-plans").iterdir()), [])

    def test_piped_yes_is_refused(self):
        r = subprocess.run(self.cmd, input="yes\n", capture_output=True, text=True, env=self.env, timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("TTY", r.stdout)
        log = self.log()
        self.assertFalse(any(x.startswith(f"terraform -chdir={self.tf} apply") for x in log))
        self.assertFalse(any("POST" in x for x in log))
        self.assertEqual(list((self.agent / "aws/tf-plans").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
