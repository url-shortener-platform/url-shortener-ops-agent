"""Loki 로그 줄 가리기(7단계 T3): 접속 로그에 접속 IP와 차단 경로 해시가 있다."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ops_fake as base  # noqa: E402


class LogLine(base.Base):
    def line(self, text):
        import importlib
        return importlib.import_module("ops_fake_under_test.readtools")._log_line(text, False)

    def test_ip_cut_by_length_limit_leaves_no_piece(self):
        for pad in range(222, 242):
            self.assertNotRegex(self.line("x" * pad + " 198.51.100.77 y"), r"198|51\.1", pad)

    def test_block_router_hash_is_hidden(self):
        got = self.line('{"ClientHost":"198.51.100.77","RouterName":"url-shortener-block-03-websecure-0123456789abcdef0123@kubernetescrd"}')
        self.assertNotRegex(got, r"198\.51|0123456789")
        self.assertIn("block-03-websecure", got)

    def test_query_cannot_reshape_lines_to_dodge_the_mask(self):
        import importlib
        loki = importlib.import_module("ops_fake_under_test.readtools").loki_query
        for q in ('{a="b"} | json | line_format "{{.ClientHost | replace `.` `_`}}"', '{a="b"} | label_format x=y', '{a="b"} | unpack',
                  '{a="b"} # "\n | LINE_FORMAT "{{b64enc .ClientHost}}" # "'):
            self.assertEqual(json.loads(loki({"logql": q}))["error"], "bad_request", q)


if __name__ == "__main__":
    unittest.main()
