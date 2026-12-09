#!/bin/sh
# 러너 시작(3단계-1). /home/runner는 실행 때 붙인 빈 tmpfs다. 읽기 전용 설치본을 링크로 깔고 Listener를 띄운다.
# JIT 설정은 시작기가 연결한 /run/ops/jit(읽기 전용)에서 읽는다(명령줄·환경 변수에 값을 두지 않음).
set -eu
# bin은 복사한다(88MB). 러너는 실행 파일의 실제 경로로 기준 폴더를 잡으므로 링크로 두면 읽기 전용 /opt에 쓰려 한다.
cp -a /opt/actions-runner/bin /home/runner/bin
for f in /opt/actions-runner/* /opt/actions-runner/.[!.]*; do
  [ -e "$f" ] || continue
  [ "$(basename "$f")" = bin ] && continue
  ln -s "$f" "/home/runner/$(basename "$f")"
done
cd /home/runner
exec /home/runner/bin/Runner.Listener run --jitconfig "$(cat /run/ops/jit)"
