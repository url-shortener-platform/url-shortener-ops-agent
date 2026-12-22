"""ops-fake: 첫 시연용 가짜 운영 툴 6개와 안전 훅."""
from __future__ import annotations

from . import accesstools, autochain, changetools, draftboard, hooks, instance, llmguard, logmask, oncalltools, readtools, statesync, tools, waits


def register(ctx) -> None:
    # 컨테이너 가드(5단계-8): 데이터 폴더 잠금을 잡은 쪽만 일한다. 못 잡으면 훅이 글·툴을 막고, 다음 글·툴 때 다시 잡아 본다.
    # 장부 사본 보내기도 주인이 된 뒤에만(두 쪽이 같은 Issue를 고치지 않게) — 주인이 되는 순간 instance.ON_OWNER가 켠다.
    instance.ON_OWNER.append(statesync.start)
    if not instance.claim():
        print(f"ops-fake: 같은 데이터 폴더를 다른 프로세스가 잡고 있음 → 잡을 때까지 글·툴을 막음 {instance.holder()}", flush=True)
    # Hermes 로그에 사람 글 원문·IPv4가 남지 않게(발견 ③). 메시지마다 pre_gateway_dispatch에서도 다시 건다.
    logmask.apply()
    # 추가 질문 카드의 고정 문구(제한 시간 안내, 시간 초과 안내)를 한국어로 덮어쓴다. config.yaml display.language: ko와 함께 쓴다.
    if hasattr(ctx, "register_locale"):
        ctx.register_locale("ko", waits.locale_ko())
    for name, schema, handler, emoji in tools.TOOLS:
        ctx.register_tool(name=name, toolset="ops-fake", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # 읽기 툴(설계 P1): 채널이 가리키는 클러스터(lab·EKS)의 실제 상태를 읽기 전용 계정으로 읽는다
    for name, schema, handler, emoji in readtools.TOOLS:
        ctx.register_tool(name=name, toolset="ops-read", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # 값 변경 PR 툴(설계 P2·R2·R4·G5, 2단계-4): hermes-pr App으로 실제 플랫폼 저장소에 PR을 연다. 병합은 사람이 한다
    for name, schema, handler, emoji in changetools.TOOLS:
        ctx.register_tool(name=name, toolset="ops-change", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # Grafana 초안 대시보드(설계 P4 draft_dashboard·R5, 2단계-8-5): ops-draft 폴더만 쓰는 키로 바로 만든다
    for name, schema, handler, emoji in draftboard.TOOLS:
        ctx.register_tool(name=name, toolset="ops-change", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # 비상 호출(5단계-2, 설계 I6): Grafana IRM으로 휴대폰 호출. 알람 스레드·관리자만, 같은 스레드는 한 건으로 묶임
    for name, schema, handler, emoji in oncalltools.TOOLS:
        ctx.register_tool(name=name, toolset="ops-change", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # 자동 사슬(5단계-4, 설계 P7·I3·결정 6): 알람 봇 스레드의 활성 알람을 고정 대응표로만 조치. 시작 알림 뒤에만 ops-run
    for name, schema, handler, emoji in autochain.TOOLS:
        ctx.register_tool(name=name, toolset="ops-change", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # prod DB 접근(6단계-2c-3, 설계 C4·T2): ops-exec ops-access → 화면 승인 → bastion SSH 터널. IP는 툴이 Slack 원문에서 위치만 찾는다
    for name, schema, handler, emoji in accesstools.TOOLS:
        ctx.register_tool(name=name, toolset="ops-change", schema=schema, handler=handler,
                          description=schema["description"], emoji=emoji)
    # 요청 상태 Issue로 장부 사본 보내기(2단계-5). hermes-exec 키가 연결돼 있을 때만 켜진다
    ctx.register_hook("pre_tool_call", hooks.pre_tool_call)
    ctx.register_hook("post_tool_call", hooks.post_tool_call)
    ctx.register_hook("transform_tool_result", hooks.transform_tool_result)
    ctx.register_hook("transform_llm_output", hooks.transform_llm_output)
    ctx.register_hook("pre_gateway_dispatch", hooks.pre_gateway_dispatch)
    # LLM 상한·장애 때 비상 호출(5단계-8, 결정 8): 알람 턴에서 모델을 못 쓰면 20분을 기다리지 않고 코드가 부른다
    ctx.register_hook("pre_llm_call", llmguard.pre_llm_call)
    ctx.register_hook("pre_api_request", llmguard.pre_api_request)
    ctx.register_hook("post_api_request", llmguard.post_api_request)
    ctx.register_hook("api_request_error", llmguard.api_request_error)
    ctx.register_hook("post_llm_call", llmguard.post_llm_call)
