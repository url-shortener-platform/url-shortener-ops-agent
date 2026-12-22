"""3단계-1 러너: Hermes와의 경계 판정(check-boundary judge_runners)과 시작기의 컨테이너 설정."""
from __future__ import annotations

import copy
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_boundary_runner_test", ROOT / "bin" / "check-boundary.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)
sys.path.insert(0, str(ROOT / "runner"))
import launcher  # noqa: E402

RDIR = Path("/tmp/ops-agent-test/runner")
HERMES = {"Mounts": [{"Source": "/tmp/ops-agent-test/hermes-data", "Destination": "/opt/data"}],
          "NetworkSettings": {"Networks": {"ops-agent-net": {}, "ops-lab": {}}},
          "Config": {"Env": ["PATH=/usr/bin", "OPS_AUDIT_SINK=sink:1"]}}
RUNNER = {"Name": "/ops-runner-dev-act-1209170000",
          "Config": {"User": "1001:1001", "Env": ["ACTIONS_RUNNER_HOOK_JOB_STARTED=/run/ops/job-started.sh"]},
          "HostConfig": {"ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"],
                         "Privileged": False},
          "NetworkSettings": {"Networks": {"ops-runner-net": {}}},
          "Mounts": [{"Type": "bind", "Source": str(RDIR / "runs" / "ops-runner-dev-act-1209170000"),
                      "Destination": "/run/ops", "RW": False},
                     {"Type": "tmpfs", "Destination": "/tmp"}]}
NO = {"create serviceaccounts/token -n ops-runner": "no", "get secrets -n ops-runner": "no"}


def fails(rows):
    return [m for ok, m in rows if not ok]


class JudgeRunners(unittest.TestCase):
    def test_all_good(self):
        self.assertEqual(fails(cb.judge_runners(HERMES, [RUNNER], NO, RDIR)), [])

    def test_no_runner_is_not_failure(self):
        self.assertEqual(fails(cb.judge_runners(HERMES, [], NO, RDIR)), [])

    def test_hermes_reaches_runner_creds(self):
        h = copy.deepcopy(HERMES)
        h["Mounts"].append({"Source": str(RDIR / "runs"), "Destination": "/x"})
        self.assertTrue(any("자격증명 폴더" in m for m in fails(cb.judge_runners(h, [], NO, RDIR))))
        h = copy.deepcopy(HERMES)
        h["NetworkSettings"]["Networks"]["ops-runner-net"] = {}
        self.assertTrue(any("러너 네트워크" in m for m in fails(cb.judge_runners(h, [], NO, RDIR))))
        h = copy.deepcopy(HERMES)
        h["Config"]["Env"].append("KUBECONFIG=/x")
        self.assertTrue(any("kube 설정" in m for m in fails(cb.judge_runners(h, [], NO, RDIR))))
        yes = dict(NO, **{"create serviceaccounts/token -n ops-runner": "yes"})
        self.assertTrue(any("serviceaccounts/token" in m for m in fails(cb.judge_runners(HERMES, [], yes, RDIR))))

    def test_weak_runner_container(self):
        cases = [("Config", "User", "0"), ("Config", "Env", []), ("Config", "Env", ["ACTIONS_RUNNER_HOOK_JOB_STARTED=/tmp/x.sh"]), ("HostConfig", "ReadonlyRootfs", False), ("HostConfig", "CapDrop", []),
                 ("HostConfig", "SecurityOpt", []), ("HostConfig", "Privileged", True)]
        for sect, key, val in cases:
            r = copy.deepcopy(RUNNER)
            r[sect][key] = val
            self.assertTrue(fails(cb.judge_runners(HERMES, [r], NO, RDIR)), f"{key}={val}")
        r = copy.deepcopy(RUNNER)
        r["NetworkSettings"]["Networks"]["ops-lab"] = {}
        self.assertTrue(any("네트워크" in m for m in fails(cb.judge_runners(HERMES, [r], NO, RDIR))))
        r = copy.deepcopy(RUNNER)
        r["Mounts"].append({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock",
                            "RW": True})
        got = fails(cb.judge_runners(HERMES, [r], NO, RDIR))
        self.assertTrue(any("docker.sock" in m for m in got) and any("읽기 전용뿐" in m for m in got))


