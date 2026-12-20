"""요청자 IP 답글 판정(slackread.requester_ipv4). 호스트명 속 IP는 답글이 아니고, 가장 최근 후보 글 하나만 본다(12-20)."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

PUBLIC = "203.0.113.10"   # 문서용 대역(allow_test_net=True로 공인처럼 받는다)
PUBLIC2 = "198.51.100.7"


class RequesterIpTest(base.Base):
    def setUp(self):
        super().setUp()
        self.messages = []
        self.slackread.set_fetch(lambda ch, ts: list(self.messages))

    def tearDown(self):
        self.slackread.set_fetch(None)
        super().tearDown()

    def say(self, text, user=base.A, ago=60, **extra):
        self.messages.append(dict({"user": user, "ts": f"{time.time() - ago:.6f}", "text": text}, **extra))

    def ip(self):
        return self.slackread.requester_ipv4(base.CHAN, base.THREAD, base.A, allow_test_net=True)

    def test_reply_ipv4s(self):
        r = self.slackread.reply_ipv4s
        self.assertEqual(r(f"제 IP는 {PUBLIC}."), ([PUBLIC], None))
        self.assertEqual(r(f"{PUBLIC}.Thanks"), ([PUBLIC], None), "붙여 쓴 한 단어는 호스트명이 아님")
        self.assertEqual(r(f"{PUBLIC}.\nThanks"), ([PUBLIC], None))
        self.assertEqual(r("10.0.0.1.nip.io 로 띄웠어요"), ([], None))
        self.assertEqual(r(f"app.{PUBLIC}.sslip.io"), ([], None))
        self.assertEqual(r(f"ip{PUBLIC}"), ([PUBLIC], None))
        self.assertEqual(r(f"<http://{PUBLIC}|{PUBLIC}>"), ([PUBLIC], None), "Slack 링크의 같은 주소는 하나")
        self.assertEqual(r(f"{PUBLIC}/32"), ([PUBLIC], None))
        self.assertIn("/32가 아닌 범위", r("203.0.113.0/24")[1])

    def test_hostname_ip_after_public_reply_does_not_block(self):
        self.say(f"제 IP는 {PUBLIC} 입니다", ago=120)
        self.say("테스트 서버는 10.0.0.1.nip.io 에 있어요", ago=60)
        self.assertEqual(self.ip(), (PUBLIC, "요청자 원문 1건"))

    def test_earlier_private_does_not_block_later_public(self):
        self.say("10.0.0.5", ago=120)
        self.say(PUBLIC, ago=60)
        self.assertEqual(self.ip()[0], PUBLIC)

    def test_latest_private_is_refused_without_falling_back(self):
        self.say(PUBLIC, ago=120)
        self.say("아 잘못 보냈네요 10.0.0.5", ago=60)
        ip, why = self.ip()
        self.assertIsNone(ip)
        self.assertIn("공인 IPv4가 아님", why)

    def test_latest_public_wins_and_others_ignored(self):
        self.say(PUBLIC, ago=180)
        self.say(PUBLIC2, ago=120)
        self.say("8.8.8.8", user=base.B, ago=60)                       # 남의 글
        self.say("1.1.1.1", ago=30, edited={"user": base.A})           # 고친 글
        self.say("192.0.2.4", ago=700)                                  # 10분 지난 글(시간순 밖이어도 뺌)
        self.assertEqual(self.ip()[0], PUBLIC2)

    def test_latest_with_two_addresses_or_range_is_refused(self):
        self.say(PUBLIC, ago=120)
        self.say(f"{PUBLIC} 말고 {PUBLIC2}", ago=60)                    # 정정 글: 앞 글로 물러나지 않는다
        ip, why = self.ip()
        self.assertIsNone(ip)
        self.assertIn("둘 이상", why)
        self.say("203.0.113.0/24", ago=30)
        self.assertIn("/32가 아닌 범위", self.ip()[1])
        self.say(f"{PUBLIC2}/32", ago=10)
        self.assertEqual(self.ip()[0], PUBLIC2)

    def test_no_candidate(self):
        self.say("곧 보낼게요")
        self.say("10.0.0.1.nip.io")
        ip, why = self.ip()
        self.assertIsNone(ip)
        self.assertIn("찾지 못함", why)


if __name__ == "__main__":
    unittest.main()
