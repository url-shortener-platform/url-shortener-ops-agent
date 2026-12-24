#!/usr/bin/env python3
"""AWS 잔존 점검(6단계 결정 2·14, 12-17). 읽기 전용 조회만 한다.

계정·리전 전체를 리소스 종류별로 훑어 "남겨 둘 것" 목록에 없는 것을 잔존으로 보고한다.
태그로 거르지 않는다: Karpenter가 띄운 EC2, 컨트롤러가 만든 NLB·SG, PVC가 만든 EBS, ENI, 로그 그룹,
RDS 최종 스냅샷처럼 terraform state 밖에서 생기는 것까지 잡기 위해서다(6단계 계획 검토).

  python3 bin/aws-residue.py [--profile urlshortener-readonly] [--keep 파일] [--regions ap-northeast-2,us-east-1]

- 남겨 둘 것 목록과 계정 ID는 공개 저장소에 두지 않는다. 기본 위치 ~/.local/share/ops-agent/aws/keep.json:
  {"account": "<12자리>", "keep": {"<종류>": ["이름 또는 접두어*", ...]}}
- 조회한 계정이 목록의 계정과 다르면 아무것도 보고하지 않고 멈춘다(엉뚱한 계정 대조 방지).
- 공인 IP 값은 출력하지 않는다(EIP는 할당 ID만).
- 종료 코드: 0 잔존 없음, 1 잔존 있음, 2 조회 못 한 종류 있음(잔존 판단 불완전), 3 계정 불일치·설정 오류·예상 못 한 오류.
- 계정 ID(12자리)는 이름·오류 어디에 있든 <account-id>로 가려 출력한다. Route 53 존 이름은 끝에 점이 붙는다(bidservice.store.).
- SSM은 이름만 본다(describe-parameters). 값은 부르지 않는다: /ops/access/ip/*에는 요청자 IP가 들어 있다.
- ViewOnlyAccess만으로는 SSM·예약·알람을 볼 수 없다(12-24 확인). 읽기 신원에 목록 권한 4개를 더해야 한다:
  ssm:DescribeParameters, scheduler:ListSchedules, scheduler:ListScheduleGroups, cloudwatch:DescribeAlarms.
  없으면 "조회 못 함"과 종료 코드 2로 끝난다(없는 것처럼 넘어가지 않는다).
- KMS 고객 관리 키·Secrets Manager도 목록 권한이 없어 보지 않는다(비용 내역으로 따로 본다). EventBridge 규칙도 보지 않는다.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_KEEP = Path.home() / ".local/share/ops-agent/aws/keep.json"
WORKERS = 12          # 동시에 띄우는 aws CLI 수(리전 17개 × 종류 25개)


def run_aws(profile, region, args):
    """aws CLI 한 번. 성공하면 (dict, None), 실패하면 (None, 짧은 오류)."""
    cmd = ["aws", "--profile", profile, "--output", "json"] + (["--region", region] if region else []) + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError as e:          # aws CLI 없음
        return None, type(e).__name__
    if r.returncode != 0:
        lines = r.stderr.strip().splitlines() or ["?"]
        for code in ("AccessDenied", "UnauthorizedOperation", "ExpiredToken", "expired", "OptInRequired"):
            if code in r.stderr:      # 마지막 줄만 보면 안 된다: 알람 조회는 이유 뒤에 "Type: Sender"가 붙는다
                return None, code
        return None, mask(next((x for x in lines if "error occurred" in x), lines[-1])[:120])
    try:
        return json.loads(r.stdout or "{}"), None
    except ValueError:
        return None, "JSON 아님"


ACCOUNT_RX = re.compile(r"(?<!\d)\d{12}(?!\d)")
RATE_RX = re.compile(r"\(429\)|Rate exceeded|Throttl|TooManyRequests")


def mask(text):
    """계정 ID(12자리)를 가린다. 버킷 이름·ARN·오류 문장에 들어 있을 수 있다."""
    return ACCOUNT_RX.sub("<account-id>", text)


# 종류: (aws 인자, 결과에서 이름 목록 뽑기). 이름은 남겨 둘 것 목록과 대조하는 키다.
REGIONAL = {
    "eks": (["eks", "list-clusters"], lambda d: d.get("clusters", [])),
    "ec2": (["ec2", "describe-instances", "--filters",
             "Name=instance-state-name,Values=pending,running,shutting-down,stopping,stopped"],
            lambda d: [i["InstanceId"] for r in d.get("Reservations", []) for i in r["Instances"]]),
    "ebs": (["ec2", "describe-volumes"], lambda d: [v["VolumeId"] for v in d.get("Volumes", [])]),
    "ebs_snap": (["ec2", "describe-snapshots", "--owner-ids", "self"], lambda d: [s["SnapshotId"] for s in d.get("Snapshots", [])]),
    "elbv2": (["elbv2", "describe-load-balancers"], lambda d: [l["LoadBalancerName"] for l in d.get("LoadBalancers", [])]),
    "elb": (["elb", "describe-load-balancers"], lambda d: [l["LoadBalancerName"] for l in d.get("LoadBalancerDescriptions", [])]),
    "nat": (["ec2", "describe-nat-gateways", "--filter", "Name=state,Values=pending,available,deleting"],
            lambda d: [n["NatGatewayId"] for n in d.get("NatGateways", [])]),
    "eip": (["ec2", "describe-addresses"], lambda d: [a.get("AllocationId", "eip") for a in d.get("Addresses", [])]),
    "eni": (["ec2", "describe-network-interfaces"], lambda d: [n["NetworkInterfaceId"] for n in d.get("NetworkInterfaces", [])]),
    # 기본 VPC 안에 컨트롤러가 만든 SG도 잡는다. VPC마다 있는 이름 default SG는 뺀다.
    "sg": (["ec2", "describe-security-groups"], lambda d: [g["GroupId"] for g in d.get("SecurityGroups", [])
                                                       if g.get("GroupName") != "default"]),
    "vpc": (["ec2", "describe-vpcs", "--filters", "Name=is-default,Values=false"], lambda d: [v["VpcId"] for v in d.get("Vpcs", [])]),
    "rds": (["rds", "describe-db-instances"], lambda d: [i["DBInstanceIdentifier"] for i in d.get("DBInstances", [])]),
    "rds_cluster": (["rds", "describe-db-clusters"], lambda d: [c["DBClusterIdentifier"] for c in d.get("DBClusters", [])]),
    "rds_snap": (["rds", "describe-db-snapshots", "--snapshot-type", "manual"],
                 lambda d: [s["DBSnapshotIdentifier"] for s in d.get("DBSnapshots", [])]),
    "rds_cluster_snap": (["rds", "describe-db-cluster-snapshots", "--snapshot-type", "manual"],
                         lambda d: [s["DBClusterSnapshotIdentifier"] for s in d.get("DBClusterSnapshots", [])]),
    "rds_auto_backup": (["rds", "describe-db-instance-automated-backups"],   # 인스턴스를 지운 뒤 보존된 자동 백업
                        lambda d: [b["DBInstanceIdentifier"] for b in d.get("DBInstanceAutomatedBackups", [])
                                   if b.get("Status") == "retained"]),
    "ecr": (["ecr", "describe-repositories"], lambda d: [r["repositoryName"] for r in d.get("repositories", [])]),
    "logs": (["logs", "describe-log-groups"], lambda d: [g["logGroupName"] for g in d.get("logGroups", [])]),
    "elasticache": (["elasticache", "describe-cache-clusters"], lambda d: [c["CacheClusterId"] for c in d.get("CacheClusters", [])]),
    # 접근 부여(6단계-2)가 쓰는 종류. 요청 때 생기는 SSM 값(/ops/access/ip·used·key)은 terraform state 밖이라 destroy 뒤에도 남는다.
    "ssm": (["ssm", "describe-parameters"], lambda d: [p["Name"] for p in d.get("Parameters", [])]),
    "lambda": (["lambda", "list-functions"], lambda d: [f["FunctionName"] for f in d.get("Functions", [])]),
    "sqs": (["sqs", "list-queues"], lambda d: [u.rsplit("/", 1)[-1] for u in d.get("QueueUrls", [])]),   # URL에는 계정 ID가 있다
    "schedule": (["scheduler", "list-schedules"], lambda d: [f"{s['GroupName']}/{s['Name']}" for s in d.get("Schedules", [])]),
    # 이름 default 그룹은 리전마다 늘 있고 지울 수 없다.
    "schedule_group": (["scheduler", "list-schedule-groups"], lambda d: [g["Name"] for g in d.get("ScheduleGroups", [])
                                                                        if g["Name"] != "default"]),
    # 종류를 적지 않으면 복합 알람이 빠진다.
    "alarm": (["cloudwatch", "describe-alarms", "--alarm-types", "MetricAlarm", "CompositeAlarm"],
              lambda d: [a["AlarmName"] for a in d.get("MetricAlarms", []) + d.get("CompositeAlarms", [])]),
}
GLOBAL = {
    "oidc": (["iam", "list-open-id-connect-providers"],
             lambda d: [p["Arn"].split("oidc-provider/", 1)[-1] for p in d.get("OpenIDConnectProviderList", [])]),
    "iam_role": (["iam", "list-roles"], lambda d: [r["RoleName"] for r in d.get("Roles", [])
                                                if not r["Path"].startswith(("/aws-service-role/", "/aws-reserved/"))]),
    "iam_policy": (["iam", "list-policies", "--scope", "Local"], lambda d: [x["PolicyName"] for x in d.get("Policies", [])]),
    "instance_profile": (["iam", "list-instance-profiles"],
                         lambda d: [x["InstanceProfileName"] for x in d.get("InstanceProfiles", [])]),
    "iam_user": (["iam", "list-users"], lambda d: [u["UserName"] for u in d.get("Users", [])]),
    "route53_zone": (["route53", "list-hosted-zones"], lambda d: [z["Name"] for z in d.get("HostedZones", [])]),
    "s3": (["s3api", "list-buckets"], lambda d: [b["Name"] for b in d.get("Buckets", [])]),
    "cloudfront": (["cloudfront", "list-distributions"], lambda d: [x["Id"] for x in (d.get("DistributionList") or {}).get("Items", [])]),
}


def kept(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _pick(pick, d):
    try:
        return pick(d), None
    except (KeyError, TypeError, AttributeError) as e:
        return None, f"응답 모양 다름({type(e).__name__})"


def scan(profile, regions, runner=run_aws):
    """{(범위, 종류): 이름 목록 또는 None}, {(범위, 종류): 오류}. 범위는 리전 이름 또는 'global'."""
    found, errors = {}, {}
    jobs = [(r, r, kind, spec) for r in regions for kind, spec in REGIONAL.items()]
    jobs += [("global", "us-east-1", kind, spec) for kind, spec in GLOBAL.items()]

    def one(job):
        scope, region, kind, (args, pick) = job
        d, err = runner(profile, region, args)
        return (scope, kind), ((None, err) if err is not None else _pick(pick, d))

    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(one, jobs))
    # 로그인 토큰이 끝날 때쯤이면 여러 조회가 한꺼번에 새로 받다가 429로 막힌다(12-24 실측). 그런 것만 하나씩 다시 조회한다.
    results = [one(job) if RATE_RX.search(res[1] or "") else (key, res) for job, (key, res) in zip(jobs, results)]
    for key, (names, err) in results:
        if err is None:
            found[key] = names
        else:
            errors[key] = err
    return found, errors


def judge(found, keep):
    """남겨 둘 것 목록에 없는 이름만 남긴 {(범위, 종류): [이름]}."""
    residue = {}
    for (scope, kind), names in found.items():
        pats = keep.get(kind, [])
        extra = [n for n in names if not kept(n, pats)]
        if extra:
            residue[(scope, kind)] = extra
    return residue


def main(argv=None, runner=run_aws):
    ap = argparse.ArgumentParser(description="AWS 잔존 점검(읽기 전용)")
    ap.add_argument("--profile", default=os.environ.get("OPS_AWS_READ_PROFILE", "urlshortener-readonly"))
    ap.add_argument("--keep", default=str(DEFAULT_KEEP))
    ap.add_argument("--regions", default="", help="쉼표로 구분. 비우면 계정에서 켜진 리전 전체")
    a = ap.parse_args(argv)

    try:
        conf = json.loads(Path(a.keep).read_text())
        want_account, keep = str(conf["account"]), conf.get("keep", {})
    except (OSError, ValueError, KeyError) as e:
        print(f"남겨 둘 것 목록을 읽지 못함({a.keep}): {e}")
        return 3
    ident, err = runner(a.profile, None, ["sts", "get-caller-identity"])
    if err:
        print(f"신원 확인 실패({err}). 읽기 신원으로 로그인: aws login --profile {a.profile}")
        return 3
    if str(ident.get("Account")) != want_account:
        print("계정 불일치: 조회한 계정이 남겨 둘 것 목록의 계정과 다르다. 아무것도 판정하지 않고 멈춘다.")
        return 3

    if a.regions:
        regions = [r for r in a.regions.split(",") if r]
    else:
        d, err = runner(a.profile, "us-east-1", ["ec2", "describe-regions"])
        if err:
            print(f"리전 목록 조회 실패({err})")
            return 3
        regions = sorted(r["RegionName"] for r in d.get("Regions", []))

    found, errors = scan(a.profile, regions, runner)
    residue = judge(found, keep)
    print(f"조회: 리전 {len(regions)}개 + 전역, 종류 {len(REGIONAL)}+{len(GLOBAL)}개")
    for (scope, kind), names in sorted(residue.items()):
        more = f" …외 {len(names) - 10}" if len(names) > 10 else ""
        print(mask(f"잔존  {scope:16} {kind:12} {', '.join(names[:10])}{more}"))
    by_err = {}
    for (scope, kind), err in errors.items():
        by_err.setdefault((kind, err), []).append(scope)
    for (kind, err), scopes in sorted(by_err.items()):
        print(mask(f"조회 못 함  {kind:12} {err} ({len(scopes)}곳)"))
    if residue:
        print(f"판정: 잔존 있음 {sum(len(v) for v in residue.values())}개")
        return 1
    if errors:
        print("판정: 잔존 없음(단, 조회 못 한 종류가 있어 불완전)")
        return 2
    print("판정: 잔존 없음")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # 예상 못 한 오류가 '잔존 있음'(1)과 섞이지 않게
        print(f"예상 못 한 오류({type(e).__name__}). 판정 못 함")
        sys.exit(3)
