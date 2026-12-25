"""bin/clean-gateway-socket.sh 시험. docker는 흉내, 소켓은 진짜다.

12-25: Mac을 재시동한 뒤 남은 gateway.sock은 Docker Desktop 컨테이너 안에서 보이지도 지워지지도 않고 bind가 errno 95로
실패해 Hermes가 시작하지 못했다(임시 폴더에서 재현). 호스트에서 지우고 다시 하면 풀린다."""
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/clean-gateway-socket.sh"
# 컨테이너 단계 흉내: codes 파일의 첫 줄을 종료 코드로 쓴다. "host"면 호스트에 소켓이 남아 있는 동안 3(bind 실패)
FAKE = """#!/bin/sh
echo "$*" | head -1 >> "$FAKE_DIR/calls"
c=$(head -1 "$FAKE_DIR/codes"); sed -i.bak 1d "$FAKE_DIR/codes"
if [ "$c" = host ]; then [ -e "$FAKE_DATA/gateway.sock" ] && exit 3; exit 0; fi
exit "$c"
"""


class CleanSocket(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.data = self.dir / "d"
        self.data.mkdir()
        (self.dir / "docker").write_text(FAKE)
        (self.dir / "docker").chmod(0o755)
        self.sock = self.data / "gateway.sock"

    def bind(self, listen=False):
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(self.sock))
        if listen:
            s.listen()
            self.addCleanup(s.close)
        else:
            s.close()

    def run_it(self, *codes):
        (self.dir / "codes").write_text("".join(f"{c}\n" for c in codes))
        (self.dir / "calls").write_text("")
        r = subprocess.run([str(SCRIPT), str(self.data), "img"], capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}", FAKE_DIR=str(self.dir), FAKE_DATA=str(self.data)))
        return r.returncode, (self.dir / "calls").read_text().count("run "), r.stderr

    def test_nothing_left(self):
        self.assertEqual(self.run_it(0)[:2], (0, 1))

    def test_dead_socket_left_on_host_is_removed_and_retried(self):
        self.bind()
        self.assertEqual(self.run_it("host", "host")[:2], (0, 2))
        self.assertFalse(self.sock.exists())

    def test_live_listener_is_never_removed(self):
        self.bind(listen=True)
        for codes in (("3", "0"), ("1", "0")):                # 컨테이너가 bind 실패로 보든, 살아 있다고 보든
            with self.subTest(codes):
                rc, calls, _ = self.run_it(*codes)
                self.assertNotEqual(rc, 0)
                self.assertEqual(calls, 1)
                self.assertTrue(self.sock.exists())

    def test_other_failures_do_not_touch_the_file(self):
        self.bind()
        for code in ("1", "125", "137"):                      # 살아 있는 리스너, docker 오류, 강제 종료
            with self.subTest(code):
                rc, calls, _ = self.run_it(code, "0")
                self.assertNotEqual(rc, 0)
                self.assertEqual(calls, 1)
                self.assertTrue(self.sock.exists())

    def test_only_a_real_socket_is_removed(self):
        target = self.dir / "keep"
        target.write_text("x")
        self.sock.symlink_to(target)
        self.assertNotEqual(self.run_it("3", "0")[0], 0)
        self.assertTrue(self.sock.is_symlink() and target.exists())
        self.sock.unlink()
        self.sock.write_text("x")
        self.assertNotEqual(self.run_it("3", "0")[0], 0)
        self.assertTrue(self.sock.exists())

    def test_still_failing_after_removal_stops(self):
        self.bind()
        rc, calls, err = self.run_it("3", "3")
        self.assertNotEqual(rc, 0)
        self.assertEqual(calls, 2)
        self.assertIn("시작", err)

    def test_run_hermes_uses_it_after_stopping_the_old_one(self):
        text = (ROOT / "bin/run-hermes.sh").read_text(encoding="utf-8")
        self.assertLess(text.index('docker rm -f "$NAME"'), text.index("clean-gateway-socket.sh"))
        self.assertLess(text.index("clean-gateway-socket.sh"), text.index('docker run -d --name "$NAME"'))


if __name__ == "__main__":
    unittest.main()
