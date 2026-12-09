#!/bin/sh
# ops-db-expire(3단계-5, 설계 A3 on_expire). 5분마다 ops-lab 클러스터 안에서 돈다. 에이전트의 App·러너는 이것을 끄거나 고칠 수 없다.
# 만료(VALID UNTIL)가 지난 ops_temp 소속 임시 계정마다:
#   1) primary에서 NOLOGIN(새 로그인 차단, replica로 복제됨)
#   2) replica·primary의 열린 세션 종료(VALID UNTIL은 열린 세션을 끊지 않는다, 3-0 실측)
#   3) on_expire=drop이면 계정 삭제, nologin이면 남김
#   4) 비밀번호를 담은 ops-temp Secret 삭제
# 비밀번호·접속 문자열은 출력하지 않는다. 계정 이름은 정해진 모양(temp_ro_…)만 다룬다.
set -eu
P="host=url-shortener-postgres-svc.url-shortener.svc port=5432 dbname=postgres connect_timeout=10"
R="host=ops-db-replica.ops-db.svc port=5432 dbname=postgres connect_timeout=10"
q() { psql "$1" -XAtq -v ON_ERROR_STOP=1 -c "$2"; }
now() { date -u '+%Y-%m-%dT%H:%M:%SZ'; }
TOKEN=$(cat /var/run/secrets/kubernetes.io/serviceaccount/token)
CA=/var/run/secrets/kubernetes.io/serviceaccount/ca.crt
del_secret() {
  code=$(curl -s -o /dev/null -w '%{http_code}' --cacert "$CA" -H "Authorization: Bearer $TOKEN" -X DELETE \
    "https://kubernetes.default.svc/api/v1/namespaces/ops-temp/secrets/$1")
  echo "$code"
}
rows=$(q "$P" "select r.rolname || '|' || r.rolcanlogin::text || '|' || coalesce(shobj_description(r.oid, 'pg_authid'), '{}')
  from pg_roles r join pg_auth_members m on m.member = r.oid join pg_roles g on g.oid = m.roleid
  where g.rolname = 'ops_temp' and r.rolvaliduntil is not null and r.rolvaliduntil < now()
    and coalesce(shobj_description(r.oid, 'pg_authid'), '') not like '%\"expired_done\":true%' order by 1")
n=0
echo "$rows" | while IFS='|' read -r name canlogin comment; do
  [ -n "$name" ] || continue
  case "$name" in temp_ro_*) ;; *) echo "$(now) 건너뜀: 정해진 이름이 아님"; continue;; esac
  echo "$name" | grep -Eq '^temp_ro_[a-z0-9_]{1,20}$' || { echo "$(now) 건너뜀: 이름 모양"; continue; }
  mode=$(echo "$comment" | jq -r '.on_expire // "drop"' 2>/dev/null || echo drop)
  [ "$mode" = nologin ] || mode=drop
  [ "$canlogin" = true ] && q "$P" "alter role \"$name\" nologin" >/dev/null
  kr=$(q "$R" "select count(pg_terminate_backend(pid)) from pg_stat_activity where usename = '$name'" 2>/dev/null || echo "replica 연결 실패")
  kp=$(q "$P" "select count(pg_terminate_backend(pid)) from pg_stat_activity where usename = '$name'")
  if [ "$mode" = drop ]; then
    q "$P" "drop role \"$name\"" >/dev/null; done_=삭제
  else
    c2=$(echo "$comment" | jq -c '. + {expired_done: true}' 2>/dev/null || echo '{"on_expire":"nologin","expired_done":true}')
    q "$P" "comment on role \"$name\" is '$(echo "$c2" | sed "s/'/''/g")'" >/dev/null; done_=로그인차단
  fi
  s=$(del_secret "ops-temp-$(echo "$name" | tr '_' '-')")
  echo "$(now) $name 만료 처리: $done_, 세션 종료 primary $kp·replica $kr, Secret 삭제 HTTP $s"
done
echo "$(now) 확인 끝"
