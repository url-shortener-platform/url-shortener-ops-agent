#!/usr/bin/env python3
"""핵심 인프라 terraform apply(6단계-3c, 실행 흐름 "스냅샷→apply→SHA 상태 기록"). 사용자 터미널에서만 돌린다.

  bin/ops-apply.sh --tfdir <플랫폼 저장소>/terraform [--profile P] [--new-state]

순서:
  0 다음이 있으면 명령 0: terraform 동작을 바꾸는 환경 변수(TF_CLI_ARGS*·TF_DATA_DIR·TF_WORKSPACE, provider 리전 덮어쓰기)나
    default가 아닌 workspace(ops-power down과 같은 tf_overrides), CLI 설정 바꾸기(TF_CLI_CONFIG_FILE·TERRAFORM_CONFIG:
    dev_overrides로 provider를 바꿈), git 저장소 위치·색인·설정을 바꾸는 GIT_DIR·GIT_WORK_TREE·GIT_INDEX_FILE·GIT_CONFIG* 등.
    그 밖의 TF_VAR_*는 이름만 알린다.
  1 가드(bin/aws-guard.py tf): 계정이 남겨 둘 것 목록의 계정인지, backend가 practice인지, TF_VAR_environment=practice인지,
    AWS_PROFILE이 --profile과 같은지. 이어서 클러스터 신원(aws-guard.py cluster): 로그인한 IAM 사용자가 terraform 입력의
    클러스터 관리자와 같은지. 만든 뒤에 알면 up이 거부되는 동안 비용이 나간다. 아니면 명령 0.
  2 SHA: 다음이 모두 맞아야 한다. 하나라도 아니면 apply 0.
    - tfdir이 플랫폼 저장소의 terraform/ 폴더이고, origin이 GitHub url-shortener-platform/url-shortener-eks-platform(앞까지 고정)
    - main 브랜치이고, terraform/ 아래에 커밋 안 된 변경·새 파일이 없다
    - git이 변경을 보지 않게 표시한 파일(assume-unchanged·skip-worktree)이 없다
    - terraform/ 바로 아래에 gitignore된 .tf·.tf.json이 없다(terraform은 읽지만 git은 모른다)
    - 로컬 HEAD가 GitHub main과 같고, 그 SHA가 main에 병합된 PR의 병합 SHA이며, 병합한 쪽이 사람(User)이다
  3 state 스냅샷: terraform state pull → aws/tf-snapshots/<UTC>-<SHA 12>-s<serial>.tfstate(폴더 700·파일 600, 원자적 쓰기,
    다시 읽어 sha256 대조). 최근 10개만 남긴다. 실패하거나 비었으면 apply 0(처음 만드는 backend만 --new-state로 넘김).
    화면에는 내용을 내지 않는다.
  4 plan을 aws/tf-plans/<SHA 12>-<PID>.tfplan에 저장(-detailed-exitcode, 사용자 화면에 그대로) → plan 파일 sha256을 잰다 →
    작업 트리를 다시 본다(2의 로컬 검사, HEAD 그대로) → 요약(생성·변경·교체·삭제, state에서 뺌·가져옴·옮김 개수, 지우거나
    교체하거나 빼는 주소) → 터미널(TTY)에서 yes 입력. 파이프·에이전트 입력은 받지 않는다.
    저장한 plan을 apply하므로 terraform은 다시 묻지 않는다. 그래서 이 yes가 확인 단계이고, -auto-approve는 쓰지 않는다.
  5 apply 직전에 plan 파일 sha256과 state(serial·lineage)가 그대로인지 다시 본다. 켜진 세션이 없으면 세션 시작 시각을 남긴다
    (비용은 apply부터, 3:30 철거 기준). apply 동안 caffeinate -w로 잠자기를 막는다. Ctrl-C는 terraform만 받는다(정리하며 멈춤).
  6 apply가 끝나면 그 SHA에 커밋 상태 ops-apply/core=success(T1·C3 완료 신호: 터미널 apply의 적용 리비전).
변경 없음(plan 종료 코드 0)이면 확인·apply를 건너뛰고 6만 한다. 상태 기록이 실패한 뒤 다시 돌리는 경로다.
apply가 실패하면 상태를 남기지 않는다(서버 작업 0회). plan 파일(비밀값이 들어 있음)은 끝날 때·SIGTERM·SIGHUP 때 지우고,
다음 실행이 죽은 실행의 것을 지운다. 종료 코드: 0 끝, 1 막음·실패, 3 설정 오류.
git 밖 terraform.tfvars(gitignore)와 TF_VAR_*도 plan에 들어간다. 커밋 상태는 저장소 SHA만 가리킨다(알림 줄을 보인다).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import signal
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

HERE = Path(__file__).resolve().parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


power = _load("ops_power", "ops-power.py")
guard, evidence, Stop = power.guard, power.evidence, power.Stop
SNAPS = power.AWSDIR / "tf-snapshots"
PLANS = power.AWSDIR / "tf-plans"
SNAP_KEEP = 10
PLATFORM = "url-shortener-platform/url-shortener-eks-platform"     # bin/check-apps.py·check-exec.py와 같은 값
STATUS_CONTEXT = "ops-apply/core"
GITHUB_REMOTE = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
           "GIT_COMMON_DIR", "GIT_NAMESPACE")
TF_CONFIG_ENV = ("TF_CLI_CONFIG_FILE", "TERRAFORM_CONFIG")
TF_VAR_GUARDED = ("TF_VAR_environment", "TF_VAR_aws_region")        # 가드·tf_overrides가 따로 본다
SHA = re.compile(r"[0-9a-f]{40}")
SHOW_ADDR = 15

Runner = Callable[..., Tuple[int, str, str]]


def tty_input(prompt: str) -> str:
    """확인은 사람이 보는 터미널에서만 받는다(echo yes | … 같은 파이프·에이전트 실행을 막는다)."""
    if not sys.stdin.isatty():
        raise Stop(1, "막음: 확인 입력은 터미널(TTY)에서만 받는다. 파이프·에이전트로는 apply하지 않았다")
    return input(prompt)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Applier:
    def __init__(self, profile: str, run: Runner = power.run_cmd, out=print, ask: Callable[[str], str] = tty_input,
                 now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc),
                 spawn: power.Spawn = power.spawn_detached):
        self.profile, self.run, self.out, self.ask, self.now, self.spawn = profile, run, out, ask, now, spawn
        self.mask = evidence.Masker(power.accounts())

    def tf(self, tfdir: str, *args: str) -> List[str]:
        return ["terraform", f"-chdir={tfdir}", *args]

    def git(self, top: str, *args: str) -> Tuple[int, str]:
        rc, so, _ = self.run(["git", "-C", top, *args])
        return rc, so.strip()

    def gh_json(self, what: str, path: str):
        rc, so, se = self.run(["gh", "api", path])
        if rc != 0:
            raise Stop(1, f"막음: GitHub {what} 조회 실패({power._last(se)}). gh auth status 확인")
        try:
            return json.loads(so or "null")
        except ValueError:
            raise Stop(1, f"막음: GitHub {what} 결과가 JSON이 아니다")

    # ── 0 ────────────────────────────────────────────────
    @staticmethod
    def overrides() -> List[str]:
        """apply 대상·입력을 SHA 밖에서 바꾸는 환경 변수 이름(값은 출력하지 않는다)."""
        return sorted(k for k, v in os.environ.items() if v and (
            k in GIT_ENV or k.startswith("GIT_CONFIG") or k in TF_CONFIG_ENV))

    # ── 2 SHA ─────────────────────────────────────────────
    def local(self, tfdir: str) -> Tuple[str, str]:
        """(저장소 최상위, HEAD). 로컬 작업 트리가 HEAD 그대로인지 본다. plan 뒤에 한 번 더 부른다."""
        rc, top = self.git(tfdir, "rev-parse", "--show-toplevel")
        if rc != 0 or not top:
            raise Stop(3, "막음: tfdir이 git 저장소 안이 아니다")
        tf = Path(tfdir).resolve()
        if tf != Path(top).resolve() / "terraform":
            raise Stop(3, "막음: 핵심 인프라 폴더(플랫폼 저장소의 terraform/)만 다룬다. 상태 이름이 ops-apply/core이기 때문")
        rc, branch = self.git(top, "rev-parse", "--abbrev-ref", "HEAD")
        if rc != 0 or branch != "main":
            raise Stop(1, f"막음: main 브랜치가 아니다({branch or '?'}). git switch main && git pull --ff-only")
        rc, dirty = self.git(top, "status", "--porcelain", "--untracked-files=all", "--", str(tf))
        if rc != 0:
            raise Stop(1, "막음: git status 실패")
        if dirty:
            raise Stop(1, f"막음: terraform/ 아래에 커밋 안 된 변경·새 파일이 있다({len(dirty.splitlines())}개). "
                          f"apply할 파일이 SHA와 달라진다")
        rc, flags = self.git(top, "ls-files", "-v", "--", str(tf))
        hidden = [ln for ln in flags.splitlines() if ln and (ln[0].islower() or ln[0] == "S")]
        if rc != 0 or hidden:
            raise Stop(1, f"막음: git이 변경을 보지 않게 표시한 파일이 있다(assume-unchanged·skip-worktree {len(hidden)}개). "
                          f"git update-index --no-assume-unchanged --no-skip-worktree로 풀고 다시" if rc == 0
                          else "막음: git ls-files 실패")
        rc, ign = self.git(top, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "--", str(tf))
        rel = tf.relative_to(Path(top).resolve())
        loaded = [p for p in ign.splitlines() if Path(p).parent == rel and p.endswith((".tf", ".tf.json"))]
        if rc != 0 or loaded:
            raise Stop(1, f"막음: terraform/에 gitignore된 설정 파일이 있다({', '.join(Path(p).name for p in loaded[:5])}). "
                          f"terraform은 읽지만 SHA에 없다" if rc == 0 else "막음: git ls-files(무시된 파일) 실패")
        rc, head = self.git(top, "rev-parse", "HEAD")
        if rc != 0 or not SHA.fullmatch(head):
            raise Stop(1, "막음: HEAD SHA를 읽지 못했다")
        return top, head

    def revision(self, tfdir: str) -> Tuple[str, str]:
        """(owner/repo, SHA). 적용할 파일이 사람이 병합한 PR의 main SHA 그대로인지 본다."""
        top, head = self.local(tfdir)
        rc, url = self.git(top, "remote", "get-url", "origin")
        m = GITHUB_REMOTE.match(url) if rc == 0 else None
        if not m or m.group(1).lower() != PLATFORM:
            raise Stop(3, f"막음: origin이 GitHub {PLATFORM}가 아니다(포크·다른 호스트 거부)")
        repo = PLATFORM
        main = str((self.gh_json("main", f"repos/{repo}/commits/main") or {}).get("sha") or "")
        if head != main:
            raise Stop(1, f"막음: 로컬 HEAD({head[:12]})가 GitHub main({main[:12] or '?'})과 다르다. git pull --ff-only 뒤 다시")
        pulls = self.gh_json("병합 PR", f"repos/{repo}/commits/{head}/pulls") or []
        cand = [p for p in pulls if isinstance(p, dict) and p.get("merged_at") and p.get("merge_commit_sha") == head
                and (p.get("base") or {}).get("ref") == "main"]
        if not cand:
            raise Stop(1, f"막음: {head[:12]}은(는) main에 병합된 PR의 병합 SHA가 아니다(사람 PR 병합만 apply)")
        num = cand[0].get("number")
        pr = self.gh_json("PR", f"repos/{repo}/pulls/{num}") or {}
        if not (pr.get("merged") is True and pr.get("merge_commit_sha") == head
                and (pr.get("merged_by") or {}).get("type") == "User"):
            raise Stop(1, f"막음: PR #{num}을(를) 병합한 쪽이 사람(User)이 아니거나 병합 정보가 맞지 않는다")
        self.out(f"통과: {repo} main {head[:12]} = PR #{num} 병합(사람)")
        return repo, head

    # ── 3 스냅샷 ───────────────────────────────────────────
    def pull(self, tfdir: str) -> Tuple[str, Tuple[int, str], int]:
        """(state 본문, (serial, lineage), 자원 수). 빈 state는 ('', (0, ''), 0).
        state 객체가 아직 없을 때 Terraform 1.14.7은 빈 출력이 아니라 serial 0·lineage ""·자원 0·출력값 0인 틀을 낸다
        (12-23 S3 backend 실측). 이 틀과 똑같을 때만 빈 state로 보고, lineage만 빈 다른 꼴은 막는다."""
        rc, so, se = self.run(self.tf(tfdir, "state", "pull"))
        if rc != 0:
            raise Stop(1, f"막음: state pull 실패({power._last(se)}). apply하지 않았다")
        if not so.strip():
            return "", (0, ""), 0
        try:
            st = json.loads(so)
            meta, n = (int(st["serial"]), str(st["lineage"])), len(st.get("resources") or [])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Stop(1, "막음: state pull 결과가 terraform state가 아니다. apply하지 않았다")
        if meta == (0, "") and st.get("resources") == [] and st.get("outputs") == {}:
            return "", meta, 0
        if not meta[1]:
            raise Stop(1, "막음: state에 lineage가 없다. apply하지 않았다")
        return so, meta, n

    def snapshot(self, tfdir: str, sha: str, new_state: bool) -> Tuple[Path, Tuple[int, str]]:
        body, meta, n = self.pull(tfdir)
        stamp = self.now().strftime("%Y%m%dT%H%M%SZ")
        if not body:
            if not new_state:
                raise Stop(1, "막음: state가 비었다. backend key를 확인한다. 처음 만드는 backend면 --new-state")
            path, note = SNAPS / f"{stamp}-{sha[:12]}-empty.tfstate", "빈 state(--new-state)"
        else:
            path, note = SNAPS / f"{stamp}-{sha[:12]}-s{meta[0]}.tfstate", f"serial {meta[0]}, 자원 {n}개"
        power.write_private(path, body)
        try:
            same = hashlib.sha256(path.read_bytes()).hexdigest() == hashlib.sha256(body.encode()).hexdigest()
        except OSError as e:
            raise Stop(1, f"막음: 스냅샷을 다시 읽지 못했다({type(e).__name__}). apply하지 않았다")
        if not same:
            raise Stop(1, "막음: 스냅샷을 다시 읽어 보니 내용이 다르다. apply하지 않았다")
        old = sorted(SNAPS.glob("*.tfstate"))[:-SNAP_KEEP]
        for f in old:
            f.unlink(missing_ok=True)
        self.out(f"통과: state 스냅샷 {path.name}({note})" + (f", 오래된 스냅샷 {len(old)}개 지움" if old else ""))
        return path, meta

    # ── 4 plan ────────────────────────────────────────────
    def plan_path(self, sha: str) -> Path:
        """plan 폴더(700, 링크 거부)를 열고, 죽은 실행이 남긴 plan을 지운 뒤 이 실행의 이름을 돌려준다."""
        os.close(power.open_private_dir(PLANS))
        for f in PLANS.glob("*.tfplan"):
            tail = f.stem.rsplit("-", 1)[-1]
            if not tail.isdigit() or (int(tail) != os.getpid() and not _alive(int(tail))):
                f.unlink(missing_ok=True)
        return PLANS / f"{sha[:12]}-{os.getpid()}.tfplan"

    def summarize(self, tfdir: str, plan: Path) -> None:
        rc, so, se = self.run(self.tf(tfdir, "show", "-json", str(plan)))
        if rc != 0:
            raise Stop(1, f"막음: plan 요약 실패({power._last(se)}). apply하지 않았다")
        try:
            changes = json.loads(so).get("resource_changes") or []
        except (ValueError, AttributeError):
            raise Stop(1, "막음: plan 요약 결과가 JSON이 아니다. apply하지 않았다")
        count = {"생성": 0, "변경": 0, "교체": 0, "삭제": 0}
        extra = {"state에서 뺌": 0, "가져옴": 0, "옮김": 0}
        gone = []
        for c in changes:
            ch = c.get("change") or {}
            acts = sorted(ch.get("actions") or [])
            addr = self.mask(str(c.get("address") or "?"))
            if acts == ["create"]:
                count["생성"] += 1
            elif acts == ["update"]:
                count["변경"] += 1
            elif acts == ["delete"]:
                count["삭제"] += 1
                gone.append(addr)
            elif acts == ["create", "delete"]:
                count["교체"] += 1
                gone.append(f"{addr}(교체)")
            elif "forget" in acts:
                extra["state에서 뺌"] += 1
                gone.append(f"{addr}(state에서만 뺌)")
            if ch.get("importing"):
                extra["가져옴"] += 1
            if c.get("previous_address"):
                extra["옮김"] += 1
        self.out("plan 요약: " + " · ".join(f"{k} {v}" for k, v in count.items())
                 + "".join(f" · {k} {v}" for k, v in extra.items() if v))
        if gone:
            more = f" …외 {len(gone) - SHOW_ADDR}" if len(gone) > SHOW_ADDR else ""
            self.out(f"주의: 지우거나 교체하거나 state에서 빼는 것 {len(gone)}개: {', '.join(gone[:SHOW_ADDR])}{more}")

    def confirm(self) -> None:
        try:
            ans = self.ask("위 plan을 그대로 적용하려면 yes 입력: ").strip()
        except EOFError:
            ans = ""
        if ans != "yes":
            raise Stop(1, "막음: yes가 아니다. 아무것도 바꾸지 않았다")

    # ── 5·6 ───────────────────────────────────────────────
    def keep_awake(self) -> None:
        try:
            self.spawn([*power.CAFFEINATE, "-w", str(os.getpid())])    # 이 스크립트가 끝나면 함께 끝난다
        except OSError as e:
            self.out(f"경고: 잠자기 막기(caffeinate) 시작 실패({type(e).__name__}). apply 동안 노트북이 잠들지 않게 둔다")

    def start_session(self) -> None:
        p = power.Power(self.profile, run=self.run, out=self.out, now=self.now)
        if not p.active_start():
            power.write_private(power.SESSION, json.dumps({"started": self.now().isoformat()}))
            self.out("통과: 세션 시작 시각 기록(비용은 apply부터)")

    def record(self, repo: str, sha: str) -> None:
        desc = f"terraform apply 끝(practice, {self.now().astimezone(power.KST):%m-%d %H:%M} KST)"
        rc, _, se = self.run(["gh", "api", "-X", "POST", f"repos/{repo}/statuses/{sha}", "-f", "state=success",
                              "-f", f"context={STATUS_CONTEXT}", "-f", f"description={desc}"])
        if rc != 0:
            raise Stop(1, f"막음: apply는 끝났지만 커밋 상태 기록 실패({power._last(se)}). 다시 돌리면 plan 변경 없음 → "
                          f"상태만 기록한다")
        self.out(f"통과: 커밋 상태 {STATUS_CONTEXT}=success → {sha[:12]}")

    def apply(self, tfdir: str, new_state: bool = False, who=None, arn=None) -> int:
        bad = sorted(set(power.tf_overrides(tfdir) + self.overrides()))     # 두 검사가 겹치는 이름은 한 번만
        if bad:
            self.out(f"막음: apply 대상·입력을 바꾸는 설정이 있다({', '.join(bad)}). 빼고 다시 돌린다"
                     f"(state·provider·저장소 판단이나 yes 확인이 바뀔 수 있음)")
            return 3
        code, lines = guard.check_tf(tfdir, self.profile, **({"who": who} if who else {}))
        for ln in lines:
            self.out(ln)
        if code != 0:
            return code
        code, lines = guard.check_cluster(guard.K8S_PROFILE, tfdir, **({"who": arn} if arn else {}))
        for ln in lines:
            self.out(ln)
        if code != 0:
            return code
        env = {"TF_VAR_environment": "practice"}
        plan: Optional[Path] = None
        try:
            repo, sha = self.revision(tfdir)
            snap, meta = self.snapshot(tfdir, sha, new_state)
            if (Path(tfdir) / "terraform.tfvars").exists():
                self.out("알림: terraform.tfvars(git 밖)의 값도 plan에 들어간다. 커밋 상태는 저장소 SHA만 가리킨다")
            tfvars = sorted(k for k in os.environ if k.startswith("TF_VAR_") and k not in TF_VAR_GUARDED)
            if tfvars:
                self.out(f"알림: 환경 변수 값도 plan에 들어간다({', '.join(tfvars)}). 커밋 상태는 저장소 SHA만 가리킨다")
            self.keep_awake()
            plan = self.plan_path(sha)
            self.out(f"terraform plan 시작({tfdir})")
            rc, _, _ = self.run(self.tf(tfdir, "plan", "-input=false", "-detailed-exitcode", f"-out={plan}"),
                                interactive=True, env=env)
            if rc not in (0, 2) or not plan.exists():
                raise Stop(1, f"막음: plan 실패(종료 코드 {rc}). apply하지 않았다")
            os.chmod(plan, 0o600)
            digest = hashlib.sha256(plan.read_bytes()).hexdigest()
            if self.local(tfdir)[1] != sha:
                raise Stop(1, "막음: plan 동안 HEAD가 바뀌었다. 다시 돌린다")
            if rc == 0:
                self.out("plan: 변경 없음. apply를 건너뛰고 커밋 상태만 기록한다")
            else:
                self.summarize(tfdir, plan)
                self.confirm()
                if hashlib.sha256(plan.read_bytes()).hexdigest() != digest:
                    raise Stop(1, "막음: 확인한 뒤 plan 파일이 바뀌었다. 아무것도 바꾸지 않았다")
                if self.pull(tfdir)[1] != meta:
                    raise Stop(1, "막음: 스냅샷 뒤에 state가 바뀌었다(다른 apply가 있었나). 아무것도 바꾸지 않았다. 다시 돌린다")
                self.start_session()
                self.out("terraform apply 시작(저장한 plan)")
                rc, _, _ = self.run(self.tf(tfdir, "apply", "-input=false", str(plan)), interactive=True, env=env)
                if rc != 0:
                    raise Stop(1, f"막음: apply 실패(종료 코드 {rc}). 커밋 상태는 남기지 않았다. apply 전 state: {snap.name}. "
                                  f"고친 뒤 다시 돌린다")
            self.record(repo, sha)
        except Stop as s:
            self.out(str(s))
            return s.code
        except OSError as e:
            self.out(f"막음: 로컬 파일 처리 실패({type(e).__name__}). apply 전이면 바뀐 것 없음, 아니면 위 출력 확인")
            return 1
        finally:
            if plan is not None:
                plan.unlink(missing_ok=True)
        self.out("판정: apply 끝")
        return 0


def main(argv=None, applier: Optional[Applier] = None, who=None, arn=None) -> int:
    ap = argparse.ArgumentParser(description="핵심 인프라 terraform apply(사용자 터미널 전용)")
    ap.add_argument("--tfdir", required=True)
    ap.add_argument("--profile", default=os.environ.get("AWS_PROFILE") or guard.DEFAULT_PROFILE)
    ap.add_argument("--new-state", action="store_true", help="state가 비어 있어도 진행(처음 만드는 backend만)")
    a = ap.parse_args(argv)
    p = applier or Applier(a.profile)
    p.profile = a.profile
    return p.apply(a.tfdir, a.new_state, who, arn)


def _terminate(signum, _frame):
    raise SystemExit(128 + signum)        # finally가 돌아 plan 파일·임시 파일을 지운다


if __name__ == "__main__":
    for _s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(_s, _terminate)
    sys.exit(main())
