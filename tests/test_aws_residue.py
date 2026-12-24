"""AWS 잔존 점검(bin/aws-residue.py). aws CLI 대신 가짜 runner로 판정만 시험한다."""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aws_residue", ROOT / "bin" / "aws-residue.py")
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)

ACCOUNT = "111122223333"


def fake(resp, account=ACCOUNT, deny=()):
    """resp: {(region 또는 None, 'svc cmd'): dict}. 없는 조회는 빈 결과. deny에 든 'svc cmd'는 AccessDenied."""
    calls = []

    def runner(profile, region, args):
        key = " ".join(args[:2])
        calls.append((region, key))
        if key == "sts get-caller-identity":
            return {"Account": account}, None
        if key in deny:
            return None, "AccessDenied"
        return resp.get((region, key), resp.get((None, key), {})), None

    runner.calls = calls
    return runner


class AwsResidueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.keep = Path(self.tmp.name) / "keep.json"
        self.keep.write_text(json.dumps({"account": ACCOUNT, "keep": {
            "s3": ["urlshortener-tfstate-*"], "rds_snap": ["urlshortener-migrated-final-20261102"],
            "iam_user": ["urlshortener-operator"]}}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, runner, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ar.main(["--keep", str(self.keep), "--regions", "ap-northeast-2", *extra], runner=runner)
        return code, buf.getvalue()

    def test_clean_when_only_kept(self):
        r = fake({(None, "s3api list-buckets"): {"Buckets": [{"Name": "urlshortener-tfstate-x"}]},
                  (None, "iam list-users"): {"Users": [{"UserName": "urlshortener-operator"}]},
                  (None, "rds describe-db-snapshots"): {"DBSnapshots": [
                      {"DBSnapshotIdentifier": "urlshortener-migrated-final-20261102"}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 0, out)
        self.assertIn("판정: 잔존 없음", out)

    def test_untagged_leftovers_reported(self):
        # 태그 없이 컨트롤러·Karpenter가 만든 것도 종류별 전체 조회로 잡혀야 한다.
        r = fake({(None, "ec2 describe-instances"): {"Reservations": [{"Instances": [{"InstanceId": "i-karpenter"}]}]},
                  (None, "elbv2 describe-load-balancers"): {"LoadBalancers": [{"LoadBalancerName": "k8s-nlb"}]},
                  (None, "ec2 describe-volumes"): {"Volumes": [{"VolumeId": "vol-pvc"}]},
                  (None, "rds describe-db-snapshots"): {"DBSnapshots": [
                      {"DBSnapshotIdentifier": "urlshortener-migrated-final-20261102"},
                      {"DBSnapshotIdentifier": "urlshortener-postgres-final-snapshot-new"}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 1, out)
        for name in ("i-karpenter", "k8s-nlb", "vol-pvc", "urlshortener-postgres-final-snapshot-new"):
            self.assertIn(name, out)
        self.assertNotIn("migrated-final", out)
        self.assertIn("잔존 있음 4개", out)

    def test_account_mismatch_stops_before_scan(self):
        r = fake({}, account="999999999999")
        code, out = self.run_main(r)
        self.assertEqual(code, 3)
        self.assertIn("계정 불일치", out)
        self.assertNotIn("999999999999", out)  # 계정 ID 값을 출력하지 않는다
        self.assertEqual([c for c in r.calls if c[1] != "sts get-caller-identity"], [])

    def test_denied_kind_makes_result_incomplete(self):
        r = fake({}, deny=("rds describe-db-snapshots",))
        code, out = self.run_main(r)
        self.assertEqual(code, 2, out)
        self.assertIn("조회 못 함  rds_snap", out)
        self.assertIn("불완전", out)

    def test_eip_prints_allocation_id_not_ip(self):
        r = fake({(None, "ec2 describe-addresses"): {"Addresses": [{"AllocationId": "eipalloc-1", "PublicIp": "203.0.113.9"}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 1)
        self.assertIn("eipalloc-1", out)
        self.assertNotIn("203.0.113.9", out)

    def test_account_id_masked_in_names_and_errors(self):
        acct = "4444" + "5555" + "6666"
        r = fake({(None, "s3api list-buckets"): {"Buckets": [{"Name": f"urlshortener-practice-{acct}-ap-northeast-2"}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 1)
        self.assertNotIn(acct, out)
        self.assertIn("urlshortener-practice-<account-id>-ap-northeast-2", out)

    def test_bad_response_shape_is_incomplete_not_residue(self):
        r = fake({(None, "ec2 describe-instances"): {"Reservations": [{"NoInstances": 1}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 2, out)
        self.assertIn("응답 모양 다름", out)

    def test_regions_scanned_separately_and_global_once(self):
        r = fake({("us-east-1", "ec2 describe-volumes"): {"Volumes": [{"VolumeId": "vol-east"}]}})
        code, out = self.run_main(r, "--regions", "ap-northeast-2,us-east-1")
        self.assertEqual(code, 1)
        self.assertIn("us-east-1", out)
        self.assertEqual(out.count("vol-east"), 1)
        self.assertEqual(sum(1 for c in r.calls if c[1] == "s3api list-buckets"), 1)

    def test_default_sg_ignored_other_sg_reported(self):
        r = fake({(None, "ec2 describe-security-groups"): {"SecurityGroups": [
            {"GroupId": "sg-def", "GroupName": "default"}, {"GroupId": "sg-k8s", "GroupName": "k8s-elb"}]}})
        code, out = self.run_main(r)
        self.assertIn("sg-k8s", out)
        self.assertNotIn("sg-def", out)

    def test_access_leftovers_reported_by_name_only(self):
        # 접근 부여가 terraform 밖에 남기는 것. SSM 값(요청자 IP)과 큐 URL의 계정 ID는 나오지 않는다.
        r = fake({(None, "ssm describe-parameters"): {"Parameters": [{"Name": "/ops/access/ip/a", "Description": "203.0.113.9"}]},
                  (None, "lambda list-functions"): {"Functions": [{"FunctionName": "urlshortener-access-grant"}]},
                  (None, "sqs list-queues"): {"QueueUrls": [
                      f"https://sqs.ap-northeast-2.amazonaws.com/{ACCOUNT}/urlshortener-access-revoke-dlq"]},
                  (None, "scheduler list-schedules"): {"Schedules": [{"Name": "ops-access-op-1a2b3c4d", "GroupName": "ops-access"}]},
                  (None, "scheduler list-schedule-groups"): {"ScheduleGroups": [{"Name": "default"}, {"Name": "ops-access"}]},
                  (None, "cloudwatch describe-alarms"): {
                      "MetricAlarms": [{"AlarmName": "urlshortener-access-revoke-failed"}],
                      "CompositeAlarms": [{"AlarmName": "composite-1"}]}})
        code, out = self.run_main(r)
        self.assertEqual(code, 1, out)
        for kind, name in (("ssm", "/ops/access/ip/a"), ("lambda", "urlshortener-access-grant"),
                           ("sqs", "urlshortener-access-revoke-dlq"), ("schedule", "ops-access/ops-access-op-1a2b3c4d"),
                           ("schedule_group", "ops-access"), ("alarm", "urlshortener-access-revoke-failed, composite-1")):
            self.assertRegex(out, rf"(?m)^잔존  ap-northeast-2 +{kind} +{name}$")
        self.assertIn("잔존 있음 7개", out)
        self.assertNotIn("203.0.113.9", out)
        self.assertNotIn("sqs.ap-northeast-2", out)
        self.assertNotIn(ACCOUNT, out)

    def test_ssm_values_never_requested(self):
        for args, _ in list(ar.REGIONAL.values()) + list(ar.GLOBAL.values()):
            self.assertFalse(args[1].startswith("get-parameter"), args)

    def test_default_schedule_group_is_not_residue(self):
        code, out = self.run_main(fake({(None, "scheduler list-schedule-groups"): {"ScheduleGroups": [{"Name": "default"}]}}))
        self.assertEqual(code, 0, out)

    def test_missing_list_permissions_make_result_incomplete(self):
        # ViewOnlyAccess만 있는 읽기 신원: 없는 것처럼 통과하지 않는다.
        code, out = self.run_main(fake({}, deny=("ssm describe-parameters", "scheduler list-schedules",
                                                 "scheduler list-schedule-groups", "cloudwatch describe-alarms")))
        self.assertEqual(code, 2, out)
        for kind in ("ssm", "schedule", "schedule_group", "alarm"):
            self.assertRegex(out, rf"(?m)^조회 못 함  {kind} +AccessDenied")

    def test_error_reason_found_in_multiline_stderr(self):
        def run(stderr):
            with mock.patch.object(ar.subprocess, "run", return_value=SimpleNamespace(returncode=254, stdout="", stderr=stderr)):
                return ar.run_aws("p", "ap-northeast-2", ["cloudwatch", "describe-alarms"])

        head = "\naws: [ERROR]: An error occurred ({}) when calling the DescribeAlarms operation: 이유\n\nAdditional error details:\nType: Sender\n"
        self.assertEqual(run(head.format("AccessDenied")), (None, "AccessDenied"))
        self.assertIn("(Throttling)", run(head.format("Throttling"))[1])

    def test_rate_limited_query_is_retried_once(self):
        base = fake({(None, "ec2 describe-volumes"): {"Volumes": [{"VolumeId": "vol-1"}]}}, deny=("ssm describe-parameters",))
        limit = "aws: [ERROR]: An error occurred (429) when calling the CreateOAuth2Token operation: Rate exceeded."
        seen = {}

        def runner(profile, region, args):
            key = " ".join(args[:2])
            seen[key] = seen.get(key, 0) + 1
            if (key == "ec2 describe-volumes" and seen[key] == 1) or key == "ec2 describe-vpcs":
                return None, limit
            return base(profile, region, args)

        code, out = self.run_main(runner)
        self.assertEqual(code, 1, out)
        self.assertIn("vol-1", out)                                   # 다시 조회해서 찾았다
        self.assertRegex(out, r"(?m)^조회 못 함  vpc .*Rate exceeded")   # 또 막히면 그대로 알린다
        self.assertEqual((seen["ec2 describe-volumes"], seen["ec2 describe-vpcs"], seen["ssm describe-parameters"]), (2, 2, 1))

    def test_missing_keep_file(self):
        code, out = self.run_main(fake({}), "--keep", str(Path(self.tmp.name) / "none.json"))
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
