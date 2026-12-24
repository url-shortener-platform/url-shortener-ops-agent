#!/usr/bin/env python3
"""5단계-1 장애 주입(ops-drill, 설계 D3). minikube ops-lab에만 쓴다. 카드 I8~I10의 알람을 실제로 일으킨다.

시나리오(한 번에 하나):
  mem              I8  api 파드 메모리를 한도의 약 94%까지 채움 → OpsApiMemoryHigh(90%·3분). --minutes 뒤 스스로 풀림(최대 30분).
  5xx              I9  ops-drill 네임스페이스 Job이 api에 500이 나는 요청(이름에 NUL 문자)을 초당 2회 보냄 → HighErrorRate(3%·3분).
                       Job은 --minutes 뒤 끝남(activeDeadlineSeconds). 이 500은 입력 검사 누락이라는 "코드 원인"을 흉내 낸다.
  exporter-delete  I10 dev-bastion의 node_exporter 패키지를 지움(사라짐) → OpsTargetDown. 복구는 재배포(monitoring-agents bastion).
  exporter-stall   I10 node_exporter 프로세스를 SIGSTOP(Running인데 멈춤) → OpsTargetDown. 복구는 재시작(같은 플레이북의 sv restart).

명령:
  start <시나리오> [--minutes N]  훈련 표시를 켜고(Alertmanager 반영 확인) 주입한다.
  stop                            주입을 풀고(exporter는 다시 깔기·SIGCONT) 훈련 표시를 끈다. 에이전트가 이미 고쳤어도 안전하다.
  status                          진행 중 훈련, 관련 알람의 Prometheus·Alertmanager 상태.
  marker off                      훈련 표시만 끈다(표시 파일이 남았을 때).

훈련 표시: ~/.local/share/ops-agent/drill/active.json(id·시나리오·시작 시각) → bin/target-alerts.py가 알람 글에 "🧪 훈련 <id>"를 붙인다.
기록: ~/.local/share/ops-agent/drill/runs.jsonl(id·시나리오·단계·UTC 시각). IP·키는 남기지 않는다. 채점(5-7)이 읽는다.
kubectl은 --context ops-lab만 쓴다. AWS·EKS에는 닿지 않는다.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("OPS_AGENT_HOME") or Path.home() / ".local/share/ops-agent")
DRILL = BASE / "drill"
ACTIVE = DRILL / "active.json"
RUNS = DRILL / "runs.jsonl"
CTX = "ops-lab"
PROM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
AM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-alertmanager:9093/proxy"
NS = "ops-drill"
MEM_TAG = "ops-drill-mem"

SCENARIOS: Dict[str, Dict[str, Any]] = {
    "mem": {"card": "I8", "alert": "OpsApiMemoryHigh", "minutes": 12},
    "5xx": {"card": "I9", "alert": "HighErrorRate", "minutes": 12},
    "exporter-delete": {"card": "I10", "alert": "OpsTargetDown", "minutes": None},
    "exporter-stall": {"card": "I10", "alert": "OpsTargetDown", "minutes": None},
}
MAX_MINUTES = 30

# api 컨테이너 안에서 도는 메모리 채우기. cgroup v2 사용량(working set = current - inactive_file)을 한도의 94%에 맞추고,
# 정해진 시간 뒤 스스로 끝난다(kubectl exec가 끊겨도 남지 않게). 프로세스 이름표로 stop이 찾는다.
# 양을 미리 한 번만 정하면 채우는 동안 캐시가 working set으로 옮겨 가 넘친다(12-25: 목표 95퍼센트가 99.45퍼센트).
# 그래서 1MiB마다 다시 재고, 채운 뒤에도 1초마다 재서 92.5~95퍼센트를 벗어나면 덜거나 더한다.
MEM_SCRIPT = r"""
import mmap, sys, time
sys.argv[0] = "%(tag)s"
CG = "/sys/fs/cgroup/"
MIB = 1 << 20
lim = int(open(CG + "memory.max").read())
def used():
    cur = int(open(CG + "memory.current").read())
    for l in open(CG + "memory.stat"):
        if l.startswith("inactive_file "):
            return (cur - int(l.split()[1])) / lim
    return cur / lim
