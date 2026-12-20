"""스레드 맥락 거르기(6단계-2e-3 후속) 시험.

ops-state(ops-report 봇)가 스레드에 올린 DB 접근 결과물의 접속 안내 줄이 Hermes 스레드 맥락(event.channel_context)을 거쳐
외부 모델로 가지 않는지 본다. 맥락 글은 Hermes v0.23.5 _format_thread_context와 같은 모양(머리 줄 + 글마다 한 줄,
줄바꿈은 공백으로 접힘)으로 만든다.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402
import test_accesstools as ta  # noqa: E402

A, B, REPORT, CHAN, THREAD = base.A, base.B, base.REPORT, base.CHAN, base.THREAD
RID = "op-0000aaaa"
HEAD = (f"*✅ prod DB 접근(bastion SSH 터널·읽기 복제본) 열림: 요청 `{RID}` · DB 사용자 `op_0000aaaa` · 만료 14:00 KST(120분) · "
        f"만료되면 규칙·계정·세션이 자동으로 닫힘 — run 123*")
NUM = f"`{RID}` · 요청 <@{A}> · 12:00~12:05 KST · 세부: <https://github.com/o/r/issues/88|요청 상태 Issue>(비공개)"
RESULT = "\n".join([HEAD, NUM] + ta.GUIDE)
# 안내에만 있는 값(모델에 가면 안 되는 것)
LEAKS = (ta.HOSTKEY, ta.HOSTKEY_FP, ta.BASTION, ta.REPLICA, "known_hosts", "ssh -N", "ssh -T", "psql", "UserKnownHostsFile",
         f"{RID}@")
HUMAN_PASTE = f"<@UHERMES01> 이 명령이 안 돼요 `ssh -N -L 5432:{ta.REPLICA}:5432 {RID}@{ta.BASTION}` 왜 그런가요?"


def collapse(s):
    return " ".join(str(s).replace("\n", " ").split())


def context(*lines):
    return ("[Thread context — prior messages in this thread (not yet in conversation history):]\n"
            + "\n".join(lines) + "\n[End of thread context]\n\n")


def bot_line(text=RESULT, extras=""):
    return "ops-report: " + collapse(text + ("\n" + extras if extras else ""))


def result_msg(text=RESULT, meta=True, ts="1764640001.000100"):
    m = {"user": REPORT, "bot_id": "BREPORT01", "ts": ts, "text": text}
    if meta:
        m["metadata"] = {"event_type": "ops_result", "event_payload": {"request_id": RID}}
    return m


class ThreadGuideTest(base.Base):
    def setUp(self):
        super().setUp()
        self.fetches = 0

        def fetch(ch, ts):
            self.fetches += 1
            return list(self.messages)
        self.slackread.set_fetch(fetch)
        self.messages = [
            {"user": A, "ts": THREAD, "text": "<@UHERMES01> prod DB 읽기 접근 2시간 부탁해요"},
            result_msg(),
        ]

    def scrub(self, ctx):
        return self.slackread.scrub_event_context(ctx, CHAN, THREAD)

    def assertNoGuide(self, s):
        for leak in LEAKS:
            self.assertNotIn(leak, s, leak)

    def test_result_guide_removed_status_kept(self):
        parent = "[thread parent] 홍길동: prod DB 읽기 접근 2시간 부탁해요"
        mine = "[assistant] 접근 요청을 올렸습니다. 승인 화면에서 승인해 주세요."
        ctx = context(parent, mine, bot_line())
        out = self.scrub(ctx)
        self.assertNoGuide(out)
        self.assertIn(collapse(HEAD), out)          # 상태 첫 줄
        self.assertIn(collapse(NUM), out)           # 요청 번호 줄
        self.assertIn(self.slackread.GUIDE_MASK, out)
        self.assertEqual(out.split("\n")[:3], ctx.split("\n")[:3], "머리 줄·사람 글·모델 자신의 답은 그대로")
        self.assertTrue(out.endswith("[End of thread context]\n\n"))
        self.assertEqual(self.fetches, 1)

    def test_human_paste_untouched(self):
        """사람이 안내 명령을 붙여 물어도 그 글은 그대로(봇 결과물만 거른다)."""
        self.messages.append({"user": A, "ts": "1764640002.000100", "text": HUMAN_PASTE})
        human = "홍길동: " + collapse(HUMAN_PASTE.replace("<@UHERMES01>", ""))
        ctx = context(bot_line(), human)
        out = self.scrub(ctx).split("\n")
        self.assertNoGuide(out[1])
        self.assertEqual(out[2], human)

    def test_unverified_human_untouched(self):
        self.messages.append({"user": B, "ts": "1764640002.000100", "text": "psql 접속은 어떻게 해요?"})
        line = "[unverified] 김철수: psql 접속은 어떻게 해요?"
        self.assertEqual(self.scrub(context(line)), context(line))

    def test_fetch_failure_fails_closed(self):
        """원문을 못 읽으면 출처를 가릴 수 없다: 안내 모양이 든 줄은 사람 글이어도 자른다(모델로 덜 가는 쪽)."""
        def boom(ch, ts):
            raise OSError("slack down")
        self.slackread.set_fetch(boom)
        human = "홍길동: " + collapse(HUMAN_PASTE)
        out = self.scrub(context(bot_line(), human))
        self.assertNoGuide(out)
        self.assertIn("prod DB 접근(bastion SSH 터널", out)  # 안내 앞(상태)은 남는다
        self.assertIn("홍길동: <@UHERMES01> 이 명령이 안 돼요", out)
        self.assertNoGuide(self.slackread.scrub_event_context(context(bot_line()), CHAN, ""))  # 스레드 번호 없음도 같다

    def test_block_extras_also_cut(self):
        """Slack이 붙인 블록 글(rich_text)이 원문 뒤에 다시 붙어도 안내는 남지 않는다."""
        out = self.scrub(context(bot_line(extras="\n".join(ta.GUIDE))))
        self.assertNoGuide(out)
        self.assertIn(collapse(NUM), out)

    def test_rendered_differs_uses_head(self):
        """원문 전체가 맞지 않게 렌더돼도(가운데에 다른 글자) 안내 앞부분 뒤를 자른다."""
        rendered = "ops-report: " + collapse(HEAD + "\n" + NUM + "\n(편집됨)\n" + "\n".join(ta.GUIDE))
        out = self.scrub(context(rendered))
        self.assertNoGuide(out)
        self.assertIn(collapse(NUM), out)

    def test_metadata_cuts_changed_wording(self):
        """안내 글자가 바뀌어(① 등이 없어도) 결과물 표지가 있는 접근 결과물이면 셋째 줄부터 뺀다."""
        odd = "\n".join([HEAD, NUM, "새 안내 형식: 이렇게 접속하세요", "다음 줄도 안내"])
        self.messages[1] = result_msg(odd)
        out = self.scrub(context(bot_line(odd)))
        self.assertNotIn("새 안내 형식", out)
        self.assertNotIn("다음 줄도 안내", out)
        self.assertIn(collapse(NUM), out)
        # 표지가 없으면 안내 모양이 아닌 줄은 그대로(다른 봇 글을 넓게 자르지 않는다)
        self.messages[1] = result_msg(odd, meta=False)
        self.assertEqual(self.scrub(context(bot_line(odd))), context(bot_line(odd)))

    def test_other_results_untouched(self):
        """장애·값 변경 결과물(안내 없음)은 그대로(에이전트가 결과를 읽고 호출하는 흐름이 있다)."""
        inc = "\n".join(["*✅ 조치 완료: OpsApiMemoryHigh*", "*감지:* OpsApiMemoryHigh · 시작 13:10:00 KST",
                         "*조치:* api 재시작", "*호출:* 사람 확인 필요 — 에이전트가 이 결과를 읽고 바로 비상 호출함"])
        self.messages[1] = result_msg(inc)
        ctx = context(bot_line(inc))
        self.assertEqual(self.scrub(ctx), ctx)
        self.assertEqual(self.fetches, 0, "안내 모양이 없으면 스레드를 다시 읽지 않는다")

    def test_partial_result_untouched(self):
        part = ("*⚠️ 일부만 완료: prod DB 접근(bastion SSH 터널·읽기 복제본) — 접근 규칙은 부여됐지만 접속 안내 값이 없거나 맞지 않음*\n"
                + NUM)
        self.messages[1] = result_msg(part)
        ctx = context(bot_line(part))
        self.assertEqual(self.scrub(ctx), ctx)

    def test_short_human_text_does_not_shield_bot_line(self):
        """검토 중간 1: Hermes 멘션이 앞에 붙은 봇 글 + 짧은 사람 글("psql")이 있어도 봇 줄의 안내는 빠진다."""
        mentioned = "<@UHERMES01> 이어보기\n" + RESULT
        self.messages[1] = result_msg(mentioned)
        self.messages.append({"user": A, "ts": "1764640002.000100", "text": "psql"})
        rendered = "ops-report: " + collapse("이어보기\n" + RESULT)  # Hermes는 자기 멘션을 빼고 렌더한다
        out = self.scrub(context(rendered, "홍길동: psql"))
        self.assertNoGuide(out.split("\n")[1])
        self.assertIn(collapse(NUM), out)
        self.assertIn("\n홍길동: psql\n", out)

    def test_metadata_head_after_mention(self):
        """검토 낮음: 상태 줄 앞에 멘션 줄이 있어도 표지 규칙이 걸린다."""
        odd = "\n".join(["<@UHERMES01>", HEAD, NUM, "새 안내 형식: 이렇게 접속하세요"])
        self.messages[1] = result_msg(odd)
        out = self.scrub(context("ops-report: " + collapse(odd.replace("<@UHERMES01>", "")) + " ① 호스트 키"))
        self.assertNotIn("새 안내 형식", out)
        self.assertIn(collapse(NUM), out)

    def test_other_bots_and_results_not_narrowed(self):
        """검토 중간 3: 다른 봇 글·안내 없는 결과물에 주소·psql이 있어도 자르지 않는다. 거절·만료 접근 결과물도 표지로 넓게 자르지 않는다."""
        alert = "*🚨 알람 발생: DbConnHigh*\n*위치:* db.x1y2z3a4b5.ap-northeast-2.rds.amazonaws.com\n① 확인: psql 연결 수"
        inc = "*✅ 조치 완료: DbConnHigh*\n*원인:* url-shortener-db.c1abcd2efgh3.ap-northeast-2.rds.amazonaws.com 연결 많음"
        deny = f"*❌ 거절: prod DB 접근(bastion SSH 터널·읽기 복제본)*\n{NUM}\n할 일: 다시 요청하려면 새 스레드"
        self.messages = [{"user": base.ALERT, "bot_id": "BALERT01", "ts": THREAD, "text": alert},
                         result_msg(inc, ts="1764640001.000100"), result_msg(deny, ts="1764640002.000100")]
        ctx = context("[thread parent] alert-sender: " + collapse(alert), bot_line(inc), bot_line(deny))
        self.assertEqual(self.scrub(ctx), ctx)

    def test_fetch_uses_short_timeout(self):
        """검토 중간 2: 훅은 이벤트 루프 위에서 도니 Slack 읽기는 짧은 제한 시간으로."""
        seen = []

        def fake(ch, ts, timeout=10):
            seen.append(timeout)
            return list(self.messages)
        self.slackread.set_fetch(None)
        orig, self.slackread._slack_fetch = self.slackread._slack_fetch, fake
        try:
            self.assertNoGuide(self.scrub(context(bot_line())))
        finally:
            self.slackread._slack_fetch = orig
        self.assertEqual(seen, [self.slackread.CONTEXT_FETCH_TIMEOUT_S])
        self.assertLessEqual(self.slackread.CONTEXT_FETCH_TIMEOUT_S, 3)

    # ---------- 훅(pre_gateway_dispatch) ----------
    def event(self, uid, text, ctx):
        return SimpleNamespace(source=SimpleNamespace(platform=SimpleNamespace(value="slack"), user_id=uid,
                                                      chat_id=CHAN, thread_id=THREAD),
                               text=text, channel_context=ctx)

    def test_hook_scrubs_channel_context(self):
        ev = self.event(A, "<@UHERMES01> 접속이 안 돼요", context(bot_line()))
        self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        self.assertNoGuide(ev.channel_context)
        self.assertIn(collapse(NUM), ev.channel_context)
        self.assertEqual(ev.text, "<@UHERMES01> 접속이 안 돼요")

    def test_hook_keeps_human_text_and_masks_ip(self):
        """사람이 보낸 글(이번 턴)은 안내 모양이어도 그대로. IPv4 가림은 전과 같다."""
        ev = self.event(A, HUMAN_PASTE, None)
        self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        self.assertEqual(ev.text, HUMAN_PASTE)
        ev = self.event(A, "203.0.113.10", context(bot_line()))
        r = self.hooks.pre_gateway_dispatch(event=ev)
        self.assertEqual(r["action"], "rewrite")
        self.assertNotIn("203.0.113.10", r["text"])
        self.assertNoGuide(ev.channel_context)  # rewrite(dataclasses.replace)가 고친 맥락을 옮긴다

    def test_hook_strips_guide_from_bot_sent_text(self):
        """ops-report가 Hermes를 불러 올린 글에 안내가 섞여 있으면 이번 턴 글에서도 뺀다."""
        ev = self.event(REPORT, "<@UHERMES01> 이어보기\n" + "\n".join(ta.GUIDE), None)
        r = self.hooks.pre_gateway_dispatch(event=ev)
        self.assertEqual(r["action"], "rewrite")
        self.assertNoGuide(r["text"])
        self.assertIn("이어보기", r["text"])

    def test_hook_scrub_error_masks_context_not_message(self):
        """검토 낮음: 거르기 중 예외면 맥락만 가리고 이번 글은 넘긴다(조용히 버리지 않음)."""
        def boom(*_a, **_k):
            raise ValueError("x")
        orig, self.slackread.scrub_event_context = self.slackread.scrub_event_context, boom
        try:
            ev = self.event(A, "접속이 안 돼요", context(bot_line()))
            self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        finally:
            self.slackread.scrub_event_context = orig
        self.assertNoGuide(ev.channel_context)
        self.assertIn("거르기 실패", ev.channel_context)

    def test_hook_masks_ip_and_secret_in_context(self):
        """스레드 이전 글(맥락)의 IPv4·비밀값도 가린다. 이번 턴 글이 깨끗해도(rewrite 없이) 맥락은 고친다."""
        ip_line = "홍길동: 내 IP는 203.0.113.10 이고 키는 xoxb-1234567890-abcdef 야"
        ev = self.event(A, "<@UHERMES01> 등록해 줘", context(ip_line, bot_line()))
        self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        self.assertNotIn("203.0.113.10", ev.channel_context)
        self.assertNotIn("xoxb-1234567890", ev.channel_context)
        self.assertIn(self.guard.IP_MASK, ev.channel_context)
        self.assertIn("홍길동: 내 IP는", ev.channel_context)     # 사람 글의 나머지는 그대로
        self.assertNoGuide(ev.channel_context)                    # 안내 거르기도 그대로 된다(가림이 대조를 깨지 않음)
        self.assertIn(collapse(NUM), ev.channel_context)
        # 안내 모양이 없는 맥락(스레드를 다시 읽지 않는 길)도 가린다
        ev = self.event(A, "등록해 줘", context("홍길동: 198.51.100.7 로 해 줘"))
        self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        self.assertNotIn("198.51.100.7", ev.channel_context)
        self.assertEqual(self.fetches, 1)
        # 가릴 것이 없으면 맥락을 바꾸지 않는다
        clean = context("홍길동: 앱 정상이야?")
        ev = self.event(A, "확인해 줘", clean)
        self.assertIsNone(self.hooks.pre_gateway_dispatch(event=ev))
        self.assertEqual(ev.channel_context, clean)

    def test_tool_result_has_no_guide(self):
        """툴 결과(모델로 가는 값)에도 안내가 없다: 스레드에 결과물이 있어도 접근 툴은 스레드 원문을 결과로 내지 않는다.
        허가된 뒤 결과에 안내가 없는 것은 test_accesstools(granted 시험)가 본다."""
        at = sys.modules["ops_fake_under_test.accesstools"]
        for name, _s, handler, _e in at.TOOLS:
            if name.endswith("status"):
                out = handler({"goal": "상태"})
                self.assertNoGuide(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
