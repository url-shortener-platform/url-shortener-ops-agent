"""IP·비밀값 판별과 가리기. Hermes 없이 시험할 수 있는 순수 함수만 둔다."""
from __future__ import annotations

import ipaddress
import re
from typing import Any, Iterable, Tuple

# 숫자 경계: 앞뒤가 숫자이거나 '숫자.'·'.숫자'로 이어지면 IP가 아니다(1.2.3.4.5). 문장 끝 마침표(…5.)·글자에 붙은 IP는 잡는다
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?!\.?\d)")

SECRET_PATTERNS = [re.compile(p) for p in (
    r"sk-ant-[A-Za-z0-9_\-]{8,}",          # Anthropic 키
    r"xox[abposr]-[A-Za-z0-9\-]{8,}",       # Slack 토큰
    r"xapp-[A-Za-z0-9\-]{8,}",              # Slack 앱 토큰
    r"https://hooks\.slack\.com/\S+",       # Slack Incoming Webhook 주소
    r"AKIA[0-9A-Z]{16}",                    # AWS 액세스 키
    r"gh[pousr]_[A-Za-z0-9]{20,}",          # GitHub 토큰
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)\b(password|passwd|pgpassword|secret)\s*[:=]\s*\S+",
)]

# 문서·시험용 주소 대역(RFC 5737). 시연에서 실제 IP 대신 쓸 수 있게 시나리오로만 허용한다.
TEST_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]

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


def mask(text: str) -> str:
    out = IPV4.sub(IP_MASK, text or "")
    for p in SECRET_PATTERNS:
        out = p.sub(SECRET_MASK, out)
    return out


def mask_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return mask(obj)
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v) for v in obj]
    return obj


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
