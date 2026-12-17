#!/usr/bin/env python3
"""커밋 전 토큰·개인키 검사(12-16, 작업 환경 결정 5). 공개 저장소에 비밀값이 커밋되는 것을 막는다.

두 겹으로 본다:
  ① 알려진 비밀값 대조: ~/.local/share/ops-agent/의 실제 값(.env·hermes.env의 토큰·키·URL, oncall/·grafana-draft/·
     alert-probe/secrets/의 값 파일, github-apps/*/key.pem 본문 줄)이 그대로 들어 있는지. 형식과 상관없이 잡고 오탐이 없다.
     AWS 계정 ID(6단계 결정 8, 12-17): aws/keep.json의 account와 aws/account-ids(줄마다 12자리)의 값. 12자리는 짧아서
     앞뒤가 숫자가 아닐 때만 맞춘다(더 긴 숫자 속 우연한 일치 제외). 출력에는 끝 4자리만 보인다.
  ② 형식 검사: Slack·GitHub·Anthropic·OpenAI·AWS·Grafana 토큰, Slack Webhook, Healthchecks 핑 URL, 개인키 머리말.
     시험 픽스처의 가짜 값(1234567·abcdef·xxxxxx·EXAMPLE·dummy·fake 등이 든 값)은 넘긴다.
IPv4는 보지 않는다(시험 데이터에 일부러 들어 있다). 값은 출력하지 않고 앞 4글자와 길이만 보인다.
줄에 `secret-scan: allow`를 적으면 그 줄은 넘긴다(가짜 값이 위 규칙에 걸릴 때만 쓴다).

사용(저장소 루트):
  python3 bin/secret-scan.py --staged   # 커밋에 새로 들어가는 줄(git 훅 bin/git-hooks/pre-commit이 부름)
  python3 bin/secret-scan.py --tree     # 지금 추적 중인 파일 전체
종료 코드: 0 깨끗함, 1 발견(커밋 막음), 2 사용 오류.
설치(한 번): git config core.hooksPath bin/git-hooks
비밀 폴더를 바꿔 시험할 때: OPS_SECRET_DIR=<폴더>
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

SECRET_DIR = Path(os.environ.get("OPS_SECRET_DIR") or Path.home() / ".local/share/ops-agent")
MIN_LEN = 16
ALLOW = "secret-scan: allow"
ENV_KEY = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASSWD|WEBHOOK|_URL)$")
# alert-probe-dryrun/secrets는 시험 실행용 가짜 값(hooks.slack.com/services/T0/B0/dry)이라 넣지 않는다.
VALUE_FILES = ("oncall/*", "grafana-draft/*", "alert-probe/secrets/*")

PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("개인키", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("Slack 토큰", re.compile(r"xox[abposr]-\d{6,}-[0-9A-Za-z-]{10,}")),
    ("Slack 앱 토큰", re.compile(r"xapp-\d-[A-Z0-9]{6,}-\d{6,}-[0-9a-f]{20,}")),
    ("Slack Webhook", re.compile(r"hooks\.slack\.com/services/T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{16,}")),
    ("GitHub 토큰", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}")),
    ("GitHub 토큰", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}")),
    ("Anthropic 키", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{30,}")),
    ("OpenAI 키", re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{40,}")),
    ("AWS 액세스 키", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Grafana 토큰", re.compile(r"\bgl(?:sa|c)_[A-Za-z0-9+/=_]{32,}")),
    ("Healthchecks 핑 URL", re.compile(r"hc-ping\.com/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")),
]
FAKE = re.compile(r"1234567|abcdef|ABCDEF|xxxxxx|XXXXXX|000000|EXAMPLE|example|dummy|DUMMY|fake|FAKE")


def known_secrets(base: Path = SECRET_DIR) -> Dict[str, str]:
    """값 → 이름(출력용). 값은 밖으로 내보내지 않는다."""
    out: Dict[str, str] = {}

    def add(v: str, name: str) -> None:
        v = v.strip().strip('"').strip("'")
        if len(v) >= MIN_LEN:
            out.setdefault(v, name)

    for env in (".env", "hermes.env"):
        p = base / env
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            k = k[len("export "):].strip() if k.startswith("export ") else k
            v = v.strip()
            if v[:1] in ("'", '"') and v[0] in v[1:]:
                v = v[1:v.index(v[0], 1)]          # 따옴표 값: 닫는 따옴표까지
            else:
                v = re.split(r"\s+#", v, 1)[0]     # 따옴표 없는 값: 줄 끝 주석 제거
            if ENV_KEY.search(k):
                add(v, f"{env}:{k}")
    for pat in VALUE_FILES:
        for p in sorted(base.glob(pat)):
            if p.is_file() and p.stat().st_size < 4096:
                text = p.read_text(encoding="utf-8", errors="ignore")
                add(text, str(p.relative_to(base)))
                for line in text.splitlines():      # 여러 줄 값 파일은 줄마다도 대조
                    add(line, str(p.relative_to(base)))
    for p in sorted(base.glob("github-apps/*/*.pem")):
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.startswith("-----") and len(line.strip()) >= 40:
                add(line, f"{p.relative_to(base)} 본문")
    return out


def known_accounts(base: Path = SECRET_DIR) -> List[str]:
    """AWS 계정 ID 목록(12자리). 값은 밖으로 내보내지 않는다."""
    ids: List[str] = []
    p = base / "aws/keep.json"
    if p.is_file():
        try:
            import json
            ids.append(str(json.loads(p.read_text(encoding="utf-8")).get("account", "")))
        except ValueError:
            pass
    p = base / "aws/account-ids"
    if p.is_file():
        ids += [x.split("#", 1)[0].strip() for x in p.read_text(encoding="utf-8").splitlines()]
    return sorted({i for i in ids if re.fullmatch(r"\d{12}", i)})


def shape(v: str) -> str:
    return f"{v[:4]}…({len(v)}자)"


def scan_lines(lines: Iterable[Tuple[str, int, str]], secrets: Dict[str, str],
               accounts: Iterable[str] = ()) -> List[str]:
    found: List[str] = []
    acct_rx = [(a, re.compile(rf"(?<!\d){a}(?!\d)")) for a in accounts]
    for path, no, text in lines:
        if ALLOW in text:
            continue
        for a, rx in acct_rx:
            if rx.search(text):
                found.append(f"{path}:{no}  AWS 계정 ID  …{a[-4:]}")
        for value, name in secrets.items():
            if value in text:
                found.append(f"{path}:{no}  알려진 비밀값  {name}")
        for kind, rx in PATTERNS:
            for m in rx.finditer(text):
                v = m.group(0)
                if kind != "개인키" and FAKE.search(v):
                    continue
                found.append(f"{path}:{no}  {kind}  {shape(v)}")
    return found


def _lines(data: bytes) -> List[str]:
    """\n으로만 나눈다(splitlines는 \r·\f·\v 등에서도 나눠, 잘린 뒷부분이 검사에서 빠진다)."""
    return data.decode("utf-8", errors="replace").split("\n")


def staged_lines() -> List[Tuple[str, int, str]]:
    # --text: NUL이 든 파일도 본문을 낸다. --diff-filter=d: 삭제만 빼고 추가·수정·이름 바꿈·형식 바뀜(T) 모두.
    raw = subprocess.run(["git", "-c", "core.quotePath=false", "diff", "--cached", "-U0", "--no-color",
                          "--no-ext-diff", "--text", "--diff-filter=d"], capture_output=True, check=True).stdout
    out: List[Tuple[str, int, str]] = []
    path, no, in_hunk = "", 0, False
    for line in _lines(raw):
        if line.startswith("diff --git "):         # 본문 줄은 늘 +/-/공백/\로 시작하므로 이 줄은 머리줄뿐이다
            path, in_hunk = "", False
            continue
        if line.startswith("@@"):                  # 덩어리 안에서도 @@로 시작하는 줄은 덩어리 머리줄뿐이다
            m = re.search(r"\+(\d+)", line)
            no, in_hunk = (int(m.group(1)) if m else 0), True
            continue
        if not in_hunk:
            if line.startswith("+++ "):            # 파일 머리줄은 첫 @@ 앞에서만 인정한다(본문 "++…" 줄과 헷갈리지 않게)
                t = line[4:].strip('"')
                path = t[2:] if t.startswith("b/") else t
            continue
        if line.startswith("+"):
            out.append((path, no, line[1:]))
            no += 1
    return out


def tree_lines() -> List[Tuple[str, int, str]]:
    files = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout.split(b"\0")
    out: List[Tuple[str, int, str]] = []
    for f in filter(None, files):
        p = Path(f.decode("utf-8", errors="replace"))
        if not p.is_file() or p.is_symlink():
            continue
        for i, line in enumerate(_lines(p.read_bytes()), 1):   # 바이너리도 건너뛰지 않는다
            out.append((str(p), i, line))
    return out


def main(argv: List[str]) -> int:
    if argv not in (["--staged"], ["--tree"]):
        print(__doc__.split("사용(저장소 루트):")[1].split("종료 코드")[0].rstrip(), file=sys.stderr)
        return 2
    lines = staged_lines() if argv == ["--staged"] else tree_lines()
    found = scan_lines(lines, known_secrets(), known_accounts())
    if not found:
        return 0
    print("secret-scan: 비밀값으로 보이는 것이 있어 멈춘다(값은 앞 4글자만 보인다).", file=sys.stderr)
    for f in found:
        print("  " + f, file=sys.stderr)
    print("가짜 시험값이면 그 줄에 'secret-scan: allow'를 적는다. 진짜 값이면 빼고, 이미 밖에 나갔다면 키부터 교체한다. "
          "계정 ID는 문서에 <account-id>로 적고, 스크립트는 실행 때 sts get-caller-identity로 받는다.",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
