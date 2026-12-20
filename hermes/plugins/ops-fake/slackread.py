"""스레드에서 요청자 본인의 편집되지 않은 글만 읽어 공인 IPv4를 찾는다. IP는 LLM에게 넘기지 않는다.

스레드 맥락 거르기(6단계-2e-3 후속): Hermes가 스레드 이전 글을 모델 맥락(event.channel_context)으로 붙일 때,
ops-report 봇이 올린 DB 접근 결과물의 접속 안내 줄(호스트 키·지문·known_hosts·ssh·psql 명령, bastion·복제본 주소)은 뺀다.
상태 첫 줄과 요청 번호 줄은 남긴다. 사람 글은 건드리지 않는다. 출처를 가릴 수 없는 안내 모양은 자르는 쪽으로 닫는다."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from . import guard, people

Fetch = Callable[[str, str], List[Dict]]
_FETCH: Optional[Fetch] = None  # 시험에서 바꿔 끼운다


def set_fetch(fn: Optional[Fetch]) -> None:
    global _FETCH
    _FETCH = fn


def _slack_fetch(channel: str, thread_ts: str, timeout: float = 10) -> List[Dict]:
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("SLACK_BOT_TOKEN 없음")
    # include_all_metadata: 결과물 표지(event_type ops_result)를 맥락 거르기가 본다. 다른 쓰는 곳은 이 칸을 읽지 않는다
    q = urllib.parse.urlencode({"channel": channel, "ts": thread_ts, "limit": 200, "include_all_metadata": "true"})
    req = urllib.request.Request(f"https://slack.com/api/conversations.replies?{q}",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(f"Slack 오류: {body.get('error')}")
    return body.get("messages") or []


# 호스트명 속 IP(10.0.0.1.nip.io, app.203.0.113.5.sslip.io)는 요청자 IP 답글이 아니다: 뒤에 이름 묶음이 두 개 이상
# (".글자….글자") 붙으면 뺀다. 문장 끝 마침표(…5.)·붙여 쓴 한 단어(…5.Thanks)는 그대로 받는다.
# 가림(guard.mask)은 이와 따로 호스트명 속 IP도 가린다.
_IN_HOSTNAME = re.compile(r"\.[A-Za-z0-9-]*[A-Za-z][A-Za-z0-9-]*\.[A-Za-z]")
_PREFIX = re.compile(r"/(\d{1,2})(?!\d)")


def reply_ipv4s(text: str) -> Tuple[List[str], Optional[str]]:
    """(요청자 답글의 IP 후보(중복 없이, 나온 순서), 문제). guard.IPV4 숫자 경계, 호스트명 속 IP는 뺀다.
    /32가 아닌 범위가 붙으면 문제로 낸다(accesstools.judge_ip_text와 같은 방향, 문구에 IP를 넣지 않는다)."""
    text = text or ""
    found: List[str] = []
    for m in guard.IPV4.finditer(text):
        if _IN_HOSTNAME.match(text, m.end()):
            continue
        pre = _PREFIX.match(text, m.end())
        if pre and pre.group(1) != "32":
            return [m.group(0)], "IP 글에 /32가 아닌 범위가 있음(주소 하나만)"
        if m.group(0) not in found:
            found.append(m.group(0))
    return found, None


def requester_ipv4(channel: str, thread_ts: str, requester: str, allow_test_net: bool = False,
                   window_s: int = 600) -> Tuple[Optional[str], str]:
    """(IP 또는 None, 사유). 요청자 글이 아니거나, 편집됐거나, 10분이 지났으면 보지 않는다.
    IP 후보가 있는 글 중 가장 최근 글 하나만 판정한다: 그 글에 주소가 둘 이상이거나, 범위이거나, 사설·예약 대역이면
    거절하고 앞 글로 물러나지 않는다(요청자가 마지막에 보낸 뜻을 따른다, accesstools.find_ip_message와 같은 방향).
    앞선 글의 사설 IP나 호스트명 속 IP는 판정을 막지 않는다."""
    fetch = _FETCH or _slack_fetch
    try:
        messages = fetch(channel, thread_ts)
    except Exception as e:  # 네트워크·권한 오류
        return None, f"스레드를 읽지 못함({type(e).__name__})"
    now = time.time()
    latest: Optional[Tuple[List[str], Optional[str]]] = None
    for m in messages:
        if m.get("user") != requester or m.get("edited") or m.get("bot_id") or m.get("subtype"):
            continue
        try:
            if now - float(m.get("ts", "0")) > window_s:
                continue
        except ValueError:
            continue
        ips, problem = reply_ipv4s(m.get("text", ""))
        if ips:
            latest = (ips, problem)  # 메시지는 시간순이다
    if latest is None:
        return None, "요청자 본인이 10분 안에 보낸 편집되지 않은 글에서 IPv4를 찾지 못함"
    ips, problem = latest
    if problem:
        return None, problem
    if len(ips) > 1:
        return None, "가장 최근 IP 글에 IPv4 주소가 둘 이상(하나만 다시 보내야 함)"
    if not guard.public_ipv4(ips[0], allow_test_net=allow_test_net):
        return None, "요청자가 보낸 주소가 공인 IPv4가 아님(사설·예약 대역 거절)"
    return ips[0], "요청자 원문 1건"


# ---------- 스레드 맥락 거르기(6단계-2e-3 후속) ----------
# 봇 결과물에서 뺄 줄: 안내 줄 모양(accesstools.guide_lines·ops-exec opsaccess.guide_lines의 ① ② ③ 범위:)과
# 안내에만 나오는 값(호스트 키·지문·known_hosts·ssh -N/-T·hostaddr·op-…@). 주소·psql은 다른 결과물에도 나올 수 있어 넣지 않는다.
GUIDE_LINE_RE = re.compile(
    r"^\s*(?:[①②③]\s*(?:호스트 키|터널|접속)|범위\s*:\s*읽기 복제본)"
    r"|known_hosts|UserKnownHostsFile|HostKeyAlgorithms|ssh-ed25519\s+AAAA|SHA256:[A-Za-z0-9+/]{20,}"
    r"|\bssh\s+-[NT]\b|hostaddr=|\bop-[0-9a-f]{8}@")
# 출처를 모르는 줄에서 자를 모양: 위 + bastion·복제본 주소·psql(넓게, 닫는 쪽)
GUIDE_SIG_RE = re.compile(
    r"[①②③]\s*(?:호스트 키|터널|접속)|범위\s*:\s*읽기 복제본|known_hosts|UserKnownHostsFile|HostKeyAlgorithms"
    r"|ssh-ed25519\s+AAAA|SHA256:[A-Za-z0-9+/]{20,}|\bssh\s+-[NT]\b|psql|hostaddr="
    r"|\bop-[0-9a-f]{8}@|\.compute\.amazonaws\.com|\.rds\.amazonaws\.com")
ACCESS_HEAD = "bastion SSH 터널"  # 접근 결과물 첫 줄(accesstools.TITLE의 일부). 안내 글자가 바뀌어도 표지로 거른다
GUIDE_MASK = "[접속 안내는 모델에 넘기지 않음: 요청자는 Slack 결과물에서 직접 봄]"
CONTEXT_FETCH_TIMEOUT_S = 3  # 훅은 gateway 이벤트 루프 위에서 동기로 돈다(v0.23.5 plugins_dispatch). 넘으면 닫는 쪽
_MENTION_RE = re.compile(r"<@[A-Z0-9]+>")
_LINE_HEAD_RE = re.compile(r"^((?:\[thread parent\] )?(?:\[unverified\] )?[^\n]*?: )")


def _collapse(text: str) -> str:
    """Hermes가 맥락 한 줄을 만들 때와 같은 접기(gateway.session.neutralize_untrusted_inline_text, v0.23.5)."""
    t = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    t = "".join(ch if ch >= " " or ch == "\t" else " " for ch in t)
    return " ".join(t.split())


def _norm(text: str) -> str:
    """대조용: 멘션을 모두 빼고 접는다(Hermes는 자기 봇 멘션을 빼고 렌더한다)."""
    return _collapse(_MENTION_RE.sub(" ", text or ""))


def is_report_message(m: Dict) -> bool:
    """줄을 뺄 봇 글: 신원 대응표의 ops-report(reporter)이거나, 봇 표지가 있는 접근 결과물."""
    if people.has_role(str(m.get("user") or ""), "reporter"):
        return True
    bot = bool(m.get("bot_id") or m.get("bot_profile") or m.get("subtype") == "bot_message")
    return bot and ACCESS_HEAD in "\n".join((m.get("text") or "").split("\n")[:3])


def _guide_indexes(lines: List[str], result_meta: bool) -> List[int]:
    """봇 글 줄 중 뺄 줄 번호. 안내 줄 모양이거나, 결과물 표지가 있는 '열림' 접근 결과물이면 상태 줄 다음 다음 줄부터
    (상태·요청 번호 줄만 남김: 안내 글자가 바뀌어도 거른다). 상태 줄은 앞 세 줄 안에서 찾는다(앞 멘션·빈 줄)."""
    drop = {i for i, line in enumerate(lines) if GUIDE_LINE_RE.search(line)}
    if result_meta:
        head = next((i for i, line in enumerate(lines[:3]) if ACCESS_HEAD in line and "열림" in line), None)
        if head is not None:
            drop |= set(range(head + 2, len(lines)))
    return sorted(drop)


def strip_guide_text(text: str, result_meta: bool = False) -> str:
    """봇 글 원문(여러 줄)에서 안내 줄을 빼고 끝에 가림 표시를 붙인다. 뺄 줄이 없으면 그대로."""
    lines = (text or "").split("\n")
    drop = _guide_indexes(lines, result_meta)
    if not drop:
        return text
    return "\n".join([l for i, l in enumerate(lines) if i not in drop] + [GUIDE_MASK])


def _cut_sig(s: str) -> str:
    m = GUIDE_SIG_RE.search(s)
    return s if not m else (s[:m.start()].rstrip() + " " + GUIDE_MASK).lstrip()


def scrub_thread_context(context: str, messages: Optional[List[Dict]]) -> str:
    """Hermes 스레드 맥락 글(한 줄 = 글 하나, 줄바꿈은 공백으로 접힘)에서 ops-report 결과물의 안내 부분을 뺀다.

    messages는 같은 스레드의 Slack 원문(conversations.replies). 맥락 줄 본문('이름: ' 뒤)을 원문 글과 앞에서부터 대조해
    가장 길게 맞는 글을 그 줄의 출처로 본다(짧은 사람 글이 봇 줄의 부분으로 잡히지 않게). 출처가
    - 안내가 든 ops-report 글이면: 그 글 원문에서 안내 줄을 뺀 것으로 바꾼다(뒤에 붙은 블록 글도 버림).
    - 다른 글(사람, 안내 없는 봇 글)이면: 그대로.
    - 없으면(원문을 못 읽음, 렌더가 다름): 안내 모양이 있으면 그 자리부터 자른다(사람 글이어도, 닫는 쪽).
    모델 자신의 이전 답([assistant] 줄)은 그대로 둔다(모델이 쓴 글이다)."""
    if not isinstance(context, str) or not context:
        return context
    if not (GUIDE_SIG_RE.search(context) or ACCESS_HEAD in context):
        return context
    keys: List[Tuple[str, Optional[str]]] = []  # (대조 열쇠, 바꿀 글 또는 None=그대로)
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        text = (m.get("text") or "").strip()
        if not _norm(text):
            continue
        repl: Optional[str] = None
        if is_report_message(m):
            lines = text.split("\n")
            meta = (m.get("metadata") or {}).get("event_type") == "ops_result"
            drop = _guide_indexes(lines, meta)
            if drop:
                repl = _collapse(strip_guide_text(text, meta))
                head = _norm("\n".join(lines[:drop[0]]))
                if head:
                    keys.append((head, repl))  # 블록 글 등으로 전체가 안 맞아도 안내 앞부분으로 잡는다
        keys.append((_norm(text), repl))
    out = []
    for line in context.split("\n"):
        if line.startswith("[assistant] "):
            out.append(line)
            continue
        hm = _LINE_HEAD_RE.match(line)
        prefix, body = (hm.group(1), line[hm.end():]) if hm else ("", line)
        nbody = _norm(body)
        best: Optional[Tuple[str, Optional[str]]] = None
        for key, repl in keys:
            if nbody.startswith(key) and (best is None or len(key) > len(best[0])):
                best = (key, repl)
        if best is not None:
            if best[1] is not None:
                line = prefix + best[1]
        elif GUIDE_SIG_RE.search(line):
            line = _cut_sig(line)              # 출처를 모르는 안내 모양: 자른다
        out.append(line)
    return "\n".join(out)


def scrub_event_context(context: str, channel: str, thread_ts: str) -> str:
    """스레드 원문을 다시 읽어(Hermes가 읽은 것과 같은 API) scrub_thread_context에 넘긴다. 읽기 실패·시간 초과면 닫는 쪽."""
    if not isinstance(context, str) or not context or not (GUIDE_SIG_RE.search(context) or ACCESS_HEAD in context):
        return context
    messages: Optional[List[Dict]] = None
    if channel and thread_ts:
        try:
            messages = _FETCH(channel, thread_ts) if _FETCH else _slack_fetch(channel, thread_ts,
                                                                              timeout=CONTEXT_FETCH_TIMEOUT_S)
        except Exception:
            messages = None
    return scrub_thread_context(context, messages)