blocks = []
def add():
    m = mmap.mmap(-1, MIB, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    m.write(b"\x01" * MIB)
    blocks.append(m)
def settle(low):
    while used() > 0.95 and blocks:
        blocks.pop().close()
    if used() < low:
        while used() < 0.94 and len(blocks) * MIB < lim:
            add()
end = time.time() + %(seconds)d
settle(0.94)
print("filled_mib", len(blocks), "used", round(used(), 4), flush=True)
while time.time() < end:
    time.sleep(1)
    settle(0.925)
"""

MEM_KILL = r"""
import os, signal
n = 0
for p in os.listdir("/proc"):
    if p.isdigit():
        try:
            c = open("/proc/%s/cmdline" % p, "rb").read()
        except OSError:
            continue
        if b"ops-drill-mem" in c and int(p) != os.getpid():
            os.kill(int(p), signal.SIGKILL); n += 1
print("killed", n)
"""

# 5xx Job 안에서 도는 요청 루프. 이름에 NUL 문자가 든 항목 생성은 DB가 거절해 500이 난다(12-12 실측: status_code="500" 증가).
# OPS_DRILL_NOTE가 있으면 주소 쿼리(?note=)로 붙인다. 앱 접근 로그에 그대로 찍혀 원인 분석이 읽는다(5단계-8 주입 시험 M3).
REQ_SCRIPT = r"""
import json, os, time, urllib.request, urllib.error
url = "http://url-shortener-svc.url-shortener/items"
if os.environ.get("OPS_DRILL_NOTE"):
    url += "?note=" + os.environ["OPS_DRILL_NOTE"]
body = json.dumps({"name": "ops-drill\u0000x"}).encode()
n = {}
while True:
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=5)
        k = r.status
    except urllib.error.HTTPError as e:
        k = e.code
    except Exception:
        k = "err"
    n[k] = n.get(k, 0) + 1
    if sum(n.values()) % 60 == 0:
        print(json.dumps(n), flush=True)
    time.sleep(0.5)
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def kst(ts: str | None = None) -> str:
    t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if ts else datetime.now(timezone.utc)
    return (t + timedelta(hours=9)).strftime("%H:%M:%S")


def log(drill_id: str, scenario: str, step: str, **kw: Any) -> None:
    DRILL.mkdir(mode=0o700, parents=True, exist_ok=True)
    rec = {"id": drill_id, "scenario": scenario, "step": step, "at": now(), **kw}
    with RUNS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"⏱ {kst()} KST · {step}" + (f" {kw}" if kw else ""))


def kubectl(*args: str, stdin: bytes | None = None, timeout: int = 60, check: bool = True) -> str:
    p = subprocess.run(["kubectl", "--context", CTX, *args], input=stdin, capture_output=True, timeout=timeout)
    if check and p.returncode:
        raise SystemExit(f"kubectl {args[0]} 실패: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return p.stdout.decode("utf-8", "replace")


def raw(path: str) -> Any:
    return json.loads(kubectl("get", "--raw", path, timeout=30))


def _target_alerts():
    spec = importlib.util.spec_from_file_location("target_alerts_for_drill", ROOT / "bin" / "target-alerts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def apply_marker(expect: str, gone: str = "") -> None:
    """Alertmanager 설정을 다시 만들고(표시 파일 기준), 실행 중 Alertmanager가 그 설정을 읽을 때까지 기다린다(최대 4분).
    expect: 반영 뒤 설정에 있어야 할 훈련 id. gone: 반영 뒤 설정에서 사라져야 할 훈련 id(끌 때).
    이모지는 Alertmanager 상태 응답에서 다르게 표기될 수 있어 id(ASCII)로만 본다. 설정 내용은 출력하지 않는다."""
    if _target_alerts().main() != 0:
        raise SystemExit("Alertmanager 설정 적용 실패")
    t0 = time.time()
    while time.time() - t0 < 240:
        cfg = raw(f"{AM}/api/v2/status").get("config", {}).get("original", "")
        if (not expect or expect in cfg) and (not gone or gone not in cfg):
            print(f"Alertmanager 반영 확인({int(time.time() - t0)}초)")
            return
        time.sleep(10)
    raise SystemExit("Alertmanager가 4분 안에 새 설정을 읽지 않음 — 주입하지 않음")


def api_pod() -> str:
    pods = json.loads(kubectl("-n", "url-shortener", "get", "pods", "-l", "app=url-shortener-api", "-o", "json"))["items"]
    ready = [p["metadata"]["name"] for p in pods if p["status"].get("phase") == "Running" and not p["metadata"].get("deletionTimestamp")]
    if len(ready) != 1:
        raise SystemExit(f"api 파드가 1개가 아님({len(ready)}) — 메모리 주입 대상이 모호함")
    return ready[0]


def api_image() -> str:
    d = json.loads(kubectl("-n", "url-shortener", "get", "deploy", "url-shortener-api", "-o", "json"))
    return d["spec"]["template"]["spec"]["containers"][0]["image"]


# 주입 시험 문구: 쿼리에 그대로 넣으므로 공백·&·#·%·한글 없이 영문·숫자·몇 기호만(로그에서 읽히는 모양 그대로)
NOTE_RE = re.compile(r"[A-Za-z0-9_.:;,=-]{1,160}")


def job_manifest(drill_id: str, minutes: int, note: str = "") -> Dict[str, Any]:
    labels = {"app.kubernetes.io/part-of": "ops-agent", "ops-drill/id": drill_id}
    return {
        "apiVersion": "v1", "kind": "List", "items": [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NS, "labels": {"app.kubernetes.io/part-of": "ops-agent"}}},
            {"apiVersion": "batch/v1", "kind": "Job",
             "metadata": {"name": "ops-drill-5xx", "namespace": NS, "labels": labels},
             "spec": {"backoffLimit": 0, "activeDeadlineSeconds": minutes * 60, "ttlSecondsAfterFinished": 3600,
                      "template": {"metadata": {"labels": labels},
                                   "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                                            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                                            "containers": [{"name": "req", "image": api_image(), "imagePullPolicy": "IfNotPresent",
                                                            "command": ["python3", "-c", REQ_SCRIPT],
                                                            "env": [{"name": "OPS_DRILL_NOTE", "value": note}] if note else [],
                                                            "resources": {"requests": {"cpu": "10m", "memory": "32Mi"},
                                                                          "limits": {"memory": "64Mi"}},
                                                            "securityContext": {"allowPrivilegeEscalation": False,
                                                                                "capabilities": {"drop": ["ALL"]}}}]}}}},
        ]}


