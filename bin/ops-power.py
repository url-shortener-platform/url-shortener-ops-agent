#!/usr/bin/env python3
"""AWS 세션 켜기·끄기(6단계-3, 결정 1·2·10). 사용자 터미널에서만 돌린다. down·status는 6-3b, up·renew는 6-3c.

  bin/ops-power.sh up --tfdir <플랫폼 main 폴더>/terraform [--profile P] [--k8s-profile K]   # 클러스터는 bin/ops-apply.sh로 먼저 만든다
  bin/ops-power.sh up [--profile P] [--k8s-profile K]   # 설치 없이 연결과 Hermes 자격만(1~7)
  bin/ops-power.sh renew [--k8s-profile K]   # Hermes EKS 읽기 자격만 다시 받는다
  bin/ops-power.sh down --tfdir <플랫폼 terraform 폴더> [--profile P] [--k8s-profile K] [--skip-evidence] [--skip-k8s] [--force-destroy]
  bin/ops-power.sh status [--profile P]

신원 둘(6단계-3h): --profile은 AWS 자원(terraform·클러스터 조회·DNS·ECR·로드밸런서), --k8s-profile(기본 urlshortener-operator)은
  kubectl 토큰과 Hermes 역할 AssumeRole에만 쓴다. AWS는 root의 AssumeRole을 막고 root는 EKS 접근 항목에 없다.

up 순서(결정 ㉠·㉤):
  1 가드: 로그인한 계정이 남겨 둘 것 목록의 계정인지(bin/aws-guard.py account). 아니면 명령 0.
    이어서 클러스터 신원이 실습 계정의 IAM 사용자·역할인지(root 불가), --tfdir이면 terraform 입력의 관리자와 같은지(aws-guard.py cluster).
  2 Hermes 읽기 역할 ARN: 환경 OPS_HERMES_EKS_ROLE_ARN 또는 파일 aws/hermes-eks-role.arn. 둘이 다르거나, 꼴이
    arn:aws:iam::<계정>:role/ops-hermes-eks-read가 아니거나, 계정이 실습 계정과 다르면 명령 0(ARN 값은 출력하지 않는다).
  3 클러스터가 ACTIVE이고 endpoint 리전·CA가 맞는지. 없으면 멈춘다(ops-apply.sh 먼저).
  4 잠자기 막기(caffeinate -ims, PID는 aws/caffeinate.pid). 이미 살아 있으면 그대로 쓴다.
  5 세션 시작 시각(aws/session.json). 켜진 세션이 있으면 그 시각을 그대로 둔다(3:00 경고·3:30 철거 기준).
  6 별도 kubeconfig(aws/kubeconfig, context ops-prod, 클러스터 신원의 aws eks get-token). 기본 context는 바꾸지 않는다.
    클러스터 ARN(계정 ID)을 넣지 않도록 update-kubeconfig 대신 직접 쓴다. 접근 항목 반영을 2분까지 기다린다.
  7 권한 0개 역할 ops-hermes-eks-read를 4시간 AssumeRole. 4시간이 거절되면(역할 연쇄 1시간 상한) 1시간으로 받고 renew를 안내한다.
    hermes-data/ops-read-eks/(폴더 700, 컨테이너에는 :ro)에 파일 600으로 원자적으로 쓴다:
      credentials.json  {"AccessKeyId","SecretAccessKey","SessionToken","Expiration"}  (값은 화면에 내지 않는다)
      cluster.json      {"cluster","region","endpoint","context"}
      ca.crt            클러스터 CA(PEM)
  --tfdir이 있으면 설치까지 한다(6단계-3h, bin/ops-install.py). 이때 1은 down과 같은 가드(계정·practice backend·environment)이고,
  클러스터 이름·리전과 역할 ARN을 그 폴더의 terraform output과 맞춰 본다(ARN 파일이 없으면 output 값으로 만든다).
  비밀값 파일·채널·IRM URL·설치 원본(GitHub main 그대로)은 4보다 먼저 모두 확인한다. 하나라도 어긋나면 클러스터 변경 0.
  8 설치 21단계(순서와 까닭은 ops-install.py). 멈추면 고친 뒤 같은 명령을 다시 돌린다. 세션 3시간이 지나면 새 단계를 시작하지 않는다.
renew: 클러스터 신원 가드(root 로그인은 필요 없다) → 켜진 세션과 cluster.json이 있는지 → 같은 역할로 credentials.json만 다시 쓴다. 세션 경과는 status와 같은
  기준(3:00 철거 준비, 3:30 철거 시작 시각 지남)으로 보인다.
up·renew가 남기는 파일과 출력에는 계정 ID를 넣지 않는다(오류 문장은 ops-evidence.Masker로 가린다).

down 순서(계획 검토: "끄기는 k8s LB·PVC·NodePool을 먼저 지운 뒤 destroy, 잔존 점검은 계정·리전 전체를 종류별로"):
  0 terraform 동작을 바꾸는 환경 변수(TF_CLI_ARGS*·TF_DATA_DIR·TF_WORKSPACE·TF_CLI_CONFIG_FILE·TERRAFORM_CONFIG)나 default가 아닌 workspace가 있으면 명령 0.
  1 가드: 계정이 남겨 둘 것 목록의 계정인지, backend가 practice인지, environment=practice인지(bin/aws-guard.py). 아니면 명령 0.
    terraform 쪽도 provider allowed_account_ids로 다른 계정을 거부한다(플랫폼 providers.tf).
  2 대상: 클러스터 이름은 terraform output eks_cluster_name(없으면 OPS_EKS_CLUSTER·기본값), 리전은 endpoint와 대조.
  3 클러스터가 있으면(없으면 리전에 다른 클러스터도 없는지 본 뒤 건너뜀 = 다시 돌리기)
    3-0 클러스터 신원 가드(up과 같음, 관리자 대조는 안 함). --skip-k8s면 보지 않는다
    3-1 지울 것을 보이고 클러스터 이름을 입력받는다(잘못 친 down이 바로 지우지 않게). 표준 입력이 터미널이어야 한다
    3-2 증거 반출(bin/ops-evidence.py). 필수 증거가 실패하면 멈춤(--skip-evidence로만 넘김)
    3-3 Argo 자동 복구 멈춤(application-controller 0개, 파드 0 대기): 지운 것을 Argo가 다시 만들지 않게
    3-4 Ingress·LoadBalancer Service 삭제 → 0 대기. 컨트롤러가 살아 있을 때 지워야 NLB·ALB·SG가 함께 사라진다
    3-5 보호 목록 밖 이름공간 삭제(이미 Terminating이면 기다리기만) → 남은 PVC 삭제 → PVC·PV 0 대기(EBS가 지워짐)
    3-6 Karpenter NodePool 삭제 → NodeClaim 0 대기(Karpenter가 띄운 EC2가 사라짐)
  4 EKS Healthchecks 체크 일시 정지(모니터링이 지워져 핑이 멈춘 뒤에. 핑이 오면 스스로 풀리므로 70초 뒤 다시 확인)
  5 AWS 쪽 확인: 리전의 로드밸런서(ALB·NLB·CLB, 남겨 둘 것 목록 제외), Karpenter EC2, PVC가 만든 EBS가 0.
    아니면 destroy 0(--force-destroy로만 넘김)
  6 terraform destroy(사용자가 yes를 친다. -auto-approve 없음)
  7 로컬 정리: Hermes EKS 읽기 자격 파일, kubeconfig, 잠자기 막기(caffeinate) 끝, 세션 종료 시각
  8 잔존 점검(bin/aws-residue.py, 읽기 신원, 계정·리전 전체, 태그로 거르지 않음)
어디서 멈춰도 다시 돌리면 이어서 한다(이미 없는 것은 통과). 비밀값(HC 키)은 파일에서만 읽고 출력하지 않는다.
종료 코드: 0 끝(잔존 0), 1 막음·실패·잔존 있음, 2 잔존 없음이지만 조회 불완전, 3 설정 오류.
kube 연결은 별도 kubeconfig(~/.local/share/ops-agent/aws/kubeconfig, context ops-prod)만 쓴다. 기본 context는 바꾸지 않는다.
kubectl 조회 실패는 0개로 보지 않는다. 예외는 Karpenter CRD가 아예 없을 때뿐이다.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import types
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
AWSDIR = BASE / "aws"
KUBECONFIG = AWSDIR / "kubeconfig"
SESSION = AWSDIR / "session.json"
CAFF_PID = AWSDIR / "caffeinate.pid"
EKS_READ_DIR = BASE / "hermes-data" / "ops-read-eks"
HC_URL = BASE / "oncall" / "hc-eks-watchdog.url"
HC_KEY = BASE / "oncall" / "hc-api.key"
HC_API = "https://healthchecks.io/api/v3/checks/"
CLUSTER = os.environ.get("OPS_EKS_CLUSTER", "urlshortener")
REGION = os.environ.get("OPS_AWS_REGION", "ap-northeast-2")
CONTEXT = "ops-prod"
PROTECTED_NS = {"kube-system", "kube-public", "kube-node-lease", "default", "karpenter", "argocd"}
TF_OVERRIDES = ("TF_DATA_DIR", "TF_WORKSPACE",
                "TF_CLI_CONFIG_FILE", "TERRAFORM_CONFIG")   # CLI 설정: provider 설치 경로(dev_overrides 등)를 바꿀 수 있다
ENDPOINT_REGION = re.compile(r"\.([a-z]{2}(?:-[a-z]+)+-\d+)\.eks\.amazonaws\.com")
KST = dt.timezone(dt.timedelta(hours=9))
WARN_AT, TEARDOWN_AT = dt.timedelta(hours=3), dt.timedelta(hours=3, minutes=30)   # 결정 2
POLL = 10
HC_RECHECK = 70
ROLE_NAME = "ops-hermes-eks-read"
ROLE_ARN_ENV = "OPS_HERMES_EKS_ROLE_ARN"
ROLE_ARN_FILE = AWSDIR / "hermes-eks-role.arn"
ROLE_ARN = re.compile(rf"arn:aws:iam::(\d{{12}}):role/{ROLE_NAME}")
CRED_SECONDS, CHAIN_SECONDS = 4 * 3600, 3600            # 역할 최대 세션 4시간, 역할 연쇄 상한 1시간(문서 확인 ⑥)
CRED_KEYS = ("AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration")
REACH_WAIT = 120                                         # 접근 항목 반영 지연(문서 확인 ②)
CAFFEINATE = ["caffeinate", "-ims"]                      # 유휴·시스템(전원 연결 시)·디스크 잠자기 막기

Runner = Callable[..., Tuple[int, str, str]]
Http = Callable[[str, str, str], Tuple[int, Dict[str, Any]]]
Spawn = Callable[[List[str]], int]


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard = _load("aws_guard", "aws-guard.py")
evidence = _load("ops_evidence", "ops-evidence.py")


def run_cmd(cmd: List[str], interactive: bool = False, env: Optional[Dict[str, str]] = None,
            stdin: Optional[str] = None) -> Tuple[int, str, str]:
    """명령 한 번. interactive면 화면·입력을 그대로 넘긴다(terraform destroy의 yes). stdin은 비밀값이 든 문서를 넘길 때 쓴다."""
    e = dict(os.environ, **(env or {}))
    try:
        if interactive:
            # Ctrl-C는 터미널이 terraform에도 보낸다. terraform은 정리하며 멈추는데, subprocess.run은 0.25초 뒤 SIGKILL을 보내
            # state 쓰기·lock 풀기를 끊는다. 그래서 띄운 뒤(자식은 기본 처리를 물려받게) 부모만 SIGINT를 무시하고 기다린다.
            p = subprocess.Popen(cmd, env=e)
            old = signal.signal(signal.SIGINT, signal.SIG_IGN)
            try:
                return p.wait(), "", ""
            finally:
                signal.signal(signal.SIGINT, old)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=e, input=stdin)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as err:
        return 127, "", type(err).__name__
    return r.returncode, r.stdout, r.stderr


def http_json(method: str, url: str, key: str) -> Tuple[int, Dict[str, Any]]:
    req = urllib.request.Request(url, method=method, headers={"X-Api-Key": key}, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (urllib.error.URLError, OSError, ValueError):
        return 0, {}


def spawn_detached(cmd: List[str]) -> int:
    """세션이 끝날 때까지 남는 프로세스(caffeinate). 이 스크립트가 끝나도 산다. PID를 돌려준다."""
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    return p.pid


def open_private_dir(d: Path) -> int:
    """폴더를 700으로 만들거나 고치고, 링크를 따라가지 않고 연 fd를 돌려준다. 링크·폴더 아님·남의 소유면 멈춘다.
    조상 폴더(BASE·hermes-data)는 따라간다: hermes-data는 컨테이너 마운트 지점이고 그 위는 호스트 사용자 것이다."""
    d.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    try:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Stop(3, f"막음: {d.name}이(가) 심볼릭 링크이거나 폴더가 아니다. 지우고 다시 돌린다")
    if os.fstat(fd).st_uid != os.getuid():
        os.close(fd)
        raise Stop(3, f"막음: {d.name}의 소유자가 이 사용자가 아니다")
    os.fchmod(fd, 0o700)
    return fd


def write_private(path: Path, text: str) -> None:
    """폴더 700·파일 600으로 원자적으로 쓴다(같은 폴더 임시 파일 → fsync → rename → 폴더 fsync). 읽는 쪽은 반쯤 쓴 파일을
    보지 않는다. 임시 파일은 링크를 따라가지 않는 폴더 fd 안에 만들고, rename 직전에 경로가 같은 폴더인지(inode) 다시 본다.
    남는 아주 짧은 경쟁 구간은 컨테이너 쪽 :ro 마운트(6-3f)가 닫는다. 파일 오류는 Stop으로 바꾼다(지우기 전에 멈춤)."""
    d = path.parent
    try:
        dfd = open_private_dir(d)
        try:
            tmp = f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                    fh.flush()
                    os.fsync(fh.fileno())
                a, b = os.fstat(dfd), os.lstat(d)
                if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
                    raise Stop(3, f"막음: 쓰는 동안 {d.name} 폴더가 바뀌었다")
                os.replace(d / tmp, path)
                os.fsync(dfd)
            except BaseException:
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
                raise
        finally:
            os.close(dfd)
    except OSError as e:
        raise Stop(1, f"막음: {d.name}/{path.name} 쓰기 실패({type(e).__name__})")


def tf_overrides(tfdir: str) -> List[str]:
    """destroy 대상(state·workspace)이나 확인 단계(-auto-approve)를 바꿀 수 있는 설정. 값은 출력하지 않는다."""
    bad = sorted(k for k, v in os.environ.items() if v and (k.startswith("TF_CLI_ARGS") or k in TF_OVERRIDES))
    try:
        ws = (Path(tfdir) / ".terraform" / "environment").read_text().strip()
    except OSError:
        ws = ""
    if ws and ws != "default":
        bad.append(f"workspace {ws}")
    region, src = tf_region(tfdir)
    if region and region != REGION:
        bad.append(f"aws_region {region}({src}) ≠ 조회 리전 {REGION}")
    return bad


def tf_region(tfdir: str) -> Tuple[Optional[str], str]:
    """terraform이 실제로 쓸 var.aws_region(provider 리전)과 그 출처. 우선순위(뒤가 이김): 변수 기본값 < TF_VAR_aws_region
    < terraform.tfvars < terraform.tfvars.json < *.auto.tfvars(.json) 이름순. CLI -var는 TF_CLI_ARGS 거부로 막는다.
    리전이 틀리면 destroy의 refresh가 자원을 '없음'으로 보고 state에서 빼서, 실제 자원이 남는다."""
    d = Path(tfdir)
    hcl = re.compile(r'^\s*aws_region\s*=\s*"([^"]*)"', re.M)

    def from_file(f: Path) -> Optional[str]:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            return None
        if f.name.endswith(".json"):
            try:
                v = json.loads(text).get("aws_region")
            except (ValueError, AttributeError):
                return None
            return v if isinstance(v, str) else None
        m = hcl.search(text)
        return m.group(1) if m else None
    region, src = None, ""
    try:
        m = re.search(r'variable\s+"aws_region"\s*\{[^}]*?default\s*=\s*"([^"]*)"', (d / "variables.tf").read_text(encoding="utf-8"))
        if m:
            region, src = m.group(1), "variables.tf 기본값"
    except OSError:
        pass
    if os.environ.get("TF_VAR_aws_region"):
        region, src = os.environ["TF_VAR_aws_region"], "TF_VAR_aws_region"
    files = [d / "terraform.tfvars", d / "terraform.tfvars.json"] + sorted(
        [*d.glob("*.auto.tfvars"), *d.glob("*.auto.tfvars.json")], key=lambda p: p.name)
    for f in files:
        v = from_file(f)
        if v:
            region, src = v, f.name
    return region, src


class Stop(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


class Power:
    installer = staticmethod(lambda *a: _load("ops_install", "ops-install.py").Installer(*a))      # 시험에서 바꾼다

    def __init__(self, profile: str, run: Runner = run_cmd, http: Http = http_json,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc), out=print,
                 ask: Callable[[str], str] = input, spawn: Spawn = spawn_detached, k8s_profile: str = guard.K8S_PROFILE):
        self.k8s_profile = k8s_profile          # kubectl 토큰·AssumeRole만. 나머지는 profile
        self.profile, self.run, self.http, self.sleep, self.clock, self.now, self.out = profile, run, http, sleep, clock, now, out
        self.ask, self.spawn = ask, spawn
        self.cluster = os.environ.get("OPS_EKS_CLUSTER") or CLUSTER
        self.info: Dict[str, Any] = {}          # eks describe-cluster의 cluster
        self.outs: Dict[str, Any] = {}          # terraform output -json(target이 채운다)

    # ── 명령 꼴 ────────────────────────────────────────────
    def aws(self, *args: str, profile: str = "") -> List[str]:
        return ["aws", "--profile", profile or self.profile, "--region", REGION, "--output", "json", *args]

    def caller(self, profile: str) -> Optional[str]:
        rc, so, _ = self.run(self.aws("sts", "get-caller-identity", profile=profile))
        try:
            return str(json.loads(so)["Arn"]) if rc == 0 else None
        except (ValueError, KeyError, TypeError):
            return None

    def cluster_identity(self, tfdir: str = "", hint: str = "") -> None:
        code, lines = guard.check_cluster(self.k8s_profile, tfdir, self.caller)
        if code != 0:
            raise Stop(code, "\n".join(lines) + hint)
        for ln in lines:
            self.out(ln)

    def k(self, *args: str) -> List[str]:
        return ["kubectl", "--kubeconfig", str(KUBECONFIG), "--context", CONTEXT, *args]

    def ajson(self, what: str, *args: str) -> Dict[str, Any]:
        rc, so, se = self.run(self.aws(*args))
        if rc != 0:
            raise Stop(1, f"막음: {what} 조회 실패({_last(se)})")
        try:
            return json.loads(so or "{}")
        except ValueError:
            raise Stop(1, f"막음: {what} 조회 결과가 JSON이 아니다")

    def kjson(self, *args: str) -> Dict[str, Any]:
        rc, so, se = self.run(self.k(*args, "-o", "json"))
        if rc != 0:
            if "karpenter" in args[1] and ("doesn't have a resource type" in se
                                            or "the server could not find the requested resource" in se):
                return {"items": []}      # Karpenter CRD가 아예 없을 때만 0개로 본다
            raise Stop(1, f"막음: kubectl {' '.join(args)} 실패({_last(se)})")
        try:
            return json.loads(so or "{}")
        except ValueError:
            raise Stop(1, f"막음: kubectl {' '.join(args)} 결과가 JSON이 아니다")

    def wait(self, what: str, left: Callable[[], List[str]], timeout: int) -> None:
        end = self.clock() + timeout
        while True:
            rest = left()
            if not rest:
                self.out(f"통과: {what} 0")
                return
            if self.clock() >= end:
                more = f" …외 {len(rest) - 5}" if len(rest) > 5 else ""
                raise Stop(1, f"막음: {what}이(가) {timeout // 60}분 안에 0이 되지 않음: {', '.join(rest[:5])}{more}. "
                              f"finalizer·컨트롤러를 확인(kubectl get … -o yaml)하고 고친 뒤 다시 돌리면 이어서 한다. "
                              f"컨트롤러가 이미 없으면 --skip-k8s(남은 것은 AWS 확인·잔존 점검이 잡는다)")
            self.sleep(POLL)

    # ── 단계 ───────────────────────────────────────────────
    def target(self, tfdir: str) -> None:
        """지울 클러스터를 tfdir state에 묶는다. 이름·리전이 어긋나면 멈춘다."""
        rc, so, se = self.run(["terraform", f"-chdir={tfdir}", "output", "-json"])
        if rc != 0:
            raise Stop(3, f"막음: terraform output 실패({_last(se)}). terraform init·로그인 확인")
        try:
            outs = json.loads(so or "{}")
        except ValueError:
            raise Stop(3, "막음: terraform output 결과가 JSON이 아니다")
        self.outs = outs if isinstance(outs, dict) else {}
        name = (self.outs.get("eks_cluster_name") or {}).get("value")
        env_name = os.environ.get("OPS_EKS_CLUSTER")
        if name and env_name and name != env_name:
            raise Stop(3, f"막음: terraform state의 클러스터({name})와 OPS_EKS_CLUSTER({env_name})가 다르다")
        self.bound = bool(name)          # state에 이름이 없으면 '없음' 경로만 허용(down이 확인)
        if name and "eks_cluster_endpoint" not in self.outs and self.no_cluster_in_state(tfdir):
            # apply가 EKS를 만들기 전에 끊기면 이름(입력값)만 출력에 남는다(12-23 실측). 이때도 '없음' 경로만 허용한다.
            self.bound = False
            self.cluster = name
            self.out(f"대상: 클러스터 {name}(state에 클러스터 자원 없음, 중간에 끊긴 apply) · 리전 {REGION}")
            return
        if name:
            m = ENDPOINT_REGION.search(str((outs.get("eks_cluster_endpoint") or {}).get("value") or ""))
            if not m:
                raise Stop(3, "막음: state의 eks_cluster_endpoint로 클러스터 리전을 확인할 수 없다(출력 없음·형식 다름). "
                              "tfdir·state 확인")
            if m.group(1) != REGION:
                raise Stop(3, f"막음: 클러스터 리전({m.group(1)})과 조회 리전({REGION})이 다르다. OPS_AWS_REGION 확인")
        self.cluster = name or env_name or CLUSTER
        how = "terraform output" if name else ("state에 출력 없음, OPS_EKS_CLUSTER" if env_name else "state에 출력 없음, 기본값")
        self.out(f"대상: 클러스터 {self.cluster}({how}) · 리전 {REGION}")

    def no_cluster_in_state(self, tfdir: str) -> bool:
        """state를 읽었고 자원이 있으며 그 안에 aws_eks_cluster가 하나도 없을 때만 True. 못 읽으면 False(막는 쪽)."""
        rc, so, _ = self.run(["terraform", f"-chdir={tfdir}", "state", "list"])
        return rc == 0 and bool(so.strip()) and "aws_eks_cluster." not in so

    def cluster_state(self) -> str:
        rc, so, se = self.run(self.aws("eks", "describe-cluster", "--name", self.cluster))
        if rc == 0:
            try:
                self.info = json.loads(so or "{}").get("cluster") or {}
            except (ValueError, AttributeError):
                self.info = {}
            return "exists"
        if "ResourceNotFoundException" in se:
            return "absent"
        raise Stop(3, f"막음: 클러스터 조회 실패({_last(se)}). {guard.login_hint(self.profile)}")

    def no_other_cluster(self) -> None:
        """'없음'이 이름·리전 착오 때문이 아닌지: 리전에 클러스터가 하나도 없어야 k8s 단계를 건너뛴다."""
        others = [c for c in self.ajson("클러스터 목록", "eks", "list-clusters").get("clusters", []) if not self._kept("eks", c)]
        if others:
            raise Stop(1, f"막음: 클러스터 {self.cluster}은(는) 없는데 리전 {REGION}에 다른 클러스터가 있다"
                          f"({', '.join(others[:3])}). 이름·리전 확인(terraform output, OPS_EKS_CLUSTER·OPS_AWS_REGION)")

    def endpoint_ca(self) -> Tuple[str, str, str]:
        """(endpoint, CA base64, CA PEM). describe-cluster 결과가 쓸 만한지 본다."""
        ep = str(self.info.get("endpoint") or "")
        ca = str((self.info.get("certificateAuthority") or {}).get("data") or "")
        if not ep.startswith("https://") or not ca:
            raise Stop(1, f"막음: 클러스터 {self.cluster}의 endpoint·CA가 아직 없다(상태 {self.info.get('status') or '?'})")
        m = ENDPOINT_REGION.search(ep)
        if m and m.group(1) != REGION:
            raise Stop(3, f"막음: 클러스터 리전({m.group(1)})과 조회 리전({REGION})이 다르다. OPS_AWS_REGION 확인")
        try:
            pem = base64.b64decode(ca, validate=True).decode("ascii")
        except (ValueError, UnicodeDecodeError):
            pem = ""
        if "-----BEGIN CERTIFICATE-----" not in pem:
            raise Stop(1, "막음: 클러스터 CA가 PEM 인증서가 아니다")
        return ep, ca, pem

    def write_kubeconfig(self) -> None:
        """별도 kubeconfig(context ops-prod). 클러스터 신원의 eks get-token으로 붙는다. 클러스터 ARN은 넣지 않는다."""
        ep, ca, _ = self.endpoint_ca()
        doc = {"apiVersion": "v1", "kind": "Config", "preferences": {}, "current-context": CONTEXT,
               "clusters": [{"name": CONTEXT, "cluster": {"server": ep, "certificate-authority-data": ca}}],
               "contexts": [{"name": CONTEXT, "context": {"cluster": CONTEXT, "user": CONTEXT}}],
               "users": [{"name": CONTEXT, "user": {"exec": {
                   "apiVersion": "client.authentication.k8s.io/v1beta1", "command": "aws", "interactiveMode": "Never",
                   "args": ["--profile", self.k8s_profile, "--region", REGION, "eks", "get-token",
                            "--cluster-name", self.cluster, "--output", "json"]}}}]}
        write_private(KUBECONFIG, json.dumps(doc, indent=1))

    def connect(self, wait: int = 0, hint: str = "") -> None:
        self.write_kubeconfig()
        end = self.clock() + wait
        while True:
            rc, _, se = self.run(self.k("get", "namespaces", "-o", "name"))
            if rc == 0:
                return
            if self.clock() >= end:
                raise Stop(1, f"막음: 클러스터는 있는데 kubectl이 닿지 않는다({_last(se)}). " + (hint or
                              "접근 항목·로그인을 고치거나, 마지막 수단으로 --skip-k8s(LB·EBS가 남아 destroy가 막힐 수 있음, "
                              "잔존 점검이 잡는다)"))
            self.sleep(POLL)

    def confirm(self) -> None:
        nss = [n["metadata"]["name"] for n in self.kjson("get", "namespaces")["items"]
               if n["metadata"]["name"] not in PROTECTED_NS]
        self.out(f"지울 것: 클러스터 {self.cluster}의 Ingress·LoadBalancer Service 전부, 이름공간 {len(nss)}개"
                 f"({', '.join(nss) or '없음'}), PVC 전부, Karpenter NodePool 전부. 그다음 terraform destroy")
        if self.ask is input and not (sys.stdin is not None and sys.stdin.isatty()):
            # echo … | ops-power.sh down 처럼 흘려 넣은 입력으로는 사람 확인을 넘지 못하게 한다(스크립트·에이전트 대리 확인 막기)
            raise Stop(1, "막음: 클러스터 이름 확인은 터미널에서 직접 입력해야 한다(표준 입력이 터미널이 아님). 아무것도 지우지 않았다")
        try:
            ans = self.ask(f"계속하려면 클러스터 이름({self.cluster})을 그대로 입력: ").strip()
        except EOFError:
            ans = ""
        if ans != self.cluster:
            raise Stop(1, "막음: 이름이 다르다. 아무것도 지우지 않았다")

    def export_evidence(self) -> None:
        since = evidence.session_start(BASE) or (self.now() - dt.timedelta(hours=4))
        until = self.now()
        out = BASE / "evidence" / until.strftime("%Y%m%dT%H%M%SZ")
        code, lines = evidence.collect(self.k(), out, since, until, dict(evidence.SERVICES),
                                       evidence.known_accounts(BASE), lambda c: self.run(c))
        for ln in lines:
            self.out("  " + ln)
        if code != 0:
            raise Stop(1, "막음: 필수 증거를 빼지 못했다. 고친 뒤 다시 돌리거나, 증거 없이 끄려면 --skip-evidence")

    def stop_argo(self) -> None:
        rc, _, se = self.run(self.k("-n", "argocd", "scale", "statefulset", "argocd-application-controller", "--replicas=0"))
        if rc != 0:
            if "(NotFound)" not in se:          # 서버가 '없음'이라고 답한 것만. 인증 플러그인 'not found' 등은 막음
                raise Stop(1, f"막음: Argo 자동 복구를 멈추지 못했다({_last(se)})")
            rc2, _, se2 = self.run(self.k("get", "namespace", "argocd", "-o", "name"))
            if rc2 == 0:
                raise Stop(1, "막음: argocd 이름공간은 있는데 application-controller StatefulSet이 없다. "
                              "이름·종류를 확인(그대로 지우면 Argo가 다시 만들 수 있다)")
            if "(NotFound)" not in se2:
                raise Stop(1, f"막음: argocd 이름공간 조회 실패({_last(se2)})")
            self.out("통과: Argo 없음")
            return

        def pods() -> List[str]:             # 라벨이 아니라 StatefulSet이 센 파드 수(Helm 이름 바꿈에도 맞다)
            n = int((self.kjson("get", "statefulset", "argocd-application-controller", "-n", "argocd").get("status") or {})
                    .get("replicas") or 0)
            return [f"파드 {n}개"] if n else []
        self.wait("Argo application-controller 파드", pods, 180)

    def _lb_left(self) -> List[str]:
        ing = [f"ingress {i['metadata']['namespace']}/{i['metadata']['name']}" for i in self.kjson("get", "ingress", "-A")["items"]]
        svc = [f"svc {s['metadata']['namespace']}/{s['metadata']['name']}" for s in self.kjson("get", "services", "-A")["items"]
               if (s.get("spec") or {}).get("type") == "LoadBalancer"]
        return ing + svc

    def delete_lbs(self) -> None:
        rc, _, se = self.run(self.k("delete", "ingress", "-A", "--all", "--wait=false"))
        if rc != 0:
            raise Stop(1, f"막음: Ingress 삭제 실패({_last(se)})")
        for s in self.kjson("get", "services", "-A")["items"]:
            if (s.get("spec") or {}).get("type") == "LoadBalancer":
                m = s["metadata"]
                rc, _, se = self.run(self.k("-n", m["namespace"], "delete", "service", m["name"], "--wait=false"))
                if rc != 0 and "NotFound" not in se:
                    raise Stop(1, f"막음: LoadBalancer Service 삭제 실패({_last(se)})")
        self.wait("Ingress·LoadBalancer Service", self._lb_left, 600)

    def delete_namespaces(self) -> None:
        target = [n for n in self.kjson("get", "namespaces")["items"] if n["metadata"]["name"] not in PROTECTED_NS]
        names = [n["metadata"]["name"] for n in target if (n.get("status") or {}).get("phase") != "Terminating"]
        if names:
            rc, _, se = self.run(self.k("delete", "namespace", *names, "--wait=false"))
            errs = [ln for ln in se.splitlines() if "rror" in ln]          # 'Error from server'·'error:' 줄만(경고 줄 제외)
            if rc != 0 and (not errs or not all("(NotFound)" in ln or "(Conflict)" in ln for ln in errs)):
                raise Stop(1, f"막음: 이름공간 삭제 실패({_last(se)})")
            self.out(f"삭제 요청: 이름공간 {len(names)}개({', '.join(names)})")
        if len(target) > len(names):
            self.out(f"이미 지우는 중: 이름공간 {len(target) - len(names)}개(기다리기만)")
        gone = {n["metadata"]["name"] for n in target}
        self.wait("지운 이름공간", lambda: [n["metadata"]["name"] for n in self.kjson("get", "namespaces")["items"]
                                       if n["metadata"]["name"] in gone], 900)
        rc, _, se = self.run(self.k("delete", "pvc", "-A", "--all", "--wait=false"))
        if rc != 0:
            raise Stop(1, f"막음: 남은 PVC 삭제 실패({_last(se)})")
        self.wait("PVC", lambda: [f"{p['metadata']['namespace']}/{p['metadata']['name']}"
                                  for p in self.kjson("get", "pvc", "-A")["items"]], 600)
        self.wait("PV(EBS)", lambda: [p["metadata"]["name"] for p in self.kjson("get", "pv")["items"]], 600)

    def delete_nodepools(self) -> None:
        rc, _, se = self.run(self.k("delete", "nodepools.karpenter.sh", "--all", "--wait=false"))
        if rc != 0 and "doesn't have a resource type" not in se:
            raise Stop(1, f"막음: NodePool 삭제 실패({_last(se)})")
        self.wait("Karpenter NodeClaim(EC2)", lambda: [n["metadata"]["name"]
                                                       for n in self.kjson("get", "nodeclaims.karpenter.sh")["items"]], 600)

    def pause_hc(self) -> str:
        """경고 문장 또는 ''. 실패해도 철거는 계속한다(비용이 휴대폰 알림보다 크다), 끝 보고에 남긴다."""
        try:
            url, key = HC_URL.read_text().strip(), HC_KEY.read_text().strip()
        except OSError:
            self.out("건너뜀: EKS Healthchecks 체크 파일 없음(oncall/hc-eks-watchdog.url·hc-api.key)")
            return ""
        if not url.startswith("https://hc-ping.com/") or not key:
            return "경고: EKS Healthchecks 체크 URL·키 형식이 맞지 않아 일시 정지 못 함"
        uuid = url.rstrip("/").split("/")[-1]
        code, _ = self.http("POST", HC_API + f"{uuid}/pause", key)
        if code != 200:
            return f"경고: EKS Healthchecks 일시 정지 실패(HTTP {code}). 웹에서 직접 일시 정지"
        self.sleep(HC_RECHECK)            # 지우기 전에 떠난 핑이 일시 정지를 풀었을 수 있다
        code, body = self.http("GET", HC_API + uuid, key)
        if body.get("status") != "paused":
            code, _ = self.http("POST", HC_API + f"{uuid}/pause", key)
            if code != 200:
                return f"경고: EKS Healthchecks 재확인 뒤 일시 정지 실패(HTTP {code})"
        self.out("통과: EKS Healthchecks 체크 일시 정지")
        return ""

    def _keep(self) -> Dict[str, Any]:
        try:
            k = json.loads(Path(guard.KEEP).read_text()).get("keep") or {}
            return k if isinstance(k, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def _kept(self, kind: str, name: Optional[str]) -> bool:
        """남겨 둘 것 목록과 정확히 같은 이름만 뺀다. destroy 관문이라 접두어*·? 패턴은 쓰지 않는다
        (k8s-* 같은 패턴이 이 클러스터의 LB를 빼는 것을 막는다. 패턴은 잔존 점검 aws-residue.py에서만 쓴다)."""
        v = self._keep().get(kind, [])
        exact = {p for p in v if isinstance(p, str) and not any(ch in p for ch in "*?[")} if isinstance(v, list) else set()
        return bool(name) and name in exact

    def aws_leftovers(self) -> List[str]:
        """state 밖에서 생겨 destroy를 막거나 과금되는 것. 남겨 둘 것 목록(keep.json의 elbv2·elb·ebs, 정확 일치)은 뺀다."""
        kept = self._kept
        left = [f"LB {n}" for n in (x.get("LoadBalancerName") for x in self.ajson(
            "로드밸런서(ALB·NLB)", "elbv2", "describe-load-balancers").get("LoadBalancers", [])) if not kept("elbv2", n)]
        left += [f"CLB {n}" for n in (x.get("LoadBalancerName") for x in self.ajson(
            "로드밸런서(CLB)", "elb", "describe-load-balancers").get("LoadBalancerDescriptions", [])) if not kept("elb", n)]
        d = self.ajson("Karpenter EC2", "ec2", "describe-instances", "--filters",
                       "Name=tag-key,Values=karpenter.sh/nodepool,karpenter.sh/provisioner-name",
                       "Name=instance-state-name,Values=pending,running,stopping,stopped")
        left += [f"EC2 {i.get('InstanceId')}" for r in d.get("Reservations", []) for i in r.get("Instances", [])]
        d = self.ajson("PVC EBS", "ec2", "describe-volumes", "--filters",
                       "Name=tag-key,Values=kubernetes.io/created-for/pvc/name,ebs.csi.aws.com/cluster",
                       "Name=status,Values=creating,available,in-use,error")          # deleting은 이미 지워지는 중
        left += [f"EBS {v.get('VolumeId')}" for v in d.get("Volumes", []) if not kept("ebs", v.get("VolumeId"))]
        return left

    def cleanup_local(self) -> None:
        if EKS_READ_DIR.is_dir():
            for f in EKS_READ_DIR.iterdir():
                if f.is_file():
                    f.unlink()
        if KUBECONFIG.exists():
            KUBECONFIG.unlink()
        try:
            pid = int(CAFF_PID.read_text().strip())
        except (OSError, ValueError):
            pid = 0
        if pid:
            rc, so, _ = self.run(["ps", "-p", str(pid), "-o", "comm="])
            if rc == 0 and so.strip().endswith("caffeinate"):
                self.run(["kill", str(pid)])
            CAFF_PID.unlink(missing_ok=True)
        try:
            s = json.loads(SESSION.read_text())
        except (OSError, ValueError):
            s = {}
        if s:
            s["ended"] = self.now().isoformat()
            SESSION.write_text(json.dumps(s, ensure_ascii=False))
        self.out("통과: 로컬 정리(Hermes EKS 자격·kubeconfig·잠자기 막기)")

    # ── 켜기(6-3c) ─────────────────────────────────────────
    def session(self) -> Dict[str, Any]:
        try:
            s = json.loads(SESSION.read_text())
        except (OSError, ValueError):
            return {}
        return s if isinstance(s, dict) else {}

    def active_start(self) -> Optional[dt.datetime]:
        s = self.session()
        if not s.get("started") or s.get("ended"):
            return None
        try:
            return dt.datetime.fromisoformat(s["started"])
        except (TypeError, ValueError):
            return None

    def session_line(self) -> str:
        start = self.active_start()
        if not start:
            return "세션: 켜진 기록 없음"
        el = self.now() - start
        note = " → 철거 시작 시각 지남" if el >= TEARDOWN_AT else (" → 철거 준비(3:30에 시작)" if el >= WARN_AT else "")
        return (f"세션: {start.astimezone(KST):%m-%d %H:%M} KST 시작, {int(el.total_seconds() // 3600)}시간 "
                f"{int(el.total_seconds() % 3600 // 60)}분 지남{note}")

    def cred_line(self) -> str:
        """Hermes EKS 자격 만료 시각만 읽는다(값은 읽어 내지 않는다)."""
        try:
            exp = _parse_time(json.loads((EKS_READ_DIR / "credentials.json").read_text())["Expiration"])
        except (OSError, ValueError, KeyError, TypeError):
            return "Hermes EKS 자격: 없음"
        left = int((exp - self.now()).total_seconds() // 60)
        return (f"Hermes EKS 자격: {exp.astimezone(KST):%m-%d %H:%M} KST 만료"
                + (f"(남은 {left}분)" if left > 0 else " → 만료됨, renew"))

    def start_session(self) -> None:
        if self.active_start():
            self.out("통과: 켜진 세션을 이어서 쓴다(시작 시각 그대로)")
            return
        write_private(SESSION, json.dumps({"started": self.now().isoformat()}))
        self.out("통과: 세션 시작 시각 기록")

    def ensure_caffeinate(self) -> str:
        """경고 문장 또는 ''. 잠자기 막기가 안 돼도 켜기는 계속한다(사람을 부르는 바닥 경로는 AWS 안에 있다, 결정 ㉤)."""
        try:
            pid = int(CAFF_PID.read_text().strip())
        except (OSError, ValueError):
            pid = 0
        if pid:
            rc, so, _ = self.run(["ps", "-p", str(pid), "-o", "comm="])
            if rc == 0 and so.strip().endswith("caffeinate"):
                self.out("통과: 잠자기 막기 이미 켜짐")
                return ""
        try:
            pid = self.spawn(list(CAFFEINATE))
        except OSError as e:
            return f"경고: 잠자기 막기(caffeinate) 시작 실패({type(e).__name__}). 노트북이 잠들지 않게 직접 둔다"
        write_private(CAFF_PID, str(pid))
        self.out("통과: 잠자기 막기 시작(caffeinate)")
        return ""

    def role_arn(self, tf: str = "") -> str:
        """환경·파일(없으면 terraform output 값 tf)에서 역할 ARN을 읽고 실습 계정의 그 역할인지 본다. 값은 출력하지 않는다."""
        env = (os.environ.get(ROLE_ARN_ENV) or "").strip()
        try:
            f = ROLE_ARN_FILE.read_text().strip()
        except OSError:
            f = ""
        if env and f and env != f:
            raise Stop(3, f"막음: Hermes 읽기 역할 ARN이 {ROLE_ARN_ENV}와 aws/{ROLE_ARN_FILE.name}에서 다르다. 하나만 둔다")
        arn = env or f or tf
        if tf and arn != tf:
            raise Stop(3, f"막음: Hermes 읽기 역할 ARN({ROLE_ARN_ENV} 또는 aws/{ROLE_ARN_FILE.name})이 terraform output과 다르다")
        if not arn:
            raise Stop(3, f"막음: Hermes 읽기 역할 ARN이 없다. {ROLE_ARN_ENV} 또는 aws/{ROLE_ARN_FILE.name}에 둔다"
                          f"(핵심 인프라 terraform output)")
        m = ROLE_ARN.fullmatch(arn)
        if not m:
            raise Stop(3, f"막음: 역할 ARN 꼴이 arn:aws:iam::<계정>:role/{ROLE_NAME}가 아니다")
        try:
            want = str(json.loads(Path(guard.KEEP).read_text())["account"])
        except (OSError, ValueError, KeyError, TypeError):
            raise Stop(3, "막음: 남겨 둘 것 목록(keep.json)에 account가 없다")
        if m.group(1) != want:
            raise Stop(1, f"막음: 역할 계정(…{m.group(1)[-4:]})이 실습 계정(…{want[-4:]})과 다르다")
        return arn

    def issue(self, arn: str) -> None:
        """역할을 AssumeRole해 credentials.json을 쓴다. 4시간이 거절되면 1시간으로 받는다."""
        name = f"ops-hermes-{self.now():%Y%m%dT%H%M%SZ}"
        for sec in (CRED_SECONDS, CHAIN_SECONDS):
            rc, so, se = self.run(self.aws("sts", "assume-role", "--role-arn", arn, "--role-session-name", name,
                                           "--duration-seconds", str(sec), profile=self.k8s_profile))
            if rc == 0 or sec == CHAIN_SECONDS or "DurationSeconds" not in se:
                break
            self.out("알림: 4시간 자격이 거절됐다(역할 연쇄 1시간 상한 또는 역할 최대 세션). 1시간으로 받는다")
        if rc != 0:
            raise Stop(1, f"막음: Hermes 읽기 역할 AssumeRole 실패({_last(se)})")
        try:
            c = json.loads(so)["Credentials"]
            cred = {k: str(c[k]) for k in CRED_KEYS}
            exp = _parse_time(cred["Expiration"])
        except (ValueError, KeyError, TypeError):
            raise Stop(1, "막음: AssumeRole 결과 형식이 맞지 않는다")
        if not all(cred.values()) or exp <= self.now():
            raise Stop(1, "막음: AssumeRole 결과에 빈 값이 있거나 이미 만료됐다")
        write_private(EKS_READ_DIR / "credentials.json", json.dumps(cred))
        hours = round((exp - self.now()).total_seconds() / 3600, 1)
        self.out(f"통과: Hermes EKS 읽기 자격 → hermes-data/ops-read-eks/ ({exp.astimezone(KST):%m-%d %H:%M} KST 만료, "
                 f"{hours:g}시간)")
        if (exp - self.now()) < dt.timedelta(hours=2):
            self.out("알림: 자격이 짧다. 만료 전에 bin/ops-power.sh renew(세션 0에서 실측해 기록)")

    def write_cluster_files(self) -> None:
        ep, _, pem = self.endpoint_ca()
        write_private(EKS_READ_DIR / "ca.crt", pem)
        write_private(EKS_READ_DIR / "cluster.json", json.dumps(
            {"cluster": self.cluster, "region": REGION, "endpoint": ep, "context": CONTEXT}))

    # ── 명령 ───────────────────────────────────────────────
    def up(self, who=None, tfdir: str = "") -> int:
        if tfdir:
            bad = tf_overrides(tfdir)
            if bad:
                self.out(f"막음: terraform 동작을 바꾸는 설정이 있다({', '.join(bad)}). 빼고 다시 돌린다(다른 state의 값으로 설치할 수 있음)")
                return 3
        code, lines = (guard.check_tf(tfdir, self.profile, **({"who": who} if who else {})) if tfdir
                       else guard.check_account(self.profile, **({"who": who} if who else {})))
        for ln in lines:
            self.out(ln)
        if code != 0:
            return code
        warn = []
        try:
            self.cluster_identity(tfdir)
            inst, tf_arn = None, ""
            if tfdir:
                self.target(tfdir)
                if not self.bound:
                    raise Stop(1, "막음: terraform state에 클러스터 출력이 없다. bin/ops-apply.sh로 먼저 만든다")
                inst = self.installer(types.SimpleNamespace(**globals()), self, tfdir)
                inst.preflight()
                tf_arn = inst.roles[ROLE_NAME]
            arn = self.role_arn(tf_arn)
            if self.cluster_state() == "absent":
                raise Stop(1, f"막음: 클러스터 {self.cluster} 없음(리전 {REGION}). bin/ops-apply.sh로 먼저 만든다")
            status = self.info.get("status")
            if status != "ACTIVE":
                raise Stop(1, f"막음: 클러스터 {self.cluster}이(가) 아직 ACTIVE가 아니다({status or '?'}). 기다린 뒤 다시 up")
            self.endpoint_ca()
            if tf_arn and not ROLE_ARN_FILE.exists():
                write_private(ROLE_ARN_FILE, arn + "\n")                # renew는 tfdir 없이 돈다
            w = self.ensure_caffeinate()
            if w:
                warn.append(w)
            self.start_session()
            self.connect(REACH_WAIT, f"{REACH_WAIT // 60}분 기다렸다. 운영자 접근 항목을 확인하거나 {guard.login_hint(self.k8s_profile)} 뒤 다시 up")
            self.out(f"통과: kubeconfig {KUBECONFIG.name}(context {CONTEXT}), kubectl 연결")
            self.write_cluster_files()
            self.issue(arn)
            if inst:
                inst.install()
                warn += inst.warn
        except Stop as s:
            self.out(str(s))
            if self.active_start():
                self.out(self.session_line())
            return s.code
        except OSError as e:
            self.out(f"막음: 로컬 파일 쓰기 실패({type(e).__name__}). 고친 뒤 다시 up(이어서 한다)")
            return 1
        for w in warn:
            self.out(w)
        self.out(self.session_line())
        self.out(("판정: 켜기 끝" if tfdir else "판정: 켜기 끝, 연결과 자격만(설치는 --tfdir)") + (f"(경고 {len(warn)})" if warn else ""))
        return 0

    def renew(self) -> int:
        try:
            self.cluster_identity()
        except Stop as s:
            self.out(str(s))
            return s.code
        if not self.active_start():
            self.out("막음: 켜진 세션이 없다(bin/ops-power.sh up 먼저)")
            return 1
        if not (EKS_READ_DIR / "cluster.json").exists():
            self.out("막음: hermes-data/ops-read-eks/cluster.json이 없다(bin/ops-power.sh up 먼저)")
            return 1
        try:
            self.issue(self.role_arn())
        except Stop as s:
            self.out(str(s))
            return s.code
        except OSError as e:
            self.out(f"막음: 로컬 파일 쓰기 실패({type(e).__name__}). 지금 자격은 그대로다")
            return 1
        self.out(self.session_line())
        return 0

    def down(self, tfdir: str, skip_evidence: bool, skip_k8s: bool, force_destroy: bool, who=None) -> int:
        bad = tf_overrides(tfdir)
        if bad:
            self.out(f"막음: terraform 동작을 바꾸는 설정이 있다({', '.join(bad)}). 빼고 다시 돌린다"
                     f"(destroy 대상 state나 yes 확인이 바뀔 수 있음)")
            return 3
        code, lines = guard.check_tf(tfdir, self.profile, **({"who": who} if who else {}))
        for ln in lines:
            self.out(ln)
        if code != 0:
            return code
        warn = []
        try:
            self.target(tfdir)
            state = self.cluster_state()
            if state == "exists" and not self.bound:
                raise Stop(1, f"막음: terraform state에 클러스터 출력이 없는데 클러스터 {self.cluster}이(가) 있다. "
                              f"이 tfdir가 만든 클러스터인지 확인할 수 없어 지우지 않는다. tfdir·state 확인")
            if state == "absent":
                self.no_other_cluster()
                self.out(f"건너뜀: 클러스터 {self.cluster} 없음, 리전에 다른 클러스터도 없음(k8s 단계)")
            elif skip_k8s:
                self.out("건너뜀: --skip-k8s(LB·PVC·NodePool을 지우지 않음)")
            else:
                self.cluster_identity(hint="\n로그인할 수 없으면 마지막 수단으로 --skip-k8s(LB·EBS가 남아 destroy가 막힐 수 있음)")
                self.connect()
                self.confirm()
                if skip_evidence:
                    self.out("건너뜀: --skip-evidence(증거 반출)")
                else:
                    self.export_evidence()
                self.stop_argo()
                self.delete_lbs()
                self.delete_namespaces()
                self.delete_nodepools()
            w = self.pause_hc()
            if w:
                warn.append(w)
            left = self.aws_leftovers()
            if left and not force_destroy:
                raise Stop(1, f"막음: AWS에 아직 있음({', '.join(left[:5])}). k8s 정리를 다시 돌리거나 콘솔에서 지운 뒤 다시. "
                              f"그대로 destroy하려면 --force-destroy")
            self.out("통과: 로드밸런서·Karpenter EC2·PVC EBS 0" if not left else f"넘김(--force-destroy): {', '.join(left[:5])}")
        except Stop as s:
            self.out(str(s))
            return s.code
        self.out(f"terraform destroy 시작({tfdir}). 계획을 보고 yes를 친다")
        rc, _, _ = self.run(["terraform", f"-chdir={tfdir}", "destroy"], interactive=True,
                            env={"TF_VAR_environment": "practice"})
        if rc != 0:
            self.out("막음: destroy 실패 또는 취소. 고친 뒤 다시 돌리면 이어서 한다")
            return 1
        self.cleanup_local()
        rc, so, se = self.run([sys.executable, "-B", str(HERE / "aws-residue.py")])
        self.out(evidence.Masker(accounts())((so + se).rstrip()))
        for w in warn:
            self.out(w)
        if rc == 0:
            self.out("판정: 끄기 끝, 잔존 0")
            return 0
        self.out("판정: " + {1: "잔존 있음(위 목록). 지운 뒤 aws-residue.py로 다시 확인", 2: "잔존 없음이지만 조회 불완전"}.get(
            rc, "잔존 점검 실패"))
        return rc if rc in (1, 2) else 3

    def status(self, who=None) -> int:
        code, lines = guard.check_account(self.profile, **({"who": who} if who else {}))
        for ln in lines:
            self.out(ln)
        self.out(self.session_line())
        if self.active_start():
            self.out(self.cred_line())
        if code != 0:
            return code
        try:
            state = self.cluster_state()
            self.out(f"클러스터 {self.cluster}: {'있음' if state == 'exists' else '없음'}")
            if state == "exists" and KUBECONFIG.exists():
                self.out(f"k8s: LB {len(self._lb_left())} · PVC {len(self.kjson('get', 'pvc', '-A')['items'])} · "
                         f"NodeClaim {len(self.kjson('get', 'nodeclaims.karpenter.sh')['items'])}")
        except Stop as e:
            self.out(str(e))
            return e.code
        return 0


def accounts() -> List[str]:
    """가릴 계정 ID: 증거 반출과 같은 목록 + 가드가 쓰는 keep.json(OPS_AWS_KEEP으로 옮겼을 때도)."""
    acc = set(evidence.known_accounts(BASE))
    try:
        acc.add(str(json.loads(Path(guard.KEEP).read_text())["account"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return sorted(acc)


def _last(text: str) -> str:
    return evidence.Masker(accounts())((text.strip().splitlines() or ["?"])[-1])[:160]


def _parse_time(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def main(argv=None, power: Optional[Power] = None, who=None) -> int:
    ap = argparse.ArgumentParser(description="AWS 세션 켜기·끄기(사용자 터미널 전용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("up", "renew"):
        u = sub.add_parser(name)
        u.add_argument("--k8s-profile", default=guard.K8S_PROFILE)
        if name == "up":
            u.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or guard.DEFAULT_PROFILE)
            u.add_argument("--tfdir", default="", help="플랫폼 main 폴더의 terraform/. 있으면 앱·관측까지 설치한다")
    d = sub.add_parser("down")
    d.add_argument("--tfdir", required=True)
    d.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or guard.DEFAULT_PROFILE)
    d.add_argument("--k8s-profile", default=guard.K8S_PROFILE)
    d.add_argument("--skip-evidence", action="store_true")
    d.add_argument("--skip-k8s", action="store_true")
    d.add_argument("--force-destroy", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or guard.DEFAULT_PROFILE)
    a = ap.parse_args(argv)
    p = power or Power(guard.DEFAULT_PROFILE)
    p.profile = getattr(a, "profile", p.profile)
    p.k8s_profile = getattr(a, "k8s_profile", p.k8s_profile)
    if a.cmd == "down":
        return p.down(a.tfdir, a.skip_evidence, a.skip_k8s, a.force_destroy, who)
    if a.cmd == "up":
        return p.up(who, a.tfdir)
    if a.cmd == "renew":
        return p.renew()
    return p.status(who)


if __name__ == "__main__":
    sys.exit(main())
