"""장부 사본 보내기(statesync, 2단계-5) 시험. 네트워크 없이 hermes-exec 호출을 흉내 낸다."""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402


class FakeExec:
    def __init__(self):
        self.dispatches, self.closed, self.sweeps = [], [], []
        self.status = 204

    def api(self, method, path, body=None):
        if method == "POST" and path.endswith("/actions/workflows/ops-state.yml/dispatches"):
            self.dispatches.append(body)
            return self.status, None
        if method == "POST" and path.endswith("/actions/workflows/ops-sweep.yml/dispatches"):
            self.sweeps.append(body)
            return self.status, None
        if method == "GET" and "/issues?" in path:
            return 200, list(self.closed)
        raise AssertionError(f"모르는 호출 {method} {path}")


def decode(dispatch):
    return json.loads(base64.b64decode(dispatch["inputs"]["snapshot"]).decode())


class StateSyncTest(base.Base):
    def setUp(self):
        super().setUp()
        self.ss = sys.modules["ops_fake_under_test.statesync"]
        self.gh = sys.modules["ops_fake_under_test.ghapp"]
        self.fake = FakeExec()
        self._saved = (self.gh.exec_api, os.environ.get("OPS_GITHUB_EXEC_DIR"))
        self.gh.exec_api = self.fake.api
        keydir = Path(tempfile.mkdtemp())
        (keydir / "key.pem").write_text("x")
        (keydir / "app.json").write_text("{}")
        os.environ["OPS_GITHUB_EXEC_DIR"] = str(keydir)
        self.ss._remote.update(at=0.0, items=[])
        self.rid = self.ledger.request_id(base.CHAN, base.THREAD)

    def tearDown(self):
        self.gh.exec_api = self._saved[0]
        if self._saved[1] is None:
            os.environ.pop("OPS_GITHUB_EXEC_DIR", None)
        else:
            os.environ["OPS_GITHUB_EXEC_DIR"] = self._saved[1]
        super().tearDown()

    def make(self, **fields):
        return self.ledger.create(self.rid, kind="access", requester=base.A, chat_id=base.CHAN, thread_ts=base.THREAD, **fields)

    def test_snapshot_uses_people_keys_not_slack_ids(self):
        self.make()

        def fn(d):
            d["ip"] = {"registered": True, "alias": "home-mac", "run": "r-1", "kst": "x", "source": "203.0.113.10"}
            d["approval"] = {"accepted": True, "by": base.A, "accepted_kst": "12-04 12:00:00 KST", "requested_at": "x"}
            d["steps"].append({"kst": "k", "tool": "t", "goal": "g", "outcome": "o", "extra": "버림"})
        self.ledger.update(self.rid, fn)
        st = self.ss.snapshot(self.ledger.load(self.rid))
        text = json.dumps(st, ensure_ascii=False)
        self.assertNotIn(base.A, text, "사람 Slack ID는 사본에 넣지 않는다(대응표 key로)")
        self.assertEqual(st["requester_key"], self.people.find(base.A)["key"])
        self.assertEqual(st["approval"]["by_key"], st["requester_key"])
        self.assertEqual(st["ip"], {"registered": True, "alias": "home-mac", "run": "r-1", "kst": "x"})
        self.assertIsNone(re.search(base.IP_RE_TEXT, text))
        self.assertEqual(set(st["steps"][0]), {"kst", "tool", "goal", "outcome"})
        self.assertEqual((st["chat_id"], st["thread_ts"]), (base.CHAN, base.THREAD))

    def test_ipv4_numeric_boundary_matches_ops_exec_cases(self):
        # ops-exec tests/test_opsstate.py test_snapshot_ipv4_numeric_boundary와 같은 표(두 식은 같아야 한다)
        caught = ("ip203.0.113.5", "_203.0.113.5", "주소203.0.113.5", "203.0.113.5입니다", "IP는 203.0.113.5.",
                  "입203.0.113.5", "127.0.0.10", "127.0.0.1 그리고 3.34.10.20", "10.0.0.1.nip.io", "1.2.3.4",
                  "1.203.0.113.5", "203.0.113.5.1", "127.0.0.1.5", "1.2.3.4.5", "\x01203.0.113.5", "\x10203.0.113.5")
        passed = ("psql hostaddr=127.0.0.1 port=5432", "127.0.0.1.", "127.0.0.1:5432", "v0.23.5",
                  "1734567890.123456", "1234.1.1.1", "2026-12-19T14:00:00Z", "\x01127.0.0.1")
        for bad in caught:  # 원문과 사본 직렬화(제어 문자가 \u00XX로 바뀜) 양쪽에서 잡혀야 한다
            self.assertIsNotNone(self.ss.IPV4.search(bad), bad)
            self.assertIsNotNone(self.ss.IPV4.search(self.ss.ip_text({"summary": bad})), bad)
        for ok in passed:
            self.assertIsNone(self.ss.IPV4.search(ok), ok)
            self.assertIsNone(self.ss.IPV4.search(self.ss.ip_text({"summary": ok})), ok)
        self.assertEqual(self.ss.IPV4.pattern,
                         r"(?<!\d)(?<!\d\.)(?!127\.0\.0\.1(?!\.?\d))\d{1,3}(?:\.\d{1,3}){3,}(?!\.?\d)")

    def test_snapshot_blanks_steps_with_glued_ip(self):
        self.make(steps=[{"kst": "10:00", "tool": "t", "goal": "확인", "outcome": "주소ip203.0.113.5 확인"}])
        st = self.ss.snapshot(self.ledger.load(self.rid))
        self.assertEqual(st["steps"][-1]["outcome"], "")
        self.assertIsNone(self.ss.IPV4.search(json.dumps(st, ensure_ascii=False)))

    def test_send_once_per_version_and_resend_after_failure(self):
        self.make()
        self.assertEqual(self.ss.send(self.rid), "sent")
        self.assertEqual(self.ss.send(self.rid), "skip", "같은 버전은 다시 보내지 않는다")
        d = self.fake.dispatches[0]
        self.assertEqual((d["ref"], d["inputs"]["request_id"]), ("main", self.rid))
        self.assertEqual(decode(d)["version"], int(d["inputs"]["version"]))
        self.ledger.update(self.rid, lambda x: self.ledger.settle(x, "cancelled", "취소"))
        self.fake.status = 500
        self.assertTrue(self.ss.send(self.rid).startswith("fail"))
        self.assertEqual(self.ss.synced_version(self.rid), 1, "실패하면 보낸 것으로 적지 않는다(재시작 뒤 다시 보냄)")
        self.fake.status = 204
        self.assertEqual(self.ss.send(self.rid), "sent")
        self.assertEqual(decode(self.fake.dispatches[-1])["settled"]["outcome"], "cancelled")

    def test_old_requests_handled_by_fake_report_are_not_sent(self):
        self.make()
        (Path(self.tmp) / "report").mkdir(exist_ok=True)
        (Path(self.tmp) / "report" / f"{self.rid}.json").write_text(json.dumps({"posted": {"ts": "1"}}))
        self.assertEqual(self.ss.send(self.rid), "skip")
        self.assertEqual(self.fake.dispatches, [])

    def test_save_hook_queues_request(self):
        self.ledger.SAVE_HOOKS.append(self.ss.enqueue)
        try:
            self.ss._pending.clear()
            self.make()
            self.assertIn(self.rid, self.ss._pending)
        finally:
            self.ledger.SAVE_HOOKS.remove(self.ss.enqueue)
            self.ss._pending.clear()

    def test_expired_by_ops_exec_closes_ledger(self):
        self.make()
        st = {"id": self.rid, "expired": {"kst": "k", "summary": "⌛ 응답 시간 초과 — 변경 0건"}}
        enc = base64.b64encode(json.dumps(st).encode()).decode()
        self.fake.closed = [{"title": f"[요청] {self.rid}", "body": f"본문\n<!-- ops-state:{enc} -->"}]
        d = self.ledger.load(self.rid)
        self.assertTrue(self.tools._closed(d))
        d = self.ledger.load(self.rid)
        self.assertEqual((d["state"], d["settled"]["outcome"]), ("settled", "expired"))

    def test_stale_duplicate_expiry_is_ignored(self):
        """같은 요청 Issue가 둘일 때(12-07 op-7e2255b1) 버전 1 사본의 마감은 버전 5까지 보낸 장부를 닫지 않는다."""
        self.make()
        self.ss._mark_synced(self.rid, 5)
        def issue(version, expired):
            st = {"id": self.rid, "version": version}
            if expired:
                st["expired"] = {"kst": "k", "summary": "⌛ 시간 초과 — 15분 동안 진행이 없어 요청을 닫았습니다. 변경 0건"}
            return {"title": f"[요청] {self.rid}", "body": "<!-- ops-state:" + base64.b64encode(json.dumps(st).encode()).decode() + " -->"}
        self.fake.closed = [issue(1, True)]
        self.assertIsNone(self.ss.remote_expired(self.rid))
        self.assertFalse(self.tools._closed(self.ledger.load(self.rid)))
        self.assertEqual(self.ledger.load(self.rid)["state"], "accepted")
        # 최신 사본(버전 5)이 마감됐으면 믿는다
        self.ss._remote.update(at=0.0, items=[])
        self.fake.closed = [issue(1, False), issue(5, True)]
        self.assertIn("시간 초과", self.ss.remote_expired(self.rid))

    def test_issue_closed_with_posted_result_settles_ledger(self):
        """Hermes가 꺼진 동안 ops-run이 결과물을 게시하고 Issue를 닫았으면 장부도 그 결과로 닫는다(정리 호출이 끝없이 돌지 않게)."""
        self.make()
        st = {"id": self.rid, "version": 1, "state": "running"}
        enc = base64.b64encode(json.dumps(st).encode()).decode()
        self.fake.closed = [{"title": f"[요청] {self.rid}", "body": f"<!-- ops-state:{enc} -->",
                             "labels": [{"name": "ops-request"}, {"name": "ops-posted"}, {"name": "ops-run-done"}],
                             "closed_at": self.ledger.iso(self.ledger.now() - dt.timedelta(minutes=3))}]
        self.assertFalse(self.tools._closed(self.ledger.load(self.rid)), "닫힌 지 10분 전: 살아 있는 Hermes가 먼저 판단하게 둔다")
        self.ss._remote.update(at=0.0, items=[])
        self.fake.closed[0]["closed_at"] = self.ledger.iso(self.ledger.now() - dt.timedelta(minutes=11))
        self.assertIsNone(self.ss.remote_expired(self.rid))
        self.assertTrue(self.tools._closed(self.ledger.load(self.rid)))
        d = self.ledger.load(self.rid)
        self.assertEqual((d["state"], d["settled"]["outcome"]), ("settled", "success"))
        self.assertIn("ops-run이 이 스레드에 게시", d["settled"]["summary"])
        self.assertEqual(self.ss.kick_sweep(), "idle")

    def test_closed_without_posted_label_is_not_settled(self):
        self.make()
        st = {"id": self.rid, "version": 1}
        enc = base64.b64encode(json.dumps(st).encode()).decode()
        self.fake.closed = [{"title": f"[요청] {self.rid}", "body": f"<!-- ops-state:{enc} -->", "labels": [{"name": "ops-request"}]}]
        self.assertFalse(self.tools._closed(self.ledger.load(self.rid)))

    def test_disabled_without_exec_key(self):
        os.environ["OPS_GITHUB_EXEC_DIR"] = tempfile.mkdtemp()
        self.make()
        self.assertFalse(self.ss.enabled())
        self.fake.closed = [{"title": f"[요청] {self.rid}", "body": ""}]
        self.assertFalse(self.tools._closed(self.ledger.load(self.rid)))

    def test_kick_sweep_only_while_synced_request_open(self):
        self.assertEqual(self.ss.kick_sweep(), "idle", "요청이 없으면 부르지 않는다(Actions 시간)")
        self.make()
        self.assertEqual(self.ss.kick_sweep(), "idle", "Issue로 보내기 전 요청은 아직 대상이 아니다")
        self.assertEqual(self.ss.send(self.rid), "sent")
        self.assertEqual(self.ss.kick_sweep(), "sent")
        self.assertEqual(self.fake.sweeps, [{"ref": "main"}])
        self.ledger.update(self.rid, lambda x: self.ledger.settle(x, "cancelled", "취소"))
        self.assertEqual(self.ss.kick_sweep(), "idle")

    def test_kick_sweep_closes_remotely_expired_ledger_without_calling(self):
        self.make()
        self.ss.send(self.rid)
        st = {"id": self.rid, "expired": {"kst": "k", "summary": "⌛ 응답 시간 초과 — 변경 0건"}}
        enc = base64.b64encode(json.dumps(st).encode()).decode()
        self.fake.closed = [{"title": f"[요청] {self.rid}", "body": f"<!-- ops-state:{enc} -->"}]
        self.assertEqual(self.ss.kick_sweep(), "idle")
        self.assertEqual(self.fake.sweeps, [])
        self.assertEqual(self.ledger.load(self.rid)["settled"]["outcome"], "expired")


if __name__ == "__main__":
    unittest.main()
