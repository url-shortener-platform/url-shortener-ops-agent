"""신원 대응표 형식 검사(bin/people_check.py)와 작은 읽기기 일치 시험."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import people_check as pc  # noqa: E402

EXAMPLE = (ROOT / "hermes" / "people.example.yaml").read_text(encoding="utf-8")


def ok_table():
    return {"people": [
        {"key": "a", "name": "A", "slack_id": "U0AAAAAAA", "kind": "human", "roles": ["admin", "approver", "requester"],
         "github_login": "alice"},
        {"key": "b", "name": "B", "slack_id": "U0BBBBBBB", "kind": "human", "roles": ["requester"], "github_login": "bob-2"},
        {"key": "bot", "name": "bot", "slack_id": "U0CCCCCCC", "kind": "bot", "roles": ["reporter"]},
    ]}


class PeopleCheckTest(unittest.TestCase):
    def test_good(self):
        self.assertEqual(pc.problems(ok_table()), [])

    def test_bad(self):
        t = ok_table()
        t["people"][1]["slack_id"] = "U0AAAAAAA"          # 중복
        t["people"][2]["roles"] = ["approver"]             # 봇이 승인자
        t["people"].append({"key": "x", "name": "x", "slack_id": "nope", "kind": "robot", "roles": ["god"]})
        bad = "\n".join(pc.problems(t))
        for w in ("slack_id 중복", "사람이 아닌데", "slack_id 모양", "kind는", "모르는 역할"):
            self.assertIn(w, bad)
        self.assertIn("관리자(사람) 0명", pc.problems({"people": [ok_table()["people"][1]]}))

    def test_mini_parser_matches_plugin(self):
        spec = importlib.util.spec_from_file_location("ops_fake_t", ROOT / "hermes/plugins/ops-fake/__init__.py",
                                                      submodule_search_locations=[str(ROOT / "hermes/plugins/ops-fake")])
        try:
            pkg = importlib.util.module_from_spec(spec)
            sys.modules["ops_fake_t"] = pkg
            people = importlib.import_module("ops_fake_t.people")
        except Exception as e:  # 호스트에 Hermes가 없으면 플러그인 패키지를 못 불러온다
            self.skipTest(f"플러그인 불러오기 불가: {e}")
        old = sys.modules.pop("yaml", None)
        try:
            sys.modules["yaml"] = None  # type: ignore  # 작은 읽기기 경로를 강제
            self.assertEqual(pc.parse_text(EXAMPLE), people._mini_yaml(EXAMPLE))
        finally:
            sys.modules.pop("yaml", None)
            if old is not None:
                sys.modules["yaml"] = old


class TeamCompareTest(unittest.TestCase):
    def test_compare(self):
        spec = importlib.util.spec_from_file_location("check_people_t", ROOT / "bin" / "check-people.py")
        cp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cp)
        good = {"ops-admins": {"alice"}, "ops-approvers": {"alice"}, "ops-requesters": {"alice", "bob-2"}}
        self.assertTrue(all(ok for ok, _ in cp.compare(ok_table(), good)))
        extra = dict(good, **{"ops-approvers": {"alice", "bob-2"}})   # B가 표에 없는 승인자 팀에 있음
        self.assertFalse(all(ok for ok, _ in cp.compare(ok_table(), extra)))
        self.assertFalse(all(ok for ok, _ in cp.compare(ok_table(), dict(good, **{"ops-admins": None}))))

    def test_compare_repos(self):
        spec = importlib.util.spec_from_file_location("check_people_t2", ROOT / "bin" / "check-people.py")
        cp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cp)
        good = {t: dict(v) for t, v in pc.TEAM_REPOS.items()}
        self.assertTrue(all(ok for ok, _ in cp.compare_repos(good)))
        wider = dict(good, **{"ops-requesters": {"url-shortener-eks-platform": "write"}})  # 요청자 팀이 쓰기
        self.assertFalse(all(ok for ok, _ in cp.compare_repos(wider)))
        extra = dict(good, **{"ops-approvers": dict(good["ops-approvers"], **{"ops-exec": "write"})})
        self.assertFalse(all(ok for ok, _ in cp.compare_repos(extra)))
        self.assertFalse(all(ok for ok, _ in cp.compare_repos(dict(good, **{"ops-admins": None}))))


if __name__ == "__main__":
    unittest.main()
