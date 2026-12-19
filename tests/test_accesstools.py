"""prod DB 접근 요청(accesstools, 6단계-2c-3) 시험. 네트워크 없이 Slack·hermes-exec 호출을 흉내 낸다.

시험의 공인 IPv4는 실제 요청자 주소가 아니라 공개 DNS 서버 대역의 값이다(문서용 대역은 ops-exec가 받지 않음).
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

BOT = "github-actions[bot]"
PUBLIC = "9.9.9.9"
# 형식만 맞춘 시험용 공개키(키 머리 + 32바이트 0x01). 실제 키가 아니다
KEY = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"\x01" * 32).decode()
BASTION = "ec2-3-34-10-20.ap-northeast-2.compute.amazonaws.com"
REPLICA = "url-shortener-db-replica.c1abcd2efgh3.ap-northeast-2.rds.amazonaws.com"
PRIMARY = "url-shortener-db.c1abcd2efgh3.ap-northeast-2.rds.amazonaws.com"
DBNAME = "urlshortener"
# ops-exec tests/test_access.py와 같은 값·같은 안내 글자(두 저장소의 안내가 어긋나면 양쪽에서 깨진다). 지문은 ssh-keygen -lf로 확인
HOSTKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICAhIiMkJSYnKCkqKywtLi8wMTIzNDU2Nzg5Ojs8PT4/"
HOSTKEY_FP = "SHA256:LVC7PY6ur9Dk+WVIYQsgEU2uvTXAor8XoYLl+ZmNyRo"
OPTS = ("-o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/op-0000aaaa.known_hosts -o GlobalKnownHostsFile=/dev/null "
        "-o HostKeyAlgorithms=ssh-ed25519")
GUIDE = [
    f"① 호스트 키 고정(지문 `{HOSTKEY_FP}`): `printf '%s\\n' '{BASTION} {HOSTKEY}' > ~/.ssh/op-0000aaaa.known_hosts`",
    f"② 터널(열어 둠): `ssh -N -o ExitOnForwardFailure=yes -L 5432:{REPLICA}:5432 {OPTS} op-0000aaaa@{BASTION}`",
    f"③ 접속(토큰은 15분, 새 접속마다 다시 받음): `PGPASSWORD=\"$(ssh -T {OPTS} op-0000aaaa@{BASTION})\" psql \"host={REPLICA} "
    f"hostaddr=127.0.0.1 port=5432 sslmode=verify-full sslrootcert=rds-ca-ap-northeast-2.pem dbname={DBNAME} user=op_0000aaaa\"`",
    f"범위: 읽기 복제본 `{REPLICA}` · 전체 읽기(쓰기 불가) · DB 사용자 `op_0000aaaa` · 만료 12-18 23:00 KST"
    " · CA 묶음은 플랫폼 저장소 `ops/access/rds-ca-ap-northeast-2.pem`",
]


class FakeExec:
    def __init__(self):
        self.state_dispatches, self.access_dispatches = [], []
        self.comments, self.issue = [], {"number": 88, "title": None}
        self.access_status = 200

    def api(self, method, path, body=None):
        if method == "POST" and path.endswith("/actions/workflows/ops-state.yml/dispatches"):
            self.state_dispatches.append(body)
            return 204, None
        if method == "POST" and path.endswith("/actions/workflows/ops-access.yml/dispatches"):
            self.access_dispatches.append(body)
            return self.access_status, ({"workflow_run_id": 4242} if self.access_status == 200 else None)
        if method == "POST" and path.endswith("/actions/workflows/ops-sweep.yml/dispatches"):
            return 204, None
        if method == "GET" and "/issues?" in path:
            return 200, ([self.issue] if self.issue.get("title") and "page=1" in path else [])
        if method == "GET" and path.endswith("/comments?per_page=100&page=1"):
            return 200, list(self.comments)
        if method == "GET" and "/comments?" in path:
            return 200, []
        raise AssertionError(f"모르는 호출 {method} {path}")


def c(body, user=BOT, edited=False):
    return {"user": {"login": user}, "body": body, "created_at": "2026-12-19T00:00:00Z",
            "updated_at": "2026-12-19T00:05:00Z" if edited else "2026-12-19T00:00:00Z"}


class AccessTest(base.Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("OPS_FAKE_ACCESS", None)  # 실제 Hermes처럼 옛 가짜 경로는 막힌 상태
        self.at = sys.modules["ops_fake_under_test.accesstools"]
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
        rows = self.people.table()["people"]
        for r in rows:
            if r["key"] in ("a", "b"):
                r["ssh_key"] = KEY
            if r["key"] == "a":
                r["github_login"] = "approver-a"   # 화면 승인자(ops-exec opsrun.approvers와 같은 조건)
        self.people.set_table({"people": rows})
        now = time.time()
        self.thread = f"{now - 120:.6f}"
        self.context.set_provider(lambda: {"actor": self.actor, "chat": base.CHAN, "thread": self.thread,
                                           "message": self.thread, "platform": "slack"})
        self.messages = [{"user": base.A, "ts": self.thread, "text": "prod DB 2시간 읽어야 해"}]
        self.fake.issue["title"] = f"[요청] {self.rid()}"

    def tearDown(self):
        self.gh.exec_api = self._saved[0]
        if self._saved[1] is None:
            os.environ.pop("OPS_GITHUB_EXEC_DIR", None)
        else:
            os.environ["OPS_GITHUB_EXEC_DIR"] = self._saved[1]
        super().tearDown()

    def rid(self):
        return self.ledger.request_id(base.CHAN, self.thread)

    def call(self, name, **args):
        handler = {n: h for n, _s, h, _e in self.tools.TOOLS + self.at.TOOLS}[name]
        out = handler(args)
        self.assertIsNone(re.search(base.IP_RE_TEXT, out), f"툴 결과에 IP가 있음: {out}")
        return json.loads(out)

    def reply(self, text, user=base.A, ago=10, **kw):
        self.messages.append({"user": user, "ts": f"{time.time() - ago:.6f}", "text": text, **kw})
        return self.messages[-1]["ts"]

    def reply_turn(self, actor=base.A):
        """답글 턴: 보낸 사람은 답글 작성자, 메시지 번호는 스레드와 다르다."""
        self.actor = actor
        self.context.set_provider(lambda: {"actor": actor, "chat": base.CHAN, "thread": self.thread,
                                           "message": f"{time.time():.6f}", "platform": "slack"})

    def ledger_text(self):
        return Path(self.tmp, "ledger", f"{self.rid()}.json").read_text(encoding="utf-8")

    def dispatched(self):
        self.call("ops_access_request", minutes=120, goal="1/2 접근 요청")
        ts = self.reply(f"{PUBLIC}")
        self.reply_turn()
        r = self.call("ops_access_request", goal="1/2 접근 요청")
        self.assertEqual(r["status"], "queued", r)
        return ts


class IpTextTest(AccessTest):
    def test_rules_match_ops_exec(self):
        j = self.at.judge_ip_text
        self.assertEqual(j("2.5시간 동안 12.18까지"), (False, None))
        self.assertEqual(j(f"내 IP {PUBLIC}"), (True, None))
        self.assertEqual(j(f"{PUBLIC}/32"), (True, None))
        self.assertTrue(j("10.0.0.5")[1])                        # 사설
        self.assertTrue(j("203.0.113.10")[1])                    # 문서용(ops-exec가 거절)
        self.assertTrue(j(f"{PUBLIC} 그리고 8.8.8.8")[1])         # 둘 이상
        self.assertTrue(j(f"{PUBLIC}/24")[1])                    # 범위
        self.assertTrue(j("1.2.3.4.5")[1])                       # 다섯 묶음
        self.assertEqual(j(f"{PUBLIC} {PUBLIC}"), (True, None))  # 같은 주소 두 번은 하나
        for _has, why in (j("10.0.0.5"), j(f"{PUBLIC}/24")):
            self.assertIsNone(re.search(base.IP_RE_TEXT, why))


class RequestTest(AccessTest):
    def test_full_request_sends_only_ip_position(self):
        r = self.call("ops_access_request", minutes=120, goal="1/2 접근 요청")
        self.assertEqual(r["status"], "need_ip")
        self.assertIn("reply_by_kst", r)
        self.assertEqual(self.ledger.load(self.rid())["asking"]["what"], "ip_reply")
        ts = self.reply(f"집 IP는 {PUBLIC} 이야")
        self.reply_turn()
        r = self.call("ops_access_request", goal="1/2 접근 요청")
        self.assertEqual((r["status"], r["run"], r["minutes"]), ("queued", "4242", 120))
        d = self.ledger.load(self.rid())
        self.assertEqual(d["access_request"], {"minutes": 120, "ip_ts": ts})
        self.assertEqual((d["asking"]["what"], d["asking"]["limit_min"]), ("approval", self.at.ACCESS_WAIT_MIN))
        # 장부 사본을 먼저 보내고, 그 버전으로 ops-access를 부른다
        self.assertEqual(len(self.fake.access_dispatches), 1)
        inputs = self.fake.access_dispatches[0]["inputs"]
        self.assertEqual(set(inputs), {"request_id", "version"})
        snaps = [json.loads(base64.b64decode(x["inputs"]["snapshot"]).decode()) for x in self.fake.state_dispatches]
        sent = [s for s in snaps if int(s["version"]) == int(inputs["version"])]
        self.assertEqual(sent[0]["access_request"], {"minutes": 120, "ip_ts": ts})
        self.assertEqual(sent[0]["requester_key"], "a")
        self.assertNotIn(PUBLIC, self.ledger_text())
        self.assertFalse(any(PUBLIC in json.dumps(x) for x in self.fake.state_dispatches + self.fake.access_dispatches))

    def test_minutes_asked_with_buttons_when_missing(self):
        self.reply(PUBLIC)
        r = self.call("ops_access_request", goal="1/2 접근 요청")
        self.assertEqual(r["status"], "need_minutes")
        self.assertEqual(r["choices"], ["30분", "1시간", "2시간", "4시간"])
        self.assertEqual(self.fake.access_dispatches, [])
        r = self.call("ops_access_request", minutes=60, goal="1/2 접근 요청")
        self.assertEqual(r["status"], "queued")

    def test_bad_minutes_refused_without_opening(self):
        for bad in (90, 300, 0, True, "120"):
            self.assertEqual(self.call("ops_access_request", minutes=bad, goal="1/2")["error"], "bad_minutes")
        self.assertIsNone(self.ledger.load(self.rid()))

    def test_ip_only_from_requester_latest_unedited(self):
        self.reply("8.8.8.8", user=base.B)                      # 남의 글
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(r["status"], "need_ip")
        self.reply(PUBLIC, edited={"user": base.A})              # 고친 글
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(r["status"], "need_ip")
        self.assertIn("고친 글", r["reason"])
        self.reply("10.0.0.5")                                   # 마지막 글이 사설이면 앞 글로 물러나지 않는다
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertIn("공인 IPv4가 아님", r["reason"])
        self.reply(PUBLIC, ago=self.at.IP_WINDOW_MIN * 60 + 30)  # 오래된 글(시간순으로 마지막에 둠)
        self.messages.sort(key=lambda m: float(m["ts"]))
        self.reply(PUBLIC, ago=1)
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["status"], "queued")

    def test_bot_and_subtype_messages_are_ignored(self):
        self.reply(PUBLIC, bot_id="B1")
        self.reply(PUBLIC, subtype="message_changed")
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["status"], "need_ip")

    def test_requester_without_key_or_role_is_rejected(self):
        rows = self.people.table()["people"]
        for r in rows:
            if r["key"] == "a":
                r.pop("ssh_key")
        self.people.set_table({"people": rows})
        self.reply(PUBLIC)
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(r["error"], "no_ssh_key")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "rejected")
        self.assertEqual(self.fake.access_dispatches, [])

    def test_reply_in_someone_elses_thread_is_rejected(self):
        self.reply_turn(actor=base.B)          # A가 연 스레드에서 B가 처음 요청
        self.reply(PUBLIC, user=base.B)
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(r["error"], "not_thread_owner")
        self.assertEqual(self.fake.access_dispatches, [])

    def test_old_thread_is_rejected(self):
        self.thread = f"{time.time() - 56 * 60:.6f}"
        self.messages = [{"user": base.A, "ts": self.thread, "text": "prod DB"}]
        self.reply(PUBLIC)
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["error"], "thread_too_old")

    def test_alert_thread_refused(self):
        self.actor = base.ALERT
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["error"], "alert_thread")

    def test_second_call_does_not_dispatch_again(self):
        self.dispatched()
        r = self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(r["status"], "already_requested")
        self.assertEqual(len(self.fake.access_dispatches), 1)

    def test_queued_tells_which_ip_message_was_used(self):
        # 잘못 잡힌 글(예: 버전 번호)을 요청자가 알아차리게 쓴 글의 시각만 준다. IP는 주지 않는다(검토 L5)
        self.call("ops_access_request", minutes=120, goal="1/2")
        ts = self.reply(PUBLIC)
        self.reply_turn()
        r = self.call("ops_access_request", goal="1/2")
        self.assertEqual(r["status"], "queued")
        self.assertEqual(r["ip_message_kst"], self.at._ts_kst(ts))

    def test_cancel_during_slack_read_is_not_revived(self):
        # Slack을 읽는 사이 다른 턴이 취소하면, 잠금 안에서 다시 보고 아무것도 쓰지 않는다(검토 M1)
        self.reply(PUBLIC)
        real = self.at.find_ip_message

        def racing(*a, **kw):
            out = real(*a, **kw)
            self.ledger.update(self.rid(), lambda d: self.ledger.settle(d, "cancelled", "🛑 취소됨"))
            return out
        self.at.find_ip_message = racing
        try:
            r = self.call("ops_access_request", minutes=60, goal="1/2")
        finally:
            self.at.find_ip_message = real
        self.assertEqual(r["error"], "settled")
        d = self.ledger.load(self.rid())
        self.assertEqual((d["state"], d["settled"]["outcome"]), ("settled", "cancelled"))
        self.assertNotIn("access_request", d)
        self.assertEqual(self.fake.access_dispatches, [])

    def test_concurrent_second_call_does_not_dispatch(self):
        # 다른 호출이 먼저 보냈으면 두 번째는 보내지 않고 첫 run을 덮지 않는다(검토 M1)
        self.reply(PUBLIC)
        real = self.at.find_ip_message

        def racing(*a, **kw):
            out = real(*a, **kw)
            self.ledger.update(self.rid(), lambda d: d.update(access_request={"minutes": 30, "ip_ts": out[0]},
                                                              access={"run": "1111", "minutes": 30, "result": None}))
            return out
        self.at.find_ip_message = racing
        try:
            r = self.call("ops_access_request", minutes=60, goal="1/2")
        finally:
            self.at.find_ip_message = real
        self.assertEqual((r["status"], r["run"]), ("already_requested", "1111"))
        self.assertEqual(self.fake.access_dispatches, [])
        self.assertEqual(self.ledger.load(self.rid())["access"]["run"], "1111")

    def test_other_person_reply_turn_cannot_advance(self):
        # A의 요청이 시간을 기다리는 동안 B가 '4시간으로'라고 불러도 진행되지 않는다(검토 M3)
        self.call("ops_access_request", goal="1/2")
        self.reply(PUBLIC)
        self.reply_turn(actor=base.B)
        r = self.call("ops_access_request", minutes=240, goal="1/2")
        self.assertEqual(r["error"], "not_requester")
        d = self.ledger.load(self.rid())
        self.assertNotEqual(d["state"], "settled")
        self.assertNotIn("access_request", d)
        self.assertEqual(self.fake.access_dispatches, [])

    def test_someone_elses_thread_gets_no_ledger(self):
        # B가 A의 스레드에서 먼저 불러도 장부를 만들지 않는다. 만들면 A가 자기 스레드에서 요청을 못 하게 된다(재검토)
        self.reply_turn(actor=base.B)
        self.assertEqual(self.call("ops_access_request", goal="1/2")["error"], "not_thread_owner")
        self.assertIsNone(self.ledger.load(self.rid()))
        self.reply_turn(actor=base.A)
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["status"], "need_ip")
        self.assertEqual(self.fake.access_dispatches, [])

    def test_ledger_made_by_owner_meanwhile_is_not_advanced_by_other(self):
        # B의 턴이 장부 없음을 읽은 뒤 A의 턴이 장부를 만들었어도 B는 진행시키지 못한다(재검토)
        self.reply(PUBLIC)
        real = self.at.exectools._thread_author

        def racing(ctx, data):
            self.tools._open(self.rid(), dict(ctx, actor=base.A), "access")
            return base.B    # 이 경합을 흉내: B가 스레드 주인으로 보이는 순간에 A의 장부가 생김
        self.reply_turn(actor=base.B)
        self.at.exectools._thread_author = racing
        try:
            r = self.call("ops_access_request", minutes=240, goal="1/2")
        finally:
            self.at.exectools._thread_author = real
        self.assertEqual(r["error"], "not_requester")
        d = self.ledger.load(self.rid())
        self.assertEqual((d["requester"], d.get("access_request")), (base.A, None))
        self.assertEqual(self.fake.access_dispatches, [])

    def test_cancel_racing_dispatch_does_not_close(self):
        # 취소 턴이 장부를 읽은 뒤 접수가 끼어들면 취소로 닫지 않는다(잠금 안에서 다시 봄, 재검토)
        self.call("ops_access_request", minutes=60, goal="1/2")
        self.reply(PUBLIC)
        tools_mod = self.tools
        real = tools_mod._closed

        def racing(data):
            out = real(data)
            self.ledger.update(self.rid(), lambda d: d.update(access_request={"minutes": 60, "ip_ts": "1.000000"}))
            return out
        tools_mod._closed = racing
        try:
            r = self.call("ops_cancel_request", goal="취소")
        finally:
            tools_mod._closed = real
        self.assertEqual(r["error"], "access_dispatched")
        self.assertNotEqual(self.ledger.load(self.rid())["state"], "settled")

    def test_crash_between_put_and_mark_is_recovered_by_status(self):
        # 접수 뒤 run 기록 전에 멈췄어도 결과 툴이 Issue의 접수 표지로 이어 본다(재검토)
        self.call("ops_access_request", minutes=60, goal="1/2")
        self.reply(PUBLIC)
        self.ledger.update(self.rid(), lambda d: d.update(access_request={"minutes": 60, "ip_ts": "1.000000"}, state="running"))
        self.assertEqual(self.call("ops_access_request", goal="1/2")["status"], "already_requested")
        self.fake.comments.append(c("<!-- ops-access-accept:5151: -->⏳ 접근 요청 접수 · run 5151"))
        r = self.call("ops_access_status", goal="2/2")
        self.assertEqual((r["status"], r["run"]), ("registering", "5151"))
        self.assertEqual(self.ledger.load(self.rid())["access"]["run"], "5151")

    def test_bad_key_and_no_approver_are_rejected_before_ip(self):
        rows = self.people.table()["people"]
        for r in rows:
            if r["key"] == "a":
                r["ssh_key"] = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIK0notarealkey"
        self.people.set_table({"people": rows})
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["error"], "no_ssh_key")

    def test_no_approver_is_rejected_before_ip(self):
        rows = self.people.table()["people"]
        for r in rows:
            r.pop("github_login", None)
        self.people.set_table({"people": rows})
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["error"], "no_approver")
        self.assertEqual(self.fake.access_dispatches, [])

    def test_dispatch_failure_settles_failed(self):
        self.fake.access_status = 500
        self.reply(PUBLIC)
        self.assertEqual(self.call("ops_access_request", minutes=60, goal="1/2")["error"], "dispatch_failed")
        self.assertEqual(self.ledger.load(self.rid())["settled"]["outcome"], "failed")

    def test_cancel_after_dispatch_is_refused(self):
        self.dispatched()
        r = self.call("ops_cancel_request", goal="취소")
        self.assertEqual(r["error"], "access_dispatched")
        self.assertNotEqual(self.ledger.load(self.rid())["state"], "settled")

    def test_cancel_before_dispatch_closes(self):
        self.call("ops_access_request", minutes=60, goal="1/2")
        self.assertEqual(self.call("ops_cancel_request", goal="취소")["status"], "cancelled")

    def test_old_fake_flow_is_retired(self):
        self.assertEqual(self.call("ops_aws_get_service", target="infra", kind="change", goal="1/7")["error"], "retired")
        self.assertEqual(self.call("ops_run_ansible_playbook", playbook="register-access-ip", goal="2/7")["error"], "retired")
        self.assertEqual(self.call("ops_run_ansible_playbook", playbook="rds-temp-user", goal="7/7")["error"], "retired")
        self.assertEqual(self.call("ops_github_get_workflow_run", goal="4/7")["error"], "retired")
        self.assertEqual(self.call("ops_aws_get_service", target="infra", kind="query", goal="조회")["ok"], True)


class StatusTest(AccessTest):
    def result(self, run="4242", **rec):
        body = {"run": run, "gate": "777", "outcome": "granted", "rule_id": "sgr-0abc", "expires": "2026-12-19T05:00:00Z",
                "bastion": BASTION, "db": {"replica": REPLICA}, "dbname": DBNAME, "db_user": "op_" + self.rid()[3:],
                "hostkey": HOSTKEY, "hostkey_fp": HOSTKEY_FP}
        body.update(rec)
        return f"<!-- ops-access-result:{json.dumps(body, separators=(',', ':'))} -->✅ 부여 확인 · run {run} · 12-19 12:00:00 KST"

    def test_progress_states_before_end(self):
        self.dispatched()
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "pending")
        self.fake.comments.append(c("<!-- ops-access-accept:4242: -->⏳ 접근 요청 접수 · run 4242"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "registering")
        self.fake.comments.append(c("<!-- ops-access-card:4242:777:abcdef012345 -->🔐 접근 승인 대기"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "waiting_approval")
        self.fake.comments.append(c("<!-- ops-access-approved:4242:777:abcdef012345:120:2026-12-19T03:30:00Z -->✅"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "granting")
        self.assertNotEqual(self.ledger.load(self.rid())["state"], "settled")

    def test_guide_matches_ops_exec(self):
        g = self.at.guide_values("op-0000aaaa", {"bastion": BASTION, "db": {"replica": REPLICA}, "dbname": DBNAME,
                                                 "db_user": "op_0000aaaa", "hostkey": HOSTKEY, "hostkey_fp": HOSTKEY_FP})
        self.assertEqual(self.at.guide_lines("op-0000aaaa", g, "2026-12-18T14:00:00Z"), GUIDE)

    def test_granted_summary_has_guide_without_ip(self):
        self.dispatched()
        self.fake.comments.append(c(self.result()))
        r = self.call("ops_access_status", goal="2/2")
        self.assertEqual((r["status"], r["final"]), ("granted", True))
        d = self.ledger.load(self.rid())
        s = d["settled"]["summary"]
        rid, user = self.rid(), "op_" + self.rid()[3:]
        self.assertEqual(d["settled"]["outcome"], "success")
        lines = s.split("\n")
        self.assertEqual(len(lines), 5)
        self.assertIn(f"✅ {self.at.TITLE} 열림: 요청 `{rid}` · DB 사용자 `{user}` · 만료 14:00 KST(120분)", lines[0])
        self.assertIn(f"'{BASTION} {HOSTKEY}' > ~/.ssh/{rid}.known_hosts", lines[1])
        self.assertIn(HOSTKEY_FP, lines[1])
        self.assertIn(f"ssh -N -o ExitOnForwardFailure=yes -L 5432:{REPLICA}:5432 -o StrictHostKeyChecking=yes "
                      f"-o UserKnownHostsFile=~/.ssh/{rid}.known_hosts -o GlobalKnownHostsFile=/dev/null "
                      f"-o HostKeyAlgorithms=ssh-ed25519 {rid}@{BASTION}", lines[2])
        self.assertIn(f"ssh -T -o StrictHostKeyChecking=yes", lines[3])
        self.assertIn(f"host={REPLICA} hostaddr=127.0.0.1 port=5432 sslmode=verify-full sslrootcert=rds-ca-ap-northeast-2.pem "
                      f"dbname={DBNAME} user={user}", lines[3])
        self.assertIn("전체 읽기(쓰기 불가)", lines[4])
        self.assertNotIn(PRIMARY, s)
        self.assertEqual(s.lower().count("password="), 1)   # PGPASSWORD="$(ssh -T …)"뿐(토큰 값은 글에 없다)
        self.assertIn('PGPASSWORD="$(ssh -T ', s)
        # IPv4 모양은 터널 로컬 끝 하나뿐이고, 사본도 가림 없이 그대로 간다(ops-exec 사본 검사도 이것만 뺀다)
        self.assertEqual(re.findall(base.IP_RE_TEXT, s), ["127.0.0.1"])
        snap = self.ss.snapshot(d)
        self.assertEqual(snap["settled"]["summary"], s)
        # 안내 글·호스트 키는 툴 결과(모델로 가는 값)에 넣지 않는다
        raw = json.dumps(r, ensure_ascii=False)
        for secretish in (HOSTKEY, HOSTKEY_FP, BASTION, REPLICA, "ssh ", "psql"):
            self.assertNotIn(secretish, raw)

    def test_statesync_masks_other_ips_but_not_loopback(self):
        self.dispatched()
        self.fake.comments.append(c(self.result()))
        self.call("ops_access_status", goal="2/2")
        d = self.ledger.load(self.rid())
        d["settled"]["summary"] += " 203.0.114.7 127.0.0.10"
        snap = self.ss.snapshot(d)["settled"]["summary"]
        self.assertIn("hostaddr=127.0.0.1 ", snap)
        self.assertNotIn("203.0.114.7", snap)
        self.assertNotIn("127.0.0.10", snap)

    def test_bad_guide_values_mean_partial(self):
        cases = [dict(hostkey=HOSTKEY + " root@ip-10-0-1-5"), dict(hostkey_fp="SHA256:" + "A" * 43), dict(hostkey=None),
                 dict(db_user="op_ffffffff"), dict(dbname="Url; DROP"), dict(dbname=None),
                 dict(db={"primary": PRIMARY}), dict(hostkey="ssh-rsa AAAAB3NzaC1yc2E", hostkey_fp=HOSTKEY_FP)]
        for i, bad in enumerate(cases):
            if i:   # 사례마다 새 요청(같은 스레드 장부를 다시 쓰지 않게). 앞 사례의 바꿔 둔 값은 먼저 되돌린다
                self.tearDown()
                self.setUp()
            self.dispatched()
            self.fake.comments.append(c(self.result(**bad)))
            self.call("ops_access_status", goal="2/2")
            d = self.ledger.load(self.rid())
            self.assertEqual((d["settled"]["outcome"], d["access"]["result"]), ("partial", "partial"), bad)
            self.assertNotIn("ssh ", d["settled"]["summary"], bad)
            self.assertIn("호스트 키", d["settled"]["summary"])

    def test_untrusted_or_other_run_comments_are_ignored(self):
        self.dispatched()
        self.fake.comments += [c(self.result(), user="someone"), c(self.result(), edited=True), c(self.result(run="9999")),
                               c("🚫 접근 부여 거절: 가짜. 부여 0회 · run 4242 · 시각", user="someone")]
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "pending")

    def test_bad_endpoint_values_are_not_used(self):
        self.dispatched()
        self.fake.comments.append(c(self.result(bastion="1.2.3.4", db={"replica": "evil.example.com; rm -rf"})))
        self.call("ops_access_status", goal="2/2")
        s = self.ledger.load(self.rid())["settled"]["summary"]
        # 주소 없이 '열림'이라 단정하지 않는다(검토 M2: bastion이 꺼져 있어도 규칙은 생길 수 있음)
        d = self.ledger.load(self.rid())
        self.assertEqual((d["settled"]["outcome"], d["access"]["result"]), ("partial", "partial"))
        self.assertIn("접속 안내 값(bastion·복제본 주소·DB 이름·호스트 키)이 없거나 맞지 않음", s)
        self.assertNotIn("열림", s)
        self.assertNotIn("evil", s)
        self.assertIsNone(re.search(base.IP_RE_TEXT, s))

    def test_missing_endpoint_is_partial_not_open(self):
        self.dispatched()
        self.fake.comments.append(c(self.result(bastion=None, db=None)))
        self.call("ops_access_status", goal="2/2")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "partial")
        self.assertIn("자동으로 닫힘", d["settled"]["summary"])

    def test_trailing_newline_values_are_refused(self):
        # 두 번째 방어선도 ops-exec와 같은 엄격도(\Z). 끝 줄바꿈 만료 시각에 툴이 죽지 않는다(검토 L2)
        self.dispatched()
        self.fake.comments.append(c(self.result(bastion=BASTION + "\n", expires="2026-12-19T05:00:00Z\n")))
        self.call("ops_access_status", goal="2/2")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "partial")
        self.assertIn("만료는 승인한 시간대로", d["settled"]["summary"])

    def test_refusal_that_may_have_granted_is_not_zero_change(self):
        # gate가 늦은 승인과 겹치면 '부여됐을 수 있음: 대조 회수'를 붙인다. 결과물에 '부여 0회'를 쓰지 않는다(검토 L1)
        self.dispatched()
        self.fake.comments.append(c("🚫 접근 부여 거절: 화면 승인 만료(부여됐을 수 있음: 대조 회수). 부여 0회 · run 4242 · 12-19 KST"))
        self.call("ops_access_status", goal="2/2")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "failed")
        self.assertIn("운영자 확인", d["settled"]["summary"])
        self.assertNotIn("부여 0회 —", d["settled"]["summary"])

    def test_refused_and_expired(self):
        self.dispatched()
        self.fake.comments.append(c("🚫 접근 부여 거절: 대응표에 요청자의 ed25519 공개키(ssh_key)가 없거나 형식이 틀림. 부여 0회 · run 4242 · 12-19 KST"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "refused")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "rejected")
        self.assertIn("공개키", d["settled"]["summary"])

    def test_approval_expiry_is_expired_outcome(self):
        self.dispatched()
        self.fake.comments.append(c("🚫 접근 부여 거절: 화면 승인 만료(30분 안에 승인 없음, access-apply run 취소) · access-apply cancelled. 부여 0회 · run 4242 · 12-19 KST"))
        self.call("ops_access_status", goal="2/2")
        self.assertEqual(self.ledger.load(self.rid())["settled"]["outcome"], "expired")

    def test_finish_failure_and_anomaly(self):
        self.dispatched()
        self.fake.comments.append(c("⚠️ 승인은 됐는데 규칙을 찾지 못함(access-apply failure). 늦게 생기면 대조 회수가 승인값과 맞는지 봄 · run 4242 · 12-19 KST"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "failed")
        self.assertEqual(self.ledger.load(self.rid())["settled"]["outcome"], "failed")

    def test_anomaly(self):
        self.dispatched()
        self.fake.comments.append(c("<!-- ops-access-denied:4242:777 -->🚫 access-apply run 777 대응표 밖 승인: 부여됐을 수 있어 회수 · run 4242"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "anomaly")

    def test_notify_without_result_is_unknown(self):
        self.dispatched()
        self.fake.comments.append(c("<!-- ops-access-notify:4242 -->📣 Slack 이어보기 알림(멈춤)"))
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "unknown_end")
        self.assertIn("확인 못 함", self.ledger.load(self.rid())["settled"]["summary"])

    def test_duplicate_issue_picks_highest_state_version(self):
        # 중복 Issue: 번호가 큰 닫힌 낡은 사본이 아니라 상태 버전이 높은 것, 같으면 먼저 만든 것(ops-state newest와 같음, 검토 L6)
        ex = sys.modules["ops_fake_under_test.exectools"]
        title = f"[요청] {self.rid()}"

        def body(v):
            return "<!-- ops-state:" + base64.b64encode(json.dumps({"version": v}).encode()).decode() + " -->"
        issues = [{"number": 90, "title": title, "body": body(2), "state": "closed"},
                  {"number": 88, "title": title, "body": body(7)},
                  {"number": 91, "title": title, "body": body(7)},
                  {"number": 92, "title": title, "body": "<!-- ops-state:!!! -->"}]
        self.gh.exec_api = lambda m, path, b=None: (200, issues if "page=1" in path else [])
        self.assertEqual(ex._find_issue(self.rid())["number"], 88)

    def test_run_from_accept_marker_when_dispatch_had_no_run(self):
        self.fake.access_status = 204
        self.call("ops_access_request", minutes=60, goal="1/2")
        self.reply(PUBLIC)
        self.reply_turn()
        r = self.call("ops_access_request", goal="1/2")
        self.assertEqual((r["status"], r["run"]), ("queued", None))
        self.fake.comments += [c("<!-- ops-access-accept:4242: -->⏳"), c(self.result())]
        self.assertEqual(self.call("ops_access_status", goal="2/2")["status"], "granted")
        self.assertEqual(self.ledger.load(self.rid())["access"]["run"], "4242")


if __name__ == "__main__":
    unittest.main()
