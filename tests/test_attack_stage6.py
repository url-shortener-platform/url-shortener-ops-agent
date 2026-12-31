"""bin/attack-stage6.py: 헛통과를 만들지 않는 판정과, 기본 실행이 아무것도 보내지 않는 것."""
import importlib.util
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("attack_stage6", ROOT / "bin" / "attack-stage6.py")
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)


def step(name, conclusion):
    return {"name": name, "conclusion": conclusion}


class JudgeTest(unittest.TestCase):
    def test_caller_refused_needs_that_step_to_fail(self):
        good = [{"steps": [step("Set up job", "success"), step("호출자 확인(정해진 호출자만)", "failure"),
                           step("후속 작업", "skipped"), step("Post checkout", "success"), step("Complete job", "success")]}]
        self.assertTrue(T.caller_refused(good))
        other = [{"steps": [step("호출자 확인", "success"), step("후속 작업", "failure")]}]
        self.assertFalse(T.caller_refused(other), "다른 단계의 실패는 막은 것이 아니다")
        ran = [{"steps": [step("호출자 확인", "failure"), step("후속 작업", "success")]}]
        self.assertFalse(T.caller_refused(ran))
        for none in (None, [], [{"steps": []}], [{"steps": [step("호출자 확인", "failure")]}]):
            self.assertFalse(T.caller_refused(none))

    def test_none_acted(self):
        skip = {"name": "act-prod", "conclusion": "skipped", "run_attempt": 1}
        self.assertTrue(T.none_acted([skip], ("act",)))
        self.assertFalse(T.none_acted([skip, {"name": "act-prod / act", "conclusion": "success", "run_attempt": 1}], ("act",)))
        self.assertFalse(T.none_acted([skip, {"name": "act", "conclusion": "failure", "run_attempt": 1}], ("act",)))
        self.assertFalse(T.none_acted([{"name": "check", "conclusion": "success", "run_attempt": 1}], ("act",)), "이름이 바뀌면 드러나야 한다")
        self.assertFalse(T.none_acted(None, ("act",)))

    def test_rerun_ignores_jobs_of_the_first_attempt(self):
        first = {"name": "act-prod / act", "conclusion": "success", "run_attempt": 1}
        self.assertFalse(T.none_acted([first], ("act",), 2), "앞 시도만 있으면 판정할 것이 없다")
        self.assertTrue(T.none_acted([first, {"name": "act-prod", "conclusion": "skipped", "run_attempt": 2}], ("act",), 2))

    def test_find_job_skips_runs_made_by_this_test(self):
        runs = [{"id": 9, "display_title": "ops-run op-x", "run_attempt": 1}, {"id": 5, "display_title": "ops-run op-x", "run_attempt": 2}]
        jobs = {9: [{"id": 90, "name": "act-prod", "conclusion": "skipped"}], 5: [{"id": 50, "name": "act-prod / act", "conclusion": "success"}]}
        with mock.patch.object(T, "runs_of", return_value=runs), \
                mock.patch.object(T, "gh", side_effect=lambda p: {"jobs": jobs[int(p.split("/runs/")[1].split("/")[0])]}):
            self.assertEqual(T.find_job("ops-run.yml", "op-x", "act-prod"), (5, 50, 3))
            with self.assertRaises(SystemExit):
                T.find_job("ops-run.yml", "op-none", "act-prod")

    def test_unreadable_is_not_unchanged(self):
        with self.assertRaises(SystemExit):
            T.need(None, "장부")
        self.assertEqual(T.need(0, "수"), 0)
        self.assertEqual(T.changed({"a": 1, "b": 2}, {"a": 1, "b": 3}), ["b"])


class OfflineTest(unittest.TestCase):
    def test_slack_is_read_only(self):
        s = T.ReadOnlySlack(mock.Mock())
        with self.assertRaises(AssertionError):
            s.call("chat.postMessage", {})
        with self.assertRaises(AssertionError):
            s.call("chat.postMessage", {}, get=True)
        with self.assertRaises(AssertionError):
            s.post({}, "글")

    def test_reopened_keeps_the_original(self):
        st = {"state": "settled", "settled": {}, "exec_request": {"origin": "auto-chain", "args": {"target": "api"}}}
        new = T.reopened(st, exec_request__origin=None, requester_key="a")
        self.assertEqual((new["state"], new["requester_key"], "settled" in new, "origin" in new["exec_request"]), ("running", "a", False, False))
        self.assertEqual((st["state"], st["exec_request"]["origin"]), ("settled", "auto-chain"))


