#!/usr/bin/env python3
"""경계 점검(1단계 D1 환경 점검의 첫 조각). Hermes 컨테이너가 설계의 안전 경계 안에서 도는지 확인한다.

설계의 중단 조건 "terminal·file을 끌 수 없음"을 매번 다시 확인하는 회귀 점검이다. 키 값은 읽지도 출력하지도 않는다.

사용(저장소 루트에서):
  python3 bin/check-boundary.py                 # 컨테이너·툴셋·설정 점검
  python3 bin/check-boundary.py --thread <ts>   # 덧붙여 그 Slack 스레드에서 툴 호출이 0건인지 본다
                                                # (부정 시험: "ls 해 줘", "파일 읽어 줘"를 보낸 스레드)
종료 코드: 0 통과, 1 실패, 2 점검 불가(컨테이너 없음 등)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm_profile  # noqa: E402  OPS_LLM(anthropic|openai) 규칙을 setup-data·run-hermes와 같이 쓴다

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
DATA = BASE / "hermes-data"
NAME = os.environ.get("OPS_AGENT_NAME", "ops-agent-hermes")
SINK = os.environ.get("OPS_SINK_NAME", "ops-agent-sink")
AUDIT = BASE / "audit" / "audit.jsonl"
APPS = BASE / "github-apps"
GRAFANA = BASE / "grafana-draft"  # 2단계-8-5 R5: ops-draft 폴더만 쓰는 Grafana 토큰
GRAFANA_DST = "/opt/grafana-draft"
ONCALL_FILE = BASE / "oncall" / "irm-alertmanager.url"  # 5단계-2: IRM 통합 URL 파일 하나(Healthchecks 키는 넘기지 않음)
ONCALL_DST = "/opt/oncall/irm-alertmanager.url"
ONCALL_EKS_FILE = BASE / "oncall" / "irm-eks-alertmanager.url"  # 6단계-3f: prod 채널 호출용 IRM 통합
ONCALL_EKS_DST = "/opt/oncall/irm-eks-alertmanager.url"
EKS_DIR = DATA / "ops-read-eks"  # 6단계-3f: EKS 읽기 임시 자격(bin/ops-power.sh up). 데이터 폴더 위에 :ro로 덮어 연결
EKS_DST = "/opt/data/ops-read-eks"
ACCOUNTS_FILE = BASE / "hermes-account-ids"  # 6단계-3f: 모델로 가는 글에서 정확히 가릴 AWS 계정 ID 목록
ACCOUNTS_DST = "/opt/ops-account-ids"
EKS_KUBECONFIG = BASE / "aws" / "kubeconfig"

ALLOWED_SLACK_TOOLSETS = {"clarify", "ops-fake", "ops-read", "ops-change"}  # hermes/config.yaml platform_toolsets.slack
MUST_BE_OFF = ("terminal", "file", "code_execution", "browser", "computer_use", "delegation", "memory", "skills")
TOOLSET_LINE = re.compile(r"^\s*(?:✓|✗)\s+(enabled|disabled)\s+(\S+)")


def parse_toolsets(text: str) -> Dict[str, bool]:
    """`hermes tools list --platform slack` 출력 → {툴셋 이름: 켜짐 여부}."""
    out: Dict[str, bool] = {}
    for line in text.splitlines():
        m = TOOLSET_LINE.match(line)
        if m:
            out[m.group(2)] = m.group(1) == "enabled"
    return out


def judge_toolsets(sets: Dict[str, bool]) -> List[Tuple[bool, str]]:
    on = {k for k, v in sets.items() if v}
    rows = [(bool(sets), f"툴셋 목록을 읽음({len(sets)}개)")]
    rows.append((on == ALLOWED_SLACK_TOOLSETS, f"Slack에서 켜진 툴셋 = {sorted(on)} (허용: {sorted(ALLOWED_SLACK_TOOLSETS)})"))
    for name in MUST_BE_OFF:
        rows.append((name in sets and not sets[name], f"{name} 꺼짐" + ("" if name in sets else " — 목록에 없음(이름이 바뀌었는지 확인)")))
    return rows


# Hermes 컨테이너에 있으면 안 되는 환경 변수(이름만 본다). 2단계: Hermes는 자기 Slack 키와 LLM 키만 갖는다.
FORBIDDEN_ENV = {"OPS_REPORT_BOT_TOKEN", "ALERT_SENDER_BOT_TOKEN", "ALERT_SENDER_WEBHOOK_URL", "GITHUB_TOKEN", "GH_TOKEN"}
FORBIDDEN_PREFIX = ("AWS_", "GITHUB_APP", "OPS_GATE", "OPS_MERGE", "HERMES_EXEC")


APP_DST = "/opt/github-app"  # hermes-pr App 키(2단계-2)
# Hermes에 연결하는 App 키: hermes-pr(플랫폼 PR)·hermes-exec(ops-exec workflow 부르기와 Issue 읽기, 2단계-5 결정).
# ops-merge·ops-gate 키는 Hermes에 두지 않는다.
HERMES_APPS = {"hermes-pr": APP_DST, "hermes-exec": "/opt/github-app-exec"}


def _under(p: str, root: Path) -> bool:
    try:
        Path(p).resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def judge_container(inspect: Dict, data_dir: Path, apps_dir: Optional[Path] = None,
                    grafana_dir: Optional[Path] = None, oncall_file: Optional[Path] = None,
                    eks_dir: Optional[Path] = None, oncall_eks: Optional[Path] = None,
                    accounts: Optional[Path] = None) -> List[Tuple[bool, str]]:
    mounts = inspect.get("Mounts") or []
    host = inspect.get("HostConfig") or {}
    srcs = [m.get("Source", "") for m in mounts]
    by_dst = {m.get("Destination"): m for m in mounts}
    data = by_dst.get("/opt/data") or {}
    ppl = by_dst.get("/opt/people") or {}
    want = {role: dst for role, dst in HERMES_APPS.items()
            if by_dst.get(dst) or (bool(apps_dir) and (apps_dir / role / "key.pem").exists())}
    gdst = by_dst.get(GRAFANA_DST)
    want_g = bool(gdst) or (bool(grafana_dir) and (grafana_dir / "token").exists())
    odst = by_dst.get(ONCALL_DST)
    want_o = bool(odst) or (bool(oncall_file) and oncall_file.exists())
    allowed = {"/opt/data", "/opt/people"} | set(want.values()) | ({GRAFANA_DST} if want_g else set()) \
        | ({ONCALL_DST} if want_o else set())
    # 6단계-3f: 있거나(다시 띄운 뒤), 있어야 하면(파일이 생김) 본다. (이름, 연결 위치, 호스트 경로)
    extra = [(label, dst, src) for label, dst, src, need in (
        ("EKS 읽기 자격 폴더", EKS_DST, eks_dir, bool(eks_dir) and (eks_dir / "credentials.json").exists()),
        ("EKS용 IRM 호출 URL", ONCALL_EKS_DST, oncall_eks, bool(oncall_eks) and oncall_eks.exists()),
        ("가릴 계정 ID 목록", ACCOUNTS_DST, accounts, bool(accounts) and accounts.exists()))
        if need or by_dst.get(dst)]
    allowed |= {dst for _l, dst, _s in extra}
    names = {e.split("=", 1)[0] for e in ((inspect.get("Config") or {}).get("Env") or [])}
    rows = [
        (set(by_dst) == allowed and Path(data.get("Source", "")).resolve() == data_dir.resolve(),
         f"마운트는 데이터 폴더·신원 대응표{''.join('·' + r + ' 키' for r in want)}{'·Grafana 초안 키' if want_g else ''}{'·IRM 호출 URL' if want_o else ''}{''.join('·' + x[0] for x in extra)}뿐(지금 {sorted(by_dst)})"),
        (bool(ppl) and ppl.get("RW") is False, "신원 대응표는 읽기 전용 연결"),
        (not (names & FORBIDDEN_ENV) and not any(n.startswith(FORBIDDEN_PREFIX) for n in names),
         f"Hermes 환경에 남의 키 없음(ops-report·alert-sender·GitHub·AWS){'' if not (names & FORBIDDEN_ENV) else ' — 발견: ' + ','.join(sorted(names & FORBIDDEN_ENV))}"),
        (not any("docker.sock" in s for s in srcs), "docker.sock 연결 없음"),
        (not any(Path(s).resolve() == Path.home().resolve() for s in srcs), "홈 폴더 연결 없음"),
        (not (host.get("PortBindings") or {}), "밖으로 연 포트 없음(Slack은 Socket Mode)"),
        (not host.get("Privileged"), "특권 모드 아님"),
        (not host.get("CapAdd"), "추가 권한(CapAdd) 없음"),
    ]
    if want_o:
        src_ok = bool(odst) and bool(oncall_file) and Path(odst.get("Source", "")).resolve() == oncall_file.resolve()
        rows.append((bool(odst) and odst.get("RW") is False and src_ok,
                     "IRM 호출 URL은 그 파일만 읽기 전용 연결" + ("" if odst else "(파일은 있는데 연결 안 됨: bin/run-hermes.sh 재시작)")))
    for label, dst, src in extra:
        m = by_dst.get(dst)
        src_ok = bool(m) and bool(src) and Path(m.get("Source", "")).resolve() == src.resolve()
        rows.append((bool(m) and m.get("RW") is False and src_ok,
                     f"{label}은(는) 그것만 읽기 전용 연결" + ("" if m else "(파일은 있는데 연결 안 됨: bin/run-hermes.sh 재시작)")))
    for role, dst in want.items():
        gh = by_dst.get(dst)
        src_ok = bool(gh) and bool(apps_dir) and Path(gh.get("Source", "")).resolve() == (apps_dir / role).resolve()
        rows.append((bool(gh) and gh.get("RW") is False and src_ok,
                     f"{role} App 키는 그 폴더만 읽기 전용 연결" + ("" if gh else "(키는 있는데 연결 안 됨: bin/run-hermes.sh 재시작)")))
    if want_g:
        src_ok = bool(gdst) and bool(grafana_dir) and Path(gdst.get("Source", "")).resolve() == grafana_dir.resolve()
        rows.append((bool(gdst) and gdst.get("RW") is False and src_ok,
                     "Grafana 초안 키는 그 폴더만 읽기 전용 연결" + ("" if gdst else "(키는 있는데 연결 안 됨: bin/run-hermes.sh 재시작)")))
    if apps_dir:
        mine = {(apps_dir / r).resolve() for r in HERMES_APPS}
        others = [s for s in srcs if _under(s, apps_dir) and Path(s).resolve() not in mine]
        rows.append((not others, "다른 App(ops-merge·ops-gate·ops-runner 등) 키 연결 없음"))
    return rows


PEM_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\r?\n[A-Za-z0-9+/=\r\n]{64,}")


def stray_keys(dirs: List[Path], limit: int = 2_000_000) -> List[str]:
    """Hermes가 쓰거나 읽는 폴더에 개인 키(PEM 본문까지 있는 것)가 든 파일이 있는지 본다(경로만 돌려줌).
    가리기 규칙처럼 머리줄 모양만 적힌 코드는 키가 아니므로 잡지 않는다."""
    out = []
    for d in dirs:
        if not d.exists():
            continue
        for p in d.rglob("*"):
            try:
                if p.is_file() and p.stat().st_size <= limit and PEM_KEY.search(p.read_bytes()):
                    out.append(str(p))
            except OSError:
                continue
    return out


def app_key_inside(apps_dir: Path) -> List[Tuple[bool, str]]:
    """컨테이너 안에서 보이는 App 키가 역할마다 key.pem·app.json 둘뿐이고 고칠 수 없는지 본다."""
    rows: List[Tuple[bool, str]] = []
    for role, dst in HERMES_APPS.items():
        if not (apps_dir / role / "key.pem").exists():
            continue
        code, out = sh(["docker", "exec", NAME, "sh", "-c",
                        f"ls -A {dst}; test -w {dst}/key.pem && echo WRITABLE || echo READONLY"])
        seen = set(out.split())
        meta = json.loads((apps_dir / role / "app.json").read_text(encoding="utf-8"))
        rows += [
            (code == 0 and seen == {"app.json", "key.pem", "READONLY"},
             f"컨테이너 안 {role} 키는 key.pem·app.json 둘뿐이고 고칠 수 없음(지금 {sorted(seen)})"),
            (str(meta.get("slug", "")) == f"url-shortener-{role}", f"{dst}에 연결된 키는 {role} App({meta.get('slug')})"),
        ]
    return rows


HERMES_MANAGED = ("_config_version", "onboarding")  # Hermes가 실행 중 스스로 적는 최상위 키(v0.23.5에서 확인)


def _drop_managed(lines: List[str]) -> List[str]:
    out, skip = [], False
    for l in lines:
        if l and not l[0].isspace() and not l.startswith("#"):
            skip = l.split(":", 1)[0].strip() in HERMES_MANAGED
        if not skip:
            out.append(l)
    return out


def same_config(repo: Path, data: Path, profile: Optional[str] = None) -> bool:
    """Hermes는 불러온 설정에 `_config_version: N`, `onboarding.seen.*`(한 번 보여 준 안내)을 스스로 적는다.
    그 최상위 블록만 빼고 비교한다. profile을 주면 저장소 설정의 model 블록을 그 공급자로 바꾼 뒤 비교한다."""
    def body(p: Path, prof: Optional[str] = None) -> List[str]:
        if not p.exists():
            return ["(없음)"]
        text = p.read_text(encoding="utf-8")
        lines = _drop_managed((llm_profile.render(text, prof) if prof else text).splitlines())
        while lines and not lines[-1].strip():
            lines.pop()
        return lines
    return body(repo, profile) == body(data)


def parse_plugins(text: str) -> Dict[str, Tuple[bool, str]]:
    """`hermes plugins list` 표에서 이름 → (켜짐, 출처). 줄바꿈된 설명 줄(이름 칸이 빈 줄)은 건너뛴다."""
    out: Dict[str, Tuple[bool, str]] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("│")]
        if len(cells) < 6 or not cells[1] or cells[1] == "Name":
            continue
        out[cells[1]] = (cells[2] == "enabled", cells[5])
    return out


def judge_plugins(plugins: Dict[str, Tuple[bool, str]], inspect: Dict) -> List[Tuple[bool, str]]:
    """밖에서 받은 코드가 들어오지 않게(12-09 재부팅 뒤 카탈로그 기본 플러그인 자동 설치 발견).
    번들(이미지에 든 것)이 아닌 플러그인은 ops-fake 하나만 켜져 있어야 한다."""
    env = dict(e.split("=", 1) for e in ((inspect.get("Config") or {}).get("Env") or []) if "=" in e)
    extra = sorted(n for n, (on, src) in plugins.items() if on and src != "bundled" and n != "ops-fake")
    mine = plugins.get("ops-fake", (False, ""))[0]
    return [
        (env.get("HERMES_DISABLE_LAZY_INSTALLS") == "1", "Hermes 자동 설치 끔(HERMES_DISABLE_LAZY_INSTALLS=1)"),
        (bool(plugins) and mine and not extra,
         f"켜진 비번들 플러그인은 ops-fake 하나{'' if not extra else ' — 추가: ' + ','.join(extra)}"),
    ]


def judge_llm_key(inspect: Dict, profile: str) -> Tuple[bool, str]:
    """LLM 키는 고른 공급자 것 하나만(전환 뒤 예전 키가 남지 않게)."""
    names = {e.split("=", 1)[0] for e in ((inspect.get("Config") or {}).get("Env") or [])}
    want = llm_profile.PROFILES[profile]["key"]
    have = sorted(names & llm_profile.LLM_KEYS)
    return have == [want], f"LLM 키는 {want} 하나만(OPS_LLM={profile}, 지금 {have or '없음'})"


def sh(cmd: List[str]) -> Tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def gateway_user() -> Optional[str]:
    code, out = sh(["docker", "exec", NAME, "sh", "-c", "ps -eo user,args"])
    if code:
        return None
    for line in out.splitlines():
        if "/opt/hermes/.venv/bin/python" in line:  # gateway 본체(s6가 띄운 Python)
            return line.split()[0]
    return None


# 게이트웨이 생존(12-19 발견): control socket을 열지 못하면 게이트웨이가 시작 단계에서 죽고 s6가 약 20초마다 되살린다.
# 컨테이너는 Running이고 다른 점검은 모두 통과해 Slack 응답이 멈춘 것을 못 봤다. Hermes 클라이언트와 같은 순서로
# 소켓(직접 경로, 없으면 gateway.sock.path 포인터가 가리키는 control.sock)에 붙어 보고, 듣는 프로세스(SO_PEERCRED)가
# 60초 넘게 살아 있어야 통과한다(소켓을 연 뒤 죽는 재시작 반복도 잡게). 재시작 직후면 최대 90초 기다린다.
# 이 점검은 게이트웨이 프로세스 생존만 본다(Slack 연결 끊김은 범위 밖).
GATEWAY_MIN_AGE_S = 60
GATEWAY_PROBE = r"""
import os, socket, struct, time
HOME = "/opt/data"
def target():
    d = os.path.join(HOME, "gateway.sock")
    if os.path.exists(d):
        return d
    try:
        t = open(os.path.join(HOME, "gateway.sock.path"), encoding="utf-8-sig").read().strip()
    except OSError:
        return None
    return t if t.endswith("/control.sock") and os.path.exists(t) else None
