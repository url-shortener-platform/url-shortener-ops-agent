from __future__ import annotations

import datetime as dt
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("verify_audit_t", ROOT / "bin" / "verify-audit.py")
va = importlib.util.module_from_spec(spec)
spec.loader.exec_module(va)
UTC = dt.timezone.utc


def row(at, phase, call, tool="clarify"):
    return json.dumps({"at": at.isoformat(), "kst": "x", "phase": phase, "call": call, "tool": tool})


class SplitUnpairedTest(unittest.TestCase):
    def setUp(self):
        self.t0 = dt.datetime(2026, 12, 4, 2, 34, 22, tzinfo=UTC)
        self.f = Path(tempfile.mkdtemp()) / "audit.jsonl"
        self.f.write_text("\n".join([row(self.t0, "intent", "c1"), row(self.t0, "intent", "c2", "ops_wait")]) + "\n")

    def test_restart_within_window_is_interrupted(self):
        r, odd = va.split_unpaired(self.f, ["c1"], [self.t0 + dt.timedelta(minutes=8)])
        self.assertEqual([i["call"] for i in r], ["c1"])
        self.assertEqual(odd, [])

    def test_no_restart_or_too_late_is_odd(self):
        for starts in ([], [self.t0 - dt.timedelta(minutes=1)], [self.t0 + dt.timedelta(hours=3)]):
            r, odd = va.split_unpaired(self.f, ["c1", "c2"], starts)
            self.assertEqual(r, [], starts)
            self.assertEqual(sorted(i["call"] for i in odd), ["c1", "c2"])

    def test_gateway_starts_parses_utc(self):
        log = self.f.parent / "gateway.log"
        log.write_text("2026-12-04 02:42:24,548 INFO gateway.run: Starting Hermes Gateway...\nother\n")
        self.assertEqual(va.gateway_starts(log), [dt.datetime(2026, 12, 4, 2, 42, 24, tzinfo=UTC)])


if __name__ == "__main__":
    unittest.main()
