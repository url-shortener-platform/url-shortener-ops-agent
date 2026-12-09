"""Grafana 초안 대시보드 툴(draftboard, 2단계-8-5 R5) 시험. 네트워크 없이 Prometheus·Grafana 호출을 흉내 낸다.
실제 키의 폴더 밖 거부는 bin/check-grafana-key.py가 실제 Grafana로 시험한다."""
from __future__ import annotations

import json
import sys
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402

GOOD = {"goal": "초안 1/1", "title": "API 오류율·지연",
        "panels": [{"title": "5xx 비율", "expr": "sum(rate(http_request_total{status_code=~\"5..\"}[5m]))", "unit": "percentunit"},
                   {"title": "p95", "type": "stat", "expr": "histogram_quantile(0.95, sum by (le) (rate(x_bucket[5m])))", "unit": "s"}]}


class DraftBoardTest(base.Base):
    def setUp(self):
        super().setUp()
        self.db = sys.modules["ops_fake_under_test.draftboard"]
        self.rt = sys.modules["ops_fake_under_test.readtools"]
        self.posts, self.queries = [], []
        self.bad_exprs = set()
        self.grafana = (200, {"status": "success", "uid": None, "url": None, "version": 1})

        def fetch(path):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query).get("query", [""])[0]
            self.queries.append(q)
            if q in self.bad_exprs:
                return 400, json.dumps({"status": "error", "error": "parse error"}).encode()
            return 200, json.dumps({"status": "success", "data": {"resultType": "vector", "result": []}}).encode()

        def post(path, body):
            self.posts.append((path, body))
            code, resp = self.grafana
            resp = dict(resp)
            uid = body["dashboard"]["uid"]
            resp.update(uid=uid, url=f"/d/{uid}/x")
            return code, resp
        self.rt.set_fetch(fetch)
        self.db.set_post(post)

    def tearDown(self):
        self.rt.set_fetch(None)
        self.db.set_post(None)
        super().tearDown()

    def run_tool(self, args):
        return json.loads(self.db.draft_dashboard(args))

    def test_creates_in_ops_draft_only(self):
        r = self.run_tool(dict(GOOD))
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.posts), 1)
        path, body = self.posts[0]
        self.assertEqual(path, "/api/dashboards/db")
        self.assertEqual(body["folderUid"], "ops-draft")
        d = body["dashboard"]
        self.assertTrue(d["uid"].startswith("draft-"))
        self.assertEqual(d["title"], "[초안] API 오류율·지연")
        self.assertEqual([p["datasource"]["uid"] for p in d["panels"]], ["prometheus", "prometheus"])
        self.assertEqual([p["type"] for p in d["panels"]], ["timeseries", "stat"])
        self.assertEqual(self.queries, [p["expr"] for p in GOOD["panels"]], "만들기 전에 PromQL 문법을 확인")
        self.assertEqual(r["folder"], "ops-draft")
        self.assertIn("/d/", r["path"])

    def test_same_title_same_uid(self):
        self.run_tool(dict(GOOD))
        self.run_tool(dict(GOOD))
        self.assertEqual(self.posts[0][1]["dashboard"]["uid"], self.posts[1][1]["dashboard"]["uid"])
        self.assertTrue(self.posts[1][1]["overwrite"])

    def test_requester_name_from_people_not_slack_id(self):
        self.run_tool(dict(GOOD))
        desc = self.posts[0][1]["dashboard"]["description"]
        self.assertNotIn(base.A, desc, "Slack ID는 Grafana에 남기지 않는다")
        self.assertNotIn("<@", desc)

    def test_bad_promql_makes_nothing(self):
        self.bad_exprs.add(GOOD["panels"][1]["expr"])
        r = self.run_tool(dict(GOOD))
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "bad_promql")
        self.assertIn("p95", r["message"])
        self.assertEqual(self.posts, [])

    def test_input_limits(self):
        cases = [
            dict(GOOD, title=""),
            dict(GOOD, title="x" * 61),
            dict(GOOD, panels=[]),
            dict(GOOD, panels=GOOD["panels"] * 5),
            dict(GOOD, panels=[dict(GOOD["panels"][0], type="table")]),
            dict(GOOD, panels=[dict(GOOD["panels"][0], unit="currencyUSD")]),
            dict(GOOD, panels=[dict(GOOD["panels"][0], expr="x" * 501)]),
            dict(GOOD, panels=[dict(GOOD["panels"][0], expr="up{instance=\"203.0.113.10:9090\"}")]),
            dict(GOOD, title="<script>"),
        ]
        for args in cases:
            r = self.run_tool(args)
            self.assertFalse(r["ok"], args)
            self.assertEqual(r["error"], "bad_request", args)
        self.assertEqual(self.posts, [])

    def test_grafana_403_is_forbidden(self):
        self.grafana = (403, {"message": "Access denied"})
        r = self.run_tool(dict(GOOD))
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "forbidden")

    def test_schema_has_no_folder_or_delete(self):
        (_name, schema, _h, _e), = self.db.TOOLS
        props = schema["parameters"]["properties"]
        self.assertEqual(sorted(props), ["goal", "panels", "title"])
        self.assertFalse(schema["parameters"]["additionalProperties"])
        panel = props["panels"]["items"]
        self.assertFalse(panel["additionalProperties"])
        self.assertNotIn("datasource", panel["properties"])


if __name__ == "__main__":
    unittest.main()
