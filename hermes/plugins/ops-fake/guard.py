"""IP·비밀값·AWS 계정 ID 판별과 가리기. Hermes 없이 시험할 수 있는 순수 함수만 둔다."""
from __future__ import annotations

import ipaddress
import os
import re
from typing import Any, Iterable, Tuple

# 숫자 경계: 앞뒤가 숫자이거나 '숫자.'·'.숫자'로 이어지면 IP가 아니다(1.2.3.4.5). 문장 끝 마침표(…5.)·글자에 붙은 IP는 잡는다
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\.?\d)")

SECRET_PATTERNS = [re.compile(p) for p in (
    r"sk-ant-[A-Za-z0-9_\-]{8,}",          # Anthropic 키
    r"xox[abposr]-[A-Za-z0-9\-]{8,}",       # Slack 토큰
    r"xapp-[A-Za-z0-9\-]{8,}",              # Slack 앱 토큰
    r"https://hooks\.slack\.com/\S+",       # Slack Incoming Webhook 주소
    r"A(?:KIA|SIA)[0-9A-Z]{16}",            # AWS 액세스 키(장기·임시)
    r"k8s-aws-v1\.[A-Za-z0-9_\-]+",         # EKS 접속 토큰(6단계-3f)
    r"(?i)X-Amz-(?:Signature|Security-Token|Credential)=[^&\s\"']+",
    r"(?i)(?:secret_?access_?key|session_?token)[\\\"']*\s*[:=]\s*\S+",
    r"gh[pousr]_[A-Za-z0-9]{20,}",          # GitHub 토큰
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)\b(password|passwd|pgpassword|secret)\s*[:=]\s*\S+",
)]

# 문서·시험용 주소 대역(RFC 5737). 시연에서 실제 IP 대신 쓸 수 있게 시나리오로만 허용한다.
TEST_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]

# AWS 계정 ID(6단계-3f, 결정 12). 우리 계정 ID는 bin/run-hermes.sh가 읽기 전용 파일로 넘긴다($OPS_ACCOUNT_IDS_FILE). 그 값은 채널과
# 상관없이 어디에 붙어 있어도 정확히 가린다. 아래 꼴 규칙은 다른 계정과, 파일이 없을 때를 위한 것이다. 늘 가리는 것: ARN·ECR 주소·SQS 꼴 주소·로그인 주소·account 이름표처럼 앞뒤로 계정 ID임이 분명한 자리.
ACCOUNT_MASK = "[계정 ID 가림]"
ACCOUNT_PATTERNS = [(re.compile(p), r) for p, r in (
    (r"(?i)(arn(?::|%3A)aws[a-z-]*(?::|%3A)[a-z0-9-]*(?::|%3A)[a-z0-9-]*(?::|%3A))\d{12}(?!\d)", r"\1" + ACCOUNT_MASK),
    (r"(?<!\d)\d{12}(?=\.dkr[.-]|\.signin\.aws)", ACCOUNT_MASK),
    (r"(amazonaws\.com(?:\.cn)?/)\d{12}(?!\d)", r"\1" + ACCOUNT_MASK),
    (r"(?i)((?:account|owner)[ _-]?(?:id|number)?[\\\"']*\s*[:=]\s*[\\\"']*)\d{12}(?!\d)", r"\1" + ACCOUNT_MASK),
)]
# strict(EKS 결과·prod 채널)인데 우리 계정 ID 파일이 없을 때만: 맥락 없는 12자리 수(버킷·역할 이름 끝 등)와 콘솔 꼴 1234-5678-9012, (노드 이름 속 사설 IP는 strict면 늘).
# GitHub 실행·작업 번호는 뺀다(12자리가 될 수 있음).
ACCOUNT_BARE = re.compile(r"(?<!\d)(?<!\d\.)(?<!/runs/)(?<!/job/)(?<!\brun )(?:\d{12}|(?<!-)\d{4}-\d{4}-\d{4}(?!-))(?!\d)(?!\.\d)")
DASHED_IP = re.compile(r"(?<![A-Za-z0-9])ip-(\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3})(?![\d-])")

