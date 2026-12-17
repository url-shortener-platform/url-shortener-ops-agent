"""AWS 잔존 점검(bin/aws-residue.py). aws CLI 대신 가짜 runner로 판정만 시험한다."""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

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

    def test_missing_keep_file(self):
        code, out = self.run_main(fake({}), "--keep", str(Path(self.tmp.name) / "none.json"))
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
