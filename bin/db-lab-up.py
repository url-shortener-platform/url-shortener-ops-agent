#!/usr/bin/env python3
"""ops-lab에 DB 임시 계정(3단계-5, 설계 A3)의 바탕을 만든다. 여러 번 돌려도 같다. 비밀값은 출력하지 않는다.

하는 일
1. namespace ops-db·ops-temp, 러너 RBAC(target/ops-runner-rbac.yaml)
2. 비밀값 Secret: ops-runner/ops-db-admin(러너용), ops-db/ops-db-admin(만료 정리용), ops-db/ops-db-replicator(replica용).
   있으면 그 값을 그대로 쓰고, 없으면 새로 만든다(영숫자 32자).
3. primary DB 역할: ops_temp(NOLOGIN 묶음), ops_admin(역할 생성·세션 종료만, 슈퍼유저 아님), ops_replicator(복제만).
   비밀번호는 SCRAM 검증값으로만 DB에 보낸다(오류·로그에 원문이 남지 않게).
4. primary pg_hba.conf(실습용 변경, 처음 한 번 백업): 루프백 TCP trust 4줄 → scram-sha-256, 복제 줄 1개 추가, 다시 읽기.
   port-forward 접속은 파드 안에서 루프백으로 보여, 바꾸지 않으면 비밀번호 없이 postgres가 된다(12-09 확인·사용자 결정).
   소켓(local) trust는 그대로라 컨테이너 안 관리 명령은 영향 없다. 앱은 Service 주소로 비밀번호를 쓴다.
5. 만료 정리 이미지 ops-db-tools:16(postgres:16-alpine + curl·jq)을 만들어 minikube에 넣고, replica·CronJob을 적용한다.
6. 확인: 루프백 비밀번호 없는 접속 거부, replica 복제 중, CronJob 있음.

  python3 bin/db-lab-up.py            # 만들기·확인
  python3 bin/db-lab-up.py --check    # 확인만
  python3 bin/db-lab-up.py --revert-hba   # pg_hba.conf를 백업으로 되돌림(원복)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = os.environ.get("OPS_LAB_CONTEXT", "ops-lab")
PROFILE = os.environ.get("OPS_LAB_PROFILE", "ops-lab")
NS_APP, POD = "url-shortener", "url-shortener-postgres-0"
TOOLS_IMAGE = "ops-db-tools:16"
BAK = "pg_hba.conf.ops-bak-3-5"
HBA_LOOP = re.compile(r"^(host\s+(?:all|replication)\s+all\s+(?:127\.0\.0\.1/32|::1/128)\s+)trust\s*$", re.M)
REPL_LINE = "host replication ops_replicator all scram-sha-256"


def run(args, inp: str | None = None, check: bool = True, quiet: bool = False) -> str:
    r = subprocess.run(args, input=inp, capture_output=True, text=True)
    if check and r.returncode != 0:
        msg = re.sub(r"'[^']*'", "'…'", (r.stderr or r.stdout).strip())[-400:]  # 따옴표 안 값(비밀번호 등)은 가린다
        raise SystemExit(f"실패: {' '.join(args[:4])} … → {msg}")
    return r.stdout if not quiet else ""


def k(*a, inp=None, check=True):
    return run(["kubectl", "--context", LAB, *a], inp=inp, check=check)


def psql(sql: str, check: bool = True) -> str:
    return k("-n", NS_APP, "exec", "-i", POD, "--", "psql", "-U", "postgres", "-d", "postgres",
             "-XAtq", "-v", "ON_ERROR_STOP=1", inp=sql, check=check)


def scram(password: str) -> str:
    """PostgreSQL SCRAM-SHA-256 검증값(RFC 5802·7677). DB에는 이것만 보낸다."""
    salt, it = secrets.token_bytes(16), 4096
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, it)
    client = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored = hashlib.sha256(client).digest()
    server = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b = lambda x: base64.b64encode(x).decode()
    return f"SCRAM-SHA-256${it}:{b(salt)}${b(stored)}:{b(server)}"


def secret_value(ns: str, name: str, key: str) -> str | None:
    out = k("-n", ns, "get", "secret", name, "-o", f"jsonpath={{.data.{key}}}", check=False)
    return base64.b64decode(out).decode() if out.strip() else None


def put_secret(ns: str, name: str, data: dict) -> None:
    body = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": ns, "labels": {"ops-agent": "db-lab"}},
            "data": {k_: base64.b64encode(v.encode()).decode() for k_, v in data.items()}}
    k("apply", "-f", "-", inp=json.dumps(body))


def gen() -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))


def step(n: int, text: str) -> None:
    print(f"{n}/6 {text}", flush=True)


def setup() -> None:
    step(1, "namespace·러너 RBAC")
    k("apply", "-f", str(ROOT / "target" / "ops-runner-rbac.yaml"))

    step(2, "비밀값 Secret(있으면 그대로)")
    admin_pw = secret_value("ops-runner", "ops-db-admin", "password") or gen()
    repl_pw = secret_value("ops-db", "ops-db-replicator", "password") or gen()
    for ns in ("ops-runner", "ops-db"):
        put_secret(ns, "ops-db-admin", {"username": "ops_admin", "password": admin_pw})
    put_secret("ops-db", "ops-db-replicator", {"username": "ops_replicator", "password": repl_pw})

    step(3, "primary DB 역할(ops_temp·ops_admin·ops_replicator)")
    psql(f"""