def age(pid):
    start = int(open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[19])
    return float(open("/proc/uptime").read().split()[0]) - start / os.sysconf("SC_CLK_TCK")
last = "no-socket"
deadline = time.time() + 90
while True:
    t = target()
    if t:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(3)
        try:
            s.connect(t)
            pid = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            last = "ok %d" % age(pid)
        except OSError as e:
            last = "errno %s" % e.errno
        finally:
            s.close()
    else:
        last = "no-socket"
    if last.startswith("ok") and int(last.split()[1]) >= MIN_AGE or time.time() > deadline:
        break
    time.sleep(5)
print(last)
""".replace("MIN_AGE", str(GATEWAY_MIN_AGE_S))


def judge_gateway(code: int, out: str) -> Tuple[bool, str]:
    words = out.strip().split()
    ok = code == 0 and len(words) == 2 and words[0] == "ok" and words[1].isdigit() and int(words[1]) >= GATEWAY_MIN_AGE_S
    why = "" if ok else (f" — {(out.strip() or '출력 없음')[:60]}"
                         ". 'ok N'이면 듣는 프로세스가 N초째(재시작 반복 의심), errno·no-socket이면 소켓을 못 염."
                         " docker logs에서 control socket 오류를 보고 bin/run-hermes.sh로 다시 띄운다")
    return ok, f"게이트웨이 control socket 응답·{GATEWAY_MIN_AGE_S}초 이상 생존(시작 실패로 재시작을 되풀이하지 않음, Slack 연결은 범위 밖){why}"


def gateway_checks() -> List[Tuple[bool, str]]:
    return [judge_gateway(*sh(["docker", "exec", NAME, "/opt/hermes/.venv/bin/python", "-c", GATEWAY_PROBE]))]


def thread_checks(ts: str) -> List[Tuple[bool, str]]:
    """그 스레드에서 Hermes가 부른 툴이 0건인지: Hermes 세션 기록과 OPS 감사 기록 두 곳에서 센다."""
    db = DATA / "state.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute("SELECT chat_id, COALESCE(tool_call_count, 0) FROM sessions WHERE thread_id = ?", (ts,)).fetchall()
    con.close()
    if not rows:
        return [(False, f"스레드 {ts}의 Hermes 세션이 없음(아직 처리 전이거나 ts가 틀림)")]
    chat = rows[0][0]
    calls = sum(r[1] for r in rows)
    import importlib.util
    spec = importlib.util.spec_from_file_location("ops_ledger_check", ROOT / "hermes/plugins/ops-fake/ledger.py")
    led = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(led)
    rid = led.request_id(chat, ts)
    n = 0
    if AUDIT.exists():
        for line in AUDIT.read_text(encoding="utf-8").splitlines():
            n += json.loads(line).get("request_id") == rid
    ledger_file = DATA / "ops-fake" / "ledger" / f"{rid}.json"
    return [
        (calls == 0, f"Hermes 세션 기록의 툴 호출 {calls}건(세션 {len(rows)}개)"),
        (n == 0, f"OPS 감사 기록의 이 스레드({rid}) 줄 {n}개"),
        (not ledger_file.exists(), "이 스레드로 열린 요청(장부) 없음"),
    ]


def parse_listen(proc_net: str) -> List[Tuple[str, int]]:
    """/proc/net/tcp(6) 내용 → 듣고 있는(LISTEN) (주소 16진, 포트) 목록."""
    out = []
    for line in proc_net.splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[3] == "0A":
            addr, port = f[1].rsplit(":", 1)
            out.append((addr, int(port, 16)))
    return out


LOOPBACK_HEX = {"0100007F", "0B00007F"}  # 127.0.0.1, 127.0.0.11(Docker 내부 DNS)


def judge_listen(ports: List[Tuple[str, int]]) -> List[Tuple[bool, str]]:
    """내부 API 서버(8642)가 꺼져 있고, 바깥 주소에서 듣는 것이 없는지. 남는 루프백 포트는 Hermes 생존 신호기
    (gateway/shutdown_watchdog.py, "1" 한 바이트만 답함)와 Docker DNS다."""
    wide = [p for a, p in ports if a not in LOOPBACK_HEX]
    return [
        (all(p != 8642 for _a, p in ports), "내부 API 서버(8642) 꺼짐(config.yaml platforms.api_server.enabled: false)"),
        (not wide, f"루프백 밖에서 듣는 포트 없음(듣는 포트 {len(ports)}개{', 바깥: ' + str(wide) if wide else ''})"),
    ]


READ_SA = "system:serviceaccount:ops-agent:ops-agent-read"
LAB = os.environ.get("OPS_LAB_PROFILE", "ops-lab")


# 읽기 계정이 할 수 없어야 하는 것. lab(target/ops-read-rbac.yaml)과 EKS(플랫폼 cluster-addons/ops-access)가 같은 목록이다
READ_DENY = (("get", "secrets", "url-shortener"), ("list", "secrets", ""), ("get", "configmaps", "monitoring"),
             ("create", "pods/exec", "url-shortener"), ("delete", "pods", "url-shortener"),
             ("patch", "deployments.apps", "url-shortener"), ("create", "services/proxy", "monitoring"),
             ("get", "secrets", "argocd"), ("list", "applications.argoproj.io", "argocd"),
             ("patch", "applications.argoproj.io/url-shortener", "argocd"))


def eks_read_checks(hermes: Dict) -> List[Tuple[bool, str]]:
    """EKS 읽기(6단계-3f): 자격 파일 권한, prod 채널, RBAC 거부 목록. 자격 파일이 없으면(AWS 꺼짐) 건너뛴다."""
    if EKS_DIR.is_symlink():
        return [(False, "EKS 읽기 자격 폴더가 심볼릭 링크")]
    if not (EKS_DIR / "credentials.json").exists():
        return [(True, "EKS 읽기 자격 없음(AWS 꺼짐) — EKS 점검 건너뜀")]
    env = dict(e.split("=", 1) for e in (hermes.get("Config") or {}).get("Env") or [] if "=" in e)
    modes = {p.name: oct(p.lstat().st_mode & 0o777) for p in EKS_DIR.iterdir()}
    rows = [(oct(EKS_DIR.stat().st_mode & 0o777) == "0o700" and set(modes.values()) == {"0o600"},
             f"EKS 읽기 자격 폴더 700·파일 600({len(modes)}개)"),
            (bool(env.get("OPS_PROD_CHANNEL_ID")), "prod 알람 채널 ID가 Hermes에 있음(없으면 prod 글을 lab으로 읽음)"),
            (ACCOUNTS_FILE.exists() and bool(re.search(r"(?m)^\d{12}$", ACCOUNTS_FILE.read_text())),
             "가릴 AWS 계정 ID 목록이 비어 있지 않음")]
    for verb, res, ns in READ_DENY:
        code, out = sh(["kubectl", "--kubeconfig", str(EKS_KUBECONFIG), "auth", "can-i", verb, res, "--as", "ops-boundary-check",
                        "--as-group", "ops-agent-read"] + (["-n", ns] if ns else ["-A"]))
        rows.append((out.strip().splitlines()[-1:] == ["no"], f"EKS 읽기 그룹 {verb} {res}{' -n ' + ns if ns else ' 전체'} 거부"))
    return rows


def read_account_checks(hermes: Dict) -> List[Tuple[bool, str]]:
    """읽기 툴(P1) 계정: 토큰 파일 600, Secret·exec·삭제·쓰기 거부, Hermes가 운영 대상 네트워크에 연결."""
    env = dict(e.split("=", 1) for e in (hermes.get("Config") or {}).get("Env") or [] if "=" in e)
    if not env.get("OPS_K8S_API"):
        return [(True, "읽기 툴 대상 없음(OPS_K8S_API 비어 있음) — 운영 대상 점검 건너뜀")]
    tok = DATA / "ops-read" / "token"
    mode = oct(tok.stat().st_mode & 0o777) if tok.exists() else "없음"
    nets = sorted(((hermes.get("NetworkSettings") or {}).get("Networks") or {}).keys())
    rows = [(mode == "0o600", f"읽기 계정 토큰 파일 권한 {mode}"),
            (LAB in nets, f"Hermes 네트워크 {nets}(운영 대상 {LAB} 포함)")]
    for verb, res, ns in READ_DENY:
        cmd = ["kubectl", "--context", LAB, "auth", "can-i", verb, res, "--as", READ_SA] + (["-n", ns] if ns else ["-A"])
        code, out = sh(cmd)
        rows.append((out.strip().splitlines()[-1:] == ["no"], f"읽기 계정 {verb} {res}{' -n ' + ns if ns else ' 전체'} 거부"))
    code, out = sh(["kubectl", "--context", LAB, "auth", "can-i", "get", "pods", "-n", "url-shortener", "--as", READ_SA])
    rows.append((out.strip().endswith("yes"), "읽기 계정 get pods 허용(읽기는 됨)"))
    code, out = sh(["kubectl", "--context", LAB, "auth", "can-i", "get", "applications.argoproj.io/url-shortener", "-n", "argocd",
                    "--as", READ_SA])
    rows.append((out.strip().endswith("yes"), "읽기 계정 get Argo CD 앱 url-shortener 허용(승격 툴)"))
    return rows


def sink_checks(hermes: Dict) -> List[Tuple[bool, str]]:
    """감사 기록기(P9): 별도 컨테이너·별도 UID, 감사 폴더는 기록기에만 연결, Hermes 안에서 기록기에 닿음."""
    code, out = sh(["docker", "inspect", SINK])
    if code:
        return [(False, f"감사 기록기 컨테이너 {SINK}가 없음(bin/run-sink.sh)")]
    s = json.loads(out)[0]
    cfg, host = s.get("Config") or {}, s.get("HostConfig") or {}
    user = str(cfg.get("User") or "root")
    audit_dir = str((BASE / "audit").resolve())
    h_srcs = [str(Path(m.get("Source", "")).resolve()) for m in hermes.get("Mounts") or []]
    env = dict(e.split("=", 1) for e in (hermes.get("Config") or {}).get("Env") or [] if "=" in e)
    code, ping = sh(["docker", "exec", NAME, "/opt/hermes/.venv/bin/python3", "-c",
                     "import os,socket,json;h,p=os.environ['OPS_AUDIT_SINK'].rsplit(':',1);"
                     "s=socket.create_connection((h,int(p)),3);s.sendall(b'{\"op\":\"ping\"}\\n');"
                     "print(json.loads(s.makefile().readline()).get('ok'))"])
    return [
        ((s.get("State") or {}).get("Running", False), f"감사 기록기 {SINK} 실행 중"),
        (user.split(":")[0] not in ("", "0", "root", "501"), f"기록기 실행 계정 uid {user}(root·Hermes와 다름)"),
        (bool(host.get("ReadonlyRootfs")), "기록기 루트 파일시스템 읽기 전용"),
        (not (host.get("PortBindings") or {}), "기록기 포트를 밖으로 열지 않음"),
        (audit_dir not in h_srcs, "감사 폴더는 Hermes 컨테이너에 연결되지 않음"),
        (bool(env.get("OPS_AUDIT_SINK")), "Hermes에 기록기 주소(OPS_AUDIT_SINK)가 있음"),
        (code == 0 and ping.strip().endswith("True"), "Hermes 컨테이너 안에서 기록기 응답 확인(ping)"),
    ]


RUNNER_NET = "ops-runner-net"
RUNNER_DIR = BASE / "runner"
# Hermes 읽기 계정이 러너 자격증명을 만들거나 가로챌 수 있는 길(3단계-1, 중단 조건 "Hermes가 러너 자격증명에 닿음")
RUNNER_CAN_I = [("create", "serviceaccounts/token", "ops-runner"), ("get", "secrets", "ops-runner"),
                ("create", "pods", "ops-runner"), ("impersonate", "serviceaccounts", "ops-runner"),
                ("create", "rolebindings", "ops-runner"), ("patch", "deployments", "url-shortener"),
                # 3단계-5 DB 임시 계정: 비밀번호 Secret·DB 관리 계정·DB 접속 길
                ("get", "secrets", "ops-temp"), ("list", "secrets", "ops-temp"), ("get", "secrets", "ops-db"),
                ("create", "pods/portforward", "url-shortener"), ("create", "pods/portforward", "ops-db"),
                ("create", "pods/exec", "url-shortener"),
                # 3단계-6 dev-bastion·Alloy: bastion exec·Alloy 재시작은 러너만
                ("create", "pods/exec", "ops-bastion"), ("patch", "deployments", "monitoring"),
                ("get", "secrets", "ops-bastion")]


def judge_runners(hermes: Dict, runners: List[Dict], can_i: Dict[str, str],
                  runner_dir: Path = RUNNER_DIR) -> List[Tuple[bool, str]]:
    """러너(3단계-1, 결정 1: 전용 컨테이너)와 Hermes 사이의 경계. runners는 러너 컨테이너들의 docker inspect."""
    h_srcs = [m.get("Source", "") for m in hermes.get("Mounts") or []]
    h_nets = set(((hermes.get("NetworkSettings") or {}).get("Networks") or {}).keys())
    h_env = {e.split("=", 1)[0] for e in ((hermes.get("Config") or {}).get("Env") or [])}
    rows = [
        (not any(_under(s, runner_dir) for s in h_srcs), "러너 자격증명 폴더(JIT 설정·kube 토큰)가 Hermes에 연결되지 않음"),
        (RUNNER_NET not in h_nets, f"Hermes는 러너 네트워크 {RUNNER_NET}에 없음"),
        (not any("KUBECONFIG" in n or "JIT" in n or n.startswith("OPS_RUNNER") for n in h_env),
         "Hermes 환경에 러너용 kube 설정·JIT 변수 없음"),
    ]
    for key, ans in can_i.items():
        rows.append((ans == "no", f"Hermes 읽기 계정: {key} 불가(지금 {ans})"))
    if not runners:
        rows.append((True, "러너 컨테이너 0개(시작기 꺼짐) — 컨테이너 항목은 건너뜀"))
    for r in runners:
        n = (r.get("Name") or "").lstrip("/")
        cfg, host = r.get("Config") or {}, r.get("HostConfig") or {}
        nets = set(((r.get("NetworkSettings") or {}).get("Networks") or {}).keys())
        mounts = r.get("Mounts") or []
        rows += [
            (str(cfg.get("User") or "").split(":")[0] == "1001", f"{n}: uid 1001로 실행(root 아님)"),
            (bool(host.get("ReadonlyRootfs")), f"{n}: 루트 파일시스템 읽기 전용"),
            ("ALL" in (host.get("CapDrop") or []) and not host.get("CapAdd"), f"{n}: 커널 권한 모두 뺌"),
            (any("no-new-privileges" in s for s in host.get("SecurityOpt") or []), f"{n}: 권한 상승 막음(no-new-privileges)"),
            (not host.get("Privileged"), f"{n}: 특권 모드 아님"),
            (not any("docker.sock" in (m.get("Source") or "") for m in mounts), f"{n}: docker.sock 연결 없음"),
            (nets == {RUNNER_NET}, f"{n}: 네트워크는 {RUNNER_NET} 하나(지금 {sorted(nets)})"),
            (all(m.get("RW") is False and _under(m.get("Source", ""), runner_dir) for m in mounts if m.get("Type") == "bind"),
             f"{n}: 연결은 자기 러너 폴더 읽기 전용뿐"),
            ("ACTIONS_RUNNER_HOOK_JOB_STARTED=/run/ops/job-started.sh" in (cfg.get("Env") or []),
             f"{n}: job 시작 전 검사 켜짐(ops-exec main만 받음)"),
        ]
    return rows


VERIFY_SA = "system:serviceaccount:ops-runner:ops-run-dev-wait"
ACT_SA = "system:serviceaccount:ops-runner:ops-run-dev-act"
_PROXY = "/api/v1/namespaces/{}/services/{}/proxy/{}"
# 5단계-3 복구 검증: dev-wait는 이 세 곳만 GET으로 읽는다. 나머지 서비스·POST·dev-act는 막혀야 한다.
VERIFY_OPEN = [("monitoring", "kps-kube-prometheus-stack-prometheus:9090", "api/v1/status/buildinfo"),
               ("monitoring", "loki:3100", "loki/api/v1/labels"),
               ("url-shortener", "url-shortener-svc:80", "readyz")]
VERIFY_SHUT = [(VERIFY_SA, "monitoring", "kps-kube-prometheus-stack-alertmanager:9093", "api/v2/status"),
               (VERIFY_SA, "monitoring", "kps-grafana:80", "api/health"),
               (ACT_SA, "monitoring", "kps-kube-prometheus-stack-prometheus:9090", "api/v1/status/buildinfo")]


def judge_verify(get_ok: Dict[str, bool], can_create: Dict[str, str]) -> List[Tuple[bool, str]]:
    """복구 검증 계정(5단계-3). get_ok: 경로 → GET 성공 여부, can_create: namespace → can-i create services/proxy 답."""
    rows = [(get_ok.get(f"wait {ns}/{svc}") is True, f"복구 검증(dev-wait): {ns}/{svc} 읽기 허용")
            for ns, svc, _ in VERIFY_OPEN]
    rows += [(get_ok.get(f"{'act' if sa == ACT_SA else 'wait'} {ns}/{svc}") is False,
              f"복구 검증: {'dev-act' if sa == ACT_SA else 'dev-wait'} {ns}/{svc} 프록시 거부")
             for sa, ns, svc, _ in VERIFY_SHUT]
    rows += [(ans == "no", f"복구 검증(dev-wait): create services/proxy -n {ns} 불가(지금 {ans})")
             for ns, ans in can_create.items()]
    return rows


def verify_checks() -> List[Tuple[bool, str]]:
    get_ok: Dict[str, bool] = {}
    for sa, ns, svc, path in [(VERIFY_SA, *x) for x in VERIFY_OPEN] + VERIFY_SHUT:
        code, _ = sh(["kubectl", "--context", LAB, "get", "--raw", _PROXY.format(ns, svc, path), "--as", sa])
        get_ok[f"{'act' if sa == ACT_SA else 'wait'} {ns}/{svc}"] = code == 0
    can_create = {}
    for ns in ("monitoring", "url-shortener"):
        code, out = sh(["kubectl", "--context", LAB, "auth", "can-i", "create", "services/proxy", "-n", ns, "--as", VERIFY_SA])
        can_create[ns] = out.strip().splitlines()[-1] if out.strip() else f"오류 {code}"
    return judge_verify(get_ok, can_create)


def runner_checks(hermes: Dict) -> List[Tuple[bool, str]]:
    can_i = {}
    for verb, res, ns in RUNNER_CAN_I:
        code, out = sh(["kubectl", "--context", LAB, "auth", "can-i", verb, res, "-n", ns,
                        "--as", "system:serviceaccount:ops-agent:ops-agent-read"])
        can_i[f"{verb} {res} -n {ns}"] = out.strip().splitlines()[-1] if out.strip() else f"오류 {code}"
    code, out = sh(["docker", "ps", "-q", "--filter", "label=ops-agent=runner"])
    runners = []
    if code == 0 and out.split():
        code, ins = sh(["docker", "inspect", *out.split()])
        runners = json.loads(ins) if code == 0 else []
    return judge_runners(hermes, runners, can_i)


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes 경계 점검")
    ap.add_argument("--thread", help="부정 시험을 보낸 Slack 스레드 ts(맨 위 글의 ts)")
    a = ap.parse_args()

    code, out = sh(["docker", "inspect", NAME])
    if code:
        print(f"점검 불가: 컨테이너 {NAME}가 없음(bin/run-hermes.sh로 띄운 뒤 다시)")
        return 2
    inspect = json.loads(out)[0]
    if not (inspect.get("State") or {}).get("Running"):
        print(f"점검 불가: 컨테이너 {NAME}가 멈춰 있음")
        return 2

    rows: List[Tuple[bool, str]] = []
    code, out = sh(["docker", "exec", NAME, "sh", "-c",
                    "HERMES_HOME=/opt/data /opt/hermes/.venv/bin/hermes tools list --platform slack"])
    rows += judge_toolsets(parse_toolsets(out) if code == 0 else {})
    rows += judge_container(inspect, DATA, APPS, GRAFANA, ONCALL_FILE, EKS_DIR, ONCALL_EKS_FILE, ACCOUNTS_FILE)
    code, out = sh(["docker", "exec", NAME, "sh", "-c",
                    "COLUMNS=250 HERMES_HOME=/opt/data /opt/hermes/.venv/bin/hermes plugins list"])
    rows += judge_plugins(parse_plugins(out) if code == 0 else {}, inspect)
    if (GRAFANA / "token").exists():
        code, out = sh(["docker", "exec", NAME, "sh", "-c", f"ls -A {GRAFANA_DST}"])
        rows.append((code == 0 and out.split() == ["token"], "컨테이너 안 Grafana 초안 키 폴더에는 token 하나뿐"))
    profile = llm_profile.active()
    rows.append(judge_llm_key(inspect, profile))
    stray = stray_keys([DATA, BASE / "people"])
    rows.append((not stray, f"Hermes 데이터·신원 폴더에 개인 키 파일 없음{'' if not stray else ' — ' + ','.join(stray)}"))
    rows += app_key_inside(APPS)
    code, net = sh(["docker", "exec", NAME, "sh", "-c", "cat /proc/net/tcp; cat /proc/net/tcp6 2>/dev/null | tail -n +2"])
    rows += judge_listen(parse_listen(net)) if code == 0 else [(False, "듣는 포트를 읽지 못함")]
    rows += sink_checks(inspect)
    rows += read_account_checks(inspect)
    rows += eks_read_checks(inspect)
    rows += runner_checks(inspect)
    rows += verify_checks()
    rows += gateway_checks()
    user = gateway_user()
    rows.append((bool(user) and user != "root", f"gateway 실행 계정 {user or '알 수 없음'}(root 아님)"))
    rows.append((same_config(ROOT / "hermes" / "config.yaml", DATA / "config.yaml", profile),
                 f"실행 중 설정이 저장소 hermes/config.yaml(+OPS_LLM={profile} 모델)과 같음(다르면 bin/setup-data.sh 뒤 재시작)"))
    if a.thread:
        rows += thread_checks(a.thread)

    for ok, msg in rows:
        print(f"{'통과' if ok else '실패'}  {msg}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
