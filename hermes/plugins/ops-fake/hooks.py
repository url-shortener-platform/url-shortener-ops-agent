"""안전 훅. pre_tool_call은 진행 줄이 나가기 전에 돈다(v0.23.5 소스 확인)."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from . import audit, clusters, context, guard, instance, ledger, llmguard, logmask, people, slackread, waits

BLOCK_IP = ("차단: 툴 인자에 IP 주소가 들어 있습니다. IP는 툴이 요청자 원문에서 직접 읽으므로 "
            "인자에서 빼고 다시 부르세요.")
BLOCK_SECRET = "차단: 툴 인자에 비밀값으로 보이는 문자열이 들어 있습니다. 빼고 다시 부르세요."


def pre_tool_call(tool_name: str = "", args: Optional[Dict[str, Any]] = None, **kw: Any):
    """IP·비밀값이 든 호출을 막고, 의도를 감사 기록에 남긴다. 기록에 실패하면 막는다(예외를 던지지 않고 block을 돌려준다)."""
    try:
        args = args or {}
        has_ip, has_secret = guard.scan(args)
        ctx = context.get()
        entry = {"phase": "intent", "tool": tool_name, "actor": ctx.get("actor", ""), "request_id": _thread_rid(ctx),
                 "call": kw.get("tool_call_id", ""), "goal": str(args.get("goal", ""))[:80], "args": args}
        if not instance.owner():  # 컨테이너 가드: 데이터 폴더의 주인이 아니면 어떤 툴도 실행하지 않는다
            entry["blocked"] = "instance"
            audit.append(entry)
            return {"action": "block", "message": instance.BLOCK}
        if has_ip or has_secret:
            entry["blocked"] = "ip" if has_ip else "secret"
            audit.append(entry)
            return {"action": "block", "message": BLOCK_IP if has_ip else BLOCK_SECRET}
        audit.append(entry)
    except Exception as e:  # 감사 기록 실패 → 실행하지 않는다
        return {"action": "block", "message": f"차단: 감사 기록 실패({type(e).__name__}). 기록 없이는 툴을 실행하지 않습니다."}
    if tool_name == "clarify":
        try:
            _clarify_started()
        except Exception:
            pass  # 기다림 표시 실패는 질문을 막을 이유가 아니다. 이때는 가짜 ops-report의 15분 규칙이 닫는다
    return None


def _thread_rid(ctx: Optional[Dict[str, Any]] = None) -> str:
    """이번 턴 스레드의 요청 번호(툴과 같은 계산: 채널+스레드). 장부가 아직 없어도 같은 값이다. 스레드 밖이면 빈 값."""
    ctx = context.get() if ctx is None else ctx
    if not ctx.get("chat") or not ctx.get("thread"):
        return ""
    return ledger.request_id(ctx["chat"], ctx["thread"])


def _open_request() -> Optional[str]:
    """이번 턴 스레드의 열린 요청 번호. 없거나 끝났으면 None."""
    rid = _thread_rid()
    if not rid:
        return None
    d = ledger.load(rid)
    return rid if d and d.get("state") != "settled" else None


def _open_for_clarify() -> Optional[str]:
    """요청이 열리기 전의 추가 질문(예: "RDS 저장공간 좀 늘려줘"에 몇 GB인지 묻기)이면 값 변경 요청을 먼저 연다.
    그래야 답이 없거나 그 사이 Hermes가 다시 떠도 장부·요청 상태 Issue가 남고, ops-sweep이 시간 초과 결과물로 닫는다(12-04 시험 C).
    이미 끝난 요청이 있는 스레드나 요청 권한이 없는 발신자면 열지 않는다."""
    rid = _thread_rid()
    if not rid or ledger.load(rid):
        return None
    from . import changetools, tools  # 순환 import를 피한다
    d, err = tools._open(rid, context.get(), changetools.KIND_VALUE)
    if err or not d:
        return None
    ledger.update(rid, lambda x: x.setdefault("steps", []).append(
        {"kst": ledger.kst(), "tool": "clarify", "goal": "", "outcome": "추가 질문 전에 요청 열림"}))
    return rid


def _clarify_started() -> None:
    """추가 질문을 띄우기 직전: 이제 버튼 답을 기다린다고 장부에 적는다(제한은 Hermes clarify_timeout)."""
    rid, limit = _open_request() or _open_for_clarify(), waits.clarify_limit_min()
    if rid and limit > 0 and not (ledger.load(rid) or {}).get("volume"):  # 증설 PR(6단계-3h)의 기다림은 병합·확인이다. 질문이 덮지 않는다
        ledger.update(rid, lambda d: waits.start(d, "clarify", limit) if d.get("state") != "settled" else None)


def _clarify_finished(result: Any) -> None:
    """추가 질문이 끝난 뒤: 시간 초과(outcome=timed_out)면 그 자리에서 요청을 닫고, 아니면 기다림을 지운다.
    결과 모양은 v0.23.5 tools/clarify_tool.py의 {"responses": [...], "outcome", "notice"?}다."""
    body = json.loads(result) if isinstance(result, str) else {}
    outcome = body.get("outcome") if isinstance(body, dict) else None
    rid = _open_request()
    if not rid:
        return

    def fn(d):
        if d.get("state") == "settled" or d.get("volume"):  # 증설 요청은 질문에 답이 없어도 닫지 않는다(PR이 열려 있거나 병합됐다)
            return
        if outcome == "timed_out":
            asking = d.get("asking") if (d.get("asking") or {}).get("what") == "clarify" else \
                {"what": "clarify", "since": ledger.iso(), "limit_min": waits.clarify_limit_min()}
            d.setdefault("steps", []).append({"kst": ledger.kst(), "tool": "clarify", "goal": "", "outcome": "응답 시간 초과"})
            ledger.settle(d, "expired", waits.expired_summary(asking))
        else:
            waits.clear(d, "clarify")
    ledger.update(rid, fn)


def _outcome(result: Any) -> str:
    """감사 기록의 결과 칸. OPS 툴은 ok/error:<코드>, Hermes clarify는 outcome:<submitted|timed_out|…>."""
    if isinstance(result, str):
        try:
            body = json.loads(result)
            if isinstance(body, dict):
                if "ok" in body:
                    return "ok" if body.get("ok") else f"error:{body.get('error', '?')}"
                if "outcome" in body:
                    return f"outcome:{body.get('outcome')}"
                if "error" in body:
                    return "error:" + str(body.get("error"))[:40]
                return "json"
        except ValueError:
            pass
        return "text"
    return type(result).__name__


def post_tool_call(tool_name: str = "", args: Optional[Dict[str, Any]] = None, result: Any = None, **kw: Any):
    try:
        audit.append({"phase": "result", "tool": tool_name, "request_id": _thread_rid(), "call": kw.get("tool_call_id", ""),
                      "outcome": _outcome(result), "status": kw.get("status", ""),
                      "duration_ms": kw.get("duration_ms")})
    except Exception:
        pass  # 결과 기록 실패는 audit.verify의 의도·결과 짝 불일치로 드러난다
    if tool_name == "clarify":
        try:
            _clarify_finished(result)
        except Exception:
            pass  # 닫기 실패면 가짜 ops-report가 clarify 마감 뒤에 닫는다(fake-report/post.py expiry)


def transform_tool_result(tool_name: str = "", result: Any = None, **_kw: Any) -> Optional[str]:
    """모든 툴 결과에서 AWS 계정 ID를 가린 뒤 모델에 넘긴다(6단계-3f, 결정 12). 바꿀 것이 없으면 None.
    읽기 툴은 자기 안에서 이미 가렸다. Hermes는 이 훅이 실패하면 원문을 넘기므로 오류는 여기서 잡아 결과를 버린다."""
    if not isinstance(result, str) or not result:
        return None
    try:
        strict = clusters.strict_here()
        try:
            body = json.loads(result)
        except ValueError:
            body = None
        if isinstance(body, (dict, list)):  # 수는 그대로 두고 글자 칸만 가린다
            masked = guard.mask_accounts_obj(body, strict)
            text = result if masked == body else json.dumps(masked, ensure_ascii=False)
            for a in guard.known_accounts():  # 칸 이름이나 수로 온 우리 계정 ID까지
                text = text.replace(a, guard.ACCOUNT_MASK)
            return text if text != result else None
        out = guard.mask_accounts(result, strict)
        return out if out != result else None
    except Exception as e:
        return json.dumps({"ok": False, "error": "mask_failed",
                           "message": f"결과에서 계정 ID를 가리지 못해 버림({type(e).__name__}). 툴은 이미 실행됐으니 다시 부르기 전에 상태를 확인"},
                          ensure_ascii=False)


MEDIA_NOTE = "[첨부 파일 뺌: prod 채널에서는 그림·파일을 모델에 넘기지 않는다(글로 풀린 내용만 읽음). 필요한 내용은 글로 받을 것]"


def _platform(source: Any) -> str:
    p = getattr(source, "platform", None)
    return str(getattr(p, "value", p) or "").lower()


def pre_gateway_dispatch(event: Any = None, **_kw: Any):
    """신원 대응표(people.yaml)에 없는 Slack 발신자의 글은 모델에 닿기 전에 버린다.

    SLACK_ALLOW_BOTS=mentions이면 멘션하는 봇은 누구든(보낸 사람 ID 없는 Webhook 포함) 사람용
    허용 목록을 건너뛴다(v0.23.5 gateway/authz_mixin.py:763-781, 12-02 알람 시험 C·D에서 확인).
    이 훅은 인증 전에 돈다(gateway/run_inbound.py:223). 훅이 예외를 던지면 Hermes는 그대로 통과시키므로
    (hermes_cli/plugins_dispatch.py ainvoke_hook) 여기서 모든 오류를 잡아 버리는 쪽(skip)으로 닫는다.
    Slack이 아닌 경로(컨테이너 안 api_server 등, 밖에 열려 있지 않음)는 건드리지 않는다."""
    try:
        logmask.apply()  # 이번 턴의 로그가 찍히기 전에(멱등). 실패해도 발신자 판정은 계속한다
    except Exception:
        pass
    try:
        if not instance.owner():  # 컨테이너 가드: 주인이 아닌 Hermes는 어떤 글도 모델에 넘기지 않는다
            return {"action": "skip", "reason": "ops-fake: 같은 데이터 폴더를 다른 Hermes가 쓰는 중"}
        source = getattr(event, "source", None)
        strict = clusters.strict_here(str(getattr(source, "chat_id", None) or ""))  # prod 채널이면 계정 ID를 엄격하게
        platform = _platform(source)
        if not platform:
            return {"action": "skip", "reason": "ops-fake: 발신 경로를 알 수 없음"}
        if platform != "slack":
            return None
        uid = str(getattr(source, "user_id", None) or "")
        if not uid:
            return {"action": "skip", "reason": "ops-fake: 보낸 사람 ID 없음(Webhook 등)"}
        who = people.find(uid)
        if who is None:
            return {"action": "skip", "reason": f"ops-fake: 신원 대응표에 없는 발신자 {uid}"}
        # 스레드 이전 글(Hermes가 모델 맥락으로 붙이는 channel_context)에서 ops-report가 올린 DB 접근 결과물의
        # 접속 안내 줄을 뺀다(6단계-2e-3 후속). 사람 글은 그대로. 대화 저장보다 먼저라 세션 기록에도 남지 않는다.
        # rewrite는 text만 바꾸므로 같은 이벤트의 칸을 직접 고친다(rewrite의 dataclasses.replace도 이 값을 옮긴다).
        # 이어서 IPv4·비밀값을 가린다(아래 이번 턴 글과 같은 가림): 요청자가 Hermes를 부르지 않고 스레드에 쓴 IP도
        # 나중에 부르면 이 맥락으로 들어온다. 안내 거르기는 원문과 글자로 대조하므로 가림은 그 뒤에 한다.
        cc = getattr(event, "channel_context", None)
        if isinstance(cc, str) and cc:
            try:
                scrubbed = slackread.scrub_event_context(cc, str(getattr(source, "chat_id", None) or ""),
                                                         str(getattr(source, "thread_id", None) or ""))
                scrubbed = guard.mask(scrubbed, strict)
            except Exception as e:  # 거르기 실패: 맥락만 가리고 이번 글은 그대로 넘긴다(글을 조용히 버리지 않게)
                scrubbed = f"[스레드 이전 글 가림: 거르기 실패({type(e).__name__})]\n\n"
            if scrubbed != cc:
                event.channel_context = scrubbed
        quoted = getattr(event, "reply_to_text", None)  # 답글이 가리키는 글: Hermes가 이번 글 앞에 붙인다(run_inbound.py)
        if isinstance(quoted, str) and quoted:
            event.reply_to_text = guard.mask(quoted, strict)
        # 입구에서 IPv4·비밀값을 가린다(12-03 발견: Hermes 세션 DB·검색 색인·수신 기록·제목에 원문이 남음).
        # rewrite는 대화 저장보다 먼저 적용된다(v0.23.5 gateway/run_inbound_hooks.py). IP 등록 툴은
        # Slack 원문을 직접 읽으므로(slackread) 모델에게 가린 글을 줘도 기능은 그대로다.
        text = getattr(event, "text", None)
        if isinstance(text, str) and text:
            masked = text
            if who.get("kind") == "bot" or "reporter" in (who.get("roles") or []):
                masked = slackread.strip_guide_text(masked)  # 봇이 Hermes를 불러 올린 글(이어보기 등)에 안내가 섞여도
            masked = guard.mask(masked, strict)
        else:
            text = masked = ""
        if strict and getattr(event, "media_urls", None):  # 그림 속 계정 ID·IP는 가릴 수 없다. prod 채널에서는 모델에 넘기지 않는다
            event.media_urls, event.media_types = [], []
            for extra in ("media_text_inlined", "media_filenames"):
                if hasattr(event, extra):
                    setattr(event, extra, [])
            masked = (masked + "\n\n" + MEDIA_NOTE).strip()
        if masked != text:
            return {"action": "rewrite", "text": masked}
        return None
    except Exception as e:  # 대응표를 못 읽는 등 → 버린다
        return {"action": "skip", "reason": f"ops-fake: 발신자 확인 실패({type(e).__name__})"}


def transform_llm_output(response_text: str = "", **_kw: Any) -> Optional[str]:
    """최종 답에 IP·비밀값이 있으면 가린다. LLM 사용액이 상한의 80%를 넘었으면 하루 한 번 한 줄을 붙인다.
    바꿀 것이 없으면 None(원문 유지)."""
    if not response_text:
        return None
    out = guard.mask(response_text, clusters.strict_here())
    try:
        if not out.startswith(llmguard.BLOCK_HEAD):  # 상한 막기 글에는 붙이지 않는다
            out += llmguard.budget_note()
    except Exception:
        pass  # 알림 실패는 답을 바꿀 이유가 아니다
    return out if out != response_text else None
