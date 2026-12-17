#!/usr/bin/env python3
"""AWS 실습 가드(6단계 결정 1·2, 12-17). 사용자 터미널에서 terraform을 돌리기 전에 부른다. 읽기 조회만 한다.

  python3 bin/aws-guard.py account [--profile P]        # 로그인한 계정이 남겨 둘 것 목록의 계정과 같은가
  python3 bin/aws-guard.py tf <terraform 폴더> [--profile P]   # 위 + backend가 practice state인가 + environment=practice인가

막는 까닭:
- 계정: 옛 계정과 새 계정 로그인이 섞일 수 있다(12-16 root·IAM 혼동). 엉뚱한 계정에 만들거나 지우지 않게.
- backend: 플랫폼 terraform 폴더는 init한 backend를 기억한다. 12-17 현재 이 폴더는 production key로 init돼 있다.
  practice가 아니면 운영 state에 apply·destroy하게 된다.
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
DEFAULT_PROFILE = os.environ.get("AWS_PROFILE") or "urlshortener-new"


def caller_account(profile):
    try:
        r = subprocess.run(["aws", "sts", "get-caller-identity", "--profile", profile, "--query", "Account", "--output", "text"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def check_account(profile, who=caller_account):
    """(코드, 문장 목록)."""
    try:
        want = str(json.loads(KEEP.read_text())["account"])
    except (OSError, ValueError, KeyError):
        return 3, [f"막음: 남겨 둘 것 목록({KEEP})이 없거나 account가 없다"]
    got = who(profile)
    if not got:
        return 3, [f"막음: {profile} 로그인 확인 실패. aws login --profile {profile}"]
    if got != want:
        return 1, [f"막음: {profile}는 다른 계정(…{got[-4:]})이다. 실습 계정은 …{want[-4:]}. 로그아웃 뒤 맞는 계정으로 로그인"]
    return 0, [f"통과: 계정 …{got[-4:]}"]


def backend_key(tfdir):
    p = Path(tfdir) / ".terraform" / "terraform.tfstate"
    try:
        return (json.loads(p.read_text()).get("backend") or {}).get("config", {}).get("key")
    except (OSError, ValueError):
        return None


ENV_KEYS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")


def tfvars_environment(tfdir):
    """폴더의 terraform.tfvars·*.auto.tfvars(.json)에 environment가 있으면 그 파일 이름. TF_VAR_보다 우선하기 때문."""
    d = Path(tfdir)
    for f in sorted([d / "terraform.tfvars", d / "terraform.tfvars.json", *d.glob("*.auto.tfvars"), *d.glob("*.auto.tfvars.json")]):
        try:
            text = f.read_text()
        except OSError:
            continue
        if re.search(r'^\s*"?environment"?\s*[=:]', text, re.M):
            return f.name
    return None


def check_tf(tfdir, profile, who=caller_account):
    # terraform provider에는 profile이 없다: 환경 키 > AWS_PROFILE > default 순으로 신원을 고른다.
    # 가드가 본 신원과 terraform이 쓸 신원이 같도록, 환경 키가 있거나 AWS_PROFILE이 --profile과 다르면 막는다.
    pre = []
    if any(os.environ.get(k) for k in ENV_KEYS):
        pre.append("막음: 환경 변수 AWS 키가 있다(terraform이 프로필 대신 이 키를 쓴다). unset AWS_ACCESS_KEY_ID "
                   "AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN")
    if os.environ.get("AWS_PROFILE") != profile:
        pre.append(f"막음: AWS_PROFILE이 {profile}가 아니다({os.environ.get('AWS_PROFILE') or '없음'} → terraform은 "
                   f"다른 신원을 쓴다). export AWS_PROFILE={profile}")
    code, lines = check_account(profile, who)
    if pre:
        code, lines = max(code, 1), pre + lines
    tv = tfvars_environment(tfdir)
    if tv:
        code = max(code, 1)
        lines.append(f"막음: {tv}에 environment가 있다(TF_VAR_보다 우선). 그 줄을 빼고 TF_VAR_environment로만 정한다")
    key = backend_key(tfdir)
    if key is None:
        code = max(code, 1)
        lines.append(f"막음: {tfdir}에 init한 backend가 없다. terraform -chdir={tfdir} init -reconfigure "
                     f"-backend-config=backend.practice.hcl")
    elif "/practice/" not in f"/{key}":
        code = max(code, 1)
        lines.append(f"막음: backend key가 practice가 아니다({key}). terraform -chdir={tfdir} init -reconfigure "
                     f"-backend-config=backend.practice.hcl")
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


def main(argv=None, who=caller_account):
    ap = argparse.ArgumentParser(description="AWS 실습 가드")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("account")
    a1.add_argument("--profile", default=DEFAULT_PROFILE)
    a2 = sub.add_parser("tf")
    a2.add_argument("dir")
    a2.add_argument("--profile", default=DEFAULT_PROFILE)
    a = ap.parse_args(argv)
    code, lines = check_account(a.profile, who) if a.cmd == "account" else check_tf(a.dir, a.profile, who)
    for line in lines:
        print(line)
    print("판정: 통과" if code == 0 else "판정: 막음")
    return code


if __name__ == "__main__":
    sys.exit(main())
