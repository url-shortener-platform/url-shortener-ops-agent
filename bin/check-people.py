#!/usr/bin/env python3
"""신원 대응표와 GitHub 팀이 같은지 본다(2단계 결정 1: 역할 = 팀).

  python3 bin/check-people.py [--file 경로]   # 기본: ~/.local/share/ops-agent/people/people.yaml

사람(kind: human)의 역할 admin·approver·requester가 각각 ops-admins·ops-approvers·ops-requesters 팀
멤버십과 같아야 한다. 팀에만 있고 표에 없는 사람도 실패다. 값(Slack ID)은 출력하지 않는다.
팀별 저장소 권한도 people_check.TEAM_REPOS와 정확히 같아야 한다(승인자=플랫폼 쓰기, 요청자=triage).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from people_check import TEAM_REPOS, TEAMS, parse_text, problems  # noqa: E402

BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
ORG = os.environ.get("OPS_GITHUB_ORG", "url-shortener-platform")


def team_members(team: str):
    r = subprocess.run(["gh", "api", f"orgs/{ORG}/teams/{team}/members", "--paginate", "--jq", ".[].login"],
                       capture_output=True, text=True)
    if r.returncode:
        return None
    return {x.strip().lower() for x in r.stdout.split() if x.strip()}


def team_repos(team: str):
    r = subprocess.run(["gh", "api", f"orgs/{ORG}/teams/{team}/repos", "--paginate",
                        "--jq", '.[] | "\\(.name) \\(.role_name)"'], capture_output=True, text=True)
    if r.returncode:
        return None
    return dict(line.split(" ", 1) for line in r.stdout.splitlines() if " " in line)


def compare_repos(have):
    rows = []
    for team, want in TEAM_REPOS.items():
        got = have.get(team)
        if got is None:
            rows.append((False, f"{team} 저장소 권한 읽기 불가"))
            continue
        rows.append((got == want, f"{team} 권한: 기준 {sorted(want.items())} / 실제 {sorted(got.items())}"))
    return rows


def compare(table, members):
    rows = []
    humans = [p for p in table.get("people", []) if isinstance(p, dict) and p.get("kind") == "human"]
    for role, team in TEAMS.items():
        want = {str(p.get("github_login", "")).lower() for p in humans if role in (p.get("roles") or [])}
        have = members.get(team)
        if have is None:
            rows.append((False, f"팀 {team} 없음 또는 읽기 불가"))
            continue
        rows.append((want == have, f"{team}: 표 {sorted(want)} / 팀 {sorted(have)}"))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(BASE / "people" / "people.yaml"))
    a = ap.parse_args()
    table = parse_text(Path(a.file).read_text(encoding="utf-8"))
    rows = [(not problems(table), "형식 검사" + ("" if not problems(table) else ": " + "; ".join(problems(table))))]
    rows += compare(table, {t: team_members(t) for t in TEAMS.values()})
    rows += compare_repos({t: team_repos(t) for t in TEAM_REPOS})
    for ok, m in rows:
        print(f"{'통과' if ok else '실패'}  {m}")
    bad = sum(not ok for ok, _ in rows)
    print("판정:", "통과" if not bad else f"실패 {bad}건")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
