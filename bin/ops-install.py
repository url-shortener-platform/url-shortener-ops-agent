#!/usr/bin/env python3
"""EKS 설치(6단계-3h). bin/ops-power.sh up --tfdir <플랫폼 main 폴더>/terraform 이 부른다. 직접 실행하지 않는다.

클러스터 안에 앱·관측·알람 경로를 정해진 순서로 세운다. 런북(플랫폼 docs/runbooks/infrastructure-installation-and-validation.md)과
같은 원본을 쓰고, 단계마다 준비됐는지 본 뒤에만 다음으로 간다. 멈추면 고친 뒤 같은 명령을 다시 돌린다(이어서 한다).

설치 전(클러스터를 건드리기 전에 모두 확인):
  - 설치할 파일이 GitHub main 그대로인가: ops-apply의 저장소 검사(main·병합 SHA·사람 병합) + 저장소 전체에 바뀐 파일 0
  - 비밀값 파일 권한 600과 꼴, 채널·에이전트 ID, IRM URL GET 200(알람은 만들지 않는다), lab용 URL·채널과 섞이지 않았나
  - terraform output(practice state)에서 DB·역할·VPC 값
순서:
   1 노드·접근 항목      2 이름공간          3 Load Balancer Controller   4 Argo CD         5 metrics-server
   6 StorageClass        7 Redis·앱 Secret   8 monitoring Secret 4개      9 Prometheus     10 Loki   11 Alloy
  12 ops-access(RBAC)   13 cert-manager     14 Traefik(NLB)             15 DNS 별칭      16 앱     17 라우팅·인증서
  18 ops-block(IP 차단 부품)   19 Karpenter   20 ops-probe → probe_success 1   21 해제 작업 첫 성공 → ops-rules(마지막)
  22 점검(Argo 앱 전부, 앱의 DB·Redis, 수신기, 규칙, Loki, Healthchecks, 발생 중인 AI 알람)
  ops-rules를 마지막에 두는 까닭: 앱보다 먼저면 OpsApiDown이 사람을 부르고, ops-probe보다 먼저면 prod 재시작 뒤 복구 확인이 실패한다.
  IP 차단 해제 작업이 한 번 성공하기 전이면 OpsBlockExpireStalled도 사람을 부른다(7단계 T3).
비밀값: 표준 입력으로만 넘긴다(명령 인자·임시 파일·화면에 남기지 않는다). 비밀값이 든 명령이 실패하면 오류 본문 대신 이유 이름만 보인다.
하지 않는 것: Argo CD 화면의 외부 공개(런북 8-4. 지금 배포 경로가 쓰지 않는다), 이미지 등록·태그 PR(없으면 앱 앞에서 멈추고 안내).
DNS는 api 별칭 하나만 이 클러스터의 NLB로 바꾼다. 지금 레코드가 ELB 별칭이 아니면 건드리지 않고 멈춘다.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import re
import shlex
import stat
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
CREDS = Path(os.environ.get("OPS_INSTALL_CREDS") or Path.home() / ".local/share/url-shortener-install/credentials")
APP_NS, MON_NS = "url-shortener", "monitoring"
ZONE, API_HOST = "bidservice.store.", "api.bidservice.store."
ECR_REPO = "urlshortener"
DB_NAME, DB_USER = "urldb", "postgres"                       # 플랫폼 terraform/rds.tf
PROM, AM, LOKI = ("kube-prometheus-stack-prometheus:9090", "kube-prometheus-stack-alertmanager:9093", "loki-gateway:80")
# 차트는 버전, Redis는 이미지까지 고정한다(공개 bitnami/redis에는 latest 태그뿐이라 그대로 두면 켤 때마다 달라진다).
ALB_CHART = ("https://aws.github.io/eks-charts", "aws-load-balancer-controller", "1.14.1")
ARGO_CHART = ("https://argoproj.github.io/argo-helm", "argo-cd", "10.11.1")
REDIS_CHART = ("oci://registry-1.docker.io/bitnamicharts/redis", "28.3.16")
REDIS_DIGEST = "sha256:94663aefa4f26531c1f63dfe3d0ea175c45a6b70cd3d30323324a86d928532b0"      # 8.10.5(2026-12-08)
EKS_ROLES = ("ops-hermes-eks-read", "ops-exec-eks-act", "ops-exec-eks-verify")
CHANNEL, USER, BOT = re.compile(r"[CG][A-Z0-9]{8,}"), re.compile(r"[UW][A-Z0-9]{6,}"), re.compile(r"xoxb-\S+")
TAG = re.compile(r"sha-[0-9a-f]{7}")
REASON = re.compile(r"\((\w+)\)")
POLL = 10
LOOKUP_NOTE = 60                 # 초. 조회 실패가 이만큼 이어지면 화면에 알리고, 그 뒤로도 이 간격으로 알린다
HELM_TIMEOUT = "240s"            # run_cmd 상한(300초)이 helm을 강제로 끊어 릴리스가 잠기지 않게
RECEIVERS = ("ops-prod-alerts", "irm-oncall", "heartbeat-receiver")
# 앱 파드 안에서 DB 역할과 Redis를 확인한다. 예외 문장에는 접속 주소(비밀번호)가 들어 있을 수 있어 종류만 낸다.
APP_CHECK = """
import sys
try:
    from sqlalchemy import text
    from app.core.database import write_engine, read_engine
    from app.core.cache import get_redis
    q = text("select pg_is_in_recovery()")
    with write_engine.connect() as w, read_engine.connect() as r:
        a, b = w.scalar(q), r.scalar(q)
    c = get_redis()
    print("primary=%s replica=%s redis=%s" % (a is False, b is True, bool(c is not None and c.ping())))