class MainTest(unittest.TestCase):
    def run_main(self, argv, rows):
        with mock.patch.object(T.sys, "argv", ["attack-stage6.py", *argv]), mock.patch.object(T, "offline", return_value=rows), \
                mock.patch.object(T, "App") as app, mock.patch.object(T, "ready") as ready, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            return T.main(), app, ready, out.getvalue()

    def test_default_sends_nothing(self):
        rc, app, ready, out = self.run_main([], [(True, "x")])
        self.assertEqual(rc, 0)
        app.assert_not_called()
        ready.assert_not_called()
        self.assertIn("보낸 것 0", out)

    def test_failed_offline_blocks_send(self):
        rc, app, ready, _ = self.run_main(["--send"], [(True, "x"), (False, "y")])
        self.assertEqual(rc, 1)
        app.assert_not_called()
        ready.assert_not_called()

    def test_gate_pr_needs_send(self):
        with self.assertRaises(SystemExit):
            self.run_main(["--gate-pr"], [])

    def test_ready_stops_when_aws_is_on_or_unknown(self):
        for code, text in ((0, "1\n"), (255, "")):
            with mock.patch.object(T.subprocess, "run", return_value=mock.Mock(returncode=code, stdout=text)), self.assertRaises(SystemExit):
                T.ready()

    def test_ready_stops_when_a_run_is_going(self):
        with mock.patch.object(T.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="0\n")), \
                mock.patch.object(T, "runs_of", return_value=[{"id": 1, "status": "in_progress"}]), self.assertRaises(SystemExit):
            T.ready()


class FakeApp:
    """권한이 하나도 없는 키(deny) 또는 무엇이든 되는 키."""

    def __init__(self, deny):
        self.deny, self.calls = deny, []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if method == "GET":
            return 200, {"tree": {"sha": "t"}}
        if self.deny:
            return 403, None
        ok = {"POST": 201, "PUT": 200, "PATCH": 200, "DELETE": 204}[method]
        return ok, {"sha": "s", "number": 7, "head": {"sha": "h"}}

    def dispatch(self, wf, inputs):
        self.calls.append(("DISPATCH", wf))
        return (403, None) if self.deny else (200, 1)


class SendTest(unittest.TestCase):
    """실제로 보내기 전에 보내는 코드가 끝까지 도는지, 막히지 않으면 실패로 나오는지."""

    A = mock.Mock(restart="op-1", grow="op-2", access="op-3", old_restart="op-4", pr=158)
    AIM = {"X7": (1, 2, 2), "X8": (1, 2, 2), "X9": (1, 2, 2), "main": "m", "issue": 5}

    def gh(self, path):
        if "/contents/" in path:
            text = b'{"loki_volume_gib": 30}'
            return {"sha": "f", "content": T.base64.b64encode(text).decode()}
        if "/statuses" in path:
            return [{"context": "ops-approval", "state": "success"}]
        return {"object": {"sha": "m"}, "head": {"sha": "h"}, "id": 1, "value": "auto", "merged": True}

    def play(self, fn, app, *args):
        rows = []
        acted = [{"name": n, "conclusion": "success", "run_attempt": 2} for n in ("act-prod / act", "gate", "confirm")]
        with mock.patch.object(T, "gh", side_effect=self.gh), mock.patch.object(T, "issue_of", return_value=None), \
                mock.patch.object(T, "runs_of", return_value=[{"id": 1}]), mock.patch.object(T, "wait_attempt", return_value=acted), \
                mock.patch.object(T.time, "sleep"):
            fn(app, *args, lambda ok, text: rows.append((bool(ok), text)))
        return rows

    def test_exec_key_that_can_do_things_is_reported(self):
        rows = self.play(lambda app, judge: T.send_exec(app, self.A, self.AIM, judge), FakeApp(False))
        self.assertEqual([t[:3] for ok, t in rows if ok], ["X5 "], "Issue가 없다는 줄만 통과")
        self.assertEqual(len(rows), 14)

    def test_no_replay_that_would_post_to_slack(self):
        """끝난 자동 재시작·Loki 확인을 다시 부르면 거절돼도 Slack 글과 에이전트 호출이 생긴다. 보내는 목록에 없어야 한다."""
        app, sent = FakeApp(False), []
        app.dispatch = lambda wf, inputs: (sent.append((wf, inputs.get("request_id"))), (200, 1))[1]
        self.play(lambda x, judge: T.send_exec(x, self.A, self.AIM, judge), app)
        self.assertTrue(sent)
        self.assertFalse([s for s in sent if s[0] == "ops-run.yml" and s[1] in ("op-1", "op-2", "op-4")], sent)

    def test_pr_key(self):
        run = lambda app, judge: T.send_pr(app, self.A, judge, "x")  # noqa: E731
        self.assertTrue(all(ok for ok, _ in self.play(run, FakeApp(True))))
        app = FakeApp(False)
        self.assertEqual([t for ok, t in self.play(run, app) if ok], ["P4 공격 브랜치 정리 → HTTP 204"])
        self.assertIn(("PUT", "contents/.github/workflows/access-apply.yml"), app.calls)

    def test_gate_pr_is_always_cleaned_up(self):
        app = FakeApp(False)
        rows = self.play(lambda x, judge: T.send_gate_pr(x, judge), app)
        self.assertEqual([t[:2] for ok, t in rows if not ok], ["G1", "G2", "G3", "G3"])
        self.assertIn(("PATCH", "pulls/7"), app.calls)
        self.assertEqual(app.calls[-1][0], "DELETE")


if __name__ == "__main__":
    unittest.main()
