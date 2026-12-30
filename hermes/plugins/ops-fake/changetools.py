"""값 변경 PR 툴(툴셋 ops-change, 2단계-4). 실제 플랫폼 저장소에 hermes-pr App으로 PR을 연다.

설계 근거
  P2  카탈로그 밖 경로·키·범위는 PR을 열기 전에 {rule, field, reason, allowed}로 거절. IP·비밀값은 pre_tool_call 훅이 막는다.
      요청 번호(request_id)는 채널+스레드로 서버가 계산하고 PR 본문에 넣는다. 요청 원문·사유 문장은 PR에 넣지 않는다.
  R2  PR 본문에 값 없는 변경 요약(파일·키·지금→바꿀 값·동작·되돌리기·승인·적용). 비밀·IP 값은 카탈로그 키에 없다.
  G5  CI 거절 이유는 검사가 남긴 annotation(ops-finding·ops-cost)으로 읽고, 고쳐 다시 내기는 2회까지. 3회째 거절과
      취소된 검사는 요청을 최종 종료로 기록한다(결과물은 결과 보고 쪽이 낸다).
  R4  되돌리기 PR은 병합된 AI 값 PR의 이전 값으로 연다. 카탈로그 reversible:false(디스크 증설)는 거절.
  G2  승격 PR(2단계-8-3)은 minikube Argo CD가 dev에서 Synced·Healthy로 배포한 커밋을 그대로 promote/<요청번호>-<sha7>
      브랜치로 만들어 main에 연다. 새 커밋을 만들지 않는다. 경로는 플랫폼 ops-scope S6와 같은 규칙으로 미리 본다.
      main은 최신 main을 포함한 PR만 병합하므로, 그 커밋에 main이 없으면 먼저 main 커밋 그대로 sync/<요청번호>-<sha7>
      브랜치를 만들어 dev로 맞추기 PR을 연다(S7). 승격 PR이 열린 뒤 main이 앞서 나가면(behind) 닫고 다시 요청하게 한다.
  I7  EKS Loki 볼륨 증설 PR(6단계-3h)은 알람의 자동 사슬(autochain)만 연다. 늘릴 값은 코드가 정하고(지금 값 + 10GiB), 대화용 툴은
      loki.json을 거절한다. 병합 뒤 크기를 바꾸는 것은 Argo CD, 정말 커졌는지 보는 것은 ops-exec disk-grow(읽기 전용)다.
병합은 이 툴에 없다(App 권한에도 없음). base는 main이고 main은 소유자 승인(CODEOWNERS·보호 규칙) 뒤 사람이 병합한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import clusters, ghapp, ledger, opscatalog as oc, people, readtools, tools, waits

KIND_VALUE, KIND_REVERT, KIND_PROMOTE = "value-pr", "revert-pr", "promote-pr"
BASE = "main"
DEV = "dev"
ARGO_APP = "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/url-shortener"
MAX_PROMOTE_FILES = 250   # compare API가 파일을 300개까지만 준다. 넘으면 전부 검사했다고 할 수 없어 거절
MAX_REVISIONS = 2
MAX_REBUILDS = 3          # main과 충돌해 다시 만들기(같은 요청에서 되풀이 방지)
REQUIRED = ("ops-scope", "ops-check", "C03 Main PR Gate")           # dev·main 룰셋의 필수 검사와 같은 이름
FINDING_RUNS = ("ops-scope", "값 검사(스키마·늘리기만·terraform)", "비용 검사(Infracost)")
# 승인 검사(ops-exec approval.py). 승인 전에는 늘 pending이라 REQUIRED에 넣지 않는다(넣으면 검사 대기 마감에 걸림). 실패만 따로 알린다
APPROVAL, APPROVAL_LOGIN = "ops-approval", "url-shortener-ops-approval[bot]"
CHECKS_WAIT_MIN = 30      # 검사 결과를 기다리는 한도
MERGE_WAIT_MIN = 24 * 60  # 소유자 승인·병합을 기다리는 한도
DNS_FILE = "terraform/dns/surface.auto.tfvars.json"
DNS_KEY = "dns_records"
DNS_ZONE = "ops.bidservice.store"
# DNS 값 PR은 병합 뒤 플랫폼 apply.yml이 plan → 승인 카드 → dns-apply 화면 승인(30분) → apply를 한다(4단계-4).
# 결과는 ops-exec가 요청 Issue에 남기고 이어보기로 부른다. 그동안 요청이 15분 무진행으로 닫히지 않게 기다림을 적는다.
DNS_APPLY_WAIT_MIN = 45
# 후속 작업(C1·C2, 6단계-1). DNS 값 PR에 ops/requests/<요청 번호>.json을 함께 넣는다. 병합 push가 apply.yml과 followup.yml을
# 같은 SHA로 시작하고, apply가 실제로 반영되면(applied만) ops-exec가 검사 뒤 ops-run으로 이어 실행한다.
# 승인은 DNS 화면 승인 클릭이 겸한다(카드에 후속 작업과 확인 코드를 보인다). 확인 코드 = 정규화 JSON의 sha256 앞 12자리.
# ops-exec(opsrun.followup_digest)와 같은 계산이다. 이 파일과 장부(exec_request)의 확인 코드가 다르면 ops-run이 거절한다.
FOLLOWUP_DIR = "ops/requests"
FOLLOWUP_HOURS = 24          # 병합 뒤 이 시간이 지나면 후속 작업은 만료(설계 C: 24시간, 핵심 인프라 7일은 6단계 뒤)
FOLLOWUP_WAIT_MIN = 60       # DNS 반영 뒤 후속 실행 결과를 기다리는 한도(followup.yml 60초 확인 + ops-run 대기열·조치)
FOLLOWUP_SWITCH = "OPS_FOLLOWUP"   # "on"일 때만 then을 받는다. 플랫폼(요청서 검사 V6·followup.yml)이 반영되기 전에 켜면 PR이 거절된다


# EKS Loki 볼륨 증설(I7·C3, 6단계-3h). 앞 작업 이름·인자·시간은 ops-exec FOLLOW_AFTER·followup_problem과 맞춘 계약이다.
LOKI_FILE = "ops/surface/prod/owned/loki.json"
LOKI_KEY = "loki_volume_gib"
LOKI_STEP = 10               # 한 번에 늘리는 양(GiB). 카탈로그 max_step과 같다. 상한은 카탈로그 maximum을 읽는다
LOKI_PLAYBOOK, LOKI_ARGS = "disk-grow", {"target": "loki"}
LOKI_OPEN_S = 60 * 60        # 알람 글 뒤 이 시간 안에만 PR을 연다(ops-exec THREAD_FRESH_MIN). 늦게 열면 확인이 거절된다
LOKI_OPEN_MARGIN_S = 60      # GitHub가 적는 PR 시각과의 차이
# PR을 연 뒤 24시간이 지나 병합되면 볼륨은 커지는데 확인은 거절된다(ops-exec FOLLOW_MAX_HOURS). 마감 처리(5분마다)가 요청을 닫고
# Hermes가 이어서 PR을 닫을 때까지 걸리는 시간을 20분 빼 둔다. 기준은 검사 통과가 아니라 PR을 연 때다
LOKI_MERGE_MIN = 24 * 60 - 20
FOLLOW_AFTER = {DNS_FILE: "dns-apply", LOKI_FILE: "loki-volume"}   # 값 파일 → 요청서의 앞 작업 이름


def is_loki(d: Optional[Dict[str, Any]]) -> bool:
    """Loki 볼륨 증설 요청의 장부인가."""
    return bool((d or {}).get("volume"))


def followup_enabled() -> bool:
    return os.environ.get(FOLLOWUP_SWITCH, "") == "on"


def followup_spec_for(rid: str, fu: Dict[str, Any], file: str = DNS_FILE) -> Dict[str, Any]:
    """장부의 change.followup으로 요청 파일 내용을 다시 만든다(브랜치 다시 만들기용)."""
    return {"version": 1, "request_id": rid, "after": FOLLOW_AFTER[file], "playbook": fu["playbook"], "args": fu["args"],
            "until_hours": fu["until_hours"]}
MARK_DNS_RESULT = re.compile(r"<!-- dns-apply-result:(\d+):(applied_unverified|applied|rejected|expired|refused|failed|noop):([0-9a-f]{0,12}) -->")


def _ok(**kw: Any) -> str:
    return tools._ok(**kw)


def _err(code: str, message: str, **kw: Any) -> str:
    return tools._err(code, message, **kw)


def _f(rule: str, field: str, reason: str, allowed: Any = None) -> Dict[str, Any]:
    return {"rule": rule, "field": field, "reason": reason, "allowed": allowed}


# ---------- 카탈로그 ----------
def load_catalog() -> Dict[str, Any]:
    text, _ = ghapp.get_file("ops/catalog.yaml", BASE)
    if text is None:
        raise RuntimeError("플랫폼 main에서 ops/catalog.yaml을 읽지 못함")
    cat = oc.parse_yaml(text)
    if cat.get("version") != 1:
        raise RuntimeError(f"카탈로그 version {cat.get('version')}은 이 툴이 모름")
    return cat


def path_findings(cat: Dict[str, Any], file: str, dns: bool = False, loki: bool = False) -> List[Dict[str, Any]]:
    """열기 전에 경로를 판정한다(ops-scope S3·S4와 같은 규칙, base main). dns=True는 DNS 툴·되돌리기에서만, loki=True는 자동 사슬에서만."""
    scope = cat.get("scope") or {}
    if not isinstance(file, str) or not file or file.startswith("/") or ".." in file.split("/"):
        return [_f("P2", "file", "경로 형식이 아님", sorted(cat["surfaces"]))]
    if oc.any_match(file, scope.get("forbidden") or []):
        return [_f("S4", file, "AI가 바꿀 수 없는 경로", sorted(cat["surfaces"]))]
    if file not in cat["surfaces"]:
        return [_f("V1", file, "카탈로그에 없는 값 파일", sorted(cat["surfaces"]))]
    if not oc.any_match(file, (scope.get("allowed") or {}).get(BASE) or []):
        return [_f("S3", file, f"base {BASE}에서 허용되지 않은 경로", sorted(cat["surfaces"]))]
    is_dns = any((k or {}).get("type") == "object" for k in (cat["surfaces"][file].get("keys") or {}).values())
    if is_dns and not dns:
        # DNS 레코드 묶음은 apply 관문(apply.yml·dns-apply 화면 승인)과 이어진 DNS 툴로만 연다(4단계-4).
        return [_f("P2", file, "DNS 레코드는 ops_github_open_dns_pr로 바꾼다", None)]
    if file == LOKI_FILE and not loki:
        # 대화로 열면 확인 요청서가 없어, 병합된 뒤 정말 커졌는지 아무도 보지 않는다(6단계-3h)
        return [_f("P2", file, "Loki 볼륨 증설 PR은 OpsVolumeUsageHigh 알람의 자동 사슬만 연다(사람 요청으로는 열지 않음)", None)]
    return []


def _read_before(path: str, hours: int) -> Optional[str]:
    """hours시간 전 main의 파일 내용. 그때 없었으면 None, 읽지 못하면 예외(못 읽은 것을 "없었음"으로 보지 않는다)."""
    head = ghapp.branch_sha(BASE)
    if not head:
        raise RuntimeError("main을 읽지 못함")
    tip = ghapp.tip_before(BASE, hours, head)
    st, _ = ghapp.api("GET", f"/repos/{{repo}}/contents/{path}?ref={tip}")
    if st == 404:
        return None
    text = ghapp.get_file(path, tip)[0] if st == 200 else None
    if text is None:
        raise RuntimeError(f"옛 값 파일을 읽지 못함(HTTP {st})")
    return text


def value_findings(cat: Dict[str, Any], file: str, current: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, Any]]:
    """ops-check와 같은 값 규칙(V3·V4·V7). 한 번에 늘리는 양과 간격은 카탈로그에 그 칸이 있는 키만 본다."""
    return (oc.validate(oc.schema_for(cat, file), new) + oc.grow_only(cat, file, current, new)
            + oc.max_step(cat, file, current, new) + oc.interval(cat, file, current, new, _read_before))


def _parse(cat: Dict[str, Any], file: str, text: str) -> Dict[str, Any]:
    if cat["surfaces"][file].get("format") == "json":
        return json.loads(text)
    return oc.parse_yaml(text)


def _render(cat: Dict[str, Any], file: str, data: Dict[str, Any]) -> str:
    if cat["surfaces"][file].get("format") != "json":
        raise RuntimeError("지금은 JSON 값 파일만 쓴다")
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def summary_rows(cat: Dict[str, Any], file: str, before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    """값 없는 변경 요약(R2). 지금 카탈로그 키는 비밀·IP가 아니라 값을 그대로 보인다. 키가 없어진 경우도 적는다."""
    keys = cat["surfaces"][file]["keys"]
    rows = []
    for k in sorted(set(before) | set(after)):
        if before.get(k) == after.get(k):
            continue
        spec = keys.get(k) or {}
        b, a = before.get(k), after.get(k)
        grow = isinstance(b, (int, float)) and isinstance(a, (int, float)) and not isinstance(a, bool) and a > b
        rows.append({"key": k, "description": spec.get("description", ""), "before": b, "after": a,
                     "action": "늘리기" if grow else "변경",
                     "reversible": spec.get("reversible", True) is not False})
    return rows


APPLY_TEXT = {"terminal": "병합 뒤 사용자 터미널에서 terraform apply",
              # 알람 기준값(2단계-8-4 P4): 차트 파일이라 main 병합만으로는 dev 추적 minikube에 안 들어간다
              "argocd": "병합하면 Argo CD가 PVC 요청 크기를 바꾼다(사람이 할 일 없음). 정말 커졌는지는 ops-exec disk-grow가 읽기만 해서 확인",
              "sync": "병합 뒤 에이전트가 main→dev 맞추기 PR을 연다 → 사람이 병합하면 minikube Argo CD가 반영(EKS는 6단계)"}


def _surface_meta(cat: Dict[str, Any], file: str) -> Dict[str, str]:
    s = cat["surfaces"][file]
    return {"approval": "소유자 승인 필요(CODEOWNERS)" if s.get("approval") == "owner" else "승인 불필요(검사 통과 시 자동 병합 대상)",
            "apply": APPLY_TEXT.get(str(s.get("apply") or ""), str(s.get("apply") or "-"))}


def pr_body(rid: str, file: str, rows: List[Dict[str, Any]], meta: Dict[str, str], revert_of: Optional[int] = None) -> str:
    lines = [f"## 변경 요청 `{rid}`", "",
             "요청 번호는 Slack 채널·스레드로 계산한 값이다. 요청 원문·사유는 PR에 넣지 않는다.", ""]
    if revert_of:
        lines += [f"되돌리기 대상: #{revert_of}(병합된 AI 값 PR)의 이전 값으로 돌린다.", ""]
    lines += ["처음 낸 값이다. 고쳐 다시 내면 댓글에 새 값을 적는다(제목·본문은 고치지 않는다).", "",
              "| 파일 | 키 | 지금 | 바꿀 값 | 동작 | 되돌리기 |", "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| `{file}` | `{r['key']}` ({r['description']}) | `{json.dumps(r['before'])}` | `{json.dumps(r['after'])}` | "
                     f"{r['action']} | {'가능' if r['reversible'] else '불가(줄일 수 없음)'} |")
    lines += ["", f"- 승인: {meta['approval']}", f"- 적용: {meta['apply']}",
              "- 검사: ops-scope · ops-check(값·terraform plan·비용) · C03 — 이 PR의 Checks",
              "- 거절되면 고쳐 다시 내지 않는다(늘릴 값은 코드가 정함). 에이전트가 PR을 닫고 사람을 부른다" if file == LOKI_FILE else
              f"- 거절되면 에이전트가 이유(annotation)를 읽고 {MAX_REVISIONS}회까지 고쳐 다시 낸다", "",
              "🤖 ops-agent(hermes-pr App)가 열었다. 병합은 사람이 한다."]
    return "\n".join(lines) + "\n"


def _title(rid: str, file: str, rows: List[Dict[str, Any]], revert_of: Optional[int]) -> str:
    """값은 넣지 않는다. 고쳐 다시 내면 값이 바뀌는데, 제목을 고치면 검사가 다시 돈다."""
    keys = ", ".join(r["key"] for r in rows)
    return ((f"[ops] 되돌리기 #{revert_of}: " if revert_of else "[ops] ") + f"{file.split('/')[0]} {keys} 변경 · {rid}")[:200]


def revision_comment(rid: str, file: str, rows: List[Dict[str, Any]], n: int) -> str:
    lines = [f"### 고쳐 다시 내기 {n}/{MAX_REVISIONS} · `{rid}`", "", "검사 거절 이유를 반영해 값을 다시 냈다. 지금 PR 값은 아래가 기준이다(본문 표는 처음 낸 값).", "",
             "| 파일 | 키 | main | 다시 낸 값 | 동작 |", "|---|---|---|---|---|"]
    lines += [f"| `{file}` | `{r['key']}` | `{json.dumps(r['before'])}` | `{json.dumps(r['after'])}` | {r['action']} |" for r in rows]
    return "\n".join(lines) + "\n"


# ---------- 요청 ----------
def _request(args: Dict[str, Any], kind: str) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    rid, ctx, err = tools._rid(args)
    if err:
        return None, None, err
    data, err = tools._open(rid, ctx, kind)
    if err:
        return rid, None, err
    if tools._closed(data):
        return rid, None, _err("settled", "이미 끝난 요청. 채널에 새 메시지로 다시 요청해야 함")
    if data.get("kind") not in (KIND_VALUE, KIND_REVERT, KIND_PROMOTE):
        return rid, None, _err("other_request", f"이 스레드는 다른 종류의 요청({data.get('kind')})을 진행 중")
    if (data.get("change") or {}).get("pr"):
        return rid, None, _err("already_open", "이 요청의 PR이 이미 있음. 상태는 ops_github_pr_status, 고치기는 ops_github_revise_pr",
                               pr=data["change"]["pr"])
    return rid, data, None


def _mine(args: Dict[str, Any]) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    rid, ctx, err = tools._rid(args)
    if err:
        return None, None, err
    data = ledger.load(rid)
    ch = (data or {}).get("change") or {}
    try:
        pr = int(args.get("pr", -1))
    except (TypeError, ValueError):
        pr = -1
    if not ch.get("pr") or pr not in (ch["pr"], ch.get("value_pr")):   # 알람 값 PR 번호로 물어도 지금 단계(맞추기 PR)를 읽는다
        return rid, None, _err("not_this_request", "이 스레드 요청의 PR이 아님", pr=ch.get("pr"))
    return rid, data, None


def followup_digest(spec: Dict[str, Any]) -> str:
    """후속 작업 확인 코드. 키 순서·공백과 상관없이 같은 내용이면 같은 값(ops-exec와 같은 계산)."""
    canon = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:12]


def followup_spec(rid: str, then: Any, requester: Optional[str]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """then(모델이 낸 값)을 후속 작업 명세로. 카탈로그(exectools.PLAYBOOKS)의 followup 허용 playbook과 정해진 인자만 받는다.
    모델이 playbook·인자를 지어내면(목록 밖, 정해진 값과 다름, 모르는 키) 열기 전에 거절한다(연쇄 요구 6)."""
    from . import exectools  # 순환 import를 피한다
    ok = sorted(k for k, v in exectools.PLAYBOOKS.items() if v.get("followup"))
    if not followup_enabled():
        return None, [_f("F1", "then", "후속 작업(DNS 반영 뒤 서버 작업)은 아직 켜지지 않음(플랫폼 반영 전). DNS만 원하면 then 없이 "
                                       "다시 요청받는다", None)]
    if not isinstance(then, dict) or set(then) - {"playbook", "args"} or not isinstance(then.get("playbook"), str):
        return None, [_f("F1", "then", "후속 작업은 {playbook, args}만 받는다", ok)]
    name = then["playbook"]
    entry = exectools.PLAYBOOKS.get(name)
    if not entry or not entry.get("followup"):
        return None, [_f("F1", "then.playbook", "후속 작업으로 쓸 수 없는 playbook", ok)]
    if not clusters.runs_here(entry, clusters.current()):  # 병합 뒤 lab에서 도는 작업을 prod 채널에서 걸지 않게(6단계-3f)
        return None, [_f("F1", "then.playbook", "이 채널의 클러스터에는 이 작업의 실행 경로가 없음. lab 채널에서 요청할 것", None)]
    given = then.get("args") if then.get("args") is not None else {}
    if not isinstance(given, dict):
        return None, [_f("F1", "then.args", "인자는 객체여야 함", entry["args"])]
    if entry["args"] is not None and given != entry["args"] and given != {}:
        return None, [_f("F1", "then.args", "이 playbook의 인자는 정해져 있음(지어낸 값은 받지 않음)", entry["args"])]
    args, bad = exectools.build_args(name, given)
    if bad:
        return None, [_f("F1", "then.args", "허용 값 밖의 인자", None)]
    roles = set((people.find(requester or "") or {}).get("roles") or [])
    if not set(entry["roles"]) & roles:
        return None, [_f("F2", "then.playbook", f"요청자에게 이 후속 작업 권한이 없음({'·'.join(entry['roles'])} 역할만)", None)]
    return {"version": 1, "request_id": rid, "after": "dns-apply", "playbook": name, "args": args,
            "until_hours": FOLLOWUP_HOURS}, []


def followup_body(spec: Dict[str, Any], dg: str) -> List[str]:
    return ["", "### 후속 작업(C1·C2)", "",
            "병합 push가 DNS apply와 후속 작업 대기(followup.yml)를 같은 커밋으로 시작한다. DNS apply가 화면 승인 뒤 실제로 반영되면"
            "(applied) ops-exec가 다시 검사하고 이어서 실행한다. apply가 거절·만료·실패하거나, 바뀐 레코드가 없거나(noop), 반영을 확인하지 못하면 0회.", "",
            "| playbook | 인자 | 기한 | 확인 코드 |", "|---|---|---|---|",
            f"| `{spec['playbook']}` | `{json.dumps(spec['args'], ensure_ascii=False)}` | 병합 뒤 {spec['until_hours']}시간 | `{dg}` |", "",
            f"요청 파일 `{FOLLOWUP_DIR}/{spec['request_id']}.json`. DNS 승인 카드의 후속 작업 확인 코드가 이 값과 같은지 보고 승인한다."]


def loki_body(spec: Dict[str, Any], dg: str) -> List[str]:
    return ["", "### ⚠️ 되돌릴 수 없음", "",
            "커진 볼륨은 줄일 수 없다. 되돌리기 PR은 열지 않는다. 병합 커밋을 손으로 되돌리면 Argo CD가 줄이려다 실패하므로 값을 다시 올려야 한다.", "",
            "### 병합", "",
            f"- 병합 방법: {PROMOTE_MERGE_HOW}",
            "- 기한: 연 뒤 24시간. 그 전에 병합되지 않으면 에이전트가 요청과 이 PR을 닫는다(늦게 병합하면 커졌는지 확인하지 못함)",
            "- 병합하지 않으려면 이 PR을 닫는다", "",
            "### 병합 뒤 확인", "",
            "병합 push가 ops-exec를 부르고, 읽기 전용 실행이 최대 15분 동안 PVC·PV·파일시스템이 이 값만큼 커졌는지 본다. "
            "커지지 않았거나 읽지 못하면 비상 호출한다.", "",
            "| playbook | 인자 | 기한 | 확인 코드 |", "|---|---|---|---|",
            f"| `{spec['playbook']}` | `{json.dumps(spec['args'], ensure_ascii=False)}` | 병합 뒤 {spec['until_hours']}시간 | `{dg}` |"]


def _open_pr(rid: str, kind: str, cat: Dict[str, Any], file: str, current: Dict[str, Any], new: Dict[str, Any],
             goal: str, revert_of: Optional[int] = None, followup: Optional[Dict[str, Any]] = None,
             open_before: Optional[float] = None) -> str:
    """브랜치 → 값 파일(과 후속 요청서) → PR → 장부. 중간에 예외가 나면 브랜치를 지운다: 장부에 없는 PR이 열린 채 남지 않게
    (응답만 잃고 PR은 열렸을 수 있는데, 브랜치를 지우면 GitHub가 그 PR을 닫는다). open_before가 지났으면 PR을 만들지 않는다."""
    main_sha = ghapp.branch_sha(BASE)
    branch = f"ops/{rid}-{int(time.time())}"
    st, _ = ghapp.api("POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main_sha})
    if st != 201:
        return _err("github", f"브랜치를 만들지 못함(HTTP {st})")
    try:
        return _open_on_branch(rid, kind, cat, file, current, new, goal, branch, revert_of, followup, open_before)
    except Exception:
        try:
            ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        except Exception:
            pass  # 원래 오류를 알린다
        raise


def _open_on_branch(rid: str, kind: str, cat: Dict[str, Any], file: str, current: Dict[str, Any], new: Dict[str, Any],
                    goal: str, branch: str, revert_of: Optional[int], followup: Optional[Dict[str, Any]],
                    open_before: Optional[float]) -> str:
    rows = summary_rows(cat, file, current, new)
    meta = _surface_meta(cat, file)
    loki = file == LOKI_FILE
    _, blob = ghapp.get_file(file, branch)
    st, _ = ghapp.put_file(file, branch, _render(cat, file, new), f"ops: {rid} {file} 값 변경", blob)
    if st not in (200, 201):
        ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        return _err("github", f"값 파일을 쓰지 못함(HTTP {st})")
    body = pr_body(rid, file, rows, meta, revert_of)
    dg = followup_digest(followup) if followup else None
    if followup:
        path = f"{FOLLOWUP_DIR}/{rid}.json"
        st, _ = ghapp.put_file(path, branch, json.dumps(followup, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                               f"ops: {rid} 후속 작업 {followup['playbook']}", None)
        if st not in (200, 201):
            ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
            return _err("github", f"후속 요청 파일을 쓰지 못함(HTTP {st})")
        body = body.rstrip("\n").rsplit("\n", 1)
        body = body[0] + "\n" + "\n".join((loki_body if loki else followup_body)(followup, dg)) + "\n\n" + body[1] + "\n"
    if open_before is not None and ledger.now().timestamp() > open_before:
        ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        return _err("too_late", "PR을 열 수 있는 시간이 지남")
    st, pr = ghapp.api("POST", "/repos/{repo}/pulls", {"title": _title(rid, file, rows, revert_of), "head": branch, "base": BASE,
                                                        "body": body})
    if st != 201:
        ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        return _err("github", f"PR을 열지 못함(HTTP {st})")

    def fn(d):
        d["kind"] = kind
        d["state"] = "running"
        d["change"] = {"pr": pr["number"], "url": pr["html_url"], "branch": branch, "file": file, "revisions": 0,
                       "before": current, "after": new, "revert_of": revert_of, "opened_kst": ledger.kst(), "opened_at": ledger.iso(),
                       "apply": cat["surfaces"][file].get("apply"),
                       "auto_merge": cat["surfaces"][file].get("approval") != "owner"}
        if followup:
            d["change"]["followup"] = {"file": f"{FOLLOWUP_DIR}/{rid}.json", "playbook": followup["playbook"],
                                       "args": followup["args"], "digest": dg, "until_hours": followup["until_hours"]}
            # ops-run이 읽는 실행 요청. origin=followup이면 ops-run은 ops-exec 자신이 부른 것만 받고, 병합 커밋의 요청 파일 확인 코드와
            # DNS 반영 기록을 다시 확인한다(Hermes가 직접 부르면 거절)
            d["exec_request"] = {"playbook": followup["playbook"], "args": followup["args"], "origin": "followup",
                                 "followup_digest": dg, "pr": pr["number"]}
            if loki:  # prod 후속은 읽기 확인 하나뿐이다. ops-exec가 채널과 이 값을 대조한다(없으면 lab으로 보고 거절)
                d["exec_request"]["cluster"] = clusters.EKS.id
        waits.start(d, "checks", CHECKS_WAIT_MIN)
        tools._step(d, "ops_auto_chain" if loki else "ops_github_open_revert_pr" if revert_of else "ops_github_open_value_pr", goal, f"PR #{pr['number']} 열림")
    ledger.update(rid, fn)
    extra = {"followup": {"playbook": followup["playbook"], "digest": dg}} if followup else {}
    return _ok(request_id=rid, pr=pr["number"], url=pr["html_url"], status="checks_pending", summary=rows,
               approval=meta["approval"], apply=meta["apply"], **extra,
               next="ops_github_pr_status로 검사 결과를 확인(검사는 보통 1~3분). 기다릴 때는 ops_wait")


THEN_REJECTED = ("후속 작업(then)을 받지 않아 PR을 열지 않았다. 다시 부르지 않는다: then을 다른 playbook으로 바꾸거나 빼서 "
                 "다시 부르지 말고, 이유를 요청자에게 그대로 알린다(요청자가 말하지 않은 후속 작업을 붙이지 않는다)")


def _rejected(rid: Optional[str], findings: List[Dict[str, Any]], goal: str, tool: str, note: Optional[str] = None) -> str:
    if rid and ledger.load(rid):
        ledger.update(rid, lambda d: tools._step(d, tool, goal, f"열기 전 거절 {len(findings)}건"))
    return _err("rejected", note or "PR을 열기 전에 거절. 이유를 요청자에게 그대로 알리고, 고칠 수 있으면 고친 값으로 다시 부른다",
                findings=findings, pr_opened=False)


def _revert_rejected(rid: Optional[str], findings: List[Dict[str, Any]], goal: str) -> str:
    """되돌리기 거절은 고쳐 다시 낼 값이 없는 최종 결과다. 15분 뒤 '시간 초과'가 아니라 바로 거절로 닫는다(2단계-8 R4 시연)."""
    out = _rejected(rid, findings, goal, "ops_github_open_revert_pr")
    if rid and ledger.load(rid):
        why = "; ".join(f"{f.get('field')}: {f.get('reason')}" for f in findings)[:200]
        ledger.update(rid, lambda d: ledger.settle(d, "rejected", f"🚫 거절: 되돌리기 — {why}. 변경 0건"))
    return out


PROMOTE_HUMAN_PR = ("이 파일은 AI 승격으로 main에 올릴 수 없습니다. 관리자가 dev 커밋을 head로 main에 사람 PR을 열어 "
                    "코드 소유자 승인 뒤 병합하세요(예: workflow 파일, dev·main 허용 경로 밖 파일)")


def _promote_rejected(rid: Optional[str], findings: List[Dict[str, Any]], goal: str) -> str:
    """승격 경로 거절은 요청자가 고쳐 다시 낼 값이 없는 최종 결과다. 할 일을 고정 문구로 정하고 바로 닫는다.
    12-10 4단계-1: 모델이 "두 파일을 승격 대상에서 제외"라는 할 수 없는 일을 안내했다."""
    out = json.loads(_rejected(rid, findings, goal, "ops_github_open_promotion_pr"))
    out["hint"] = "최종 거절. 다시 부르지 말고 거절 사유와 next_step을 그대로 알린다"
    out["next_step"] = PROMOTE_HUMAN_PR
    if rid and ledger.load(rid):
        why = "; ".join(f"{f.get('rule')} {f.get('field')}" for f in findings)[:200]
        ledger.update(rid, lambda d: ledger.settle(
            d, "rejected", f"🚫 거절: dev → main 승격 — 허용되지 않은 경로({why}). 변경 0건. 할 일: {PROMOTE_HUMAN_PR}"))
    return json.dumps(out, ensure_ascii=False)


# ---------- 1. ops_github_open_value_pr ----------
def open_value_pr(args: Dict[str, Any], **_kw: Any) -> str:
    goal, file, changes = args.get("goal", ""), args.get("file"), args.get("changes")
    rid, data, err = _request(args, KIND_VALUE)
    if err:
        return err
    try:
        cat = load_catalog()
        found = path_findings(cat, file)
        if found:
            return _rejected(rid, found, goal, "ops_github_open_value_pr")
        if not isinstance(changes, dict) or not changes:
            return _rejected(rid, [_f("P2", "changes", "바꿀 키와 값이 없음", sorted(cat["surfaces"][file]["keys"]))], goal,
                             "ops_github_open_value_pr")
        text, _ = ghapp.get_file(file, BASE)
        if text is None:
            return _rejected(rid, [_f("V1", file, "main에 값 파일이 없음", None)], goal, "ops_github_open_value_pr")
        current = _parse(cat, file, text)
        new = dict(current)
        new.update(changes)
        found = value_findings(cat, file, current, new)
        if found:
            return _rejected(rid, found, goal, "ops_github_open_value_pr")
        if new == current:
            return _err("no_change", "지금 값과 같아 바꿀 것이 없음", current={k: current.get(k) for k in changes})
        return _open_pr(rid, KIND_VALUE, cat, file, current, new, goal)
    except Exception as e:  # GitHub·카탈로그 오류. 메시지에 토큰은 없다
        return _err("unavailable", f"GitHub 작업 실패({type(e).__name__}: {str(e)[:120]})")


# ---------- 1-2. ops_github_open_dns_pr (4단계-4) ----------
def dns_names(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    b, a = before.get(DNS_KEY) or {}, after.get(DNS_KEY) or {}
    return sorted(n for n in set(b) | set(a) if b.get(n) != a.get(n))


# ---------- 1-3. Loki 볼륨 증설 PR (I7·C3, 6단계-3h). 툴이 아니다: autochain이 알람을 확인한 뒤에만 부른다 ----------
def _loki_pr_open() -> Optional[int]:
    """main으로 열린 PR 가운데 loki.json을 바꾸는 것의 번호(사람이 연 것도 센다). 다 읽지 못하면 예외.
    포크에서 온 PR은 세지 않는다: 공개 저장소라 누구나 열 수 있어, 세면 남이 증설을 막고 그 PR의 승인을 권하게 된다."""
    st, prs = ghapp.api("GET", f"/repos/{{repo}}/pulls?state=open&base={BASE}&per_page=100")
    if st != 200 or not isinstance(prs, list) or len(prs) >= 100:
        raise RuntimeError(f"열린 PR 목록을 다 읽지 못함(HTTP {st})")
    for pr in prs:
        head, base = ((pr.get(k) or {}).get("repo") or {} for k in ("head", "base"))
        if not base.get("full_name") or head.get("full_name") != base["full_name"]:
            continue
        for page in range(1, 31):  # GitHub는 PR 파일을 3,000개까지 준다
            st, files = ghapp.api("GET", f"/repos/{{repo}}/pulls/{pr['number']}/files?per_page=100&page={page}")
            if st != 200 or not isinstance(files, list):
                raise RuntimeError(f"PR #{pr['number']}의 파일을 읽지 못함(HTTP {st})")
            if any(LOKI_FILE in (f.get("filename"), f.get("previous_filename")) for f in files):
                return int(pr["number"])
            if len(files) < 100:
                break
    return None


def loki_plan() -> Dict[str, Any]:
    """지금 증설 PR을 열어도 되나. {"stop": 이유, "why": 설명} 또는 {"stop": None, cat, current, new}.
    stop: pr_open(이미 열림)·cap(상한)·recent(24시간 안에 이미 늘림)·failed(확인하지 못함). 모르는 것은 늘 failed다."""
    try:
        cat = load_catalog()
        found = path_findings(cat, LOKI_FILE, loki=True)
        if found:
            return {"stop": "failed", "why": found[0]["reason"]}
        other = _loki_pr_open()
        if other:
            return {"stop": "pr_open", "pr": other, "why": f"증설 PR #{other}이(가) 이미 열려 승인·병합을 기다림"}
        text, _ = ghapp.get_file(LOKI_FILE, BASE)
        current = _parse(cat, LOKI_FILE, text) if text is not None else None
        now = current.get(LOKI_KEY) if isinstance(current, dict) else None
        if not isinstance(now, int) or isinstance(now, bool):
            return {"stop": "failed", "why": "main의 Loki 볼륨 값을 읽지 못함"}
        new = dict(current, **{LOKI_KEY: now + LOKI_STEP})
        cap = cat["surfaces"][LOKI_FILE]["keys"][LOKI_KEY]["maximum"]
        if new[LOKI_KEY] > cap:
            return {"stop": "cap", "why": f"Loki 볼륨이 {now}GiB라 {LOKI_STEP}GiB를 더하면 상한 {cap}GiB를 넘음"}
        found = value_findings(cat, LOKI_FILE, current, new)
        if any(f["rule"] == "V7" and f["allowed"] for f in found):  # allowed가 없는 V7은 "확인하지 못함"이다
            return {"stop": "recent", "why": f"24시간 안에 이미 늘렸는데(지금 {now}GiB) 다시 참"}
        if found:
            return {"stop": "failed", "why": f"{found[0]['rule']} {found[0]['reason']}"[:160]}
        return {"stop": None, "cat": cat, "current": current, "new": new}
    except Exception as e:  # 메시지에 토큰은 없다
        return {"stop": "failed", "why": f"GitHub를 읽지 못함({type(e).__name__}: {str(e)[:100]})"}


def open_loki_pr(rid: str, ctx: Dict[str, str], volume: Dict[str, Any], goal: str, open_before: float) -> Dict[str, Any]:
    """증설 PR을 연다. ctx의 actor는 알람 봇(스레드 첫 글의 작성자)이어야 한다: ops-exec가 Slack 첫 글과 다시 대조한다.
    volume: 장부에 둘 알람 정보(alertname, index). 돌려주는 값: {"stop": 이유, "why"} 또는 {"stop": None, "result": 열린 PR}."""
    with ledger._locked("loki-slot"):  # 알람 둘이 겹쳐 와도 PR은 하나
        plan = loki_plan()
        if plan["stop"]:
            return plan
        data, err = tools._open(rid, ctx, KIND_VALUE)
        if err:
            return {"stop": "failed", "why": str(json.loads(err).get("message"))}
        if tools._closed(data) or data.get("requester") != ctx.get("actor") or (data.get("change") or {}).get("pr"):
            return {"stop": "failed", "why": "이 스레드에 다른 요청이 이미 있음"}
        ledger.update(rid, lambda d: d.__setitem__("volume", dict(volume)))
        spec = {"version": 1, "request_id": rid, "after": FOLLOW_AFTER[LOKI_FILE], "playbook": LOKI_PLAYBOOK, "args": dict(LOKI_ARGS),
                "until_hours": FOLLOWUP_HOURS}
        try:
            out = json.loads(_open_pr(rid, KIND_VALUE, plan["cat"], LOKI_FILE, plan["current"], plan["new"], goal,
                                      followup=spec, open_before=open_before))
        except Exception as e:
            out = {"ok": False, "message": f"GitHub 작업 실패({type(e).__name__})"}
        if out.get("ok"):
            return {"stop": None, "result": out}
        why = str(out.get("message"))

        def fail(d):
            tools._step(d, "ops_auto_chain", goal, "증설 PR을 열지 못함")
            ledger.settle(d, "failed", f"❌ 실패: Loki 볼륨 증설 PR을 열지 못함 — {why}. 변경 0건")
        ledger.update(rid, fail)
        return {"stop": "failed", "why": why}


def _loki_grown(ch: Dict[str, Any]) -> str:
    return f"{(ch.get('before') or {}).get(LOKI_KEY)} → {(ch.get('after') or {}).get(LOKI_KEY)}GiB"


def _loki_merged(rid: str, ch: Dict[str, Any], goal: str) -> str:
    """증설 PR이 병합됐다. 확인 결과를 60분 기다린다고 적고, 이미 나온 결과가 있으면 바로 읽어 마감한다
    ("병합됨"과 "실행 끝남" 이어보기는 어느 쪽이 먼저 올지 모른다)."""
    from . import exectools  # 순환 import를 피한다

    def fn(d):
        if d.get("settled") and not d.get("exec") and not d["volume"].get("unchecked"):  # 끝난 요청의 PR을 다시 열어 병합함
            d["volume"]["unchecked"] = True
            loki_todo(d, _loki_unchecked(ch["pr"]), close=False)
        if d.get("state") == "settled" or d.get("exec"):
            return
        d["change"]["last"] = {"overall": "passed", "kst": ledger.kst(), "merged": True}
        d["exec"] = {"run": None, "playbook": LOKI_PLAYBOOK, "version": None, "requested_kst": ledger.kst(), "result": None,
                     "followup": True, "lead": f"✅ Loki 볼륨 증설 PR #{ch['pr']} 병합({_loki_grown(ch)})"}
        waits.start(d, "followup", FOLLOWUP_WAIT_MIN)
        tools._step(d, "ops_github_pr_status", goal, f"PR #{ch['pr']} 병합, {LOKI_PLAYBOOK} 확인 대기")
    ledger.update(rid, fn)
    now = ledger.load(rid) or {}
    done = loki_cleanup(rid) if now.get("settled") and not now.get("exec") else {}
    if done:
        return _ok(request_id=rid, status="unchecked", merged=True, final=True, **done,
                   note="요청이 끝난 뒤 병합됐다. 볼륨은 커질 수 있지만 확인하지 않는다. 그 사실과 비상 호출 결과를 한 줄씩 쓰고 🏁 로그 끝")
    return exectools.status(rid, goal)


def loki_page(d: Dict[str, Any], reason: str, summary: str) -> Dict[str, Any]:
    """증설 요청의 비상 호출(코드가 부름). 알람 이름·스레드·클러스터는 장부에서 읽는다. 이 스레드에서 먼저 나간 호출에 묻히지 않게 따로 묶는다."""
    from . import oncalltools
    try:
        out = json.loads(oncalltools.send("trigger", (d.get("volume") or {}).get("alertname", ""), d.get("thread_ts", ""), reason,
                                          re.sub(r"\s+", " ", summary)[:200], clusters.for_channel(d.get("chat_id"), clusters.EKS),
                                          tag=f"loki-pr{(d.get('change') or {}).get('pr')}-{reason}"))
    except Exception as e:
        out = {"ok": False, "error": type(e).__name__}
    return {"paged": bool(out.get("ok")), "page_reason": reason,
            "page_note": "이미 호출함" if out.get("ok") and out.get("sent") is False else (out.get("message") or out.get("error") or "")}


def loki_todo(d: Dict[str, Any], page: Optional[Tuple[str, str]], release: bool = False, close: bool = True) -> None:
    """요청을 닫는 그 저장에서 남은 일(호출·PR 닫기)도 장부에 적는다. 따로 하면 그 사이 꺼졌을 때 아무도 부르지 않는다.
    loki_cleanup이 하고, 끝날 때까지 5분마다 다시 한다(statesync.kick_sweep)."""
    v = d["volume"]
    old = v.get("cleanup") or {}
    v.pop("done", None)
    v["cleanup"] = {"page": list(page) if page else None, "release": bool(release or old.get("release")), "close": bool(close or old.get("close"))}


def loki_left(d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """닫힌 증설 요청에 남은 일. 아무것도 적지 않고 닫힌 요청(예상하지 못한 길)도 잡는다: PR이 열린 채 남으면 병합돼도 확인하지 않는다."""
    v, ex = d.get("volume") or {}, d.get("exec") or {}
    if not v or v.get("cleanup"):
        return v.get("cleanup")
    if not d.get("settled") or v.get("done") or ex.get("result") == "success" or not (d.get("change") or {}).get("pr"):
        return None
    return {"page": ["verify_failed" if ex else "action_failed", f"Loki 볼륨 증설 요청이 끝나지 못하고 닫힘: {d['settled'].get('summary')}"],
            "release": True, "close": not ex}


def loki_expired(d: Dict[str, Any], outcome: str, asked: Optional[str]) -> None:
    """ops-exec가 이 요청을 닫았다(대부분 마감). 병합을 기다리다 끝났으면 호출하지 않는다: 알람이 풀리지 않은 채 20분이 지났을 때
    Alertmanager가 이미 불렀다. PR이 병합돼 있으면 loki_cleanup이 이유를 바꿔 부른다."""
    if outcome == "success":
        d["volume"]["done"] = True
    else:
        loki_todo(d, None if asked == "merge" else ("action_failed", "Loki 볼륨 증설 요청이 끝나지 못하고 닫힘 — 볼륨은 그대로일 수 있음"), True)


def _loki_unchecked(pr_no: int) -> Tuple[str, str]:
    return "verify_failed", f"Loki 볼륨 증설 PR #{pr_no}은 병합됐는데 정말 커졌는지 확인한 결과가 없음"


def _loki_close(pr_no: int) -> str:
    """끝난 요청의 PR을 닫고, 다시 열어 병합하지 말라고 적는다. merged | closed(이미 닫혀 있음 포함) | ""(읽거나 닫지 못함)."""
    try:
        st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{pr_no}")
        if st == 200 and pr.get("state") == "open":
            st, pr = ghapp.api("PATCH", f"/repos/{{repo}}/pulls/{pr_no}", {"state": "closed"})
        if st != 200:
            return ""
        if pr.get("merged"):
            return "merged"
        ghapp.api("POST", f"/repos/{{repo}}/issues/{pr_no}/comments", {"body": "이 PR의 요청은 끝났다. 다시 열어 병합하지 않는다: "
                  "볼륨은 커지지만 정말 커졌는지 확인하지 않는다. 알람이 다시 오면 에이전트가 새 PR을 연다."})
        return "closed"
    except Exception:
        return ""


def loki_cleanup(rid: str) -> Dict[str, Any]:
    """닫힌 증설 요청에 남은 일을 한다. 여러 번 불러도 된다. PR 닫기와 호출은 서로를 막지 않고, 못 한 것만 장부에 남긴다."""
    d = ledger.load(rid) or {}
    todo, pr_no = loki_left(d), (d.get("change") or {}).get("pr")
    if not todo:
        return {}
    page, close, merged, out = todo.get("page"), bool(todo.get("close") and pr_no), False, {}
    if close:
        got = _loki_close(pr_no)
        close, merged = not got, got == "merged"
        if merged:
            page = _loki_unchecked(pr_no)
        if close:
            out.update(cleanup="pending", cleanup_note=f"PR #{pr_no}을 아직 닫지 못함. 5분마다 다시 한다")
    if page:
        out.update(loki_page(d, *page))
        page = None if out["paged"] else page
    left = {"page": list(page) if page else None, "release": bool(todo.get("release")), "close": close}

    def fn(x):
        if loki_left(x) != todo:   # 그 사이 새로 적힌 일(예: 늦게 온 결과)을 지우지 않는다
            return
        v = x["volume"]
        if merged:
            v["unchecked"] = True
        if page or close:
            v["cleanup"] = left
        else:
            v.pop("cleanup", None)
            v["done"] = True
    ledger.update(rid, fn)
    if todo.get("release") and not close and (d.get("volume") or {}).get("index"):  # 알람이 그대로면 다음 알람 글에서 새로 열 수 있게
        from . import autochain
        autochain._index_release(d["volume"]["index"], rid)
    return out


DNS_APPLY_WORKFLOW = "apply.yml"
DNS_RESERVE_MIN = 10  # 검사를 통과한 요청이 PR을 열기까지 자리를 잡아 두는 시간(PR이 열리면 change.file이 이어받는다)


def _dns_reserve(rid: str) -> List[Dict[str, Any]]:
    """한 번에 하나 검사와 자리 잡기를 잠금 하나로 묶는다(12-11 겹침 시험: 9초 차이 두 요청이 모두 통과한 결함).
    통과하면 장부에 dns_reserved를 적고 빈 목록, 아니면 거절 사유."""
    with ledger._locked("dns-slot"):
        found = dns_busy(rid)
        if not found and ledger.load(rid):
            ledger.update(rid, lambda d: d.__setitem__("dns_reserved", ledger.iso()))
        return found


def _dns_release(rid: str, out: str) -> str:
    """PR을 열지 못하고 끝난 호출이면 자리를 돌려준다."""
    try:
        ok = bool(json.loads(out).get("ok"))
    except (ValueError, AttributeError):
        ok = False
    if not ok and ledger.load(rid):
        ledger.update(rid, lambda d: d.pop("dns_reserved", None))
    return out


def dns_busy(rid: str) -> List[Dict[str, Any]]:
    """DNS 요청은 한 번에 하나(4단계-6). apply.yml은 승인 대기 run 뒤에 하나만 줄 세우고, 그 뒤에 또 오면 앞 대기 run을
    GitHub가 시작 전에 취소한다(결과 job도 돌지 않아 요청이 기록 없이 남는다). 그래서 PR을 열기 전에 막는다.
    끝나지 않은 다른 DNS 요청(장부)이나 끝나지 않은 apply run이 있으면, 또는 run 목록을 못 읽으면 거절 사유를 돌려준다."""
    found = []
    now = ledger.now()
    for d in ledger.all_requests():
        if d.get("id") == rid or d.get("state") == "settled":
            continue
        reserved = ledger.parse(d.get("dns_reserved"))
        fresh = bool(reserved and (now - reserved).total_seconds() < DNS_RESERVE_MIN * 60)
        if (d.get("change") or {}).get("file") != DNS_FILE and not fresh:
            continue
        pr_no = (d.get("change") or {}).get("pr")
        if pr_no:  # 사람이 병합하지 않고 닫은 PR은 알림이 오지 않아 장부가 열린 채 남는다(12-11 #117)
            st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{pr_no}")
            if st == 200 and isinstance(pr, dict) and pr.get("state") == "closed" and not pr.get("merged"):
                continue
        if not tools._closed(d):
            found.append(_f("Q1", "순서", f"앞 DNS 요청 {d.get('id')}이(가) 아직 끝나지 않음(DNS 변경은 한 번에 하나). "
                                        "그 요청이 끝난 뒤 채널에 새 메시지로 다시 요청", None))
    st, runs = ghapp.api("GET", f"/repos/{{repo}}/actions/workflows/{DNS_APPLY_WORKFLOW}/runs?per_page=10")
    if st != 200 or not isinstance(runs, dict):
        found.append(_f("Q1", "순서", f"DNS apply run 목록을 읽지 못함(HTTP {st}). 잠시 뒤 새 메시지로 다시 요청", None))
    elif any(r.get("status") != "completed" for r in runs.get("workflow_runs") or []):
        found.append(_f("Q1", "순서", "끝나지 않은 DNS apply run이 있음(승인 대기·실행 중). 끝난 뒤 새 메시지로 다시 요청", None))
    return found


def open_dns_pr(args: Dict[str, Any], **_kw: Any) -> str:
    """하위 존 ops.bidservice.store의 레코드를 추가·변경(set)·삭제(delete)하는 값 PR. 병합 뒤 apply는 화면 승인을 거친다."""
    goal, sets, dels = args.get("goal", ""), args.get("set") or {}, args.get("delete") or []
    tool = "ops_github_open_dns_pr"
    rid, data, err = _request(args, KIND_VALUE)
    if err:
        return err
    followup = None
    if args.get("then") is not None:
        followup, found = followup_spec(rid, args["then"], data.get("requester"))
        if found:
            return _rejected(rid, found, goal, tool, THEN_REJECTED)
    try:
        cat = load_catalog()
        found = path_findings(cat, DNS_FILE, dns=True)
        if found:
            return _rejected(rid, found, goal, tool)
        found = _dns_reserve(rid)
        if found:
            return _rejected(rid, found, goal, tool)
        return _dns_release(rid, _open_dns_change(rid, cat, sets, dels, goal, tool, followup))
    except Exception as e:
        _dns_release(rid, "{}")
        return _err("unavailable", f"GitHub 작업 실패({type(e).__name__}: {str(e)[:120]})")


def _open_dns_change(rid: str, cat: Dict[str, Any], sets: Any, dels: Any, goal: str, tool: str,
                     followup: Optional[Dict[str, Any]] = None) -> str:
    if not isinstance(sets, dict) or not isinstance(dels, list) or not (sets or dels):
        return _rejected(rid, [_f("P2", "set·delete", "바꿀 레코드가 없음", None)], goal, tool)
    if set(sets) & set(dels):
        return _rejected(rid, [_f("P2", "set·delete", "같은 이름을 추가·삭제에 함께 넣음", sorted(set(sets) & set(dels)))], goal, tool)
    text, _ = ghapp.get_file(DNS_FILE, BASE)
    if text is None:
        return _rejected(rid, [_f("V1", DNS_FILE, "main에 값 파일이 없음", None)], goal, tool)
    current = _parse(cat, DNS_FILE, text)
    recs = dict(current.get(DNS_KEY) or {})
    missing = sorted(n for n in dels if n not in recs)
    if missing:
        return _rejected(rid, [_f("P2", "delete", "없는 레코드는 지울 수 없음", missing)], goal, tool)
    for n in dels:
        recs.pop(n, None)
    recs.update(sets)
    new = dict(current)
    new[DNS_KEY] = recs
    found = value_findings(cat, DNS_FILE, current, new)
    if found:
        return _rejected(rid, found, goal, tool)
    if new == current:
        return _err("no_change", "지금 레코드와 같아 바꿀 것이 없음")
    return _open_pr(rid, KIND_VALUE, cat, DNS_FILE, current, new, goal, followup=followup)


def _dns_result(rid: str) -> Optional[Dict[str, str]]:
    """ops-exec가 요청 Issue에 남긴 DNS apply 결과(github-actions 댓글만). 없으면 None."""
    from . import exectools  # 순환 import를 피한다
    issue = exectools._find_issue(rid)
    if not issue:
        return None
    found = None
    for c in exectools._comments(issue["number"]):
        if (c.get("user") or {}).get("login") != exectools.BOT:
            continue
        m = MARK_DNS_RESULT.search(c.get("body") or "")
        if m:
            found = {"run": m.group(1), "outcome": m.group(2), "digest": m.group(3)}
    return found


def _dns_final(ch: Dict[str, Any], res: Dict[str, str]) -> Tuple[str, str]:
    names = ", ".join(f"`{n}.{DNS_ZONE}`" for n in dns_names(ch.get("before") or {}, ch.get("after") or {})) or "없음"
    run, pr = res["run"], ch["pr"]
    return {
        "applied": ("success", f"✅ DNS 레코드 반영: {names} (PR #{pr}, apply run {run}, 확인 코드 `{res['digest']}`)"),
        "applied_unverified": ("success", f"✅ DNS 레코드 반영(apply 성공): {names} (PR #{pr}, apply run {run}, 확인 코드 `{res['digest']}`). "
                                          f"⚠️ 다만 5분 안에 권한 네임서버 조회로 새 값을 확인하지 못했습니다 — 몇 분 뒤 다시 조회해 보세요"),
        "noop": ("success", f"✅ PR #{pr} 병합 — 실제 레코드가 이미 같은 값이라 바꿀 것이 없습니다(apply run {run})"),
        "rejected": ("rejected", f"🚫 DNS 화면 승인 거절 — 레코드 변경 0건({names}). main에는 값이 남아 다음 DNS 변경이 막힙니다. "
                                 f"되돌리려면 새 메시지로 `@ops-agent PR #{pr} 되돌려줘`"),
        "expired": ("rejected", f"🚫 DNS 화면 승인 만료(30분) — 레코드 변경 0건({names}). main에는 값이 남아 다음 DNS 변경이 막힙니다. "
                                f"되돌리려면 새 메시지로 `@ops-agent PR #{pr} 되돌려줘`"),
        "refused": ("rejected", f"🚫 DNS plan 검사 거절(레코드 밖 변경이거나 이전에 거절·만료된 값이 남아 있음) — 변경 0건. "
                                f"apply run {run}에서 이유 확인. 남은 값은 되돌리기 PR로 정리"),
        "failed": ("failed", f"❌ DNS apply 실패 — 승인 뒤 plan이 카드와 다르거나 apply가 실패했습니다({names}). "
                             f"main에는 새 값이 남아 실제 레코드와 다를 수 있고, 다음 DNS 변경이 plan에서 막힙니다. "
                             f"다음 할 일: ① apply run {run}에서 실패 이유 확인 "
                             f"② 정리: 새 메시지로 `@ops-agent PR #{pr} 되돌려줘`(main을 이전 값으로) "
                             f"③ 같은 값을 다시 원하면 되돌리기가 끝난 뒤 새 요청으로(같은 run 재실행은 적용하지 않음)"),
    }[res["outcome"]]


# ---------- 2. ops_github_pr_status ----------
def _latest_runs(sha: str) -> Dict[str, Dict[str, Any]]:
    st, d = ghapp.api("GET", f"/repos/{{repo}}/commits/{sha}/check-runs?per_page=100")
    """이름마다 가장 최근 run. 같은 커밋에 run이 여럿이면(PR 이벤트가 겹쳐 concurrency가 하나를 취소) 취소되지 않은 것을 먼저 본다."""
    runs: Dict[str, Dict[str, Any]] = {}
    key = lambda r: (r.get("conclusion") != "cancelled", r["id"])
    for r in (((d or {}).get("check_runs") or []) if st == 200 and isinstance(d, dict) else []):
        if r["name"] not in runs or key(r) > key(runs[r["name"]]):
            runs[r["name"]] = r
    return runs


def _annotations(run_id: int) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    st, anns = ghapp.api("GET", f"/repos/{{repo}}/check-runs/{run_id}/annotations?per_page=50")
    findings, cost = [], None
    for a in ((anns or []) if st == 200 and isinstance(anns, list) else []):
        try:
            body = json.loads(a.get("message") or "")
        except ValueError:
            continue
        if a.get("title") == "ops-finding" and isinstance(body, dict):
            findings.append({k: body.get(k) for k in ("rule", "field", "reason", "allowed", "check")})
        elif a.get("title") == "ops-cost" and isinstance(body, dict):
            cost = {k: body.get(k) for k in ("level", "delta_usd", "reason")}
    return findings, cost


def checks_view(sha: str) -> Dict[str, Any]:
    runs = _latest_runs(sha)
    req = {n: ((runs.get(n) or {}).get("status"), (runs.get(n) or {}).get("conclusion")) for n in REQUIRED}
    findings: List[Dict[str, Any]] = []
    cost = None
    for n in FINDING_RUNS:
        r = runs.get(n)
        if r and r.get("status") == "completed" and r.get("conclusion") in ("failure", "success"):
            f, c = _annotations(r["id"])
            findings += f if r.get("conclusion") == "failure" else []
            cost = c or cost
    if any(c == "cancelled" for _, c in req.values()):
        overall = "cancelled"
    elif any(s != "completed" for s, _ in req.values()):
        overall = "pending"
    elif all(c in ("success", "neutral", "skipped") for _, c in req.values()):
        overall = "passed"
    else:
        overall = "failed"
    if overall == "failed" and cost and cost.get("level") == "reject":
        findings.append(_f("G8", "(월 비용)", str(cost.get("reason") or "비용 상한 초과"), None))
    if overall == "failed" and req["C03 Main PR Gate"][1] == "failure":
        findings.append(_f("C03", "(코드 검사)", "C03 Main PR Gate 실패. 값 파일만 바꾼 PR이면 플랫폼 쪽 문제일 수 있음", None))
    return {"overall": overall, "required": {n: (c or s or "missing") for n, (s, c) in req.items()},
            "findings": findings, "cost": cost}


def approval_view(sha: str) -> Tuple[str, str]:
    """승인 검사의 최신 상태 (success|pending|failure|missing|unknown, 이유). ops-approval App이 쓴 것만 믿는다. 읽지 못하면 unknown."""
    try:
        st, d = ghapp.api("GET", f"/repos/{{repo}}/commits/{sha}/statuses?per_page=100")
    except Exception:
        return "unknown", ""
    if st != 200 or not isinstance(d, list):
        return "unknown", ""
    for s in d:   # 최신이 먼저
        if s.get("context") == APPROVAL and (s.get("creator") or {}).get("login") == APPROVAL_LOGIN:
            state = "failure" if s.get("state") == "error" else str(s.get("state"))
            return state, " ".join(str(s.get("description") or "").split())[:140]
    return "missing", ""


def rebuild_branch(rid: str, ch: Dict[str, Any]) -> Dict[str, Any]:
    """AI PR이 main과 충돌하면(같은 값 파일의 다른 PR이 먼저 병합됨) 자기 브랜치를 최신 main 위에 같은 변경으로 다시 만든다.

    바꾸려던 키만 최신 main 값 위에 다시 얹는다. 그 키가 main에서 이미 달라졌으면(누가 같은 키를 바꿈) 다시 만들지 않고
    사람에게 넘긴다. 커밋은 git data API로 한 번에 만들어 브랜치를 옮긴다(중간에 빈 PR 상태가 생기지 않게).
    돌려주는 값: {"rebuilt": True, before, after} 또는 {"findings": [...]} 또는 {"error": "..."}."""
    cat = load_catalog()
    file, before, after = ch["file"], ch.get("before") or {}, ch.get("after") or {}
    current = _parse(cat, file, ghapp.get_file(file, BASE)[0] or "{}")
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    moved = [k for k in changed if current.get(k) != before.get(k)]
    if moved:
        return {"findings": [_f("P2", k, "PR을 연 뒤 main에서 같은 키가 바뀜. 다시 만들지 않고 사람이 판단", None) for k in moved]}
    new = dict(current)
    for k in changed:
        if k in after:
            new[k] = after[k]
        else:
            new.pop(k, None)
    found = value_findings(cat, file, current, new)
    if found:
        return {"findings": found}
    if new == current:
        return {"error": "main에 이미 같은 값이 들어가 바꿀 것이 없음"}
    main_sha = ghapp.branch_sha(BASE)
    st, commit = ghapp.api("GET", f"/repos/{{repo}}/git/commits/{main_sha}")
    if st != 200:
        return {"error": f"main 커밋을 읽지 못함(HTTP {st})"}
    entries = [{"path": file, "mode": "100644", "type": "blob", "content": _render(cat, file, new)}]
    fu = ch.get("followup")
    if fu:   # 후속 요청 파일도 같은 내용으로 다시 넣는다(빠지면 ops-exec가 거절, 검토 2)
        spec = followup_spec_for(rid, fu, file)
        if followup_digest(spec) != fu.get("digest"):
            return {"error": "장부의 후속 작업과 확인 코드가 맞지 않아 다시 만들지 않음(사람이 확인)"}
        entries.append({"path": fu["file"], "mode": "100644", "type": "blob",
                        "content": json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"})
    st, tree = ghapp.api("POST", "/repos/{repo}/git/trees", {"base_tree": commit["tree"]["sha"], "tree": entries})
    if st != 201:
        return {"error": f"트리를 만들지 못함(HTTP {st})"}
    n = int(ch.get("rebuilds", 0)) + 1
    st, c = ghapp.api("POST", "/repos/{repo}/git/commits", {"message": f"ops: {rid} 최신 main 기준으로 다시 만들기 {n}",
                                                            "tree": tree["sha"], "parents": [main_sha]})
    if st != 201:
        return {"error": f"커밋을 만들지 못함(HTTP {st})"}
    st, _ = ghapp.api("PATCH", f"/repos/{{repo}}/git/refs/heads/{ch['branch']}", {"sha": c["sha"], "force": True})
    if st != 200:
        return {"error": f"브랜치를 옮기지 못함(HTTP {st})"}
    rows = summary_rows(cat, file, current, new)
    ghapp.api("POST", f"/repos/{{repo}}/issues/{ch['pr']}/comments", {"body": "\n".join(
        [f"최신 main 기준으로 다시 만들었다({n}회). 같은 값 파일의 다른 PR이 먼저 병합되어 충돌했기 때문이다.",
         "바꾸는 키와 값은 그대로이고, 나머지 값은 지금 main을 따른다. 검사가 다시 돌고 이전 승인은 취소된다.", ""]
        + [f"- `{r['key']}`: {r['before']} → {r['after']}" for r in rows])})
    return {"rebuilt": True, "n": n, "before": current, "after": new, "rows": rows}


def pr_status(args: Dict[str, Any], **_kw: Any) -> str:
    rid, data, err = _mine(args)
    if err:
        return err
    ch = data["change"]
    try:
        st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{ch['pr']}")
        if st != 200:
            return _err("github", f"PR을 읽지 못함(HTTP {st})")
        if is_loki(data) and pr.get("merged"):
            return _loki_merged(rid, ch, args.get("goal", ""))
        view = checks_view(pr["head"]["sha"])
        conflict = pr.get("state") == "open" and pr.get("mergeable") is False and pr.get("mergeable_state") == "dirty"
        sync_ok = _contains(DEV, ch.get("sha", "")) if pr.get("merged") and ch.get("sync") else None
        # 알람 기준값처럼 dev 추적 배포에 들어가야 하는 값(apply: sync)은 병합 뒤 main→dev 맞추기 PR로 이어 간다
        alert_sync = _alert_sync(rid, ch) if (pr.get("merged") and ch.get("apply") == "sync" and not ch.get("sync")
                                              and not tools._closed(data)) else None
        # 승격 PR이 main보다 뒤처짐: main은 최신 main을 포함한 PR만 병합하는데, 갱신하면 head가 dev 커밋이 아니게 된다
        behind = bool(ch.get("promote") and pr.get("state") == "open" and pr.get("mergeable_state") == "behind"
                      and not tools._closed(data))
        if behind:
            ghapp.api("POST", f"/repos/{{repo}}/issues/{ch['pr']}/comments", {"body": "main이 앞서 나가 이 승격 PR은 병합할 수 없다"
                      "(main은 최신 main을 포함한 PR만 병합, 갱신하면 head가 dev 커밋이 아니게 됨). 닫고 새 요청에서 dev 맞추기부터 다시 한다."})
            ghapp.api("PATCH", f"/repos/{{repo}}/pulls/{ch['pr']}", {"state": "closed"})
        rb = None
        if conflict and not tools._closed(data):
            if ch.get("promote") or ch.get("sync"):
                rb = {"error": "승격·맞추기 PR이 충돌. 다시 만들지 않는다(사람이 dev와 main의 충돌을 푼 뒤 새 승격 요청)"}
            elif int(ch.get("rebuilds", 0)) >= MAX_REBUILDS:
                rb = {"error": f"다시 만들기 {MAX_REBUILDS}회를 넘김. 사람이 확인"}
            else:
                rb = rebuild_branch(rid, ch)
        dns_wait = bool(pr.get("merged") and ch.get("file") == DNS_FILE and not tools._closed(data))
        dns_res = _dns_result(rid) if dns_wait else None
    except Exception as e:
        return _err("unavailable", f"GitHub 조회 실패({type(e).__name__})")
    if alert_sync and alert_sync.get("pr"):
        def to_sync(d):
            c = d["change"]
            c.update(value_pr=c["pr"], value_url=c.get("url"), pr=alert_sync["pr"], url=alert_sync["url"],
                     branch=alert_sync["branch"], sync=True, alert=True, sha=alert_sync["sha"])
            waits.start(d, "checks", CHECKS_WAIT_MIN)
            tools._step(d, "ops_github_pr_status", args.get("goal", ""),
                        f"값 PR #{c['value_pr']} 병합 → 맞추기 PR #{alert_sync['pr']} 열림")
        ledger.update(rid, to_sync)
        return _ok(request_id=rid, pr=alert_sync["pr"], url=alert_sync["url"], value_pr=ch["pr"], status="sync_opened",
                   main=alert_sync["sha"][:7], approval="사람이 병합(Create a merge commit)",
                   note=f"값 PR #{ch['pr']}이 main에 병합됐다. minikube(dev 추적)에 반영하려고 dev 맞추기 PR을 열었다. "
                        "PR 번호와 'Create a merge commit으로 병합' 안내를 한 줄로 알리고 끝낸다. 판정은 ops-report 이어보기로 받는다")
    if alert_sync and alert_sync.get("error"):
        ledger.update(rid, lambda d: tools._step(d, "ops_github_pr_status", args.get("goal", ""), "맞추기 PR을 열지 못함"))
        return _err("github", alert_sync["error"] + ". 값은 main에 있다. 잠시 뒤 상태를 다시 확인하거나 사람이 main→dev를 맞춘다")
    # 증설 PR을 다시 만들지 못하면 이유가 무엇이든 아래에서 닫고 부른다(열어 두면 마감까지 아무도 모른다)
    stuck = ((rb.get("findings") or [{}])[0].get("reason") or rb.get("error") or "이유 모름") if rb and is_loki(data) and not rb.get("rebuilt") else None
    if rb is not None and not stuck:
        if rb.get("rebuilt"):
            def rebuilt(d):
                c = d["change"]
                c.update(before=rb["before"], after=rb["after"], rebuilds=rb["n"])
                waits.start(d, "checks", CHECKS_WAIT_MIN)
                tools._step(d, "ops_github_pr_status", args.get("goal", ""), f"main과 충돌 → 최신 main 기준으로 다시 만듦({rb['n']})")
            ledger.update(rid, rebuilt)
            return _ok(request_id=rid, pr=ch["pr"], url=ch.get("url"), checks="pending", rebuilt=True, summary=rb["rows"],
                       note="같은 값 파일의 다른 PR이 먼저 병합되어 충돌했다. 최신 main 기준으로 다시 만들었고 검사가 다시 돈다"
                            "(이전 승인은 취소됨). 이 사실을 한 줄로 알리고 끝낸다. 판정은 ops-report 이어보기로 받는다")
        ledger.update(rid, lambda d: tools._step(d, "ops_github_pr_status", args.get("goal", ""), "main과 충돌, 다시 만들지 못함"))
        return _ok(request_id=rid, pr=ch["pr"], url=ch.get("url"), checks=view["overall"], conflict=True,
                   findings=rb.get("findings") or [], error=rb.get("error"),
                   note="main과 충돌해 병합할 수 없다. 다시 만들지 못한 이유(findings·error)를 [거절] 서식으로 전하고 사람 판단을 기다린다")
    merged, closed = bool(pr.get("merged")), pr.get("state") == "closed"
    approval, approval_why = approval_view(pr["head"]["sha"]) if view["overall"] == "passed" and pr.get("state") == "open" else (None, "")
    blocked = approval == "failure"
    left = 0 if is_loki(data) else MAX_REVISIONS - int(ch.get("revisions", 0))   # 증설 값은 코드가 정해 고쳐 다시 내지 않는다
    final = None
    follow = None
    if merged and ch.get("sync") and ch.get("alert"):
        if sync_ok:
            final = ("success", f"✅ 알람 기준 변경이 dev에 들어갔습니다(값 PR #{ch.get('value_pr')}, 맞추기 PR #{ch['pr']}). "
                                "minikube는 Argo CD 동기화 뒤 1~2분 안에 Prometheus 규칙에 반영, EKS는 6단계")
        else:
            final = ("failed", f"❌ 맞추기 PR #{ch['pr']}이 squash·rebase로 병합돼 dev에 main 커밋이 없습니다. "
                               "알람 값은 main에 있고 minikube에는 아직 반영되지 않았습니다. 사람이 main→dev를 merge commit으로 맞춰 주세요")
    elif alert_sync and alert_sync.get("already"):
        final = ("success", f"✅ PR #{ch['pr']} 병합 — 알람 기준 변경이 main에 들어갔고 dev도 이미 main을 포함합니다. "
                            "minikube는 Argo CD 동기화 뒤 1~2분 안에 반영, EKS는 6단계")
    elif merged and ch.get("sync"):
        if sync_ok:
            final = ("success", f"✅ PR #{ch['pr']} 병합 — dev가 main {str(ch.get('sha', ''))[:7]}을 포함합니다. "
                                "dev 배포가 Synced·Healthy가 되면 새 메시지로 승격을 다시 요청하세요")
        else:
            final = ("failed", f"❌ PR #{ch['pr']}은 병합됐지만 dev에 main 커밋이 없습니다(squash·rebase 병합). "
                               "새 메시지로 승격을 다시 요청하면 맞추기 PR을 다시 엽니다(Create a merge commit으로 병합)")
    elif behind:
        final = ("rejected", f"🚫 PR #{ch['pr']} 닫음 — main이 앞서 나가 병합할 수 없습니다. 새 메시지로 승격을 다시 요청하면 "
                             "dev 맞추기부터 합니다. 변경 0건")
    elif dns_res:
        final = _dns_final(ch, dns_res)
        fu = ch.get("followup")
        if fu and dns_res["outcome"] == "applied":
            follow = final[1]   # DNS는 반영됨. 마감은 후속 작업 결과(ops_exec_run_status)에서
            final = None
        elif fu:
            why = {"applied_unverified": "실제 반영을 권한 네임서버에서 확인하지 못해",
                   "noop": "바뀐 레코드가 없어 승인 카드가 없었으므로"}.get(dns_res["outcome"], "DNS가 반영되지 않아")
            final = (final[0], final[1] + f" · 후속 작업 `{fu['playbook']}` 0회({why} 시작하지 않음)")
    elif merged and ch.get("promote"):
        final = ("success", f"✅ PR #{ch['pr']} 병합 — dev 커밋 {str(ch.get('sha', ''))[:7]}이 main에 들어갔습니다. "
                            "EKS 반영은 6단계(ECR 이미지) 경로")
    elif merged and not dns_wait:
        final = ("success", f"✅ PR #{ch['pr']} 병합 — 값 변경이 main에 들어갔습니다. 적용: {_surface_apply_text(ch)}")
    elif closed and not merged:
        final = ("rejected", f"🚫 PR #{ch['pr']}이 병합되지 않고 닫혔습니다. 변경 0건")
    elif stuck:
        final = ("failed", f"❌ Loki 볼륨 증설 PR #{ch['pr']}이 main과 충돌했는데 다시 만들지 못함({stuck}) — 요청을 끝내고 PR도 닫습니다. 변경 0건")
    elif view["overall"] == "failed" and is_loki(data):
        why = "; ".join(f"{f.get('rule')} {f.get('reason')}" for f in view["findings"])[:200] or "이유 기록 없음"
        final = ("failed", f"❌ Loki 볼륨 증설 PR #{ch['pr']} 검사 거절({why}) — 요청을 끝내고 PR도 닫습니다. 변경 0건")
    elif view["overall"] == "cancelled":
        final = ("failed", f"❌ PR #{ch['pr']} 검사 run이 취소되어 요청을 닫았습니다. 변경 0건")
    elif view["overall"] == "failed" and left <= 0:
        final = ("failed", f"❌ 검사 거절 {MAX_REVISIONS + 1}회 — {MAX_REVISIONS}회 고친 뒤에도 통과하지 못해 요청을 닫았습니다. "
                           f"변경 0건(PR #{ch['pr']}는 사람이 확인)")

    def fn(d):
        if d.get("state") == "settled":
            return
        c = d["change"]
        c["last"] = {"overall": view["overall"], "kst": ledger.kst(), "merged": merged}
        if final:
            waits.clear(d)
            tools._step(d, "ops_github_pr_status", args.get("goal", ""), final[1][:60])
            ledger.settle(d, final[0], final[1])
            if is_loki(d):  # 사람이 닫은 PR은 사람이 이미 결정한 것이라 부르지 않는다(다시 열어 병합하지 말라고만 적는다)
                loki_todo(d, None if closed else ("action_failed", final[1]))
        elif follow:
            if not d.get("exec"):
                fu = c["followup"]
                d["exec"] = {"run": None, "playbook": fu["playbook"], "version": None, "requested_kst": ledger.kst(),
                             "result": None, "followup": True, "dns": follow}
                waits.start(d, "followup", FOLLOWUP_WAIT_MIN)
                tools._step(d, "ops_github_pr_status", args.get("goal", ""), f"DNS 반영, 후속 {fu['playbook']} 대기")
        elif dns_wait:
            if (d.get("asking") or {}).get("what") != "approval":
                waits.start(d, "approval", DNS_APPLY_WAIT_MIN)
                tools._step(d, "ops_github_pr_status", args.get("goal", ""), f"PR #{c['pr']} 병합, DNS apply 승인 대기")
        elif view["overall"] == "passed" and (d.get("asking") or {}).get("what") != "merge":
            waits.start(d, "merge", _loki_merge_left(c) if is_loki(d) else MERGE_WAIT_MIN)
            tools._step(d, "ops_github_pr_status", args.get("goal", ""),
                        f"검사 통과, 승인 검사 실패({approval_why})"[:120] if blocked else "검사 통과, 병합 대기")
        elif view["overall"] == "failed" and (d.get("asking") or {}).get("what") != "revise":
            waits.start(d, "revise", CHECKS_WAIT_MIN)
            tools._step(d, "ops_github_pr_status", args.get("goal", ""), f"검사 거절 {len(view['findings'])}건")
    if follow and (data.get("exec") or {}).get("followup"):
        # 이미 후속 대기 중이면(실행 결과 알림에 모델이 이 툴을 다시 부른 경우) 후속 결과를 바로 읽어 마감까지 이어 간다(검토 4)
        from . import exectools  # 순환 import를 피한다
        return exectools.status(rid, args.get("goal", ""))
    ledger.update(rid, fn)
    out = dict(request_id=rid, pr=ch["pr"], url=ch.get("url"), checks=view["overall"], required=view["required"],
               findings=view["findings"], cost=view["cost"], merged=merged, closed=closed,
               revisions_used=int(ch.get("revisions", 0)), revisions_left=max(0, left))
    if approval:
        out["approval"] = approval
    if final and is_loki(data):
        done = loki_cleanup(rid)
        out.update(done, final=final[0], summary=final[1],
                   note="요청이 닫혔다. 결과물은 ops-report가 같은 스레드에 낸다. "
                        + ("cleanup_note를 한 줄 쓰고 " if done.get("cleanup") else "")
                        + ("비상 호출 결과를 한 줄 쓰고 " if "paged" in done else "") + "🏁 로그 끝 한 줄만 쓸 것")
    elif final:
        out.update(final=final[0], summary=final[1], note="요청이 닫혔다. 결과물은 ops-report가 같은 스레드에 낸다. 🏁 로그 끝 한 줄만 쓸 것(summary를 다시 쓰지 않음)")
    elif follow:
        out.update(status="followup_pending", dns=follow,
                   note="DNS는 반영됐다. 후속 작업은 ops-exec가 병합 커밋의 요청 파일·확인 코드·DNS 반영 기록을 다시 확인한 뒤 ops-run으로 "
                        "실행한다(Hermes가 부르지 않는다). DNS 결과와 '후속 작업 대기'를 한 줄로 알리고 끝낸다. 결과는 ops-report 이어보기로 "
                        "받고 그때 ops_exec_run_status로 읽는다")
    elif dns_wait:
        out.update(status="apply_pending",
                   note="DNS 값 PR이 main에 병합됐다. 플랫폼 apply.yml이 plan을 만들고 이 스레드에 승인 카드를 올린다. 승인 기한은 "
                        "카드의 '만료' 시각이다(마감 시각을 따로 쓰지 않는다). 레코드는 승인 뒤에만 바뀐다. 이 사실을 한 줄로 알리고 끝낸다. "
                        "결과는 ops-report 이어보기로 받는다")
    elif blocked:
        out.update(approval_reason=approval_why, deadline_kst=waits.deadline_kst(ledger.load(rid)["asking"]),
                   note="검사는 통과했지만 승인 검사 ops-approval이 실패해 지금은 병합할 수 없다. approval_reason을 그대로 전한다. "
                        "병합 방법은 안내하지 않고, `ops-main` 룰셋을 끄지 말라고 한 줄로 알리고 끝낸다")
    elif view["overall"] == "passed" and ch.get("auto_merge") and not (ch.get("promote") or ch.get("sync")):
        out.update(merge="auto", note="검사 통과. 승인 불필요 값이라 ops-merge가 곧 자동 병합한다(사람 병합·마감 안내 없음). "
                                      "그 사실을 한 줄로 알리고 끝낸다. 병합 결과는 ops-report 이어보기로 받는다")
    elif view["overall"] == "passed":
        out.update(note="검사 통과. 병합은 소유자가 한다. 기다리게 됐다고 알리고 끝낸다",
                   deadline_kst=waits.deadline_kst(ledger.load(rid)["asking"]))
        if ch.get("promote") or is_loki(data):
            out.update(merge_how=PROMOTE_MERGE_HOW + (". 커진 볼륨은 되돌릴 수 없다" if is_loki(data) else ""), note=out["note"] + ". 병합 방법은 merge_how를 고치지 말고 그대로 옮긴다")
    elif view["overall"] == "failed" and (ch.get("promote") or ch.get("sync")):
        out.update(note="승격·맞추기 PR 검사 거절. findings를 [거절] 서식으로 전한다. 이 PR은 고쳐 다시 내지 않는다(사람 판단)")
    elif view["overall"] == "failed":
        out.update(note=f"거절. findings를 요청자에게 알리고, 고칠 수 있으면 ops_github_revise_pr로 {max(0, left)}회까지 다시 낸다")
    return _ok(**out)


def _loki_merge_left(ch: Dict[str, Any]) -> int:
    """병합을 기다릴 수 있는 남은 시간(분). PR을 연 때부터 잰다."""
    opened = ledger.parse(ch.get("opened_at")) or ledger.now()
    return max(1, LOKI_MERGE_MIN - int((ledger.now() - opened).total_seconds() // 60))


def _surface_apply_text(ch: Dict[str, Any]) -> str:
    return "사용자 터미널에서 terraform apply" if ch.get("file", "").startswith("terraform/") else "배포 경로"


# ---------- 3. ops_github_revise_pr ----------
def revise_pr(args: Dict[str, Any], **_kw: Any) -> str:
    goal, changes = args.get("goal", ""), args.get("changes")
    rid, data, err = _mine(args)
    if err:
        return err
    if tools._closed(data):
        return _err("settled", "이미 끝난 요청")
    ch = data["change"]
    if is_loki(data):
        return _err("code_decides", "Loki 볼륨 증설 값은 코드가 정한다. 고쳐 다시 내지 않는다")
    if ch.get("promote") or ch.get("sync"):
        return _err("not_value_pr", "승격·맞추기 PR은 값을 고쳐 다시 내지 않는다. dev를 고친 뒤 새 요청으로 다시 승격")
    if int(ch.get("revisions", 0)) >= MAX_REVISIONS:
        return _err("revision_limit", f"고쳐 다시 내기는 {MAX_REVISIONS}회까지. ops_github_pr_status로 최종 상태를 확인")
    try:
        st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{ch['pr']}")
        if st != 200 or pr.get("state") != "open":
            return _err("not_open", "열린 PR이 아님")
        view = checks_view(pr["head"]["sha"])
        if view["overall"] != "failed":
            return _err("not_rejected", f"검사가 거절한 뒤에만 고친다(지금 {view['overall']})", checks=view["overall"])
        cat = load_catalog()
        file = ch["file"]
        if not isinstance(changes, dict) or not changes:
            return _rejected(rid, [_f("P2", "changes", "바꿀 키와 값이 없음", sorted(cat["surfaces"][file]["keys"]))], goal,
                             "ops_github_revise_pr")
        text, _ = ghapp.get_file(file, BASE)
        current = _parse(cat, file, text or "{}")
        new = dict(current)
        new.update(changes)
        found = value_findings(cat, file, current, new)
        if found:
            return _rejected(rid, found, goal, "ops_github_revise_pr")
        if new == current:
            return _err("no_change", "main 값과 같아 바꿀 것이 없음. 요청을 취소하려면 ops_cancel_request")
        cur_text, blob = ghapp.get_file(file, ch["branch"])
        if cur_text is not None and _parse(cat, file, cur_text) == new:
            return _err("same_as_pr", "지금 PR에 낸 값과 같아 다시 낼 의미가 없음(횟수 차감 안 함). 다른 값이 필요하면 요청자에게 묻는다")
        n = int(ch.get("revisions", 0)) + 1
        st, _ = ghapp.put_file(file, ch["branch"], _render(cat, file, new), f"ops: {rid} 고쳐 다시 내기 {n}/{MAX_REVISIONS}", blob)
        if st not in (200, 201):
            return _err("github", f"값 파일을 고치지 못함(HTTP {st})")
        rows = summary_rows(cat, file, current, new)
        # 제목·본문을 고치면 edited 이벤트로 검사가 한 번 더 돌고 concurrency가 하나를 취소한다(12-04 시험).
        # 댓글은 pull_request 이벤트를 만들지 않는다. 댓글 실패는 값 변경을 막지 않는다
        cst, _ = ghapp.api("POST", f"/repos/{{repo}}/issues/{ch['pr']}/comments",
                           {"body": revision_comment(rid, file, rows, n)})
    except Exception as e:
        return _err("unavailable", f"GitHub 작업 실패({type(e).__name__})")

    def fn(d):
        d["change"]["revisions"] = n
        d["change"]["after"] = new
        waits.start(d, "checks", CHECKS_WAIT_MIN)
        tools._step(d, "ops_github_revise_pr", goal, f"PR #{ch['pr']} 고쳐 다시 내기 {n}/{MAX_REVISIONS}")
    ledger.update(rid, fn)
    return _ok(request_id=rid, pr=ch["pr"], revision=n, revisions_left=MAX_REVISIONS - n, summary=rows,
               comment="ok" if cst in (200, 201) else f"HTTP {cst}",
               status="checks_pending", next="ops_github_pr_status로 다시 확인")


# ---------- 4. ops_github_open_revert_pr ----------
def open_revert_pr(args: Dict[str, Any], **_kw: Any) -> str:
    goal = args.get("goal", "")
    try:
        src = int(args.get("source_pr", -1))
    except (TypeError, ValueError):
        src = -1
    rid, data, err = _request(args, KIND_REVERT)
    if err:
        return err
    try:
        st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{src}")
        if st != 200:
            return _revert_rejected(rid, [_f("R4", "source_pr", "PR을 찾지 못함", None)], goal)
        if not pr.get("merged") or (pr.get("base") or {}).get("ref") != BASE:
            return _revert_rejected(rid, [_f("R4", "source_pr", f"{BASE}에 병합된 PR만 되돌린다", None)], goal)
        if (pr.get("user") or {}).get("login") != ghapp.bot_login():
            return _revert_rejected(rid, [_f("R4", "source_pr", "AI가 연 값 PR만 되돌린다. 사람이 연 PR은 사람이 되돌린다", None)], goal)
        cat = load_catalog()
        st, files = ghapp.api("GET", f"/repos/{{repo}}/pulls/{src}/files?per_page=100")
        names = [f["filename"] for f in files or []]
        # 후속 작업(C1·C2)이 붙은 DNS PR은 요청 파일도 함께 바꿨다. 되돌리기는 값 파일만 되돌리고 요청 파일은 기록으로 둔다
        # (followup.yml은 요청 파일이 바뀐 push에서만 돌므로 되돌리기 병합이 후속 작업을 다시 부르지 않는다)
        req = [n for n in names if re.fullmatch(r"ops/requests/op-[0-9a-f]{8}\.json", n)]
        values = [n for n in names if n not in req]
        if LOKI_FILE in values:
            return _revert_rejected(rid, [_f("R4", LOKI_KEY, "되돌릴 수 없는 값(볼륨은 줄일 수 없음). 되돌리기 대신 그대로 두거나 사람이 판단", None)], goal)
        if (len(values) != 1 or path_findings(cat, values[0], dns=True) or len(req) > 1
                or (req and (values[0] != DNS_FILE
                             or not ((pr.get("head") or {}).get("ref") or "").startswith("ops/" + req[0][len("ops/requests/"):-len(".json")] + "-")))):
            return _revert_rejected(rid, [_f("R4", "source_pr", "카탈로그 값 파일 하나만 바꾼 PR만 되돌린다"
                                             "(DNS 값 PR의 후속 요청 파일 하나는 함께 있어도 됨)", names)], goal)
        file, merge_sha = values[0], pr["merge_commit_sha"]
        if file != DNS_FILE:
            return _revert_value(rid, cat, file, src, merge_sha, goal)
        busy = _dns_reserve(rid)
        if busy:
            return _revert_rejected(rid, busy, goal)
        try:   # PR을 열지 못하고 끝나면(거절·바꿀 것 없음·실패) 자리를 바로 돌려준다(전에는 최대 10분 잡혀 있었음)
            return _dns_release(rid, _revert_value(rid, cat, file, src, merge_sha, goal))
        except Exception:
            _dns_release(rid, "{}")
            raise
    except Exception as e:
        return _err("unavailable", f"GitHub 작업 실패({type(e).__name__}: {str(e)[:120]})")


def _revert_value(rid: str, cat: Dict[str, Any], file: str, src: int, merge_sha: str, goal: str) -> str:
    """병합 전 값으로 되돌리는 PR을 연다. 원래 PR 뒤에 값이 다시 바뀌었거나 줄일 수 없는 값이면 거절."""
    st, commit = ghapp.api("GET", f"/repos/{{repo}}/commits/{merge_sha}")
    parent = commit["parents"][0]["sha"]
    before = _parse(cat, file, ghapp.get_file(file, parent)[0] or "{}")
    after = _parse(cat, file, ghapp.get_file(file, merge_sha)[0] or "{}")
    current = _parse(cat, file, ghapp.get_file(file, BASE)[0] or "{}")
    keys = cat["surfaces"][file]["keys"]
    found = []
    for k in sorted(set(before) | set(after)):
        if before.get(k) == after.get(k):
            continue
        if (keys.get(k) or {}).get("reversible", True) is False:
            found.append(_f("R4", k, "되돌릴 수 없는 값(줄일 수 없음). 되돌리기 대신 그대로 두거나 사람이 판단", None))
        elif current.get(k) != after.get(k):
            found.append(_f("R4", k, f"#{src} 병합 뒤 값이 다시 바뀜. 되돌리기 대신 새 값 변경 요청으로", None))
    if found:
        return _revert_rejected(rid, found, goal)
    new = dict(current)
    for k in set(before) | set(after):
        if before.get(k) != after.get(k):
            if k in before:
                new[k] = before[k]
            else:
                new.pop(k, None)
    found = value_findings(cat, file, current, new)
    if found:
        return _revert_rejected(rid, found, goal)
    if new == current:
        return _err("no_change", "이미 이전 값과 같음")
    return _open_pr(rid, KIND_REVERT, cat, file, current, new, goal, revert_of=src)


# ---------- 5. ops_github_open_promotion_pr ----------
def promote_findings(cat: Dict[str, Any], files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """승격 PR 경로 판정(플랫폼 ops-scope S6와 같은 규칙): 금지 경로 S4, dev·main 허용 밖 S3, main 값 파일 삭제·이름 변경 S5."""
    scope = cat.get("scope") or {}
    allowed = scope.get("allowed") or {}
    value_paths = allowed.get(BASE) or []
    ok_paths = list(allowed.get(DEV) or []) + list(value_paths)
    out = []
    forbidden = scope.get("forbidden") or []
    for f in files:
        name, status = f.get("filename", ""), f.get("status", "")
        if oc.any_match(name, forbidden):
            out.append(_f("S4", name, "AI가 바꿀 수 없는 경로(승격 대상 아님, 사람이 main에 직접 PR)", None))
            continue
        if not oc.any_match(name, ok_paths):
            out.append(_f("S3", name, "dev·main 허용 경로 밖", ok_paths))
        if status in ("removed", "renamed") and oc.any_match(name, value_paths):
            out.append(_f("S5", name, "값 파일 삭제·이름 변경 금지", None))
        prev = f.get("previous_filename")
        if prev and oc.any_match(prev, forbidden):
            out.append(_f("S4", prev, "금지 경로에서 옮겨 온 파일", None))
    return out


def argo_view() -> Dict[str, Any]:
    """minikube Argo CD 앱(url-shortener)의 동기화·건강·배포 커밋. 읽기 계정은 이 앱 하나만 get할 수 있다."""
    d = readtools._get(ARGO_APP)  # 승격 근거는 늘 lab(minikube) Argo CD다(채널과 상관없음)
    st = (d or {}).get("status") or {}
    op = (st.get("operationState") or {})
    return {"sync": (st.get("sync") or {}).get("status"), "health": (st.get("health") or {}).get("status"),
            "revision": (st.get("sync") or {}).get("revision") or "", "operation": op.get("phase"),
            "target": ((d or {}).get("spec") or {}).get("source", {}).get("targetRevision"),
            "synced_kst": readtools._kst_from_iso(op.get("finishedAt"))}


def _contains(branch: str, sha: str) -> bool:
    st, d = ghapp.api("GET", f"/repos/{{repo}}/compare/{sha}...{branch}")
    return st == 200 and isinstance(d, dict) and d.get("status") in ("ahead", "identical")


def _plain(text: str) -> str:
    """커밋 제목을 PR 본문에 옮길 때 멘션·표 깨짐을 막는다."""
    return (text or "").splitlines()[0][:100].replace("@", "＠").replace("|", "¦").replace("`", "'") if text else ""


# 승격 PR 병합 방법(PR 본문·Slack 공용). main 병합은 직접 push 차단(ops-lock, 우회는 PR에서만)에 늘 걸려 승인·검사가 끝나도 막혀 보인다.
# 12-25 PR 148: 이것을 몰라 사용자가 ops-main(승인·검사, 우회 없음)을 껐다.
PROMOTE_MERGE_HOW = ("소유자 승인 → `ops-approval`까지 필수 검사가 모두 초록인지 확인(승인 뒤 1분쯤) → 규칙 우회를 골라 Create a merge commit으로 병합. "
                     "직접 push 차단(`ops-lock`) 때문에 늘 막혀 보이는 것이 정상이다. `ops-main` 룰셋은 끄지 않는다(승인·검사는 우회되지 않음)")


def promote_body(rid: str, sha: str, argo: Dict[str, Any], commits: List[Dict[str, Any]], files: List[Dict[str, Any]]) -> str:
    lines = [f"## 승격 요청 `{rid}`", "",
             "요청 번호는 Slack 채널·스레드로 계산한 값이다. 요청 원문은 PR에 넣지 않는다.", "",
             f"dev 커밋 `{sha[:7]}`을 그대로 main에 올린다(이 PR의 head는 dev 커밋이며 새 커밋을 만들지 않았다).", "",
             "### 검증 근거(minikube Argo CD)",
             f"- 앱 `url-shortener`: {argo['sync']} · {argo['health']} · 배포 커밋 `{argo['revision'][:7]}` · 마지막 동기화 {argo['synced_kst']}",
             f"- 이미지: `ghcr.io/url-shortener-platform/url-shortener-api:dev-{sha[:7]}`", "",
             f"### 들어가는 커밋 {len(commits)}개" + (" (앞 30개)" if len(commits) > 30 else ""), ""]
    lines += [f"- `{c['sha'][:7]}` {_plain((c.get('commit') or {}).get('message', ''))}" for c in commits[:30]]
    lines += ["", f"바뀐 파일 {len(files)}개. 경로는 ops-scope S6(dev·main 허용 경로, 금지 경로 제외)로 다시 검사한다.", "",
              "- 승인: 소유자 승인 필요(CODEOWNERS). 자동 병합 대상 아님",
              f"- 병합 방법: {PROMOTE_MERGE_HOW}",
              "- 적용: main 병합까지. EKS 반영은 6단계(ECR 이미지) 경로", "",
              "🤖 ops-agent(hermes-pr App)가 열었다. 병합은 사람이 한다."]
    return "\n".join(lines) + "\n"


def sync_body(rid: str, main_sha: str, dev_sha: str) -> str:
    return "\n".join([
        f"## dev 맞추기 `{rid}`", "",
        f"승격 요청을 받았지만 dev 배포 커밋 `{dev_sha[:7]}`에 main `{main_sha[:7]}`이 들어 있지 않다.",
        "main은 최신 main을 포함한 PR만 병합하므로, 먼저 main 커밋을 그대로 dev에 병합한다(이 PR의 head는 main 커밋이며 새 커밋을 만들지 않았다).", "",
        "- 병합 방법: **Create a merge commit**(squash·rebase로 병합하면 dev에 main 커밋이 들어가지 않는다)",
        "- 병합 뒤: dev-image가 이미지를 만들고 minikube Argo CD가 배포한다. Synced·Healthy가 되면 Slack 새 메시지로 승격을 다시 요청한다",
        "- 검사: ops-scope S7(head가 main 커밋인지) · ops-check · C03", "",
        "🤖 ops-agent(hermes-pr App)가 열었다. 병합은 사람이 한다."]) + "\n"


def alert_sync_body(rid: str, value_pr: int, main_sha: str) -> str:
    return "\n".join([
        f"## dev 맞추기(알람 기준값) `{rid}`", "",
        f"알람 기준값 PR #{value_pr}이 main에 병합됐다. minikube Argo CD는 dev를 따라가므로 main `{main_sha[:7]}`을 그대로 dev에 병합한다"
        "(이 PR의 head는 main 커밋이며 새 커밋을 만들지 않았다).", "",
        "- 병합 방법: **Create a merge commit**(squash·rebase로 병합하면 dev에 main 커밋이 들어가지 않는다)",
        "- 병합 뒤: minikube Argo CD가 동기화하고 Prometheus 규칙에 새 기준값이 보인다. EKS 반영은 6단계",
        "- 검사: ops-scope S7(head가 main 커밋인지) · ops-check · C03", "",
        "🤖 ops-agent(hermes-pr App)가 열었다. 병합은 사람이 한다."]) + "\n"


def _alert_sync(rid: str, ch: Dict[str, Any]) -> Dict[str, Any]:
    """병합된 알람 값 PR 뒤 main→dev 맞추기 PR을 연다. dev가 이미 main을 포함하면 열지 않는다."""
    main_sha = ghapp.branch_sha(BASE)
    if _contains(DEV, main_sha):
        return {"already": True, "sha": main_sha}
    branch = f"sync/{rid}-{main_sha[:7]}"
    st, _ = ghapp.api("POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main_sha})
    if st != 201:
        return {"error": f"맞추기 브랜치를 만들지 못함(HTTP {st})"}
    st, pr = ghapp.api("POST", "/repos/{repo}/pulls", {
        "title": f"[ops] dev 맞추기 main {main_sha[:7]} → dev · {rid}", "head": branch, "base": DEV,
        "body": alert_sync_body(rid, ch["pr"], main_sha)})
    if st != 201:
        ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        return {"error": f"맞추기 PR을 열지 못함(HTTP {st})"}
    return {"pr": pr["number"], "url": pr["html_url"], "branch": branch, "sha": main_sha}


def _open_sync_pr(rid: str, dev_sha: str, goal: str) -> str:
    tool = "ops_github_open_promotion_pr"
    main_sha = ghapp.branch_sha(BASE)
    branch = f"sync/{rid}-{main_sha[:7]}"
    st, _ = ghapp.api("POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": main_sha})
    if st != 201:
        return _err("github", f"맞추기 브랜치를 만들지 못함(HTTP {st}). 같은 맞추기 PR이 이미 있을 수 있음")
    st, pr = ghapp.api("POST", "/repos/{repo}/pulls", {
        "title": f"[ops] dev 맞추기 main {main_sha[:7]} → dev · {rid}", "head": branch, "base": DEV,
        "body": sync_body(rid, main_sha, dev_sha)})
    if st != 201:
        ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
        return _err("github", f"맞추기 PR을 열지 못함(HTTP {st})")

    def fn(d):
        d["kind"] = KIND_PROMOTE
        d["state"] = "running"
        d["change"] = {"pr": pr["number"], "url": pr["html_url"], "branch": branch, "sync": True, "sha": main_sha,
                       "dev_sha": dev_sha, "revisions": 0, "opened_kst": ledger.kst()}
        waits.start(d, "checks", CHECKS_WAIT_MIN)
        tools._step(d, tool, goal, f"dev가 main을 포함하지 않음 → 맞추기 PR #{pr['number']} 열림(main {main_sha[:7]})")
    ledger.update(rid, fn)
    return _ok(request_id=rid, pr=pr["number"], url=pr["html_url"], status="sync_opened", main=main_sha[:7], dev=dev_sha[:7],
               approval="사람이 병합(Create a merge commit)",
               next="승격 PR이 아니라 dev 맞추기 PR을 열었다. 병합되고 dev 배포가 Synced·Healthy가 되면 새 메시지로 승격을 다시 요청하라고 알린다")


def open_promotion_pr(args: Dict[str, Any], **_kw: Any) -> str:
    goal, want = args.get("goal", ""), str(args.get("sha") or "").strip().lower()
    tool = "ops_github_open_promotion_pr"
    rid, data, err = _request(args, KIND_PROMOTE)
    if err:
        return err
    if want and not (7 <= len(want) <= 40 and all(c in "0123456789abcdef" for c in want)):
        return _rejected(rid, [_f("G2", "sha", "커밋은 16진수 7~40자", None)], goal, tool)
    try:
        try:
            argo = argo_view()
        except Exception as e:
            return _rejected(rid, [_f("G2", "argocd", f"dev 배포 상태를 읽지 못함({type(e).__name__}). 검증 근거 없이 승격하지 않음", None)],
                             goal, tool)
        sha = argo["revision"]
        found = []
        if argo["target"] != DEV:
            found.append(_f("G2", "argocd", f"Argo CD 앱이 dev가 아닌 {argo['target']}를 따라감", None))
        if argo["sync"] != "Synced" or argo["health"] != "Healthy":
            found.append(_f("G2", "argocd", f"dev 배포가 아직 검증되지 않음({argo['sync']}·{argo['health']}). Synced·Healthy가 된 뒤 다시 요청",
                            "Synced·Healthy"))
        if not (len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)):
            found.append(_f("G2", "argocd", "배포 커밋을 알 수 없음", None))
        elif want and not sha.startswith(want):
            found.append(_f("G2", "sha", f"요청한 커밋은 지금 dev 배포 커밋({sha[:7]})이 아님. 배포·검증된 커밋만 승격", sha[:7]))
        if found:
            return _rejected(rid, found, goal, tool)
        if not _contains(DEV, sha):
            return _rejected(rid, [_f("S6", "sha", f"{sha[:7]}이 dev 브랜치에 없음", None)], goal, tool)
        st, cmp = ghapp.api("GET", f"/repos/{{repo}}/compare/{BASE}...{sha}")
        if st != 200:
            return _err("github", f"main과 비교하지 못함(HTTP {st})")
        if cmp.get("status") == "diverged":
            return _open_sync_pr(rid, sha, goal)
        if int(cmp.get("ahead_by", 0)) == 0:
            return _err("no_change", f"dev {sha[:7]}의 내용이 이미 main에 있음. 승격할 것이 없음", sha=sha[:7])
        files, commits = cmp.get("files") or [], cmp.get("commits") or []
        if len(files) >= MAX_PROMOTE_FILES:
            return _rejected(rid, [_f("G2", "files", f"바뀐 파일이 {len(files)}개라 한 번에 검사할 수 없음. 나눠서 승격", MAX_PROMOTE_FILES)],
                             goal, tool)
        cat = load_catalog()
        found = promote_findings(cat, files)
        if any(LOKI_FILE in (f.get("filename"), f.get("previous_filename")) for f in files):
            # 승격에 실린 증설은 확인 요청서가 없어 정말 커졌는지 아무도 보지 않는다(6단계-3h)
            found.append(_f("P2", LOKI_FILE, "Loki 볼륨 값은 승격으로 바꾸지 않는다. dev의 값을 main과 같게 되돌린 뒤 다시 승격", None))
        if found:
            return _promote_rejected(rid, found, goal)
        branch = f"promote/{rid}-{sha[:7]}"
        st, _ = ghapp.api("POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        if st != 201:
            return _err("github", f"승격 브랜치를 만들지 못함(HTTP {st}). 같은 커밋의 승격 PR이 이미 있을 수 있음")
        st, pr = ghapp.api("POST", "/repos/{repo}/pulls", {
            "title": f"[ops] 승격 dev {sha[:7]} → main · {rid}", "head": branch, "base": BASE,
            "body": promote_body(rid, sha, argo, commits, files)})
        if st != 201:
            ghapp.api("DELETE", f"/repos/{{repo}}/git/refs/heads/{branch}")
            return _err("github", f"PR을 열지 못함(HTTP {st})")
    except Exception as e:
        return _err("unavailable", f"GitHub 작업 실패({type(e).__name__}: {str(e)[:120]})")

    def fn(d):
        d["kind"] = KIND_PROMOTE
        d["state"] = "running"
        d["change"] = {"pr": pr["number"], "url": pr["html_url"], "branch": branch, "promote": True, "sha": sha,
                       "files": len(files), "commits": len(commits), "revisions": 0, "opened_kst": ledger.kst()}
        waits.start(d, "checks", CHECKS_WAIT_MIN)
        tools._step(d, tool, goal, f"승격 PR #{pr['number']} 열림(dev {sha[:7]})")
    ledger.update(rid, fn)
    return _ok(request_id=rid, pr=pr["number"], url=pr["html_url"], status="checks_pending", sha=sha[:7],
               commits=len(commits), files=len(files), argocd={k: argo[k] for k in ("sync", "health", "synced_kst")},
               approval="소유자 승인 필요(자동 병합 대상 아님)", apply="main 병합까지. EKS 반영은 6단계",
               next="검사(1~3분)가 끝나면 ops-report 이어보기로 ops_github_pr_status를 부른다")


def close_for_cancel(d: Dict[str, Any]) -> Optional[int]:
    """요청 취소 때 이 요청이 연 PR이 아직 열려 있으면 닫는다(병합된 것은 그대로). 닫은 PR 번호."""
    ch = d.get("change") or {}
    if not ch.get("pr"):
        return None
    try:
        st, pr = ghapp.api("GET", f"/repos/{{repo}}/pulls/{ch['pr']}")
        if st == 200 and pr.get("state") == "open":
            st, _ = ghapp.api("PATCH", f"/repos/{{repo}}/pulls/{ch['pr']}", {"state": "closed"})
            return ch["pr"] if st == 200 else None
    except Exception:
        return None
    return None


# ---------- 스키마 ----------
_CHANGES = {"type": "object", "description": "바꿀 키와 새 값(카탈로그에 있는 키만). 예: {\"rds_allocated_storage\": 30}",
            "additionalProperties": {"type": ["string", "integer", "number", "boolean"]}}

TOOLS = [
    ("ops_github_open_value_pr", tools._schema(
        "ops_github_open_value_pr",
        "카탈로그(ops/catalog.yaml)에 있는 값 파일의 값을 바꾸는 PR을 플랫폼 main에 연다. 카탈로그 밖 경로·키·범위는 열기 전에 "
        "거절하고 findings(rule·field·reason·allowed)를 돌려준다. 병합은 사람이 한다. EKS Loki 볼륨은 알람의 자동 사슬만 늘린다. 알람 값은 병합 뒤 pr_status가 dev 맞추기 PR을 연다.",
        {"file": {"type": "string", "description": "값 파일 경로. terraform/surface.auto.tfvars.json(RDS 인스턴스 종류·저장공간) 또는 "
                                                 "url-shortener/url-shortener-chart/ops-alerts.json(앱 알람 기준값·지속 시간, 병합 뒤 dev 맞추기 PR)"},
         "changes": _CHANGES},
        required=("file", "changes", "goal")), open_value_pr, "🔧"),
    ("ops_github_open_dns_pr", tools._schema(
        "ops_github_open_dns_pr",
        f"하위 존 {DNS_ZONE}의 DNS 레코드를 추가·변경(set)·삭제(delete)하는 PR을 플랫폼 main에 연다(4단계 DNS). 이름은 하위 존 안의 "
        "상대 이름(status → status.ops.bidservice.store). 종류는 TXT·CNAME(.bidservice.store로 끝나는 호스트)·A(별칭 traefik-nlb만). "
        "검사 통과 뒤 자동 병합되고, 실제 레코드는 apply 승인 카드에서 사람이 dns-apply를 승인해야 바뀐다.",
        {"set": {"type": "object", "description": "추가·변경할 레코드. 예: {\"status\": {\"type\": \"TXT\", \"value\": \"hello\", \"ttl\": 300}}",
                 "additionalProperties": {"type": "object", "properties": {
                     "type": {"type": "string", "enum": ["A", "CNAME", "TXT"]}, "value": {"type": "string"},
                     "ttl": {"type": "integer"}}, "required": ["type", "value"]}},
         "delete": {"type": "array", "items": {"type": "string"}, "description": "지울 레코드 이름"},
         "then": {"type": "object", "description": "요청자가 DNS 반영 뒤 이어서 할 서버 작업을 말했을 때만. 정해진 후속 작업 playbook만"
                                                  "(지금은 noop). 예: {\"playbook\": \"noop\"}. 요청자가 말하지 않은 작업·인자를 지어내지 않는다",
                  "properties": {"playbook": {"type": "string"}, "args": {"type": "object"}}, "required": ["playbook"]}},
        required=("goal",)), open_dns_pr, "🔧"),
    ("ops_github_pr_status", tools._schema(
        "ops_github_pr_status",
        "이 요청 PR의 필수 검사(ops-scope·ops-check·C03)·비용 등급·거절 이유·병합 여부를 조회한다. 병합·닫힘·3회째 거절이면 요청을 닫는다.",
        {"pr": {"type": "integer"}}, required=("pr", "goal")), pr_status, "🔧"),
    ("ops_github_revise_pr", tools._schema(
        "ops_github_revise_pr",
        f"검사가 거절한 PR의 값을 고쳐 다시 낸다({MAX_REVISIONS}회까지). changes는 main 대비 이 요청에서 바꿀 키 전체.",
        {"pr": {"type": "integer"}, "changes": _CHANGES}, required=("pr", "changes", "goal")), revise_pr, "🔧"),
    ("ops_github_open_revert_pr", tools._schema(
        "ops_github_open_revert_pr",
        "AI가 연 값 PR 중 main에 병합된 것을 이전 값으로 되돌리는 PR을 연다. 줄일 수 없는 값(reversible:false)은 거절.",
        {"source_pr": {"type": "integer", "description": "되돌릴 병합된 PR 번호"}}, required=("source_pr", "goal")),
     open_revert_pr, "🔧"),
    ("ops_github_open_promotion_pr", tools._schema(
        "ops_github_open_promotion_pr",
        "minikube Argo CD가 dev에서 Synced·Healthy로 배포한 커밋을 main으로 올리는 승격 PR을 연다(그 커밋 그대로, 새 커밋 없음). "
        "dev에 없는 커밋·검증 안 된 배포·금지 경로가 있으면 열기 전에 거절. 병합은 사람이 한다.",
        {"sha": {"type": "string", "description": "요청자가 커밋을 말했을 때만(7~40자). 없으면 지금 dev 배포 커밋"}},
        required=("goal",)), open_promotion_pr, "🔧"),
]