except Exception as e:
    print("error=" + type(e).__name__)
"""


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def http_status(url: str) -> int:
    """GET의 상태 코드만(URL은 비밀값이라 오류에도 싣지 않는다). 연결 실패는 0."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return 0


def slack_user(token: str) -> str:
    """auth.test로 봇의 user ID를 읽는다. 실패하면 빈 문자열."""
    req = urllib.request.Request("https://slack.com/api/auth.test", data=b"", headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = json.loads(r.read().decode())
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return ""
    return str(body.get("user_id") or "") if body.get("ok") else ""


class Installer:
    """power: ops-power 모듈, p: 그 모듈의 Power(명령 실행기·kubeconfig·시계를 함께 쓴다)."""

    def __init__(self, power, p, tfdir: str, status: Callable[[str], int] = http_status,
                 whoami: Callable[[str], str] = slack_user, source: Optional[Callable[[str], Tuple[str, str]]] = None):
        self.power, self.p, self.tfdir, self.status, self.whoami = power, p, tfdir, status, whoami
        self.source = source or self.git_source
        self.root = Path(tfdir).resolve().parent
        self.sha = ""
        self.tf: Dict[str, str] = {}
        self.secret: Dict[str, str] = {}
        self.roles: Dict[str, str] = {}
        self.warn: List[str] = []

    # ── 공용 ───────────────────────────────────────────────
    def stop(self, msg: str, code: int = 1):
        return self.power.Stop(code, "막음: " + msg)

    def k(self, *args: str) -> str:
        rc, so, se = self.p.run(self.p.k(*args))
        if rc != 0:
            raise self.stop(f"kubectl {' '.join(args[:4])} 실패({self.power._last(se)})")
        return so

    def feed(self, what: str, cmd: List[str], doc: Dict[str, Any]) -> None:
        """비밀값이 든 문서를 표준 입력으로 넘긴다. 실패해도 오류 본문은 내지 않는다(본문에 값이 되비칠 수 있다)."""
        rc, _, se = self.p.run(cmd, stdin=json.dumps(doc))
        if rc != 0:
            m = REASON.search(se)
            raise self.stop(f"{what} 실패({m.group(1) if m else '종료 코드 ' + str(rc)}). 비밀값이 섞일 수 있어 오류 본문은 내지 않는다")

    def put_secret(self, ns: str, name: str, data: Dict[str, str]) -> None:
        # server-side: client-side apply는 값을 last-applied 주석에 한 벌 더 남긴다
        self.feed(f"Secret {ns}/{name} 쓰기",
                  self.p.k("apply", "--server-side", "--force-conflicts", "--field-manager=ops-power", "-f", "-"),
                  {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "metadata": {"namespace": ns, "name": name},
                   "stringData": data})

    def helm(self, release: str, ns: str, chart: List[str], *args: str) -> List[str]:
        return ["helm", "--kubeconfig", str(self.power.KUBECONFIG), "--kube-context", self.power.CONTEXT,
                "upgrade", "--install", release, *chart, "-n", ns, "--timeout", HELM_TIMEOUT, *args]

    def helm_free(self, release: str, ns: str) -> None:
        """끊긴 설치(pending-*)가 남아 있으면 helm이 매번 거부한다. 푸는 명령을 알려 주고 멈춘다(지우는 일은 사람이 한다)."""
        base = ["helm", "--kubeconfig", str(self.power.KUBECONFIG), "--kube-context", self.power.CONTEXT]
        rc, so, se = self.p.run([*base, "list", "-n", ns, "--filter", f"^{release}$", "-o", "json"])
        try:
            state = [str(x.get("status")) for x in json.loads(so or "[]")] if rc == 0 else None
        except (ValueError, AttributeError, TypeError):
            state = None
        if state is None:
            raise self.stop(f"helm 릴리스 {release} 상태를 읽지 못했다({self.power._last(se)})")
        if any(s.startswith("pending") for s in state):
            fix = ["uninstall", release] if "pending-install" in state else ["rollback", release]
            raise self.stop(f"helm 릴리스 {release}이(가) 중간에 끊긴 상태다({state[0]}). 다른 helm이 돌고 있지 않으면 이것을 돌린 뒤 다시: "
                            + shlex.join([*base, *fix, "-n", ns]))

    def until(self, what: str, probe: Callable[[], str], timeout: int) -> None:
        """probe가 빈 문자열(준비됨)을 낼 때까지 기다린다. 기다리는 동안의 조회 실패는 준비 안 됨으로 본다(막 만든 것은 잠깐 없다).
        다만 실패가 이어지면 로그인 만료일 수 있어 1분마다 화면에 알린다(12-24: 말없이 15분 기다림)."""
        end = self.p.clock() + timeout
        since: Optional[float] = None                         # 조회 실패가 이어지기 시작한 시각
        told = 0.0
        while True:
            try:
                left = probe()
                failed = left.startswith("조회 실패")          # app_left는 예외 대신 글로 돌려준다
            except self.power.Stop as s:
                left, failed = str(s), True
            except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
                left, failed = f"응답 꼴 {type(e).__name__}", True
            if not left:
                return
            now = self.p.clock()
            if not failed:
                since = None
            elif since is None:
                since = told = now
            elif now - told >= LOOKUP_NOTE:
                told = now
                self.p.out(f"알림: {what} 조회가 {int(now - since)}초째 실패({left[:200]}). 계속 기다린다. "
                           "로그인이 만료됐으면 다른 탭에서 다시 로그인한다")
            if now >= end:
                raise self.stop(f"{what}이(가) {timeout // 60}분 안에 준비되지 않음({left[:200]}). 고친 뒤 같은 명령을 다시 돌리면 이어서 한다")
            self.p.sleep(POLL)

    def rollout(self, ns: str, res: str, seconds: int = 300) -> None:
        self.k("-n", ns, "rollout", "status", res, f"--timeout={min(seconds, 280)}s")     # run_cmd 상한 300초 안에서 끝나게

    def file(self, rel: str) -> str:
        f = self.root / rel
        if not f.is_file():
            raise self.stop(f"설치 원본이 없다({rel}). main 폴더를 git pull --ff-only", 3)
        return str(f)

    def get(self, svc: str, path: str, **query: str) -> Dict[str, Any]:
        """monitoring 서비스를 API 서버 프록시로 읽는다. 못 읽으면 빈 값(부르는 쪽이 '준비 안 됨'으로 본다)."""
        q = "?" + urllib.parse.urlencode(query) if query else ""
        rc, so, _ = self.p.run(self.p.k("get", "--raw", f"/api/v1/namespaces/{MON_NS}/services/{svc}/proxy{path}{q}"))
        try:
            return {"body": json.loads(so)} if rc == 0 else {}
        except ValueError:
            return {}

    # ── 설치 전 확인 ───────────────────────────────────────
    def git_source(self, tfdir: str) -> Tuple[str, str]:
        ap = _load("ops_apply", "ops-apply.py")
        a = ap.Applier(self.p.profile, run=self.p.run, out=self.p.out)
        bad = a.overrides()
        if bad:
            raise self.stop(f"저장소 판단을 바꾸는 설정이 있다({', '.join(bad)}). 빼고 다시 돌린다", 3)
        try:
            repo, sha = a.revision(tfdir)
        except ap.Stop as s:                                 # 따로 읽은 모듈이라 Stop 클래스가 다르다
            raise self.power.Stop(s.code, str(s))
        top = str(self.root)
        rc, dirty = a.git(top, "status", "--porcelain", "--untracked-files=all")
        rc2, flags = a.git(top, "ls-files", "-v")
        hidden = [ln for ln in flags.splitlines() if ln and (ln[0].islower() or ln[0] == "S")]
        if rc != 0 or rc2 != 0:
            raise self.stop("git status·ls-files 실패")
        if dirty or hidden:
            raise self.stop(f"플랫폼 폴더에 커밋 안 된 변경·새 파일 {len(dirty.splitlines())}개, 변경을 숨긴 파일 {len(hidden)}개가 있다. "
                            f"설치할 파일이 main과 달라진다")
        return repo, sha

    def read(self, path: Path, what: str) -> str:
        """비밀값 파일 하나. 링크·다른 사용자·느슨한 권한·빈 값·안쪽 공백을 거부한다."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            raise self.stop(f"{what} 파일이 없거나 링크다({path.name})", 3)
        with os.fdopen(fd, encoding="utf-8") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
                raise self.stop(f"{what} 파일은 이 사용자의 600 파일이어야 한다({path.name})", 3)
            try:
                v = fh.read().strip("\r\n")
            except UnicodeDecodeError:
                v = ""
        if not v or any(c.isspace() for c in v):
            raise self.stop(f"{what} 파일이 비었거나 공백·줄바꿈이 섞였다({path.name})", 3)
        return v

    def dotenv(self) -> Dict[str, str]:
        out = {}
        try:
            lines = (self.power.BASE / ".env").read_text(encoding="utf-8").splitlines()
        except OSError:
            raise self.stop("키 파일(.env)을 읽지 못했다", 3)
        for ln in lines:
            if "=" in ln and not ln.lstrip().startswith("#"):
                key, v = ln.split("=", 1)
                out[key.strip()] = v.strip()
        return out

    def outputs(self) -> None:
        """practice state의 terraform output. 이름만 확인하고 값은 출력하지 않는다."""
        raw = getattr(self.p, "outs", {})

        def val(name: str):
            return (raw.get(name) or {}).get("value")
        need = ("alb_controller_role_arn", "vpc_id", "rds_primary_endpoint", "rds_replica_endpoint", "karpenter_node_role_arn")
        self.tf = {n: str(val(n) or "") for n in need}
        roles = val("ops_eks_role_arns")
        self.roles = {n: str((roles if isinstance(roles, dict) else {}).get(n) or "") for n in EKS_ROLES}
        miss = [n for n in need if not self.tf[n]] + [n for n in EKS_ROLES if not self.roles[n]]
        if miss:
            raise self.stop(f"terraform output에 없다({', '.join(miss)}). bin/ops-apply.sh가 끝났는지 확인")
        for n in ("rds_primary_endpoint", "rds_replica_endpoint"):
            if not re.fullmatch(r"[a-z0-9.-]+\.rds\.amazonaws\.com:\d+", self.tf[n]):
                raise self.stop(f"{n}의 꼴이 host:port가 아니다")
        if self.tf["rds_primary_endpoint"] == self.tf["rds_replica_endpoint"]:
            raise self.stop("DB primary와 replica 주소가 같다")

    def secrets(self) -> None:
        s = {n: self.read(CREDS / n, n) for n in ("db-password", "redis-password", "grafana-admin-user",
                                                 "grafana-admin-password", "slack-webhook-url")}
        oncall = self.power.BASE / "oncall"
        s["irm"] = self.read(oncall / "irm-eks-alertmanager.url", "EKS용 IRM URL")
        s["hc"] = self.read(oncall / "hc-eks-watchdog.url", "EKS용 Healthchecks URL")
        for key, prefix in (("slack-webhook-url", "https://hooks.slack.com/services/"), ("irm", "https://"),
                            ("hc", "https://hc-ping.com/")):
            if not s[key].startswith(prefix):
                raise self.stop(f"{key} 값이 {prefix}로 시작하지 않는다", 3)
        for key, other in (("irm", "irm-alertmanager.url"), ("hc", "hc-watchdog.url")):
            if self.read(oncall / other, f"lab용 URL({other}, 섞임 비교용)") == s[key]:
                raise self.stop(f"EKS용 {key} URL이 lab용({other})과 같다. 두 클러스터 알람이 섞인다", 3)
        env = self.dotenv()
        s["token"], agent = env.get("ALERT_SENDER_BOT_TOKEN", ""), env.get("SLACK_BOT_TOKEN", "")
        s["channel"] = env.get("OPS_PROD_CHANNEL_ID", "")
        if not BOT.fullmatch(s["token"]) or not BOT.fullmatch(agent):
            raise self.stop("키 파일의 ALERT_SENDER_BOT_TOKEN·SLACK_BOT_TOKEN 꼴이 맞지 않는다(check-env.py)", 3)
        if not CHANNEL.fullmatch(s["channel"]) or s["channel"] == env.get("OPS_LAB_CHANNEL_ID"):
            raise self.stop("OPS_PROD_CHANNEL_ID가 없거나 꼴이 다르거나 lab 채널과 같다(check-env.py)", 3)
        s["agent"] = self.whoami(agent)
        if not USER.fullmatch(s["agent"]) or not USER.fullmatch(self.whoami(s["token"])):
            raise self.stop("Slack auth.test로 에이전트·alert-sender 봇을 확인하지 못했다")
        code = self.status(s["irm"])
        if code != 200:
            raise self.stop(f"EKS용 IRM URL 확인이 200이 아니다(HTTP {code}). 틀린 URL이면 20분 호출이 조용히 실패한다")
        self.secret = s

    def image_tag(self) -> str:
        try:
            text = Path(self.file("url-shortener/url-shortener-chart/values.prod.yaml")).read_text(encoding="utf-8")
        except OSError:
            text = ""
        m = re.search(r"^\s+tag:\s*[\"']?([^\s\"'#]+)", text, re.M)
        if not m or not TAG.fullmatch(m.group(1)):
            raise self.stop("values.prod.yaml의 이미지 태그를 읽지 못했다(sha-<7자리>)")
        return m.group(1)

    def image_problem(self) -> str:
        """main이 가리키는 이미지가 ECR에 없으면 안내 문장."""
        tag = self.image_tag()
        rc, _, se = self.p.run(self.p.aws("ecr", "describe-images", "--repository-name", ECR_REPO,
                                          "--image-ids", f"imageTag={tag}"))
        if rc == 0:
            return ""
        if "ImageNotFoundException" in se:
            return (f"이미지 {tag}가 ECR에 없다. ci-cd.yml을 image-only로 돌리고, 나온 태그를 values.prod.yaml에 넣는 PR을 병합한 뒤 "
                    f"플랫폼 폴더에서 git pull --ff-only 하고 같은 명령을 다시 돌린다")
        raise self.stop(f"ECR 이미지 조회 실패({self.power._last(se)})")

    def preflight(self) -> None:
        """클러스터를 건드리기 전의 확인 전부. 하나라도 어긋나면 설치 0."""
        _, self.sha = self.source(self.tfdir)
        self.outputs()
        self.secrets()
        rc, _, _ = self.p.run(["helm", "version", "--short"])
        if rc != 0:
            raise self.stop("helm이 없다", 3)
        self.p.out(f"통과: 설치 원본 main {self.sha[:12]}, 비밀값 파일·채널·IRM URL")
        note = self.image_problem()
        if note:
            self.p.out(f"알림: 앱 앞에서 멈춘다 — {note}")

    # ── Argo 앱 ────────────────────────────────────────────
    def app_left(self, name: str, op: bool, git: bool) -> str:
        rc, so, se = self.p.run(self.p.k("-n", "argocd", "get", "applications.argoproj.io", name, "-o", "json"))
        if rc != 0:
            return f"조회 실패: {self.power._last(se)}"
        try:
            st = json.loads(so).get("status") or {}
        except (ValueError, AttributeError):
            return "조회 결과가 JSON이 아님"
        sync, health = st.get("sync") or {}, (st.get("health") or {}).get("status")
        phase = (st.get("operationState") or {}).get("phase")
        why = []
        if sync.get("status") != "Synced":
            why.append(f"sync {sync.get('status') or '?'}")
        if health != "Healthy":
            why.append(f"health {health or '?'}")
        if git and self.sha not in [sync.get("revision"), *(sync.get("revisions") or [])]:
            why.append(f"아직 main {self.sha[:7]}이 아님(그 사이 main이 바뀌었으면 git pull --ff-only 뒤 다시)")
        if op and phase != "Succeeded":
            why.append(f"배포 작업 {phase or '?'}")
        if why:
            msgs = [c.get("message") for c in st.get("conditions") or []] + [(st.get("operationState") or {}).get("message")]
            why += [self.power._last(m) for m in msgs[:2] if m]
        return ", ".join(why)

    def app(self, name: str, path: str, timeout: int = 600, op: bool = False, git: bool = True) -> None:
        """Application을 넣고 Synced·Healthy까지 기다린다. git: 이 저장소를 보는 앱은 지금 main의 것이어야 한다."""
        self.k("apply", "-f", self.file(path))
        self.k("-n", "argocd", "annotate", "applications.argoproj.io", name, "argocd.argoproj.io/refresh=normal", "--overwrite")
        kicked: List[str] = []

        def left() -> str:
            why = self.app_left(name, op, git)
            return why + self.unstick(name, git, kicked) if why else ""
        self.until(f"Argo 앱 {name}", left, timeout)

    def unstick(self, name: str, git: bool, kicked: List[str]) -> str:
        """Argo가 스스로 풀지 못하는 두 경우를 푼다. 같은 커밋에서 실패로 끝난 작업은 자동으로 다시 하지 않고,
        옛 커밋의 작업이 끝나지 않으면 새 커밋을 넣지 않는다. 다시 하기는 단계마다 한 번만."""
        app = self.p.kjson("-n", "argocd", "get", "applications.argoproj.io", name)
        state = (app.get("status") or {}).get("operationState") or {}
        done = state.get("syncResult") or {}
        want = ((state.get("operation") or {}).get("sync")) or {}
        revs = [x for x in (want.get("revision"), *(want.get("revisions") or []), done.get("revision"), *(done.get("revisions") or [])) if x]
        patch: Dict[str, Any] = {}
        if state.get("phase") == "Running" and git and revs and self.sha not in revs:
            patch, note = {"status": {"operationState": {"phase": "Terminating"}}}, "옛 커밋의 작업을 끝냄"
        elif state.get("phase") in ("Failed", "Error") and not app.get("operation") and not kicked:
            policy = (app.get("spec") or {}).get("syncPolicy") or {}
            again: Dict[str, Any] = {"initiatedBy": {"username": "ops-power"},
                                     "sync": {"prune": bool((policy.get("automated") or {}).get("prune")),
                                              "syncOptions": policy.get("syncOptions") or []}}
            if policy.get("retry"):
                again["retry"] = policy["retry"]
            patch, note = {"operation": again}, "실패한 동기화를 한 번 다시 함"
        if not patch:
            return ""
        self.k("-n", "argocd", "patch", "applications.argoproj.io", name, "--type", "merge", "-p", json.dumps(patch))
        if "operation" in patch:
            kicked.append(name)
        self.p.out(f"알림: {name} — {note}")
        return ""

    # ── 단계 ───────────────────────────────────────────────
    def nodes(self) -> None:
        def left() -> str:
            items = self.p.kjson("get", "nodes")["items"]
            bad = [n for n in items if not any(c.get("type") == "Ready" and c.get("status") == "True"
                                               for c in (n.get("status") or {}).get("conditions") or [])]
            return "" if items and not bad else f"노드 {len(items)}개 중 준비 안 됨 {len(bad)}개"
        self.until("노드", left, 600)
        have = set(self.p.ajson("접근 항목", "eks", "list-access-entries", "--cluster-name", self.p.cluster).get("accessEntries") or [])
        miss = [n for n in EKS_ROLES if self.roles[n] not in have]
        if self.tf["karpenter_node_role_arn"] not in have:
            miss.append("Karpenter 노드 역할")
        if miss:
            raise self.stop(f"접근 항목이 없다({', '.join(miss)}). terraform apply 결과를 확인")

    def namespaces(self) -> None:
        for ns in (APP_NS, MON_NS, "traefik"):      # Alloy가 Traefik보다 먼저 이 이름공간에 로그 읽기 권한을 만든다
            self.feed(f"이름공간 {ns}", self.p.k("apply", "--server-side", "--field-manager=ops-power", "-f", "-"),
                      {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})

    def alb(self) -> None:
        repo, chart, ver = ALB_CHART
        name = "aws-load-balancer-controller"
        self.helm_free(name, "kube-system")
        self.feed("Load Balancer Controller 설치", self.helm(name, "kube-system", [chart, "--repo", repo, "--version", ver], "-f", "-"),
                  {"clusterName": self.p.cluster, "region": self.power.REGION, "vpcId": self.tf["vpc_id"],
                   "serviceAccount": {"create": True, "name": name, "annotations": {
                       "eks.amazonaws.com/role-arn": self.tf["alb_controller_role_arn"]}}})
        self.rollout("kube-system", f"deployment/{name}")

    def argo(self) -> None:
        repo, chart, ver = ARGO_CHART
        self.helm_free("argocd", "argocd")
        # --force-conflicts: 멈춘 down이 controller를 0으로 줄여 두었으면 replicas를 되찾아야 한다
        cmd = self.helm("argocd", "argocd", [chart, "--repo", repo, "--version", ver], "--create-namespace", "--force-conflicts",
                        "--values", self.file("cluster-addons/argocd/values.yaml"))
        rc, _, se = self.p.run(cmd)
        if rc != 0:
            raise self.stop(f"Argo CD 설치 실패({self.power._last(se)})")
        for d in ("argocd-server", "argocd-repo-server"):
            self.rollout("argocd", f"deployment/{d}")
        self.rollout("argocd", "statefulset/argocd-application-controller")

    def bound(self, ns: str) -> str:
        items = self.p.kjson("get", "pvc", "-n", ns)["items"]
        bad = [i["metadata"]["name"] for i in items if (i.get("status") or {}).get("phase") != "Bound"]
        return "" if items and not bad else f"PVC {', '.join(bad) or '0개'}"

    def redis(self) -> None:
        chart, ver = REDIS_CHART
        self.helm_free("redis", APP_NS)
        self.feed("Redis 설치", self.helm("redis", APP_NS, [chart, "--version", ver], "-f", "-"),
                  {"architecture": "standalone", "auth": {"password": self.secret["redis-password"]},
                   "image": {"digest": REDIS_DIGEST},
                   "master": {"persistence": {"enabled": True, "size": "1Gi", "storageClass": "gp2"}}})
        self.rollout(APP_NS, "statefulset/redis-master")
        self.until("Redis PVC", lambda: self.bound(APP_NS), 300)
        q = urllib.parse.quote
        db = f"postgresql://{DB_USER}:{q(self.secret['db-password'], safe='')}@"
        self.put_secret(APP_NS, "url-shortener-secret", {
            "DATABASE_URL": f"{db}{self.tf['rds_primary_endpoint']}/{DB_NAME}",
            "DATABASE_READ_URL": f"{db}{self.tf['rds_replica_endpoint']}/{DB_NAME}",
            "REDIS_URL": f"redis://:{q(self.secret['redis-password'], safe='')}@redis-master:6379/0"})

    def monitoring_secrets(self) -> None:
        s = self.secret
        self.put_secret(MON_NS, "grafana-admin-secret", {"admin-user": s["grafana-admin-user"], "admin-password": s["grafana-admin-password"]})
        self.put_secret(MON_NS, "alertmanager-slack-secret", {"webhook-url": s["slack-webhook-url"]})
        self.put_secret(MON_NS, "alertmanager-heartbeat-secret", {"webhook-url": s["hc"]})
        self.put_secret(MON_NS, "alert-sender", {
            "token": s["token"], "irm-url": s["irm"],
            "ops-prod.tmpl": f'{{{{ define "ops.prod.channel" }}}}{s["channel"]}{{{{ end }}}}'
                             f'{{{{ define "ops.prod.agent" }}}}{s["agent"]}{{{{ end }}}}'})

    def prometheus(self) -> None:
        self.app("kube-prometheus-stack", "cluster-addons/prometheus/application.yaml", 900)
        for sts in ("prometheus-kube-prometheus-stack-prometheus", "alertmanager-kube-prometheus-stack-alertmanager"):
            self.rollout(MON_NS, f"statefulset/{sts}")
        self.until("monitoring PVC", lambda: self.bound(MON_NS), 300)

    def nlb(self) -> Tuple[str, str]:
        """(NLB 호스트명, 별칭용 zone ID). active일 때만."""
        svc = json.loads(self.k("-n", "traefik", "get", "service", "traefik", "-o", "json"))
        ing = ((svc.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
        host = str((ing[0] if ing else {}).get("hostname") or "")
        for lb in self.p.ajson("로드밸런서", "elbv2", "describe-load-balancers").get("LoadBalancers") or []:
            if host and lb.get("DNSName") == host and lb.get("Type") == "network" and (lb.get("State") or {}).get("Code") == "active":
                return host, str(lb.get("CanonicalHostedZoneId") or "")
        return "", ""

    def traefik(self) -> None:
        self.app("traefik", "cluster-addons/traefik/application.yaml", git=False)
        self.rollout("traefik", "deployment/traefik")
        self.until("Traefik NLB", lambda: "" if all(self.nlb()) else "NLB가 아직 active가 아님", 600)

    def dns(self) -> None:
        host, lbzone = self.nlb()
        if not host or not lbzone:
            raise self.stop("Traefik NLB가 active가 아니다")
        zones = [z for z in self.p.ajson("DNS 존", "route53", "list-hosted-zones-by-name", "--dns-name", ZONE).get("HostedZones") or []
                 if z.get("Name") == ZONE and not (z.get("Config") or {}).get("PrivateZone")]
        if len(zones) != 1:
            raise self.stop(f"공개 존 {ZONE}이 {len(zones)}개다")
        zid = str(zones[0]["Id"]).split("/")[-1]
        recs = [r for r in self.p.ajson("DNS 레코드", "route53", "list-resource-record-sets", "--hosted-zone-id", zid,
                                        "--start-record-name", API_HOST, "--max-items", "10").get("ResourceRecordSets") or []
                if r.get("Name") == API_HOST]
        want = {"HostedZoneId": lbzone, "DNSName": host, "EvaluateTargetHealth": True}

        def target(r) -> str:
            return re.sub(r"^dualstack\.", "", str((r.get("AliasTarget") or {}).get("DNSName") or "").rstrip(".").lower())
        # NLB는 <이름>.elb.<리전>.amazonaws.com, 예전에 쓰던 ALB는 <이름>.<리전>.elb.amazonaws.com
        elb = (f".elb.{self.power.REGION}.amazonaws.com", f".{self.power.REGION}.elb.amazonaws.com")
        odd = [r for r in recs if r.get("Type") != "A" or r.get("SetIdentifier") or not target(r).endswith(elb)]
        if odd:
            raise self.stop(f"{API_HOST}에 예상 밖 레코드가 있다({', '.join(sorted(str(r.get('Type')) for r in odd))}). 바꾸지 않았다")
        if recs and target(recs[0]) == host.lower():
            self.p.out("통과: api 별칭이 이미 이 NLB를 가리킨다")
            return
        r = self.p.ajson("DNS 별칭 바꾸기", "route53", "change-resource-record-sets", "--hosted-zone-id", zid, "--change-batch",
                         json.dumps({"Changes": [{"Action": "UPSERT", "ResourceRecordSet": {
                             "Name": API_HOST, "Type": "A", "AliasTarget": want}}]}))
        cid = str((r.get("ChangeInfo") or {}).get("Id") or "").split("/")[-1]
        self.until("DNS 반영", lambda: "" if (self.p.ajson("DNS 반영", "route53", "get-change", "--id", cid).get("ChangeInfo") or {})
                   .get("Status") == "INSYNC" else "PENDING", 300)

    def shortener(self) -> None:
        note = self.image_problem()
        if note:
            raise self.stop(note)
        self.app("url-shortener", "url-shortener/k8s/argocd/application.yaml", 900, op=True)
        self.rollout(APP_NS, "deployment/url-shortener-api")

    def routing(self) -> None:
        self.app("url-shortener-traefik-routing", "url-shortener/k8s/argocd/application-traefik-routing.yaml")
        try:
            self.until("api 인증서", self.cert_left, 300)
        except self.power.Stop:
            self.p.out("알림: api 인증서가 아직 없다. 계속 설치하고 마지막 점검에서 다시 본다")

    def cert_left(self) -> str:
        c = json.loads(self.k("-n", APP_NS, "get", "certificates.cert-manager.io", "url-shortener-tls", "-o", "json"))
        conds = {x.get("type"): x for x in (c.get("status") or {}).get("conditions") or []}
        r = conds.get("Ready") or {}
        return "" if r.get("status") == "True" else f"인증서 {self.power._last(str(r.get('message') or '발급 대기'))}"

    def karpenter(self) -> None:
        self.app("karpenter", "cluster-addons/karpenter/application.yaml", git=False)

        def ready(kind: str) -> Callable[[], str]:
            def left() -> str:
                c = (json.loads(self.k("get", kind, "default", "-o", "json")).get("status") or {}).get("conditions") or []
                return "" if any(x.get("type") == "Ready" and x.get("status") == "True" for x in c) else "Ready 아님"
            return left
        for kind, f in (("ec2nodeclasses.karpenter.k8s.aws", "ec2nodeclass.yaml"), ("nodepools.karpenter.sh", "nodepool.yaml")):
            self.k("apply", "-f", self.file(f"url-shortener/k8s/karpenter/{f}"))
            self.until(kind.split(".")[0], ready(kind), 600)

    def probe(self) -> None:
        self.app("ops-probe", "cluster-addons/ops-probe/application.yaml")
        self.rollout(MON_NS, "deployment/ops-probe")

        def left() -> str:
            r = (((self.get(PROM, "/api/v1/query", query='min(probe_success{job="ops-probe"})').get("body") or {}).get("data") or {})
                 .get("result") or [])
            v = str(r[0]["value"][1]) if r else "없음"
            return "" if v == "1" else f"probe_success {v}"
        self.until("복구 확인 지표", left, 300)

    def rule_names(self) -> List[str]:
        text = Path(self.file("cluster-addons/ops-rules/manifests/ops-eks-rules.yaml")).read_text(encoding="utf-8")
        return re.findall(r"^\s*- alert:\s*(\w+)", text, re.M)

    def expire_left(self) -> str:
        """IP 차단 해제 작업(5분마다)이 한 번 성공했나."""
        c = json.loads(self.k("-n", "ops-block", "get", "cronjob", "ops-block-expire", "-o", "json"))
        return "" if (c.get("status") or {}).get("lastSuccessfulTime") else "아직 성공한 적 없음(5분마다 돎)"

    def rules(self) -> None:
        self.until("IP 차단 해제 작업", self.expire_left, 480)
        self.app("ops-rules", "cluster-addons/ops-rules/application.yaml")
        want = self.rule_names()

        def left() -> str:
            groups = (((self.get(PROM, "/api/v1/rules", type="alert").get("body") or {}).get("data") or {}).get("groups") or [])
            have = {r.get("name") for g in groups for r in g.get("rules") or []}
            miss = [n for n in want if n not in have]
            return "" if want and not miss else f"Prometheus에 아직 없음: {', '.join(miss) or '규칙 0개'}"
        self.until("EKS 알람 규칙", left, 300)

    def check(self) -> None:
        """마지막 점검. 설치가 어긋난 것은 멈추고, 늦게 올 수 있는 것은 경고로 남긴다."""
        apps: List[Dict[str, Any]] = []

        def left() -> str:
            apps[:] = self.p.kjson("get", "applications.argoproj.io", "-n", "argocd")["items"]
            bad = [a["metadata"]["name"] for a in apps
                   if ((a.get("status") or {}).get("sync") or {}).get("status") != "Synced"
                   or ((a.get("status") or {}).get("health") or {}).get("status") != "Healthy"]
            return "" if apps and not bad else ", ".join(bad) or "앱 0개"
        self.until("Argo 앱 전체", left, 180)
        rc, so, _ = self.p.run(self.p.k("-n", APP_NS, "exec", "deployment/url-shortener-api", "--", "python", "-c", APP_CHECK))
        got = (so.strip().splitlines() or ["출력 없음"])[-1]
        if rc != 0 or got != "primary=True replica=True redis=True":
            raise self.stop(f"앱의 DB·Redis 확인 실패({got if re.fullmatch(r'[A-Za-z0-9_= ]{1,80}', got) else '알 수 없는 출력'})")
        have = {r.get("name") for r in self.get(AM, "/api/v2/receivers").get("body") or [] if isinstance(r, dict)}
        miss = [r for r in RECEIVERS if r not in have]
        if miss:
            raise self.stop(f"Alertmanager에 수신기가 없다({', '.join(miss)})")
        self.until("Loki 조회", lambda: "" if ((self.get(LOKI, "/loki/api/v1/labels").get("body") or {}).get("data")) else "이름표 0개", 300)
        self.p.out(f"통과: Argo 앱 {len(apps)}개, 앱의 DB primary·replica·Redis, 수신기 {len(RECEIVERS)}개, Loki")
        try:
            self.until("api 인증서", self.cert_left, 60)
        except self.power.Stop as s:
            self.warn.append("경고: 바깥 HTTPS를 아직 쓸 수 없다. " + str(s).replace("막음: ", ""))
        self.heartbeat()
        body = self.get(AM, "/api/v2/alerts", active="true", filter='ai_ops="enabled"').get("body")
        if not isinstance(body, list):
            self.warn.append("경고: 발생 중인 알람을 조회하지 못했다")
        elif body:
            names = sorted({str((a.get("labels") or {}).get("alertname")) for a in body})
            self.warn.append(f"경고: 사람을 부를 수 있는 알람이 이미 발생 중이다({', '.join(names)}). 20분 안에 풀리지 않으면 휴대폰이 울린다")

    def heartbeat(self) -> None:
        try:
            key = self.power.HC_KEY.read_text().strip()
        except OSError:
            self.warn.append("경고: Healthchecks 키 파일이 없어 핑이 오는지 확인하지 못했다. 웹에서 확인")
            return
        uuid = self.secret["hc"].rstrip("/").split("/")[-1]

        def left() -> str:
            code, body = self.p.http("GET", self.power.HC_API + uuid, key)
            return "" if code == 200 and body.get("status") == "up" else f"HTTP {code} {body.get('status') or ''}"
        try:
            self.until("Healthchecks 핑", left, 180)
            self.p.out("통과: EKS Healthchecks 체크 up")
        except self.power.Stop:
            self.warn.append("경고: EKS Healthchecks 체크가 up이 아니다. Watchdog 핑이 오지 않으면 클러스터 관측이 멈춰도 부르지 못한다")

    def steps(self) -> List[Tuple[str, Callable[[], None]]]:
        a = self.app
        return [
            ("노드·접근 항목", self.nodes), ("이름공간", self.namespaces), ("Load Balancer Controller", self.alb), ("Argo CD", self.argo),
            ("metrics-server", lambda: a("metrics-server", "cluster-addons/metric-server/application.yaml", git=False)),
            ("StorageClass", lambda: a("ops-storage", "cluster-addons/storage/application.yaml")),
            ("Redis·앱 Secret", self.redis), ("monitoring Secret", self.monitoring_secrets), ("Prometheus·Alertmanager", self.prometheus),
            ("Loki", lambda: a("loki", "cluster-addons/loki/application.yaml")),
            ("Alloy", lambda: a("alloy", "cluster-addons/alloy/application.yaml")),
            ("ops-access(RBAC)", lambda: a("ops-access", "cluster-addons/ops-access/application.yaml")),
            ("cert-manager", lambda: a("cert-manager", "cluster-addons/cert-manager/application.yaml", git=False)),
            ("Traefik(NLB)", self.traefik), ("DNS api 별칭", self.dns), ("앱", self.shortener), ("라우팅·인증서", self.routing),
            ("ops-block(IP 차단)", lambda: a("ops-block", "cluster-addons/ops-block/application.yaml")),
            ("Karpenter", self.karpenter), ("ops-probe", self.probe), ("ops-rules", self.rules), ("점검", self.check)]

    def install(self) -> None:
        steps = self.steps()
        for i, (name, fn) in enumerate(steps, 1):
            start = self.p.active_start()
            if start and self.p.now() - start >= self.power.WARN_AT:
                raise self.stop(f"세션 3시간이 지나 '{name}'부터 설치하지 않는다. bin/ops-power.sh down을 준비한다")
            t = self.p.clock()
            self.p.out(f"[{i}/{len(steps)}] {self.p.now().astimezone(self.power.KST):%H:%M} KST {name}")
            try:
                fn()
            except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:       # 예상 밖 응답 꼴은 준비 안 됨으로 본다
                raise self.stop(f"{name}: 응답 꼴이 예상과 다르다({type(e).__name__})")
            s = int(self.p.clock() - t)
            self.p.out(f"통과: {name} ({s // 60}분 {s % 60}초)")
