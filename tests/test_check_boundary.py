"""경계 점검(bin/check-boundary.py)의 판정 함수 시험. Docker 없이 돈다."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_boundary_under_test", ROOT / "bin" / "check-boundary.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)

LIST_OK = """⚠ install out of sync
Built-in toolsets (slack):
  ✗ disabled  terminal  💻 Terminal & Processes
  ✗ disabled  file  📁 File Operations
  ✗ disabled  code_execution  ⚡ Code Execution
  ✗ disabled  browser  🌐 Browser Automation
  ✗ disabled  computer_use  🖱️  Computer Use
  ✗ disabled  delegation  👥 Task Delegation
  ✗ disabled  memory  💾 Memory
  ✗ disabled  skills  📚 Skills
  ✓ enabled  clarify  ❓ Clarifying Questions

Plugin toolsets (slack):
  ✓ enabled  ops-fake  🔌 Ops-Fake
  ✓ enabled  ops-read  🔌 Ops-Read
"""


class ToolsetTest(unittest.TestCase):
    def test_ok(self):
        sets = cb.parse_toolsets(LIST_OK)
        self.assertEqual({k for k, v in sets.items() if v}, {"clarify", "ops-fake", "ops-read"})
        self.assertTrue(all(ok for ok, _ in cb.judge_toolsets(sets)))

    def test_terminal_on_fails(self):
        sets = cb.parse_toolsets(LIST_OK.replace("✗ disabled  terminal", "✓ enabled  terminal"))
        bad = [m for ok, m in cb.judge_toolsets(sets) if not ok]
        self.assertTrue(any("terminal" in m for m in bad))
        self.assertTrue(any("켜진 툴셋" in m for m in bad))

    def test_unreadable_list_fails(self):
        self.assertFalse(all(ok for ok, _ in cb.judge_toolsets({})))


class ContainerTest(unittest.TestCase):
    def test_mounts_and_ports(self):
        data = Path(tempfile.mkdtemp())
        good = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                           {"Source": "/x/people", "Destination": "/opt/people", "RW": False}],
                "HostConfig": {"PortBindings": {}},
                "Config": {"Env": ["SLACK_BOT_TOKEN=x", "ANTHROPIC_API_KEY=x", "OPS_PEOPLE_FILE=/opt/people/people.yaml"]}}
        self.assertTrue(all(ok for ok, _ in cb.judge_container(good, data)))
        sock = {"Mounts": good["Mounts"] + [{"Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}],
                "HostConfig": {"PortBindings": {"8642/tcp": [{}]}, "Privileged": True}}
        bad = [m for ok, m in cb.judge_container(sock, data) if not ok]
        self.assertGreaterEqual(len(bad), 4)

    def test_people_must_be_read_only_and_no_foreign_keys(self):
        data = Path(tempfile.mkdtemp())
        rw = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True},
                         {"Source": "/x/people", "Destination": "/opt/people", "RW": True}],
              "HostConfig": {}, "Config": {"Env": ["OPS_REPORT_BOT_TOKEN=x", "AWS_ACCESS_KEY_ID=x"]}}
        bad = [m for ok, m in cb.judge_container(rw, data) if not ok]
        self.assertTrue(any("읽기 전용" in m for m in bad))
        self.assertTrue(any("남의 키" in m for m in bad))
        old = {"Mounts": [{"Source": str(data), "Destination": "/opt/data", "RW": True}], "HostConfig": {}}
        self.assertTrue(any("둘뿐" in m for ok, m in cb.judge_container(old, data) if not ok), "대응표 연결이 없으면 실패")

    def test_listen(self):
        net = ("  sl  local_address rem_address   st\n"
               "   0: 0100007F:A0C3 00000000:0000 0A\n"   # 127.0.0.1:41155 생존 신호기
               "   1: 0B00007F:807B 00000000:0000 0A\n"   # Docker DNS
               "   2: 0100007F:21C2 00000000:0000 0A\n"   # 127.0.0.1:8642 API 서버
               "   3: 00000000:1F90 00000000:0000 0A\n"   # 0.0.0.0:8080
               "   4: 0100007F:1F91 0100007F:9999 01\n")  # 연결(LISTEN 아님)
        ports = cb.parse_listen(net)
        self.assertEqual(len(ports), 4)
        bad = [m for ok, m in cb.judge_listen(ports) if not ok]
        self.assertEqual(len(bad), 2)
        self.assertTrue(all(ok for ok, _ in cb.judge_listen(ports[:2])))

    def test_same_config_ignores_hermes_version_line(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.yaml").write_text("x: 1\n")
        (d / "b.yaml").write_text("x: 1\n_config_version: 54\n")
        (d / "c.yaml").write_text("x: 2\n_config_version: 54\n")
        self.assertTrue(cb.same_config(d / "a.yaml", d / "b.yaml"))
        self.assertFalse(cb.same_config(d / "a.yaml", d / "c.yaml"))
        (d / "e.yaml").write_text("x: 1\nonboarding:\n  seen:\n    busy_input_prompt: true\n_config_version: 54\n")
        self.assertTrue(cb.same_config(d / "a.yaml", d / "e.yaml"))
        (d / "f.yaml").write_text("x: 1\nplatform_toolsets:\n  slack: [terminal]\n")
        self.assertFalse(cb.same_config(d / "a.yaml", d / "f.yaml"), "Hermes 관리 키가 아닌 변경은 잡아야 함")


if __name__ == "__main__":
    unittest.main()
