#!/usr/bin/env python3
"""철거 전 증거 반출(6단계-3b, 계획 검토 빈틈 "철거 전에 채점 증거를 밖으로 빼는 단계"). 읽기 조회만 한다.

EKS를 지우면 클러스터 안에만 있던 기록(이벤트, Alertmanager 알람·silence, Prometheus 알람 이력, Loki 앱 로그)이 함께 사라진다.
ops-power down이 destroy 전에 이것을 로컬 폴더(~/.local/share/ops-agent/evidence/<UTC 시각>/)로 빼 둔다.

  python3 -B bin/ops-evidence.py --kubeconfig K --context C [--since ISO] [--out DIR] [--services 파일]

- 저장 전에 가린다: IP는 모두 <ip-N>(같은 IP는 같은 번호, 대응표는 남기지 않음), 계정 ID는 <account-id>.
  IP: 점 표기 IPv4, 호스트 이름 속 ip-10-0-1-23·ec2-3-34-1-2 꼴, IPv6(8묶음 또는 :: 줄임 꼴).
  계정 ID: keep.json·account-ids 파일의 값(앞뒤가 숫자가 아닐 때만), ARN 안 12자리(URL 인코딩 포함), ECR 호스트 앞 12자리.
  그 밖의 12자리 숫자(지표 값·나노초 시각)는 건드리지 않는다.
- k8s 객체는 env 값(value)·probe httpHeaders 값·kubectl last-applied 주석·args·command 속 비밀번호 꼴 값을 지운 뒤
  저장한다(매니페스트 평문 비밀값). valueFrom 참조는 둔다. k8s 결과가 JSON이 아니면 저장하지 않고 실패로 본다.
- JSON 결과는 디코드해 문자열마다 가린다(이스케이프 뒤 놓침 방지). Loki 로그 본문의 비밀값은 가리지 않는다(앱 전제).
- 꼭 있어야 하는 것(k8s 객체)이 실패하면 종료 코드 1. 관측(Alertmanager·Prometheus·Loki) 실패는 경고로 남기고 0.
- 서비스 이름(이름:포트)은 EKS 기본값을 쓰고, 세션 0에서 실제 이름이 다르면 --services JSON으로 바꾼다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
SERVICES = {   # monitoring 이름공간의 서비스:포트(EKS Argo 앱 이름 kube-prometheus-stack 기준, 세션 0에서 확인)
    "prometheus": "kube-prometheus-stack-prometheus:9090",
    "alertmanager": "kube-prometheus-stack-alertmanager:9093",
    "loki": "loki-gateway:80",       # EKS 노드 SG가 API 서버 프록시에 연 것은 gateway(8080)뿐이다. loki:3100은 막힌다
}
APP_NS = "url-shortener"
LOKI_LIMIT = 5000

IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\.?\d)")
DASHED_IP = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=%2[Ff]))(ip|ec2)-(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})(?!\d)")
_H = r"[0-9A-Fa-f]{1,4}"
IPV6 = re.compile(rf"(?<![\w:.])(?:{_H}(?::{_H}){{7}}|(?:{_H}(?::{_H}){{0,6}})?::(?:{_H}(?::{_H}){{0,6}})?)(?![\w:])")
_SEP = r"(?::|%3[Aa])"
ARN_ACCOUNT = re.compile(rf"(arn{_SEP}aws[a-z-]*{_SEP}[a-z0-9-]*{_SEP}[a-z0-9-]*{_SEP})(\d{{12}})(?={_SEP}|/|%2[Ff])")
ECR_ACCOUNT = re.compile(r"(?<!\d)\d{12}(?=\.dkr\.ecr[.-])")
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
SECRET_WORD = r"(?:password|passwd|pwd|secret|token|api[-_]?key|credential)"
SECRET_ARG = re.compile(rf"(?i)([\w.-]*{SECRET_WORD}[\w.-]*\s*[=:]\s*)(\S+)")        # --db-password=x, TOKEN: x
SECRET_FLAG = re.compile(rf"(?i)^--?[\w.-]*{SECRET_WORD}[\w.-]*$")                   # --password 다음 인자가 값

Runner = Callable[[List[str]], Tuple[int, str, str]]


def run_cmd(cmd: List[str]) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as e:
        return 127, "", type(e).__name__
    return r.returncode, r.stdout, r.stderr


def known_accounts(base: Path = BASE) -> List[str]:
    """가릴 계정 ID: keep.json의 account와 account-ids 파일(줄마다 하나). 값은 출력하지 않는다."""
    out = set()
    try:
        out.add(str(json.loads((base / "aws/keep.json").read_text())["account"]))
    except (OSError, ValueError, KeyError):
        pass
    try:
        out.update(x.strip() for x in (base / "aws/account-ids").read_text().split() if re.fullmatch(r"\d{12}", x.strip()))
    except OSError:
        pass
    return sorted(out)


class Masker:
    def __init__(self, accounts: List[str]):
        self.accounts = [a for a in accounts if re.fullmatch(r"\d{12}", a)]
        self.ips: Dict[str, int] = {}

    def __call__(self, text: str) -> str:
        text = ARN_ACCOUNT.sub(r"\1<account-id>", text)
        text = ECR_ACCOUNT.sub("<account-id>", text)
        for a in self.accounts:
            text = re.sub(rf"(?<!\d){a}(?!\d)", "<account-id>", text)
        text = DASHED_IP.sub(self._dashed, text)
        text = IPV4.sub(self._ip, text)
        return IPV6.sub(self._ip6, text)

    def _alias(self, ip: str) -> str:
        return f"<ip-{self.ips.setdefault(ip, len(self.ips) + 1)}>"

    def _ip(self, m: "re.Match[str]") -> str:
        return self._alias(m.group(0))

    def _dashed(self, m: "re.Match[str]") -> str:
        parts = m.groups()[1:]
        if any(int(x) > 255 for x in parts):
            return m.group(0)
        return f"{m.group(1)}-{self._alias('.'.join(str(int(x)) for x in parts))}"

    def _ip6(self, m: "re.Match[str]") -> str:
        return m.group(0) if m.group(0) == "::" else self._alias(m.group(0).lower())


def scrub(o):
    """k8s 객체에서 평문 비밀이 놓이는 자리를 지운다(제자리): env 값, probe httpHeaders 값, last-applied 주석,
    args·command 속 비밀번호 꼴 값(--x-password=값, --token 값). 그 밖의 args는 증거로 둔다."""
    if isinstance(o, dict):
        o.pop(LAST_APPLIED, None)
        for k, v in o.items():
            if k in ("env", "httpHeaders") and isinstance(v, list):
                for e in v:
                    if isinstance(e, dict) and "value" in e:
                        e["value"] = "<가림>"
            elif k in ("args", "command") and isinstance(v, list):
                o[k] = _scrub_args(v)
                continue
            scrub(v)
    elif isinstance(o, list):
        for v in o:
            scrub(v)
    return o


def _scrub_args(args: list) -> list:
    out, hide_next = [], False
    for a in args:
        if not isinstance(a, str):
            out.append(a)
            continue
        if hide_next:
            out.append("<가림>")
            hide_next = False
            continue
        out.append(SECRET_ARG.sub(r"\1<가림>", a))
        hide_next = bool(SECRET_FLAG.match(a))
    return out


def mask_json(o, mask: "Masker"):
    """디코드한 JSON의 문자열(값·키)마다 가린다. 직렬화된 글자에 대면 \\n 같은 이스케이프 뒤를 놓친다."""
    if isinstance(o, str):
        return mask(o)
    if isinstance(o, list):
        return [mask_json(v, mask) for v in o]
    if isinstance(o, dict):
        return {mask(k) if isinstance(k, str) else k: mask_json(v, mask) for k, v in o.items()}
    return o


def items(since: dt.datetime, until: dt.datetime, svc: Dict[str, str]) -> List[Tuple[str, bool, List[str]]]:
    """(이름, 꼭 있어야 함, kubectl 인자)."""
    def proxy(name: str, path: str, query: Dict[str, str]) -> List[str]:
        q = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
        return ["get", "--raw", f"/api/v1/namespaces/monitoring/services/{svc[name]}/proxy{path}" + (f"?{q}" if q else "")]
    s, u = int(since.timestamp()), int(until.timestamp())
    return [
        ("k8s-events", True, ["get", "events", "-A", "-o", "json"]),
        ("k8s-pods", True, ["get", "pods", "-A", "-o", "json"]),
        ("k8s-nodes", True, ["get", "nodes", "-o", "json"]),
        ("k8s-pvc", True, ["get", "pvc", "-A", "-o", "json"]),
        ("k8s-deployments", True, ["get", "deployments", "-A", "-o", "json"]),
        ("am-alerts", False, proxy("alertmanager", "/api/v2/alerts", {})),
        ("am-silences", False, proxy("alertmanager", "/api/v2/silences", {})),
        ("prom-alerts", False, proxy("prometheus", "/api/v1/query_range",
                                     {"query": "ALERTS", "start": str(s), "end": str(u), "step": "30"})),
        ("loki-app", False, proxy("loki", "/loki/api/v1/query_range",
                                  {"query": f'{{namespace="{APP_NS}"}}', "start": f"{s}000000000", "end": f"{u}000000000",
                                   "limit": str(LOKI_LIMIT), "direction": "forward"})),
    ]


def collect(kubectl: List[str], out: Path, since: dt.datetime, until: dt.datetime, svc: Dict[str, str],
            accounts: List[str], run: Runner = run_cmd) -> Tuple[int, List[str]]:
    """(종료 코드, 보고 줄). 파일은 권한 600, 폴더는 700."""
    mask = Masker(accounts)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    index = {"since": since.isoformat(), "until": until.isoformat(), "items": {}}
    lines, failed_required = [], []
    for name, required, args in items(since, until, svc):
        rc, so, se = run(kubectl + args)
        if rc != 0:
            err = mask((se.strip().splitlines() or ["?"])[-1])[:160]
            index["items"][name] = {"ok": False, "error": err}
            lines.append(f"{'실패' if required else '경고'}  {name}: {err}")
            if required:
                failed_required.append(name)
            continue
        try:
            data = json.loads(so)
        except ValueError:
            data = None
        if data is None and name.startswith("k8s-"):    # 객체를 못 읽으면 env 값을 지울 수 없다: 저장하지 않고 실패
            index["items"][name] = {"ok": False, "error": "JSON이 아님(저장 안 함)"}
            lines.append(f"{'실패' if required else '경고'}  {name}: JSON이 아님(저장 안 함)")
            if required:
                failed_required.append(name)
            continue
        if data is None:
            body = mask(so)
        else:
            body = json.dumps(mask_json(scrub(data) if name.startswith("k8s-") else data, mask), ensure_ascii=False)
        f = out / f"{name}.json"
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        index["items"][name] = {"ok": True, "bytes": len(body.encode()), "sha256": hashlib.sha256(body.encode()).hexdigest()}
        lines.append(f"저장  {name} ({len(body.encode())}바이트)")
    index["masked_ips"] = len(mask.ips)
    fd = os.open(out / "index.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, indent=1)
    if failed_required:
        lines.append(f"판정: 필수 증거 실패({', '.join(failed_required)}). 폴더 {out}")
        return 1, lines
    lines.append(f"판정: 저장 끝(가린 IP {len(mask.ips)}개). 폴더 {out}")
    return 0, lines


def session_start(base: Path = BASE) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(json.loads((base / "aws/session.json").read_text())["started"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def main(argv=None, run: Runner = run_cmd, now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)) -> int:
    ap = argparse.ArgumentParser(description="철거 전 증거 반출(읽기 전용)")
    ap.add_argument("--kubeconfig", required=True)
    ap.add_argument("--context", required=True)
    ap.add_argument("--since", help="ISO 시각(UTC). 없으면 세션 시작, 그것도 없으면 4시간 전")
    ap.add_argument("--out")
    ap.add_argument("--services", help='JSON {"prometheus": "이름:포트", ...}')
    a = ap.parse_args(argv)
    until = now()
    since = dt.datetime.fromisoformat(a.since) if a.since else (session_start() or until - dt.timedelta(hours=4))
    svc = dict(SERVICES)
    if a.services:
        svc.update(json.loads(Path(a.services).read_text()))
    out = Path(a.out) if a.out else BASE / "evidence" / until.strftime("%Y%m%dT%H%M%SZ")
    code, lines = collect(["kubectl", "--kubeconfig", a.kubeconfig, "--context", a.context], out, since, until, svc,
                          known_accounts(), run)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