class JobStartedHook(unittest.TestCase):
    """6단계-3g 검토 3: 옛 브랜치의 ops-run을 부르면 뒤에 더한 검사 없이 lab을 조치할 수 있었다. 러너가 main이 아닌 job을 받지 않는다."""
    REPO = "url-shortener-platform/ops-exec"

    def code(self, ref="refs/heads/main", repo=REPO, wf="ops-run.yml", wf_ref=None, **drop):
        env = {"GITHUB_REF": ref, "GITHUB_REPOSITORY": repo,
               "GITHUB_WORKFLOW_REF": f"{repo}/.github/workflows/{wf}@{wf_ref or ref}"}
        env = {k: v for k, v in env.items() if k not in drop}
        return subprocess.run(["/bin/sh", str(ROOT / "runner" / launcher.HOOK)], env=env, capture_output=True).returncode

    def test_main_only(self):
        self.assertEqual((self.code(), self.code(wf="ops-runner-smoke.yml")), (0, 0))
        for kw in ({"ref": "refs/heads/stage5-6-cards"}, {"ref": "refs/tags/main"}, {"ref": "refs/heads/main2"}, {"ref": "refs/pull/1/merge"},
                   {"wf_ref": "refs/heads/stage5-6-cards"}, {"repo": "url-shortener-platform/other"}, {"repo": "evil/ops-exec"},
                   {"wf": "other.yml"}, {"ref": ""}, {"GITHUB_REF": 1}, {"GITHUB_REPOSITORY": 1}, {"GITHUB_WORKFLOW_REF": 1}):
            self.assertEqual(self.code(**kw), 1, kw)

    def test_runner_gets_the_hook_file(self):
        """파일이 없으면 러너가 job을 실패시킨다. 러너 폴더에 함께 넣고, 컨테이너가 그 경로를 가리키는지 본다."""
        src = (ROOT / "runner" / "launcher.py").read_text(encoding="utf-8")
        self.assertIn("write_private(run_dir / HOOK, ", src)
        a = launcher.docker_args("n", "dev-act", 7, Path("/tmp/r/x"))
        self.assertIn("ACTIONS_RUNNER_HOOK_JOB_STARTED=/run/ops/job-started.sh", a)
        self.assertEqual(a[a.index("ACTIONS_RUNNER_HOOK_JOB_STARTED=/run/ops/job-started.sh") - 1], "-e")


class LauncherArgs(unittest.TestCase):
    def test_container_is_locked_down(self):
        a = launcher.docker_args("ops-runner-dev-act-x", "dev-act", 7, Path("/tmp/r/x"))
        s = " ".join(a)
        for want in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--user 1001:1001",
                     "--network ops-runner-net", "--rm", "/tmp/r/x:/run/ops:ro", "--label ops-runner-id=7"):
            self.assertIn(want, s)
        self.assertNotIn("docker.sock", s)
        self.assertNotIn("--privileged", s)
        # JIT 설정 값은 명령줄(docker inspect에 남음)에 넣지 않고, 시작 스크립트가 연결된 파일에서 읽는다
        self.assertIn("--entrypoint /opt/ops-entry.sh", s)
        self.assertIn("--tmpfs /home/runner:", s)
        entry = (ROOT / "runner" / "ops-entry.sh").read_text(encoding="utf-8")
        self.assertIn('$(cat /run/ops/jit)', entry)

    def test_public_repo_group_refused(self):
        self.assertEqual(launcher.group_problems({"allows_public_repositories": False}), [])
        self.assertTrue(launcher.group_problems({"allows_public_repositories": True}))


if __name__ == "__main__":
    unittest.main()
