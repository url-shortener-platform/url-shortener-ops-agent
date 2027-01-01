"""정해진 실행(exectools, 3단계-3) 시험. 네트워크 없이 hermes-exec 호출을 흉내 낸다."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

BOT = "github-actions[bot]"


class FakeExec:
    def __init__(self):
        self.state_dispatches, self.run_dispatches = [], []
        self.comments, self.issue = [], {"number": 77, "title": None}
        self.run_status = 200

    def api(self, method, path, body=None):
        if method == "POST" and path.endswith("/actions/workflows/ops-state.yml/dispatches"):
            self.state_dispatches.append(body)
            return 204, None
        if method == "POST" and path.endswith("/actions/workflows/ops-run.yml/dispatches"):
            self.run_dispatches.append(body)
            return self.run_status, ({"workflow_run_id": 555} if self.run_status == 200 else None)
        if method == "POST" and path.endswith("/actions/workflows/ops-sweep.yml/dispatches"):
            return 204, None
        if method == "GET" and "/issues?" in path:
            return 200, ([self.issue] if self.issue.get("title") and "page=1" in path else [])
        if method == "GET" and path.endswith("/comments?per_page=100&page=1"):
            return 200, list(self.comments)
        if method == "GET" and "/comments?" in path:
            return 200, []
        raise AssertionError(f"모르는 호출 {method} {path}")


def c(body, user=BOT):
    return {"user": {"login": user}, "body": body}


class ExecTest(base.Base):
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
        self.fake.issue["title"] = f"[요청] {self.rid()}"

    def tearDown(self):
        self.gh.exec_api = self._saved[0]
        if self._saved[1] is None:
            os.environ.pop("OPS_GITHUB_EXEC_DIR", None)
        else:
            os.environ["OPS_GITHUB_EXEC_DIR"] = self._saved[1]
        super().tearDown()

    # ---------- IP 차단(7단계 T3) ----------
    def block(self, text="8.8.4.4 10분만 막아 줘", user=None, minutes=10, chat=None, opener=None, **msg):
        """요청자의 첫 글 하나가 있는 스레드에서 ip-block을 부른다. (결과, 글 번호)."""
        import time
        sr = sys.modules["ops_fake_under_test.slackread"]
        ex = sys.modules["ops_fake_under_test.exectools"]
        tools = sys.modules["ops_fake_under_test.tools"]
        ts = f"{time.time() - 60:.6f}"
        ctx = {"actor": user or base.A, "chat": chat or base.CHAN, "thread": base.THREAD, "message": ts if opener else base.THREAD}
        first = [{"ts": base.THREAD, "user": opener, "text": "이 IP 막아야 하는지 조사해 줘"}] if opener else []
        old, sr._FETCH = sr._FETCH, lambda _c, _t: first + [{"ts": ts, "user": user or base.A, "text": text, **msg}]
        try:
            return json.loads(ex.request(self.rid(), ctx, "ip-block", "1/2 IP 차단 요청", tools._open, {"minutes": minutes, "ip": "1.1.1.1"})), ts
        finally:
            sr._FETCH = old

    def test_ip_block_sends_message_number_not_ip(self):
        out, ts = self.block()
        self.assertEqual(out["status"], "queued", out)
        d = self.ledger.load(self.rid())
        self.assertEqual(d["exec_request"], {"playbook": "ip-block", "args": {"minutes": 10}, "ip_ts": ts})
        self.assertNotRegex(json.dumps([d, out, self.fake.run_dispatches], ensure_ascii=False), r"8\.8\.4\.4|1\.1\.1\.1")
        self.assertEqual((d.get("waiting") or {}).get("for", "approval"), "approval")

    def test_ip_block_refusals(self):
        for kw, want in (({"minutes": 61}, "bad_minutes"), ({"minutes": "10"}, "bad_minutes"), ({"minutes": True}, "bad_minutes"),
                         ({"text": "그 IP 막아"}, "need_ip_message"), ({"text": "8.8.4.0/24 막아"}, "need_ip_message"),
                         ({"text": "10.0.0.5 막아"}, "need_ip_message"), ({"edited": {"ts": "1"}}, "need_ip_message")):
            self.assertEqual(self.block(**kw)[0]["error"], want, kw)
        self.assertEqual(self.fake.run_dispatches, [])

    def test_ip_block_needs_role(self):
        self.assertEqual(self.block(user=base.B)[0]["error"], "role_required")
        self.assertEqual(self.fake.run_dispatches, [])

    def test_other_persons_reply_cannot_drive_ip_block(self):
        """승인자가 연 스레드에서 권한 없는 사람이 '응 1시간 막아'라고 답해도 실행하지 않는다(전체 검토 1)."""
        out, _ts = self.block(user=base.B, opener=base.A)
        self.assertEqual(out["error"], "not_requester", out)
        self.assertIsNone(self.ledger.load(self.rid()), "장부도 만들지 않는다")
        self.ledger.create(self.rid(), kind="exec", requester=base.A)
        self.assertEqual(self.block(user=base.B, opener=base.A)[0]["error"], "not_requester")
        self.assertEqual(self.block(user=base.B, opener=base.B)[0]["error"], "not_requester", "장부의 요청자와도 같아야 한다")
        self.assertEqual(self.fake.run_dispatches, [])
        self.assertEqual(self.block(opener=base.A)[0]["status"], "queued", "요청자 본인의 답글은 된다")

    def test_prod_channel_opens_for_ip_block_only(self):
        from unittest import mock
        prod = "C0PRODPROD1"
        with mock.patch.dict(os.environ, {"OPS_PROD_CHANNEL_ID": prod}):
            ex = sys.modules["ops_fake_under_test.exectools"]
            self.assertEqual({k for k, v in ex.PLAYBOOKS.items() if v.get("human_prod")}, {"ip-block"})
            out, ts = self.block(chat=prod)
            self.assertEqual(out["status"], "queued", out)
            self.assertEqual(self.ledger.load(self.rid())["exec_request"]["cluster"], "urlshortener")

    def test_ip_block_result_words(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        self.assertIn("자리 `block-03`, 10분", ex.success_summary("ip-block", "1", {"target": "block-03", "minutes": "10", "until_kst": "15:10"}))
        why = "실행 끝: 실패(시작 전 확인에서 멈춤, `slots:full`, 조치 0회)"
        self.assertIn("20개가 모두", ex.failed_summary("IP 차단", "1", why))
        left = ex.failed_summary("IP 차단", "1", "실행 끝: 실패(자리 `block-07`에 차단이 남았을 수 있음, 기한 뒤 자동 해제)")
        self.assertIn("`block-07`에 차단이 남아", left)

    def test_noop_sends_state_then_dispatches_with_that_version(self):
        out = self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["status"], "queued")
        self.assertEqual(out["run"], "555")
        d = self.ledger.load(self.rid())
        self.assertEqual(d["exec_request"], {"playbook": "noop", "args": {}, "ask_ts": base.THREAD})
        self.assertEqual(len(self.fake.run_dispatches), 1)
        inputs = self.fake.run_dispatches[0]["inputs"]
        self.assertEqual(set(inputs), {"request_id", "version"}, "ops-run 입력은 요청 번호·버전뿐")
        ver = int(inputs["version"])
        self.assertGreaterEqual(self.ss.synced_version(self.rid()), ver, "ops-run을 부르기 전에 그 버전 사본을 보냈어야 함")
        sent = [int(x["inputs"]["version"]) for x in self.fake.state_dispatches]
        self.assertIn(ver, sent)
        st = self.ss.snapshot(d)
        self.assertEqual(st["exec_request"]["playbook"], "noop")

    def test_second_call_does_not_dispatch_again(self):
        self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        out = self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.assertEqual(out["status"], "already_requested")
        self.assertEqual(len(self.fake.run_dispatches), 1)

    def test_requester_without_role_is_refused_before_dispatch(self):
        self.actor = base.B
        out = self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.assertEqual(out["error"], "role_required")
        self.assertEqual(self.fake.run_dispatches, [])
        self.assertEqual(self.ledger.load(self.rid())["settled"]["outcome"], "rejected")

    def test_dispatch_failure_settles_failed(self):
        self.fake.run_status = 403
        out = self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.assertEqual(out["error"], "dispatch_failed")
        self.assertEqual(self.ledger.load(self.rid())["settled"]["outcome"], "failed")

    def test_status_reads_only_this_runs_actions_comments(self):
        self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.fake.comments = [
            c("<!-- ops-run-accept:555 -->⏳ 정해진 실행 접수: `noop` · run 555 · x"),
            c("✅ 실행 끝: 성공 · run 5550 · x"),                 # 다른 run
            c("✅ 실행 끝: 성공 · run 555 · x", user="someone"),  # 사람이 흉내 낸 댓글
        ]
        out = self.call("ops_exec_run_status", goal="2/2 결과")
        self.assertEqual(out["status"], "queued")
        self.assertNotEqual(self.ledger.load(self.rid())["state"], "settled")
        self.fake.comments.append(c("<!-- ops-run-claim:555 -->▶️ 실행 시작: `noop` · run 555 · x"))
        self.fake.comments.append(c("✅ 실행 끝: 성공 · run 555 · x"))
        out = self.call("ops_exec_run_status", goal="2/2 결과")
        self.assertEqual((out["status"], out["final"]), ("success", True))
        d = self.ledger.load(self.rid())
        self.assertEqual(d["settled"]["outcome"], "success")
        self.assertIn("run 555", d["settled"]["summary"])
        again = self.call("ops_exec_run_status", goal="2/2 결과")
        self.assertTrue(again["final"])

    def test_status_rejected_reason(self):
        self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.fake.comments = [c("🚫 조치 직전 검사에서 멈춤: 정지 표시가 켜져 있음(OPS_EXEC_STOP=1). 조치 0회 · run 555 · x")]
        out = self.call("ops_exec_run_status", goal="2/2 결과")
        self.assertEqual(out["status"], "rejected")
        self.assertIn("정지 표시", out["reason"])
        self.assertIn("정지 표시", self.ledger.load(self.rid())["settled"]["summary"])

    def test_restart_dispatches_target_api_for_auto_exec(self):
        out = self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2 api 재시작")
        self.assertEqual(out["status"], "queued")
        self.assertEqual(self.ledger.load(self.rid())["exec_request"], {"playbook": "rolling-restart", "args": {"target": "api"}, "ask_ts": base.THREAD})

    def test_alert_thread_manual_restart_refused_b_too(self):
        """5-4에서 닫은 빈틈: 알람 봇 스레드에서는 보통 실행 툴로 조치하지 않는다(자동 사슬만). B의 새 스레드는 권한 거절."""
        self.actor = base.ALERT
        r = self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")
        self.assertEqual(r["error"], "alert_thread_auto_only")
        self.assertIsNone(self.ledger.load(self.rid()), "거절해도 알람 스레드 장부를 만들지 않음(자동 사슬을 막지 않게)")
        thread = "1764640099.000100"
        self.context.set_provider(lambda: {"actor": base.B, "chat": base.CHAN, "thread": thread, "message": thread, "platform": "slack"})
        r = self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")
        self.assertEqual(r["error"], "no_auto_exec_permission")
        self.assertIn(f"<@{base.A}>", r["message"])
        self.assertEqual(len(self.fake.run_dispatches), 0)

    def test_other_persons_reply_cannot_drive_auto_playbooks(self):
        """권한 있는 A의 스레드에서 B가 답글로 시키면 A의 권한으로 돌지 않는다. A의 답글은 되고 그 글 번호를 보낸다."""
        sr, reply = sys.modules["ops_fake_under_test.slackread"], "1764640000.000999"
        sr.set_fetch(lambda ch, th: [{"ts": th, "user": base.A, "text": "api 상태 봐줘"}])
        try:
            for with_ledger in (False, True):   # 장부의 요청자가 A로 이미 있어도 같다
                if with_ledger:
                    self.ledger.create(self.rid(), kind="exec", requester=base.A, chat_id=base.CHAN, thread_ts=base.THREAD)
                for who in (base.B, ""):   # ""는 두 사람의 글이 한 턴으로 합쳐진 경우
                    self.context.set_provider(lambda w=who: {"actor": w, "chat": base.CHAN, "thread": base.THREAD, "message": reply, "platform": "slack"})
                    for kw in ({"playbook": "rolling-restart"}, {"playbook": "monitoring-agents", "target": "bastion"}, {"playbook": "noop"}):
                        r = self.call("ops_run_ansible_playbook", goal="1/2", **kw)
                        self.assertEqual(r["error"], "not_requester", (kw, r))
            self.assertEqual(self.fake.run_dispatches, [])
            self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD, "message": reply, "platform": "slack"})
            self.assertEqual(self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")["status"], "queued")
            self.assertEqual(self.ledger.load(self.rid())["exec_request"]["ask_ts"], reply)
        finally:
            sr.set_fetch(None)

    def test_human_reply_in_alert_thread_refused(self):
        """알람 글에 사람이 답글로 "api 재시작해줘"라고 해도(관리자 A여도) 스레드 첫 글이 알람 봇이면 거절."""
        sr = sys.modules["ops_fake_under_test.slackread"]
        sr.set_fetch(lambda ch, th: [{"ts": th, "user": base.ALERT, "text": "🚨 알람 발생: OpsApiMemoryHigh"}])
        try:
            self.context.set_provider(lambda: {"actor": base.A, "chat": base.CHAN, "thread": base.THREAD,
                                               "message": "1764640000.000999", "platform": "slack"})
            r = self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")
            self.assertEqual(r["error"], "alert_thread_auto_only")
            sr.set_fetch(lambda ch, th: (_ for _ in ()).throw(RuntimeError("down")))
            r = self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")
            self.assertEqual(r["error"], "thread_unreadable")
        finally:
            sr.set_fetch(None)
        self.assertEqual(len(self.fake.run_dispatches), 0)

    def test_rate_limit_comes_back_as_rejection(self):
        self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2")
        self.fake.comments = [c("<!-- ops-run-accept:555 -->⏳ 정해진 실행 접수: `rolling-restart` · run 555 · x"),
                              c("🚫 조치 직전 검사에서 멈춤: 같은 대상(target=api) 60분 2회 상한을 넘음. 화면 승인이 필요함. 조치 0회 · run 555 · x")]
        out = self.call("ops_exec_run_status", goal="2/2")
        self.assertEqual(out["status"], "rejected")
        self.assertIn("60분 2회 상한", out["reason"])
        self.assertIn("api 재시작", self.ledger.load(self.rid())["settled"]["summary"])

    def test_screen_playbook_records_approval_wait_so_idle_sweep_waits(self):
        """12-10 ③: 화면 승인을 기다리는 30분 동안 15분 진행 없음으로 먼저 닫히면 안 된다."""
        self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=10,
                  account_choice="new-drop", goal="1/2")
        asking = self.ledger.load(self.rid())["asking"]
        self.assertEqual(asking["what"], "approval")
        self.assertGreater(asking["limit_min"], 30, "gate 30분보다 길어야 한다")

    def test_auto_playbook_has_no_approval_wait(self):
        self.call("ops_run_ansible_playbook", playbook="noop", goal="1/2 실행")
        self.assertIsNone(self.ledger.load(self.rid()).get("asking"))

    def test_dev_db_temp_user_args_and_summary(self):
        bad = self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=300,
                        account_choice="new-drop", goal="1/2")
        self.assertEqual(bad["error"], "bad_ttl")
        ex = self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=120,
                       account_choice="existing", goal="1/2")
        self.assertEqual(ex["error"], "existing_not_supported")
        ask = self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=120, goal="1/2")
        self.assertEqual(ask["error"], "need_account_choice")
        self.assertEqual(self.fake.run_dispatches, [])
        out = self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=120,
                        account_choice="new-keep", goal="1/2")
        self.assertEqual(out["status"], "queued")
        self.assertEqual(self.ledger.load(self.rid())["exec_request"],
                         {"playbook": "rds-temp-user", "args": {"ttl_min": 120, "on_expire": "nologin"}})
        res = '{"account":"temp_ro_ab12cd34","valid_until_kst":"12-09 23:10 KST","on_expire":"nologin","secret":"ops-temp-temp-ro-ab12cd34"}'
        self.fake.comments = [c(f"✅ 실행 끝: 성공 · 결과 `{res}` · run 555 · x")]
        st = self.call("ops_exec_run_status", goal="2/2")
        self.assertEqual(st["status"], "success")
        summary = self.ledger.load(self.rid())["settled"]["summary"]
        self.assertIn("`temp_ro_ab12cd34`", summary)
        self.assertIn("로그인 차단", summary)
        self.assertIn("get secret ops-temp-temp-ro-ab12cd34", summary)

    def test_clarify_first_then_exec_gets_exec_kind(self):
        hooks = sys.modules["ops_fake_under_test.hooks"]
        self.assertIsNone(hooks.pre_tool_call(tool_name="clarify", args={"question": "만료 후 처리?", "choices": ["a", "b"]},
                                              tool_call_id="c1"))
        self.assertEqual(self.ledger.load(self.rid())["kind"], "value-pr")
        out = self.call("ops_run_ansible_playbook", playbook="rds-temp-user", env="dev", ttl_min=10,
                        account_choice="new-drop", goal="1/2")
        self.assertEqual(out["status"], "queued")
        self.assertEqual(self.ledger.load(self.rid())["kind"], "exec", "추가 질문으로 먼저 열린 장부는 실행 요청 종류로 바로잡혀야 함")

    def test_agent_redeploy_and_patch_args_roles_and_summary(self):
        bad = self.call("ops_run_ansible_playbook", playbook="monitoring-agents", target="grafana", goal="1/2")
        self.assertEqual(bad["error"], "bad_target")
        out = self.call("ops_run_ansible_playbook", playbook="monitoring-agents", target="bastion", goal="1/2")
        self.assertEqual(out["status"], "queued")
        self.assertEqual(self.ledger.load(self.rid())["exec_request"], {"playbook": "monitoring-agents", "args": {"target": "bastion"}, "ask_ts": base.THREAD})
        self.fake.comments = [c('✅ 실행 끝: 성공 · 결과 `{"target":"bastion","agent_version":"1.7.0-1ubuntu0.3","metrics":"ok"}` · run 555 · x')]
        self.call("ops_exec_run_status", goal="2/2")
        self.assertIn("`1.7.0-1ubuntu0.3`", self.ledger.load(self.rid())["settled"]["summary"])

    def test_alert_bot_thread_never_uses_manual_path(self):
        for i, (pb, extra) in enumerate([("monitoring-agents", {"target": "alloy"}), ("security-patch", {"host": "dev-bastion"}),
                                         ("rds-temp-user", {"env": "dev", "ttl_min": 10, "account_choice": "new-drop"})]):
            thread = f"17646401{i:02d}.000100"
            self.context.set_provider(lambda t=thread: {"actor": base.ALERT, "chat": base.CHAN, "thread": t, "message": t,
                                                        "platform": "slack"})
            r = self.call("ops_run_ansible_playbook", playbook=pb, goal="1/2", **extra)
            self.assertEqual(r["error"], "alert_thread_auto_only", pb)
        self.assertEqual(len(self.fake.run_dispatches), 0)

    def test_patch_summary_has_counts_and_versions(self):
        out = self.call("ops_run_ansible_playbook", playbook="security-patch", host="dev-bastion", goal="1/2")
        self.assertEqual(out["status"], "queued")
        res = '{"host":"dev-bastion","patched":"43","remaining":"0","pkg":"libc6","before":"2.39-0ubuntu8.4","after":"2.39-0ubuntu8.13"}'
        self.fake.comments = [c(f"✅ 실행 끝: 성공 · 결과 `{res}` · run 555 · x")]
        self.call("ops_exec_run_status", goal="2/2")
        s = self.ledger.load(self.rid())["settled"]["summary"]
        self.assertIn("43개", s)
        self.assertIn("2.39-0ubuntu8.4 → 2.39-0ubuntu8.13", s)

    def test_cancel_after_dispatch_is_refused_and_request_stays_open(self):
        self.call("ops_run_ansible_playbook", playbook="security-patch", host="dev-bastion", goal="1/2")
        r = self.call("ops_cancel_request", goal="취소")
        self.assertEqual(r["error"], "exec_dispatched")
        self.assertEqual(r["run"], "555")
        d = self.ledger.load(self.rid())
        self.assertNotEqual(d.get("state"), "settled", "실행을 보낸 요청을 취소로 닫으면 결과물이 '바뀐 것 0건'이라고 거짓말한다")

    def test_prod_rds_flow_stays_fake(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        self.assertFalse(ex.is_real("rds-temp-user", {}))
        self.assertFalse(ex.is_real("rds-temp-user", {"env": "prod"}))
        self.assertTrue(ex.is_real("rds-temp-user", {"env": "dev"}))

    def test_duplicate_note_is_not_a_rejection(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        state, _ = ex.judge([c("🚫 조치 직전 검사에서 멈춤: 이미 실행한 요청(run 1). 조치 0회 · run 555 · x")], "555")
        self.assertEqual(state, "pending")

    def test_blocked_restart_says_why(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        body = "❌ 실행 끝: 실패(시작 전 확인에서 멈춤, 배포 중 `argo-health:Suspended rollout:paused`, 조치 0회) · run 777 · x"
        state, why = ex.judge([c(body)], "777")
        self.assertEqual(state, "failed")
        s = ex.failed_summary("api 재시작", "777", why)
        self.assertIn("배포 중이라 시작하지 않음(`argo-health:Suspended rollout:paused`), 조치 0회", s)
        s = ex.failed_summary("api 재시작", "777", "실행 끝: 실패(시작 전 확인에서 멈춤, `patch-refused:403`, 조치 0회)")
        self.assertIn("시작 전 확인에서 멈춤(`patch-refused:403`), 조치 0회. 대상은 바뀌지 않음", s)
        self.assertNotIn("배포 중", s)
        s = ex.failed_summary("api 재시작", "778", "실행 끝: 실패(failure)")
        self.assertTrue(s.startswith("❌ 실패: api 재시작 — run 778. "), s)
        self.assertIn("다음 할 일", s)       # 4단계 drift 시험: 실패 뒤 답이 "로그 끝"뿐이던 것(6단계-0b)
        self.assertIn("새 요청", s)


    def test_verify_pass_is_in_success_summary(self):
        """5단계-3: ops-run 끝 댓글의 복구 검증 통과 수치가 결과물에 나간다(그 run 댓글만)."""
        self.call("ops_run_ansible_playbook", playbook="rolling-restart", goal="1/2 api 재시작")
        self.fake.comments = [
            c("✅ 실행 끝: 성공 · 복구 검증 통과 `probe=1/60` · run 5550 · x"),  # 다른 run
            c("<!-- ops-run-claim:555 -->▶️ 실행 시작: `rolling-restart` · run 555 · x"),
            c("✅ 실행 끝: 성공 · 복구 검증 통과 `probe=60/60 alerts=0/2 samples=3/3 logs=0` · run 555 · x"),
        ]
        out = self.call("ops_exec_run_status", goal="2/2 재시작 결과")
        self.assertEqual(out["status"], "success")
        summary = self.ledger.load(self.rid())["settled"]["summary"]
        self.assertTrue(summary.endswith(" · 복구 검증 통과(`probe=60/60 alerts=0/2 samples=3/3 logs=0`)"), summary)

    def test_verify_failure_is_failed_with_numbers(self):
        ex = sys.modules["ops_fake_under_test.exectools"]
        body = "❌ 실행 끝: 실패(조치는 성공, 복구 검증 실패 `alert:HighErrorRate logs=37 probe=60/60`) · run 777 · x"
        state, why = ex.judge([c(body)], "777")
        self.assertEqual(state, "failed")
        self.assertEqual(ex.failed_summary("api 재시작", "777", why),
                         "❌ 실패: api 재시작 — 조치는 끝났지만 복구 검증 실패(`alert:HighErrorRate logs=37 probe=60/60`). "
                         "복구되지 않았을 수 있으니 사람이 확인해야 함 — run 777")
        body = "❌ 실행 끝: 실패(조치는 성공, 복구 검증 못 함 `verify failure`) · 결과 `{}` · run 778 · x"
        state, why = ex.judge([c(body)], "778")
        self.assertIn("복구 검증 못 함(`verify failure`)", ex.failed_summary("api 재시작", "778", why))

if __name__ == "__main__":
    unittest.main()
