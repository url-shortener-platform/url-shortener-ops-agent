#!/usr/bin/env bash
# 멈춘 Hermes가 남긴 control socket(gateway.sock)을 치운다. run-hermes.sh가 앞의 컨테이너를 지운 뒤, 새로 띄우기 직전에 부른다.
#   bin/clean-gateway-socket.sh <데이터 폴더> <Hermes 이미지>
#
# 두 가지가 남는다.
#  1) Docker Desktop 연결 폴더에 남은 유령 항목(12-19 발견): 호스트에서 지워도 컨테이너 안에서 bind가 EADDRINUSE로 실패해
#     게이트웨이가 약 20초마다 재시작을 되풀이했다(12-19 12:59~23:40 KST). 별도 컨테이너에서 같은 이름으로 bind했다 지우면
#     비워진다(그날 이 방법으로 복구). 게이트웨이와 같은 uid·네트워크 없이 돈다.
#  2) Mac을 재시동한 뒤 호스트에 남은 소켓(12-25 발견): 컨테이너 안에서는 보이지도 지워지지도 않고 bind가 errno 95로 실패한다.
#     호스트에서 지운 뒤 1)을 한 번 더 해야 풀린다.
# 소켓에 접속되면(살아 있는 리스너) 손대지 않고 멈추고, 정리 뒤에도 항목이 보이면 멈춘다(Hermes는 남의 uid 소켓이면 시작을 거부).
# 옛 fallback 포인터(gateway.sock.path)도 지운다: 지금 게이트웨이가 없으므로 가리킬 리스너가 없다.
set -euo pipefail
DATA="${1:?데이터 폴더}"
IMG="${2:?Hermes 이미지}"
SOCK="$DATA/gateway.sock"

in_container() {  # 종료 코드 3 = bind 실패(호스트에 남은 소켓일 수 있음). 다른 실패는 호스트 파일을 건드리지 않는다
  docker run --rm --user "$(id -u):$(id -g)" --network none -v "$DATA:/opt/data" \
    --entrypoint /opt/hermes/.venv/bin/python "$IMG" -c '
import os, socket, sys
p = "/opt/data/gateway.sock"
probe = socket.socket(socket.AF_UNIX)
probe.settimeout(2)
try:
    probe.connect(p)
    sys.exit("control socket에 살아 있는 리스너가 있음: 다른 Hermes가 돌고 있다. 시작하지 않음")
except OSError:
    pass
for q in (p, "/opt/data/gateway.sock.path"):
    try:
        os.unlink(q)
    except OSError:
        pass
s = socket.socket(socket.AF_UNIX)
try:
    s.bind(p)
    s.close()
    os.unlink(p)
except OSError as e:
    print("control socket 정리 실패(errno %s)" % e.errno, file=sys.stderr)
    sys.exit(3)
if os.path.lexists(p):
    sys.exit("control socket 항목이 남음: 게이트웨이가 시작하지 못하므로 멈춤")
'
}

dead_on_host() {  # 진짜 소켓이고 듣는 프로그램이 없을 때만 참(접속 거절 = 죽은 소켓. 다른 결과는 모름으로 보고 손대지 않는다)
  [ -S "$SOCK" ] && [ ! -L "$SOCK" ] && (cd "$DATA" && python3 -B -c '
import socket, sys
s = socket.socket(socket.AF_UNIX)
s.settimeout(2)
try:
    s.connect("gateway.sock")
except ConnectionRefusedError:
    sys.exit(0)
except OSError:
    pass
sys.exit(1)
')
}

rc=0
in_container || rc=$?
[ "$rc" -eq 0 ] && exit 0
if [ "$rc" -eq 3 ] && dead_on_host; then
  echo "호스트에 남은 죽은 control socket을 지우고 다시 한다" >&2
  rm -f "$SOCK"
  in_container && exit 0
fi
echo "시작 거부: control socket을 정리하지 못해 게이트웨이가 시작하지 못하므로 멈춤($SOCK)" >&2
exit 1
