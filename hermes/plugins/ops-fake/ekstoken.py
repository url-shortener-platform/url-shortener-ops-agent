"""EKS 접속 토큰(6단계-3f, 결정 ㉠). 표준 라이브러리로 STS GetCallerIdentity 주소에 SigV4로 서명한다(네트워크 호출 없음).

- 자격은 bin/ops-power.sh up·renew가 쓴 $HERMES_HOME/ops-read-eks/ 파일뿐이다(컨테이너에는 :ro로만 연결). IAM 권한이 0개인
  역할의 최대 4시간 임시 자격이고, 클러스터 안 권한은 RBAC 그룹 ops-agent-read가 정한다.
- 토큰 = "k8s-aws-v1." + URL-safe base64(서명한 주소, 패딩 없음). 서명 헤더는 host·x-k8s-aws-id, 서명 만료 60초, 토큰 유효 15분(문서 확인 ①).
  메모리에만 10분 두고 파일·로그·오류 글에 넣지 않는다.
- endpoint는 이 리전의 EKS 주소 꼴이고 클러스터 이름이 표(clusters.EKS)와 같을 때만 쓴다. 토큰을 다른 곳으로 보내지 않기 위해서다.
- 자격이 없음·만료·모양이 다름은 모두 EksUnavailable로 이유를 말하고 멈춘다. lab으로 바꿔 읽지 않는다.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import clusters, ledger

CACHE_SEC = 600
SIGN_EXPIRES = 60
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
REGION_RE = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d")
FILES = ("cluster.json", "credentials.json", "ca.crt")
OFF = "AWS가 꺼져 있거나 bin/ops-power.sh up을 하지 않음"

_lock = threading.Lock()
_cache: Dict[str, Any] = {}


class EksUnavailable(RuntimeError):
    """EKS에 붙을 수 없는 이유. 글에 자격·주소·계정 ID를 넣지 않는다."""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or "/opt/data") / "ops-read-eks"


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def canonical_query(pairs: List[Tuple[str, str]]) -> str:
    return "&".join(f"{k}={v}" for k, v in sorted((_q(k), _q(v)) for k, v in pairs))


def signature(secret: str, method: str, path: str, query: str, headers: Dict[str, str], payload_hash: str,
              amz_date: str, region: str, service: str) -> str:
    """SigV4 서명(16진수). query는 이미 canonical 꼴이다."""
    names = sorted(h.lower() for h in headers)
    low = {k.lower(): " ".join(v.split()) for k, v in headers.items()}
    creq = "\n".join([method, path, query, "".join(f"{n}:{low[n]}\n" for n in names), ";".join(names), payload_hash])
    day = amz_date[:8]
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(creq.encode("utf-8")).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(b"AWS4" + secret.encode("utf-8"), day), region), service), "aws4_request")
    return hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()


def make_token(cred: Dict[str, str], cluster: str, region: str, now: dt.datetime) -> str:
    amz = now.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    host = f"sts.{region}.amazonaws.com"
    pairs = [("Action", "GetCallerIdentity"), ("Version", "2011-06-15"), ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
             ("X-Amz-Credential", f"{cred['AccessKeyId']}/{amz[:8]}/{region}/sts/aws4_request"), ("X-Amz-Date", amz),
             ("X-Amz-Expires", str(SIGN_EXPIRES)), ("X-Amz-SignedHeaders", "host;x-k8s-aws-id"),
             ("X-Amz-Security-Token", cred["SessionToken"])]
    query = canonical_query(pairs)
    sig = signature(cred["SecretAccessKey"], "GET", "/", query, {"host": host, "x-k8s-aws-id": cluster}, EMPTY_SHA256,
                    amz, region, "sts")
    url = f"https://{host}/?{query}&X-Amz-Signature={sig}"
    return "k8s-aws-v1." + base64.urlsafe_b64encode(url.encode("ascii")).decode("ascii").rstrip("=")


def _read(name: str) -> str:
    try:
        return (home() / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise EksUnavailable(f"EKS 연결 없음({name} 없음): {OFF}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise EksUnavailable(f"EKS 연결 파일 {name}을 읽지 못함({type(e).__name__})") from None


def _json(name: str) -> Dict[str, Any]:
    try:
        d = json.loads(_read(name))
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise EksUnavailable(f"EKS 연결 파일 {name} 모양이 다름. bin/ops-power.sh up을 다시 실행")
    return d


def target() -> Tuple[str, str]:
    """(endpoint, region). 이름·리전·주소 꼴이 맞지 않으면 멈춘다."""
    c = _json("cluster.json")
    region, ep = str(c.get("region") or ""), str(c.get("endpoint") or "")
    if c.get("cluster") != clusters.EKS.id:
        raise EksUnavailable("EKS 연결 파일의 클러스터 이름이 고정표와 다름. 읽지 않음")
    if not REGION_RE.fullmatch(region) or not re.fullmatch(
            rf"https://[A-Za-z0-9]+(?:\.[a-z0-9]+)?\.{re.escape(region)}\.eks\.amazonaws\.com", ep):
        raise EksUnavailable("EKS 연결 파일의 주소가 이 리전의 EKS 주소 꼴이 아님. 읽지 않음")
    return ep, region


def credentials(now: dt.datetime) -> Tuple[Dict[str, str], dt.datetime]:
    c = _json("credentials.json")
    try:
        cred = {k: c[k] for k in ("AccessKeyId", "SecretAccessKey", "SessionToken")}
        exp = dt.datetime.fromisoformat(str(c["Expiration"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        cred, exp = {}, None
    if exp is None or exp.tzinfo is None or not all(isinstance(v, str) and v for v in cred.values()):
        raise EksUnavailable("EKS 읽기 자격 모양이 다름. bin/ops-power.sh renew를 다시 실행")
    if exp <= now:
        raise EksUnavailable(f"EKS 읽기 자격이 만료됨({ledger.kst(exp)}). 사람이 bin/ops-power.sh renew를 실행해야 함")
    return cred, exp


def connection(now: Optional[dt.datetime] = None) -> Tuple[str, str, str]:
    """(endpoint, 토큰, CA 파일 경로). 파일은 부를 때마다 읽는다(renew·down이 바로 보이게). 토큰만 메모리에 둔다."""
    now = now or _now()
    ep, region = target()
    cred, exp = credentials(now)
    if "-----BEGIN CERTIFICATE-----" not in _read("ca.crt"):
        raise EksUnavailable("EKS CA 파일이 PEM 인증서가 아님. bin/ops-power.sh up을 다시 실행")
    key = hashlib.sha256("|".join((ep, cred["AccessKeyId"], cred["SessionToken"])).encode("utf-8")).hexdigest()
    with _lock:
        if _cache.get("key") != key or not (now < _cache["until"]):
            _cache.clear()
            _cache.update(key=key, token=make_token(cred, clusters.EKS.id, region, now),
                          until=min(now + dt.timedelta(seconds=CACHE_SEC), exp))
        return ep, _cache["token"], str(home() / "ca.crt")


def forget() -> None:
    """401을 받으면 다음 번에 새로 서명하게 한다."""
    with _lock:
        _cache.clear()