IP_MASK = "[IP 가림]"
SECRET_MASK = "[비밀값 가림]"


def find_ipv4(text: str) -> list:
    return IPV4.findall(text or "")


def has_secret(text: str) -> bool:
    return any(p.search(text or "") for p in SECRET_PATTERNS)


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)
    elif obj is not None:
        yield str(obj)


def scan(obj: Any) -> Tuple[bool, bool]:
    """(IPv4가 있음, 비밀값이 있음)."""
    ip = secret = False
    for s in _strings(obj):
        ip = ip or bool(find_ipv4(s))
        secret = secret or has_secret(s)
    return ip, secret


def known_accounts() -> tuple:
    """우리 계정 ID들. 컨테이너가 사는 동안 바뀌지 않는다(run-hermes.sh가 다시 띄울 때 새로 씀)."""
    path = os.environ.get("OPS_ACCOUNT_IDS_FILE", "")
    if path not in _known:
        try:
            with open(path, encoding="utf-8") as f:
                _known[path] = tuple(sorted(set(re.findall(r"(?<!\d)\d{12}(?!\d)", f.read()))))
        except (OSError, UnicodeDecodeError):
            _known[path] = ()
    return _known[path]


_known: dict = {}
_nodes: dict = {}  # 노드 이름 속 IP → 번호. 프로세스가 사는 동안 같은 노드는 같은 번호라 결과끼리 맞춰 볼 수 있다


def mask_accounts(text: str, strict: bool = False) -> str:
    out, known = text or "", known_accounts()
    for a in known:  # 앞뒤 글자를 보지 않는다(%22·\\u0022·이름 끝에 붙은 것까지)
        for form in (a, f"{a[:4]}-{a[4:8]}-{a[8:]}", f"{a[:4]} {a[4:8]} {a[8:]}"):
            out = out.replace(form, ACCOUNT_MASK)
    for p, r in ACCOUNT_PATTERNS:
        out = p.sub(r, out)
    if strict:
        if not known:
            out = ACCOUNT_BARE.sub(ACCOUNT_MASK, out)
        out = DASHED_IP.sub(lambda m: f"ip-[노드 {_nodes.setdefault(m.group(1), len(_nodes) + 1)}]", out)
    return out


def unmask_nodes(text: str) -> str:
    """가린 노드 이름(ip-[노드 N])을 원래 이름으로. 모델이 앞 결과의 노드 이름으로 다시 물을 때 읽기 툴만 쓴다."""
    back = {n: ip for ip, n in _nodes.items()}
    return re.sub(r"ip-\[노드 (\d+)\]", lambda m: "ip-" + back[int(m.group(1))] if int(m.group(1)) in back else m.group(0), text)


def mask(text: str, strict: bool = False) -> str:
    out = IPV4.sub(IP_MASK, text or "")
    for p in SECRET_PATTERNS:
        out = p.sub(SECRET_MASK, out)
    return mask_accounts(out, strict)


def _walk(obj: Any, fn: Any) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(v, fn) for v in obj]
    return obj


def mask_obj(obj: Any, strict: bool = False) -> Any:
    return _walk(obj, lambda s: mask(s, strict))


def mask_accounts_obj(obj: Any, strict: bool = False) -> Any:
    return _walk(obj, lambda s: mask_accounts(s, strict))


def public_ipv4(s: str, allow_test_net: bool = False) -> bool:
    """접속 허용 규칙에 넣어도 되는 공인 /32인지. 사설·예약·루프백 등은 거절한다."""
    try:
        ip = ipaddress.IPv4Address(s)
    except ValueError:
        return False
    if allow_test_net and any(ip in n for n in TEST_NETS):
        return True
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_reserved or ip.is_loopback
                                       or ip.is_link_local or ip.is_unspecified or ip.is_private)