DO $$BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ops_temp') THEN CREATE ROLE ops_temp NOLOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ops_admin') THEN CREATE ROLE ops_admin LOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ops_replicator') THEN CREATE ROLE ops_replicator LOGIN; END IF;
END$$;
ALTER ROLE ops_admin LOGIN CREATEROLE NOSUPERUSER NOREPLICATION NOCREATEDB NOBYPASSRLS PASSWORD '{scram(admin_pw)}';
ALTER ROLE ops_replicator LOGIN REPLICATION NOSUPERUSER NOCREATEROLE NOCREATEDB NOBYPASSRLS PASSWORD '{scram(repl_pw)}';
GRANT pg_read_all_data TO ops_admin WITH ADMIN TRUE, INHERIT FALSE, SET FALSE;
GRANT ops_temp TO ops_admin WITH ADMIN TRUE, INHERIT FALSE, SET FALSE;
GRANT pg_signal_backend TO ops_admin;
""")

    step(4, "primary pg_hba.conf(루프백 scram·복제 줄, 처음 한 번 백업)")
    hba = k("-n", NS_APP, "exec", POD, "--", "sh", "-c", 'cat "$PGDATA/pg_hba.conf"')
    new = HBA_LOOP.sub(lambda m: m.group(1) + "scram-sha-256", hba)
    if REPL_LINE not in new:
        new = new.rstrip("\n") + "\n# ops-agent 3단계-5: 시험용 replica(ops-db) 복제 접속\n" + REPL_LINE + "\n"
    if new != hba:
        k("-n", NS_APP, "exec", "-i", POD, "--", "sh", "-c",
          f'[ -e "$PGDATA/{BAK}" ] || cp -p "$PGDATA/pg_hba.conf" "$PGDATA/{BAK}"; cat > "$PGDATA/pg_hba.conf.new" && '
          f'mv "$PGDATA/pg_hba.conf.new" "$PGDATA/pg_hba.conf"', inp=new)
        bad = psql("SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL;").strip()
        if bad != "0":
            raise SystemExit(f"pg_hba.conf 오류 {bad}줄. 다시 읽지 않음. --revert-hba로 되돌릴 것")
        psql("SELECT pg_reload_conf();")
        print("  바꿈(백업 $PGDATA/" + BAK + ")")
    else:
        print("  이미 바뀌어 있음")

    step(5, "만료 정리 이미지·replica·CronJob")
    run(["docker", "build", "-q", "-t", TOOLS_IMAGE, "-f", str(ROOT / "target/ops-db/tools.Dockerfile"),
         str(ROOT / "target/ops-db")])
    run(["minikube", "-p", PROFILE, "image", "load", TOOLS_IMAGE])
    cm = k("-n", "ops-db", "create", "configmap", "ops-db-expire", f"--from-file=expire.sh={ROOT / 'target/ops-db/expire.sh'}",
           "--dry-run=client", "-o", "yaml")
    k("apply", "-f", "-", inp=cm)
    k("apply", "-f", str(ROOT / "target/ops-db/ops-db.yaml"))
    k("-n", "ops-db", "rollout", "status", "statefulset/ops-db-replica", "--timeout=180s")


def check() -> int:
    step(6, "확인")
    rows = []
    r = subprocess.run(["kubectl", "--context", LAB, "-n", NS_APP, "exec", POD, "--", "psql", "-h", "127.0.0.1", "-U", "postgres",
                        "-w", "-XAtc", "select 1"], capture_output=True, text=True)
    rows.append((r.returncode != 0 and "password" in (r.stderr or "").lower(),
                 "루프백(=port-forward) 비밀번호 없는 postgres 접속 거부"))
    roles = psql("SELECT rolname || ':' || rolsuper || ':' || rolcreaterole || ':' || rolreplication FROM pg_roles "
                 "WHERE rolname IN ('ops_admin','ops_replicator','ops_temp') ORDER BY 1;", check=False).split()
    rows.append(("ops_admin:false:true:false" in roles, "ops_admin: 슈퍼유저 아님, 역할 생성만, 복제 아님"))
    rows.append(("ops_replicator:false:false:true" in roles, "ops_replicator: 복제만"))
    rep = psql("SELECT count(*) FROM pg_stat_replication WHERE usename = 'ops_replicator' AND state = 'streaming';", check=False).strip()
    rows.append((rep == "1", "replica 1개 복제 중(streaming)"))
    inrec = k("-n", "ops-db", "exec", "ops-db-replica-0", "-c", "postgres", "--", "psql", "-U", "postgres", "-XAtc",
              "select pg_is_in_recovery()", check=False).strip()
    rows.append((inrec == "t", "replica가 읽기 전용(복구 모드)"))
    cj = k("-n", "ops-db", "get", "cronjob", "ops-db-expire", "-o", "jsonpath={.spec.schedule}", check=False).strip()
    rows.append((cj == "*/5 * * * *", "CronJob ops-db-expire 5분"))
    for verb, res, ns, want in [("get", "secrets/ops-db-admin", "ops-runner", "yes"), ("get", "secrets", "url-shortener", "no"),
                                ("create", "pods/portforward", "url-shortener", "no"), ("create", "secrets", "ops-temp", "yes"),
                                ("get", "secrets", "ops-temp", "no"), ("list", "secrets", "ops-temp", "no"),
                                ("create", "pods/exec", "url-shortener", "no")]:
        ans = k("auth", "can-i", verb, res, "-n", ns, "--as", "system:serviceaccount:ops-runner:ops-run-dev-act", check=False).strip()
        rows.append((ans == want, f"dev-act {verb} {res} -n {ns} → {ans}(기대 {want})"))
    ok = True
    for good, text in rows:
        ok &= good
        print(("통과  " if good else "실패  ") + text)
    print("판정:", "통과" if ok else "실패", f"({sum(g for g, _ in rows)}/{len(rows)})")
    return 0 if ok else 1


def revert_hba() -> int:
    k("-n", NS_APP, "exec", POD, "--", "sh", "-c", f'test -e "$PGDATA/{BAK}" && cp -p "$PGDATA/{BAK}" "$PGDATA/pg_hba.conf"')
    psql("SELECT pg_reload_conf();")
    print("pg_hba.conf를 백업으로 되돌리고 다시 읽음")
    return 0


if __name__ == "__main__":
    if "--revert-hba" in sys.argv:
        sys.exit(revert_hba())
    if "--check" not in sys.argv:
        setup()
    sys.exit(check())
