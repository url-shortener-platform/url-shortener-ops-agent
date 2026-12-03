"""fake-report의 글 만들기 시험(Slack 호출 없음)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IPV4 = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")


class FakeReportText(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fake-report-test-")
        os.environ["OPS_AGENT_HOME"] = self.tmp
        os.environ["OPS_FAKE_HOME"] = str(Path(self.tmp) / "hermes-data" / "ops-fake")
        (Path(self.tmp) / ".env").write_text("OPS_REPORT_BOT_TOKEN=xoxb-test\nSLACK_BOT_TOKEN=xoxb-test\n")
        spec = importlib.util.spec_from_file_location("fake_report_under_test", ROOT / "fake-report" / "post.py")
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.m.people.set_table({"people": [
            {"key": "a", "slack_id": "UAAAA0001", "kind": "human", "roles": ["requester", "approver", "auto_exec"]},
            {"key": "b", "slack_id": "UBBBB0002", "kind": "human", "roles": ["requester"]}]})

    def tearDown(self):
        self.m.people.set_table(None)
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ("OPS_AGENT_HOME", "OPS_FAKE_HOME"):
            os.environ.pop(k, None)
        for k in [k for k in sys.modules if k.startswith("ops_fake_report")]:
            del sys.modules[k]

    def sample(self, outcome="success"):
        L = self.m.ledger
        return {"id": "op-1a2b3c4d", "kind": "access", "state": "settled", "chat_id": "C1", "thread_ts": "1.2",
                "requester": "UAAAA0001",
                "pr": {"number": 171, "merged": True},
                "approval": {"requested_at": L.iso(), "deadline_min": 40, "accepted": outcome == "success",
                             "accepted_kst": "12-02 12:05:00 KST", "by": "UAAAA0001"},
                "sg_applied": outcome == "success",
                "account": {"name": "temp_ro_20261202"} if outcome == "success" else None,
                "settled": {"outcome": outcome, "summary": "✅ 완료" if outcome == "success" else "❌ 실패 — 변경 0건."}}

    def test_success_text(self):
        t = self.m.result_text(self.sample(), {})
        self.assertIsNone(IPV4.search(t))
        self.assertIn("#171", t)
        self.assertIn("temp_ro_20261202", t)
        self.assertIn("12:05 <@UAAAA0001>", t)
        self.assertIn("home-mac/32:22", t)

    def test_failure_and_expired_text(self):
        t = self.m.result_text(self.sample("failed"), {})
        self.assertTrue(t.startswith("*❌"))
        self.assertIn("④ 화면 승인 – → ⑤ apply – → ⑥ 반영 확인 –", t)
        t = self.m.result_text(self.sample("failed"), {"expired": {"summary": "⌛ 제한 시간 초과 — 변경 0건, 다시 요청하세요."}})
        self.assertTrue(t.startswith("*⌛"))

    def test_approval_card(self):
        d = self.sample()
        d["state"] = "waiting"
        t = self.m.approval_card(d)
        self.assertIsNone(IPV4.search(t))
        self.assertIn("approve op-1a2b3c4d --by a", t)
        self.assertIn("본인 승인 가능", t)


    def test_expiry_rules(self):
        import datetime as dt
        L, ex = self.m.ledger, self.m.expiry
        t0 = dt.datetime(2026, 12, 2, 12, 0, tzinfo=dt.timezone.utc)  # 21:00 KST
        iso = t0.isoformat()
        sc = {"asking_expire_min": 15}
        m = dt.timedelta(minutes=1)
        d = {"state": "running", "updated_at": iso, "asking": {"what": "ip_reply", "since": iso, "limit_min": 15}}
        self.assertIsNone(ex(d, {}, t0 + 14 * m, sc))
        self.assertIn("IP 답글을 15분", ex(d, {}, t0 + 16 * m, sc))
        # 추가 질문은 플러그인이 즉시 닫으므로 여기서는 1분 더 기다린 뒤에만 닫는다
        d["asking"] = {"what": "clarify", "since": iso, "limit_min": 9}
        self.assertIsNone(ex(d, {}, t0 + 9 * m + dt.timedelta(seconds=30), sc))
        self.assertIn("추가 질문 답을 9분", ex(d, {}, t0 + 11 * m, sc))
        # 승인: 마감 전에 눌렀으면 툴 판정을 기다린다
        d = {"state": "waiting", "updated_at": iso, "approval": {"requested_at": iso, "deadline_min": 40},
             "asking": {"what": "approval", "since": iso, "limit_min": 40}}
        self.assertIsNone(ex(d, {"at": (t0 + 39 * m).isoformat()}, t0 + 41 * m, sc))
        self.assertIn("승인 클릭을 40분", ex(d, {}, t0 + 41 * m, sc))
        self.assertIn("마감 21:40 KST", ex(d, {}, t0 + 41 * m, sc))
        # asking 칸이 없던 옛 장부의 승인 대기도 같은 문구로 닫는다
        del d["asking"]
        self.assertIn("승인 클릭을 40분", ex(d, {}, t0 + 41 * m, sc))
        # 기다리는 것이 없으면 15분 동안 진행이 없을 때만
        d = {"state": "running", "updated_at": iso}
        self.assertIsNone(ex(d, {}, t0 + 14 * m, sc))
        self.assertIn("15분 동안 진행이 없어", ex(d, {}, t0 + 16 * m, sc))
    def test_cancelled_text(self):
        d = self.sample("failed")
        d["settled"] = {"outcome": "cancelled", "summary": "🛑 취소됨 — 요청자가 멈추라고 해서 닫았습니다. 이미 바뀐 것 1건(접속 IP 등록 1건(SSM 값))."}
        d["cancel"] = {"changes": ["접속 IP 등록 1건(SSM 값)"]}
        t = self.m.result_text(d, {})
        self.assertTrue(t.startswith("*🛑 취소됨"))
        self.assertIn("*남아 있는 것:* 접속 IP 등록 1건(SSM 값)", t)
        self.assertIn("👉 *할 일:* 관리자에게 회수 요청", t)
        d["cancel"] = {"changes": []}
        self.assertIn("*남아 있는 것:* 없음\n👉 *할 일:* 다시 필요하면", self.m.result_text(d, {}))
    def test_layout_12_03(self):
        """12-03 서식: 굵은 첫 줄, 요청 번호 줄, 빈 줄로 나뉜 덩어리, 진행은 두 줄 목록, 할 일은 마지막 줄."""
        d = self.sample()
        d["created_kst"] = "12-02 16:58:10 KST"
        d["settled"]["kst"] = "12-02 17:04:30 KST"
        lines = self.m.result_text(d, {}).split("\n")
        self.assertEqual(lines[0], "*✅ 완료*")
        self.assertEqual(lines[1], "`op-1a2b3c4d` · 요청 <@UAAAA0001> · 16:58~17:04 KST")
        self.assertEqual(lines[2], "")
        self.assertEqual(lines[3], "*진행*")
        self.assertTrue(lines[4].startswith("• ① PR ✅ #171 → ② plan 검증 ✅ → ③ 병합 ✅"))
        self.assertTrue(lines[5].startswith("• ④ 화면 승인 ✅ 12:05 <@UAAAA0001> → ⑤ apply ✅"))
        self.assertTrue(lines[-1].startswith("👉 *할 일:*"))
        card = self.m.approval_card({**d, "state": "waiting"}).split("\n")
        self.assertEqual(card[0], "*🔔 승인 요청: prod RDS 임시 접근* `op-1a2b3c4d`")
        self.assertTrue(any(l.startswith("*마감:*") for l in card))
        self.assertTrue(any(l.startswith("• 시연: `python3 fake-report/post.py approve op-1a2b3c4d --by a`") for l in card))
    def test_emoji_budget(self):
        """이모지는 첫 줄 상태 하나와 👉만(12-03 사용자 결정). 안 된 단계에는 이모지가 없고, 전부 안 됐으면 한 줄."""
        import re
        d = self.sample("failed")
        d.update(pr=None, approval={}, sg_applied=False)
        t = self.m.result_text(d, {})
        self.assertIn("*진행:* 시작 전에 끝남(0/6단계)", t)
        body = t.split("\n", 1)[1]
        emojis = re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]", body)
        self.assertEqual(emojis, ["👉"], body)
        r = dict(self.sample("failed"), kind="restart", run=None, reject={"holders": "A"},
                 settled={"outcome": "rejected", "summary": "🚫 거절: api 재시작 — 자동 실행 권한 없음"})
        t = self.m.result_text(r, {})
        self.assertTrue(t.startswith("*🚫 거절: api 재시작 — 자동 실행 권한 없음*"))
        self.assertIn("*권한 보유:* A", t)
        self.assertIn("*진행:* 시작 전에 끝남(0/3단계)", t)

if __name__ == "__main__":
    unittest.main()