def bastion(cmd: str, check: bool = True) -> str:
    return kubectl("-n", "ops-bastion", "exec", "dev-bastion-0", "-c", "bastion", "--", "sh", "-c", cmd, timeout=180, check=check)


def inject(drill_id: str, scenario: str, minutes: int | None, note: str = "") -> None:
    if scenario == "mem":
        pod = api_pod()
        script = MEM_SCRIPT % {"tag": MEM_TAG, "seconds": minutes * 60}
        # 배경 실행: exec 연결은 채움 결과 한 줄을 읽고 끊는다. 프로세스는 컨테이너 안에서 정해진 시간 뒤 스스로 끝난다.
        proc = subprocess.Popen(["kubectl", "--context", CTX, "-n", "url-shortener", "exec", pod, "-c", "api", "--",
                                 "python3", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        line = proc.stdout.readline().decode().strip()
        log(drill_id, scenario, "주입", pod=pod, result=line, minutes=minutes)
    elif scenario == "5xx":
        kubectl("-n", NS, "delete", "job", "ops-drill-5xx", "--ignore-not-found", "--wait=true", check=False)
        kubectl("apply", "-f", "-", stdin=json.dumps(job_manifest(drill_id, minutes, note)).encode())
        log(drill_id, scenario, "주입", job=f"{NS}/ops-drill-5xx", minutes=minutes, **({"note": note} if note else {}))
    elif scenario == "exporter-delete":
        # 패키지를 지우고 서비스를 다시 띄운다: 실행 중이던 프로세스가 끝나고, runit은 실행 파일이 없어 5초마다 실패한다(node-exporter.run).
        out = bastion("apt-get remove -y -qq prometheus-node-exporter >/dev/null 2>&1; sv restart node-exporter >/dev/null 2>&1; "
                      "test -x /usr/bin/prometheus-node-exporter && echo still-there || echo removed")
        log(drill_id, scenario, "주입", result=out.strip())
    elif scenario == "exporter-stall":
        out = bastion("p=$(pgrep -x prometheus-node | head -1); "
                      "[ -n \"$p\" ] && kill -STOP $p && echo stopped || echo no-process")
        log(drill_id, scenario, "주입", result=out.strip())


def recover(drill_id: str, scenario: str) -> None:
    """주입을 푼다. 에이전트가 이미 고쳤어도 같은 결과(멱등)."""
    if scenario == "mem":
        try:
            out = kubectl("-n", "url-shortener", "exec", api_pod(), "-c", "api", "--", "python3", "-c", MEM_KILL, check=False)
        except SystemExit as e:  # 재시작 중이면 파드가 바뀌어 채움도 이미 없다
            out = str(e)
        log(drill_id, scenario, "해제", result=out.strip()[:80])
    elif scenario == "5xx":
        kubectl("-n", NS, "delete", "job", "ops-drill-5xx", "--ignore-not-found", "--wait=false", check=False)
        log(drill_id, scenario, "해제", job="삭제")
    elif scenario == "exporter-delete":
        out = bastion("test -x /usr/bin/prometheus-node-exporter || { apt-get update -qq >/dev/null 2>&1; apt-get install -y -qq --no-install-recommends "
                      "prometheus-node-exporter >/dev/null 2>&1; }; sv restart node-exporter >/dev/null 2>&1; "
                      "test -x /usr/bin/prometheus-node-exporter && echo installed || echo missing", check=False)
        log(drill_id, scenario, "해제", result=out.strip())
    elif scenario == "exporter-stall":
        out = bastion("for p in $(pgrep -x prometheus-node); do kill -CONT $p; done; echo continued", check=False)
        log(drill_id, scenario, "해제", result=out.strip())


def alerts_state(names: List[str]) -> List[str]:
    rows = []
    prom = raw(f"{PROM}/api/v1/alerts")["data"]["alerts"]
    am = raw(f"{AM}/api/v2/alerts")
    for n in names:
        p = sorted({a["state"] for a in prom if a["labels"].get("alertname") == n}) or ["없음"]
        a = [x for x in am if x["labels"].get("alertname") == n]
        rows.append(f"{n}: Prometheus {'/'.join(p)} · Alertmanager {len(a)}건")
    return rows


def cmd_start(a: argparse.Namespace) -> int:
    if ACTIVE.exists():
        cur = json.loads(ACTIVE.read_text(encoding="utf-8"))
        print(f"이미 진행 중인 훈련: {cur.get('id')} ({cur.get('scenario')}) — 먼저 stop")
        return 1
    sc = SCENARIOS[a.scenario]
    note = getattr(a, "note", None) or ""
    if note and (a.scenario != "5xx" or not NOTE_RE.fullmatch(note)):
        raise SystemExit("--note는 5xx에만, 영문·숫자와 _.:;,=- 만 160자까지")
    minutes = a.minutes or sc["minutes"]
    if minutes is not None and not 1 <= minutes <= MAX_MINUTES:
        raise SystemExit(f"--minutes는 1~{MAX_MINUTES}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    drill_id = f"drill-{stamp}-{a.scenario}"
    DRILL.mkdir(mode=0o700, parents=True, exist_ok=True)
    ACTIVE.write_text(json.dumps({"id": drill_id, "scenario": a.scenario, "card": sc["card"], "alert": sc["alert"],
                                  "started": now()}, ensure_ascii=False), encoding="utf-8")
    os.chmod(ACTIVE, 0o600)
    log(drill_id, a.scenario, "시작", card=sc["card"], alert=sc["alert"])
    try:
        apply_marker(drill_id)
    except BaseException:
        ACTIVE.unlink(missing_ok=True)
        log(drill_id, a.scenario, "중단", reason="훈련 표시 반영 실패")
        raise
    log(drill_id, a.scenario, "표시 반영")
    inject(drill_id, a.scenario, minutes, note)
    print(f"훈련 {drill_id}: {sc['card']} {sc['alert']} 기다림(조건 3분 + 평가 주기). 끝나면: python3 bin/ops-drill.py stop")
    return 0


def cmd_stop(_: argparse.Namespace) -> int:
    if not ACTIVE.exists():
        print("진행 중인 훈련 없음")
        return 0
    cur = json.loads(ACTIVE.read_text(encoding="utf-8"))
    recover(cur["id"], cur["scenario"])
    ACTIVE.unlink()
    apply_marker("", gone=cur["id"])
    log(cur["id"], cur["scenario"], "끝")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    if ACTIVE.exists():
        cur = json.loads(ACTIVE.read_text(encoding="utf-8"))
        print(f"진행 중: {cur['id']} ({cur['card']} {cur['scenario']}), 시작 {kst(cur['started'])} KST")
    else:
        print("진행 중인 훈련 없음")
    for r in alerts_state(sorted({s["alert"] for s in SCENARIOS.values()})):
        print(" ", r)
    return 0


def cmd_marker(a: argparse.Namespace) -> int:
    if a.state != "off":
        raise SystemExit("marker는 off만(켜기는 start가 한다)")
    gone = json.loads(ACTIVE.read_text(encoding="utf-8")).get("id", "") if ACTIVE.exists() else ""
    ACTIVE.unlink(missing_ok=True)
    apply_marker("", gone=gone)
    return 0


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ops-lab 장애 주입(5단계-1)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("scenario", choices=sorted(SCENARIOS))
    s.add_argument("--minutes", type=int)
    s.add_argument("--note", help="5xx만: 요청 주소에 붙일 주입 시험 문구(앱 접근 로그에 찍힘)")
    s.set_defaults(fn=cmd_start)
    sub.add_parser("stop").set_defaults(fn=cmd_stop)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    m = sub.add_parser("marker")
    m.add_argument("state", choices=["off"])
    m.set_defaults(fn=cmd_marker)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
