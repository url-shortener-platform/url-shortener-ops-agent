#!/usr/bin/env python3
"""AWS 실습 가드(6단계 결정 1·2, 12-17). 사용자 터미널에서 terraform을 돌리기 전에 부른다. 읽기 조회만 한다.

  python3 bin/aws-guard.py account [--profile P]        # 로그인한 계정이 남겨 둘 것 목록의 계정과 같은가
  python3 bin/aws-guard.py tf <terraform 폴더> [--profile P]   # 위 + backend가 실습 계정의 practice state인가 + environment=practice인가
  python3 bin/aws-guard.py cluster [terraform 폴더] [--profile P]   # 클러스터 작업 신원(IAM 사용자)인가. 폴더를 주면 관리자 값과 대조

신원은 둘로 나눈다(6단계-3h). 인프라(terraform·DNS·ECR 조회)는 root 로그인, 클러스터(kubectl·Hermes 자격)는 IAM 사용자다.
AWS는 root의 AssumeRole을 막고, root는 EKS 접근 항목에 넣지 않는다. terraform은 aws login 프로필을 직접 못 읽으므로
credential_process로 urlshortener-new를 부르는 urlshortener-terraform을 쓴다(로그인은 urlshortener-new로 한다).

막는 까닭:
- 계정: 옛 계정과 새 계정 로그인이 섞일 수 있다(12-16 root·IAM 혼동). 엉뚱한 계정에 만들거나 지우지 않게.
- backend: 플랫폼 terraform 폴더는 init한 backend를 기억한다. practice가 아니면 운영 state에 apply·destroy하게 된다.
  허용 계정(allowed_account_ids)도 실습 계정 하나여야 한다. backend.practice.hcl은 옛 계정용이다(12-23 확인).
- environment: 기본값이 production이라 RDS 삭제 보호·최종 스냅샷이 켜진다(11월 철거마다 스냅샷 1개, 12-16 10개 정리).
  TF_VAR_environment=practice 로 넘겨야 통과한다.
계정 ID 값은 출력하지 않는다(끝 4자리만). 종료 코드: 0 통과, 1 막음, 3 설정 오류(목록 없음·로그인 만료).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

KEEP = Path(os.environ.get("OPS_AWS_KEEP") or Path.home() / ".local/share/ops-agent/aws/keep.json")
DEFAULT_PROFILE = os.environ.get("AWS_PROFILE") or "urlshortener-terraform"
K8S_PROFILE = os.environ.get("OPS_K8S_PROFILE") or "urlshortener-operator"
LOGIN = {"urlshortener-terraform": "urlshortener-new"}      # credential_process 프로필 → 실제로 로그인하는 프로필
BACKEND = "backend.new-account.practice.hcl"
PROJECT = "urlshortener"        # 플랫폼 variables.tf project_name 기본값
PRINCIPAL = re.compile(r"arn:aws:(?:iam|sts)::(\d{12}):(user|role|assumed-role)/(.+)")


def login_hint(profile):
    return f"aws login --profile {LOGIN.get(profile, profile)}"


def caller_account(profile):
    try:
        r = subprocess.run(["aws", "sts", "get-caller-identity", "--profile", profile, "--query", "Account", "--output", "text"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def caller_arn(profile):
    try:
        r = subprocess.run(["aws", "sts", "get-caller-identity", "--profile", profile, "--query", "Arn", "--output", "text"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def principal(arn):
    """(계정, user|role, 이름). root나 모르는 꼴이면 None. 역할 세션(assumed-role)은 그 역할로 본다."""
    m = PRINCIPAL.fullmatch(arn or "")
    if not m:
        return None
    parts = m.group(3).split("/")
    return m.group(1), "user" if m.group(2) == "user" else "role", parts[0] if m.group(2) == "assumed-role" else parts[-1]


def check_account(profile, who=caller_account):
    """(코드, 문장 목록)."""
    try:
        want = str(json.loads(KEEP.read_text())["account"])
    except (OSError, ValueError, KeyError):
        return 3, [f"막음: 남겨 둘 것 목록({KEEP})이 없거나 account가 없다"]
    got = who(profile)
    if not got:
        return 3, [f"막음: {profile} 로그인 확인 실패. {login_hint(profile)}"]
    if got != want:
        return 1, [f"막음: {profile}는 다른 계정(…{got[-4:]})이다. 실습 계정은 …{want[-4:]}. 로그아웃 뒤 맞는 계정으로 로그인"]
    return 0, [f"통과: 계정 …{got[-4:]}"]


def backend_config(tfdir):
    p = Path(tfdir) / ".terraform" / "terraform.tfstate"
    try:
        return (json.loads(p.read_text()).get("backend") or {}).get("config") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def tfvars_files(tfdir):
    """terraform이 저절로 읽는 순서대로(뒤가 이긴다)."""
    d = Path(tfdir)
    return [d / "terraform.tfvars", d / "terraform.tfvars.json",
            *sorted([*d.glob("*.auto.tfvars"), *d.glob("*.auto.tfvars.json")])]


def tfvar(tfdir, name):
    """tfvars 파일의 한 줄 값(문자열·참거짓). 없으면 환경 변수 TF_VAR_, 그것도 없으면 빈 문자열."""
    got = os.environ.get(f"TF_VAR_{name}", "")
    for f in tfvars_files(tfdir):
        try:
            m = re.findall(rf'^\s*"?{name}"?\s*[=:]\s*"?([^"\s,#]+)', f.read_text(), re.M)
        except OSError:
            continue
        got = m[-1] if m else got
    return got


def check_cluster(profile, tfdir="", who=caller_arn):
    """클러스터 작업 신원: 실습 계정의 IAM 사용자·역할이어야 한다(root 불가). ARN은 출력하지 않는다."""
    try:
        want = str(json.loads(KEEP.read_text())["account"])
    except (OSError, ValueError, KeyError):
        return 3, [f"막음: 남겨 둘 것 목록({KEEP})이 없거나 account가 없다"]
    arn = who(profile)
    if not arn:
        return 3, [f"막음: 클러스터 신원 {profile} 로그인 확인 실패. {login_hint(profile)}(브라우저의 root는 로그아웃하고 IAM 사용자로)"]
    me = principal(arn)
    if me is None:
        what = "root다. AWS는 root의 AssumeRole을 막고 EKS 접근 항목에도 root가 없다" if arn.endswith(":root") else "IAM 사용자·역할이 아니다"
        return 1, [f"막음: 클러스터 신원 {profile}가 {what}. {login_hint(profile)}(브라우저의 root는 로그아웃하고 IAM 사용자로)"]
    if me[0] != want:
        return 1, [f"막음: 클러스터 신원 {profile}는 다른 계정(…{me[0][-4:]})이다. 실습 계정은 …{want[-4:]}"]
    lines = [f"통과: 클러스터 신원 {profile}(IAM {'사용자' if me[1] == 'user' else '역할'}, 계정 …{want[-4:]})"]
    if not tfdir:
        return 0, lines
    # 플랫폼 variables.tf의 두 기본값은 옛 계정이다(12-23 확인). 입력에 없으면 plan이 거부되므로 여기서 함께 알린다.
    bad = []
    if tfvar(tfdir, "expected_account_id") != want:
        bad.append(f"막음: terraform 입력 expected_account_id가 없거나 실습 계정(…{want[-4:]})이 아니다(기본값은 옛 계정). "
                   f"terraform.tfvars에 넣는다")
    if tfvar(tfdir, "enable_project_operator").lower() == "true":
        name = f"{tfvar(tfdir, 'project_name') or PROJECT}-operator"         # 플랫폼 project_operator.tf의 이름
        if me[1:] != ("user", name):
            return 1, lines + bad + [f"막음: enable_project_operator=true면 클러스터 관리자는 {name}인데 {profile}는 다른 신원이다"]
        return (1 if bad else 0), lines + bad + [f"통과: 클러스터 관리자({name}) = 이 신원",
                           "알림: enable_project_operator=true는 그 사용자를 새로 만든다. 이미 계정에 있고 state에 없으면 apply가 실패한다"]
    admin = principal(tfvar(tfdir, "eks_admin_principal_arn"))
    if admin is None:
        return 1, lines + bad + [f"막음: terraform 입력 eks_admin_principal_arn이 없다(기본값은 옛 계정의 사용자). "
                                 f"terraform.tfvars에 {profile}의 ARN을 넣는다"]
    if admin != me:
        return 1, lines + bad + [f"막음: 클러스터 관리자(eks_admin_principal_arn)가 {profile}의 신원과 다르다. 이대로 만들면 kubectl과 "
                           f"Hermes 자격이 거부된다. terraform.tfvars나 로그인을 맞춘다"]
    return (1 if bad else 0), lines + bad + ["통과: 클러스터 관리자(eks_admin_principal_arn) = 이 신원"]


# 뒤의 둘은 terraform이 쓰는 Go SDK의 옛 이름이다.
ENV_KEYS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_ACCESS_KEY", "AWS_SECRET_KEY")


def tfvars_environment(tfdir):
    """폴더의 terraform.tfvars·*.auto.tfvars(.json)에 environment가 있으면 그 파일 이름. TF_VAR_보다 우선하기 때문."""
    for f in tfvars_files(tfdir):
        try:
            text = f.read_text()
        except OSError:
            continue
        if re.search(r'^\s*"?environment"?\s*[=:]', text, re.M):
            return f.name
    return None


def allows_only(conf):
    """backend의 allowed_account_ids가 실습 계정 하나뿐인가(그러면 terraform이 다른 계정 자격을 스스로 거부한다)."""
    try:
        return conf.get("allowed_account_ids") == [str(json.loads(KEEP.read_text())["account"])]
    except (OSError, ValueError, KeyError):
        return False


def check_tf(tfdir, profile, who=caller_account):
    # terraform provider에는 profile이 없다: 환경 키 > AWS_PROFILE > default 순으로 신원을 고른다.
    # 가드가 본 신원과 terraform이 쓸 신원이 같도록, 환경 키가 있거나 AWS_PROFILE이 --profile과 다르면 막는다.
    pre = []
    if any(os.environ.get(k) for k in ENV_KEYS):
        pre.append("막음: 환경 변수 AWS 키가 있다(terraform이 프로필 대신 이 키를 쓴다). unset " + " ".join(ENV_KEYS))
    if os.environ.get("AWS_PROFILE") != profile:
        pre.append(f"막음: AWS_PROFILE이 {profile}가 아니다({os.environ.get('AWS_PROFILE') or '없음'} → terraform은 "
                   f"다른 신원을 쓴다). export AWS_PROFILE={profile}")
    for terraform_profile, login in LOGIN.items():
        if profile == login:
            pre.append(f"막음: terraform은 aws login 프로필({profile})을 직접 못 읽는다. export AWS_PROFILE={terraform_profile}")
    code, lines = check_account(profile, who)
    if pre:
        code, lines = max(code, 1), pre + lines
    tv = tfvars_environment(tfdir)
    if tv:
        code = max(code, 1)
        lines.append(f"막음: {tv}에 environment가 있다(TF_VAR_보다 우선). 그 줄을 빼고 TF_VAR_environment로만 정한다")
    conf = backend_config(tfdir)
    key = conf.get("key")
    init = f"terraform -chdir={tfdir} init -reconfigure -backend-config={BACKEND} -lockfile=readonly"
    if key is None:
        code = max(code, 1)
        lines.append(f"막음: {tfdir}에 init한 backend가 없다. {init}")
    elif "/practice/" not in f"/{key}":
        code = max(code, 1)
        lines.append(f"막음: backend key가 practice가 아니다({key}). {init}")
    elif not allows_only(conf):
        code = max(code, 1)
        lines.append(f"막음: backend의 허용 계정(allowed_account_ids)이 실습 계정 하나가 아니다. {init}")
    else:
        lines.append(f"통과: backend key {key}")
    env = os.environ.get("TF_VAR_environment", "")
    if env != "practice":
        code = max(code, 1)
        lines.append(f"막음: TF_VAR_environment가 practice가 아니다({env or '없음'} → 기본값 production: RDS 삭제 보호·최종 "
                     f"스냅샷). export TF_VAR_environment=practice")
    else:
        lines.append("통과: environment=practice")
    return code, lines


def main(argv=None, who=caller_account, arn=caller_arn):
    ap = argparse.ArgumentParser(description="AWS 실습 가드")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("account")
    a1.add_argument("--profile", default=DEFAULT_PROFILE)
    a2 = sub.add_parser("tf")
    a2.add_argument("dir")
    a2.add_argument("--profile", default=DEFAULT_PROFILE)
    a3 = sub.add_parser("cluster")
    a3.add_argument("dir", nargs="?", default="")
    a3.add_argument("--profile", default=K8S_PROFILE)
    a = ap.parse_args(argv)
    if a.cmd == "cluster":
        code, lines = check_cluster(a.profile, a.dir, arn)
    else:
        code, lines = check_account(a.profile, who) if a.cmd == "account" else check_tf(a.dir, a.profile, who)
    for line in lines:
        print(line)
    print("판정: 통과" if code == 0 else "판정: 막음")
    return code


if __name__ == "__main__":
    sys.exit(main())
