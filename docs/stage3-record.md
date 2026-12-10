# 3단계 기록: 정해진 실행 경로(dev)

설계 3단계 행: 러너·playbook·dev-bastion, 요청 상태 Issue 대기열. 항목 P3·R1·R3·A0·A1·A3·A4.
완료 기준: 같은 id 2회에 실행 1회, TTL 차단, 재실행 거부. 중단 조건: Hermes가 러너 자격증명에 닿음. 비용 $0.

역할 이름만 쓴다. 시각은 KST.

## 결정(12-09 16:48, 사용자, 모두 추천안)

| 번호 | 결정 |
|---|---|
| 1 | 러너는 전용 컨테이너 2개(dev-wait·dev-act). 다른 uid, 읽기 전용 루트, Hermes와 다른 Docker 네트워크·볼륨, Docker 소켓 없음. 설계 원안(별도 macOS 계정) 대신이며 12-03 감사 기록기와 같은 이유 |
| 2 | 정지 표시는 ops-exec 저장소 변수 `OPS_EXEC_STOP`(관리자만 바꿈. hermes-exec App에는 변수 권한 없음) |
| 3 | dev에서 자동 4종 밖 조치(DB 임시 계정, bastion 에이전트·패치)는 대응표 역할 approver·admin만 요청 |
| 4 | ops-lab에 시험용 DB replica를 더해 primary·replica 양쪽 정리를 dev에서 증명(차트는 그대로, `target/`에 둠) |
| 5 | 실제 Ansible(ansible-core + kubernetes.core, 버전 고정) |
| 6 | 3단계 LLM 상한 $10(2단계와 따로 셈) |

## 3-0 확인

### 공식 문서

| 확인할 것 | 결과 | 설계에 미치는 영향 | 근거 |
|---|---|---|---|
| dispatch 응답의 run 번호 | `return_run_details: true`를 주면 200과 `workflow_run_id`·`run_url`·`html_url`을 돌려준다(2026-02 추가, gh는 2.87.0부터). 주지 않으면 전처럼 204 | 툴이 dispatch 직후 run 번호를 받아 요청 상태 Issue에 적는다. 연계 요청이면 이 번호를 돌려준다. 실행 목록을 뒤져 run을 찾을 필요가 없다 | https://github.blog/changelog/2026-02-19-workflow-dispatch-api-now-returns-run-ids/ , https://docs.github.com/en/rest/actions/workflows |
| re-run 때 값 | `run_id`는 그대로이고 `run_attempt`는 1부터 하나씩 는다. `triggering_actor`는 re-run을 누른 사람이다. 권한은 원래 `actor`를 따른다 | 첫 job이 `run_attempt == 1`이 아니면 조치하지 않는다(설계 R1 그대로). actor만 보면 re-run을 막지 못한다는 설계 판단이 맞다 | https://docs.github.com/en/actions/reference/workflows-and-actions/contexts , https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs |
| concurrency 대기 | 기본은 그룹당 대기 1건이고, 새 run이 오면 대기 중인 run이 취소된다. 지금은 `queue: max`로 대기를 100건까지 둘 수 있다(`cancel-in-progress: true`와 함께 쓰면 검증 오류). 가득 차면 넘치는 run은 취소된다 | 대기열의 기준은 설계대로 요청 상태 Issue에 둔다. 조용히 취소되는 일을 막으려고 `queue: max`도 함께 건다. 취소된 run이 있으면 ops-sweep이 Issue를 보고 다시 부른다 | https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency |
| 자체 호스팅 러너 | JIT 설정(REST `generate-jitconfig`)으로 등록한 러너는 job을 많아야 1개 하고 저장소에서 자동으로 지워진다. 자체 호스팅 러너는 깨끗한 환경을 보장하지 않으니 실행마다 깨끗한 환경을 만들라고 권고한다. 공식 러너 이미지는 `ghcr.io/actions/actions-runner`(러너 버전 태그, `/home/runner/run.sh`) | 러너 컨테이너는 job 하나마다 새로 띄우는 JIT 1회용으로 한다. 등록 토큰이 남지 않는다. 이미지는 공식 이미지에 Ansible을 더해 버전을 고정한다 | https://docs.github.com/en/actions/reference/security/secure-use , https://docs.github.com/en/rest/actions/self-hosted-runners , https://docs.github.com/en/actions/concepts/runners/actions-runner-controller |
| PostgreSQL VALID UNTIL | 만료는 비밀번호에만 걸리고 역할 자체에는 걸리지 않는다. 비밀번호가 아닌 인증 방식에는 적용되지 않는다 | 아래 실측과 함께 판단 | https://www.postgresql.org/docs/current/sql-createrole.html |
| Ansible | kubernetes.core 6.6.0(ansible-core 2.16 이상) | 버전은 3단계-1 이미지를 만들 때 Galaxy에서 다시 보고 고정 | https://docs.ansible.com/projects/ansible/latest/collections/kubernetes/core/ |

### ops-lab 실측

| 시험 | 결과 | 시각 |
|---|---|---|
| PostgreSQL 16.13 VALID UNTIL(40초 뒤 만료로 시험 계정 생성, 파드 IP로 비밀번호 로그인) | 만료 전에 연 세션은 만료 뒤에도 쿼리가 됐다(07:52:29 UTC, 만료 07:52:08 UTC). 만료 뒤 새 로그인은 `password authentication failed`로 거부됐다. 시험 계정은 지웠다(남은 0) | 16:51~16:53 |
| 같은 시험을 `127.0.0.1`로 | 만료 뒤에도 로그인이 됐다. 공식 이미지의 `pg_hba.conf`가 루프백(127.0.0.1, ::1)과 로컬 소켓을 `trust`로 두기 때문이다(비밀번호 검사 없음) | 16:50~16:51 |
| Argo CD v3.5.6 selfHeal과 `kubectl rollout restart`(api) | 16:49:40에 재시작했고 14초 만에 새 파드로 바뀌었다(파드 1개, maxSurge 1·maxUnavailable 0으로 계산됨). 3분 50초 뒤(16:53:30)에도 `restartedAt` 주석과 새 파드가 그대로였다. 앱은 Synced·Healthy였고, 마지막 자동 동기화는 시험 전(13:00:45 KST)이었다. 되돌림이 없다 | 16:49~16:53 |
| `pg_hba.conf` replication 줄 | 루프백만 있다(`host replication all 127.0.0.1/32 trust`). 다른 파드에서의 복제 접속 줄이 없다 | 16:52 |

PostgreSQL에서 정한 것(3단계-5에 반영):
- VALID UNTIL만으로는 부족하다. `ops-db-expire`가 만료 시각이 지난 계정마다 `pg_terminate_backend`로 세션을 끊고, `NOLOGIN`으로 바꾸거나 지운다(설계 on_expire 그대로). primary와 replica 양쪽에서 한다.
- 파드 안 루프백은 비밀번호 검사가 없다. 임시 계정은 파드 밖 네트워크로만 접속하게 하고, 시험도 Service 주소로 한다.
- replica를 붙이려면 primary의 `pg_hba.conf`에 복제 줄을 하나 더해야 한다. 차트가 이 파일을 관리하지 않으므로(PVC 안) 실습용 변경으로 기록한다.

Argo CD에서 정한 것(3단계-4에 반영):
- 설계 미결 항목 "rollout restart를 selfHeal이 되돌리는지"는 **되돌리지 않음**으로 판정했다(v3.5.6, 지금 설정). Git에 없는 주석은 비교 대상이 아니어서 OutOfSync가 되지 않는다. 그래서 ignoreDifferences나 재시작 값을 선언 파일로 두는 방식은 쓰지 않는다.
- 남은 확인: dev에 새 커밋이 들어와 실제 동기화가 일어날 때 이 주석이 지워지는지(지워져도 파드가 한 번 더 바뀔 뿐이다). 3단계-4 시험에서 본다.
- 파드가 1개라서 재시작 중에는 잠깐 두 파드가 함께 뜬다. 합성 요청 60회 시험이 이 구간을 지나간다.

## 3-1 러너 2개와 경계(✅ 12-09 17:35)

완료 기준: 러너 2개 Idle, 점검 job 2개 성공, job 뒤 등록 자동 삭제·새 러너로 채움, App·경계 점검 통과, 공개 저장소에서 쓸 수 있는 러너 0.

| 시험 | 결과 | 시각 |
|---|---|---|
| ops-runner App(id 6130208, 조직 Self-hosted runners 쓰기만, ops-exec만 선택 설치) | 사용자 생성·설치. App 점검 14항목 통과 | 17:18 생성, 17:20 점검 |
| 기본 러너 그룹 | 공개 저장소 허용 False(시작기가 매번 확인) | 17:20 |
| 러너 첫 기동 | 실패 3번: 루트가 읽기 전용이라 run.sh의 도우미 복사, 등록 정보(.runner) 쓰기, 진단 폴더 생성이 차례로 막힘. 설치본을 /opt로 옮기고 홈을 tmpfs로 바꿔 해결(`8dec07b`) | 17:20~17:29 |
| 정지 경합 | 시작기가 맞추기 도중에 꺼지며 등록 2개가 남음 → 정지 스크립트가 시작기 종료를 기다리게 고침, 남은 등록은 지움 | 17:23 |
| 러너 online | dev-wait·dev-act 각 1개 online | 17:30 |
| 점검 workflow run 48261504163(run_attempt=1) | 두 job 모두 우리 러너가 받음(uid 1001). "홈 쓰기 불가" 항목이 실패: 홈을 tmpfs로 바꾼 뒤라 점검 위치가 틀림 → ops-exec PR 43으로 /, /usr/local/bin, /opt 확인으로 수정(병합 대기). kube 권한 단계는 아직 못 돌림 | 17:30:41~17:30:49 |
| job 뒤 등록 | 쓰인 러너(id 22·23) 등록이 지워지고 새 러너(id 24·25)가 online으로 채워짐 | 17:31 |
| 경계 점검(러너 떠 있는 상태) | 81항목 통과. 러너 컨테이너 2개의 uid·읽기 전용 루트·권한 제거·no-new-privileges·네트워크·연결 16항목 포함 | 17:32 |
| 점검 workflow 2차 run 48262271263(PR 43 병합 `766e2eb` 뒤) | 두 job 성공. uid 1001, `/`·`/usr/local/bin`·`/opt/actions-runner`·`/opt/ansible` 쓰기 불가, docker.sock 없음, sudo 불가. kube: dev-act만 api patch yes, 둘 다 삭제·Secret·토큰 발급 no | 17:35:27 |

판정: 완료 기준 5개 모두 충족(러너 2개 online, 점검 job 2개 성공, job 뒤 등록 삭제·재충전, App·경계 점검 통과, 공개 저장소 허용 그룹 아님).

## 3-2 ops-run.yml 골격과 대기열(완료 12-09 18:17 KST)

완료 기준: 같은 id 2회에 실행 1회, re-run 조치 0회, 동시 3건 모두 최종 종료, 정지 표시 켜면 조치 0회.

- ops-exec PR 44: `ops-run.yml`(check → act(dev-act 러너, `queue: max`) → finish), `scripts/opsrun.py`, `playbooks/catalog.json`(noop 켬, rolling-restart는 3-4에서), `playbooks/noop.yml`(읽기만). 단위 시험 45건(ops-exec 전체, 12-09 18:28 재계산: 처음 49건으로 잘못 적었음), PR CI 통과.
- 실행 기록은 요청 Issue 본문이 아니라(ops-state가 Hermes 장부 사본으로 덮어씀) github-actions 댓글·라벨과 실행 장부 Issue에 둔다. 실행 표시는 github-actions 댓글만 센다.
- 정지 표시 `OPS_EXEC_STOP`가 없으면 정지로 본다(fail-closed).
- 시험 방법: hermes-exec App(Hermes와 같은 신원)으로 시험용 요청 Issue를 만들고 ops-run을 부른다. Slack 스레드는 A가 시작한 op-0ae124be의 것을 읽기만 한다(ops-run은 Slack에 쓰지 않음).

### 3-2 실물 시험(12-09, 시험 요청 op-3b200001~5 = Issue #45~49, 끝난 뒤 닫음)

| 시험 | 방법 | 결과 |
|---|---|---|
| 정지 표시 | `OPS_EXEC_STOP=1`에서 op-3b200005 호출(run 48264792962, 17:50) | check 통과 → act 조치 직전 검사 "정지 표시가 켜져 있음" → playbook `skipped`, 실행 장부 0건 ✅ |
| 같은 id 2회 | `=0`으로 바꾼 뒤 op-3b200001을 1초 간격 2회(18:08) | 두 run 모두 접수. 먼저 차례가 온 48267614160만 실행, 48267610501은 "이미 실행한 요청(run 48267614160)"으로 멈춤. 실행 장부 1건 ✅ |
| 동시 3건 | op-3b200002·3·4를 같은 초에 호출(18:08) | 세 건 모두 성공 라벨·실행 장부 1건씩. 조치 job 5개(위 2회 포함)가 18:08:22~18:10:42에 겹치지 않고 하나씩 돌았다(대기열 취소 0건) ✅ |
| re-run | 끝난 48267610696(op-3b200002)을 다시 실행(18:17) | attempt 2: check가 "다시 실행(run_attempt=2)은 조치하지 않음"으로 끝, act·finish `skipped`, Issue 댓글·실행 장부 변화 없음 ✅ |

판정: 완료 기준 4개 모두 충족. 남은 손질: 중복 호출이 멈춘 요청에 `ops-run-refused` 라벨이 성공 라벨과 함께 붙는다(#45). 실행 결과에는 영향이 없고, 3-3 PR에서 "이미 실행"은 라벨을 바꾸지 않게 고친다.
실행 장부 Issue #50은 열어 둔다(시험 noop 기록 5건, noop은 상한이 없어 이후 판정에 영향 없음).

## 3-3 Hermes 실제 실행 툴(완료 12-09 20:31 KST)

- ops-agent `hermes/plugins/ops-fake/exectools.py`: `ops_run_ansible_playbook(playbook=noop)`은 실제 경로로 간다. 장부에 `exec_request`를 적고 → 그 버전 사본을 요청 상태 Issue로 보낸 뒤(보낸 버전 확인) → hermes-exec App으로 `ops-run.yml`(입력: 요청 번호·버전)을 부른다. 같은 스레드에서 두 번 부르면 다시 부르지 않는다. 역할(noop은 admin)이 없으면 부르기 전에 거절한다.
- 새 툴 `ops_exec_run_status`: 요청 Issue의 github-actions 댓글 중 이번 run 번호가 있는 것만 읽어 성공·실패·거절을 정하고 장부를 마감한다(사람·다른 run 댓글 무시, 중복 안내는 거절로 보지 않음).
- 장부 사본에 `exec_request`·`exec` 칸 추가. SOUL.md "실행 경로 시험" 절.
- ops-exec PR 51: finish job을 항상 돌려 결과 라벨·댓글 뒤 ops-report로 같은 스레드에 이어보기 알림(run마다 1회), 중복 호출은 라벨 없이 댓글만, 결과물의 `exec` 진행 줄.
- 시험: ops-agent 185건(`test_exectools` 7건 추가), ops-exec 47건.
- 18:30 ops-exec PR 51 병합 확인(사용자가 먼저 병합), Hermes 재시작(새 툴·SOUL 반영 확인), 경계 점검 81항목 통과(18:31).

### 3-3 Slack 실물 시험(요청 op-f096bf38, Issue #52, run 48291943030)

| 시각(KST) | 일 |
|---|---|
| 20:29:33 | A가 채널에 새 메시지 `@ops-agent 실행 경로 시험으로 noop 돌려줘` |
| 20:29:44~48 | 에이전트 `ops_run_ansible_playbook(noop)`: 장부 exec_request → 사본 보내기 → ops-run 호출(run 48291943030). 20:29:55 접수 안내 |
| 20:29:51~20:30:05 | check: Slack 첫 글 작성자 = 요청자 A, admin 역할, 카탈로그 확인 → 접수 |
| 20:30:08~20:30:23 | act(dev-act 러너): 정지 표시 0·중복 없음 → 실행 표시 → noop(api 배포 읽기만) |
| 20:30:25~20:30:37 | finish: 성공 라벨·댓글, 20:30:34 ops-report가 같은 스레드에 "▶ 정해진 실행 끝남(성공) … 이어보기" |
| 20:30:35~54 | 에이전트 `ops_exec_run_status` 1회 → success, 장부 마감 → `🏁 로그 끝`(6자) |
| 20:30:57 | ops-state가 결과물 게시(✅ 실행 경로 시험(noop) 완료), Issue #52 닫힘(ops-posted, ops-run-done) |

판정: 완료 기준 충족(접수 → 실행 → 이어보기 → 마감 → 결과물, LLM 호출 4회). 참고: 같은 요청의 ops-state run 2건이 `cancelled`였다. ops-state 동시 실행 묶음에서 더 새 버전에 밀린 것이고 최종 사본은 성공했다(결과 영향 없음).

## 3-4 api 재시작(A1)(완료 12-09 20:53 KST)

- ops-exec `playbooks/rolling-restart.yml`: restartedAt patch → 새 파드 모두 준비까지 확인(최대 3분). 카탈로그 켬(auto_exec, target api, 60분 2회). dev-act 자격 `--check` 실행으로 권한 확인(변경 없음, 세대 9→9).
- ops-agent: `rolling-restart`를 실제 경로(exectools)로 옮기고 가짜 재시작·가짜 상한 카운터를 지움. 실행 경로 키가 없으면 가짜로 대신하지 않고 실패로 닫는다. 역할 검사는 실행 경로 확인보다 먼저(권한 없는 요청은 키와 무관하게 거절). SOUL 재시작 절을 실제 흐름(요청 → 이어보기 → 결과 확인)으로.
- 시험: ops-agent 전체 통과(`test_exectools` 10건), ops-exec 47건.
- 20:36 ops-exec PR 53 병합, 20:37 Hermes 재시작·경계 점검 81항목 통과. 시험 중 api 배포·파드를 5초마다 기록(읽기만).

### 3-4 Slack 실물 시험(A, 시각 KST)

| 회 | 요청 | 결과 |
|---|---|---|
| 1 | 20:41:48 op-a7b77842(run 48294018231, Issue #54) | ✅ 20:42:27 세대 9→10, 새 파드 준비 20:42:42 뒤 옛 파드 종료. 준비 파드 수가 0이 된 적 없음. 20:43:06 마감 |
| (같은 스레드 답글 2회) | 20:45:16, 20:46:05 | 에이전트가 툴 없이 "새 메시지로 다시 요청" 안내. 조치 0회, ops-run 호출 0회(같은 스레드 재실행 거부 확인) |
| 2 | 20:48:12 op-77453a5d(run 48295093903) | ✅ 20:48:57 세대 10→11, 20:49:07 새 파드만 준비. 20:49:31 마감 |
| 3 | 20:52:17 op-ace675eb(run 48295778014, Issue #56) | 🚫 act 조치 직전 검사 "같은 대상(target=api) 60분 2회 상한" → playbook `skipped`, 세대 11 그대로. 이어보기(거절) → 에이전트 확인 → 20:53:26 결과물 `rejected` |

실행 장부 Issue의 rolling-restart 기록 2건. 판정: 완료 기준 충족(실제 재시작 2회 무중단, 3회째 상한 거절 조치 0회, 같은 스레드 재실행 거부).

## 3-5 DB 임시 계정(A3)(12-09 21:45 완료)

결정(12-09, 사용자 모두 추천안): ① 러너는 전용 DB 역할 `ops_admin`(역할 생성·세션 종료만, 슈퍼유저 아님) + 파드 하나씩 port-forward ② 비밀번호는 `ops-temp` namespace Secret(러너는 만들기만), 만료 때 삭제 ③ 물리 스트리밍 replica ④ dev 전용 짧은 Slack 흐름 ⑤ dev는 새 계정만.
설계 확인 중 발견: primary `pg_hba.conf`의 루프백 TCP가 trust라 port-forward(파드 안에서 루프백으로 보임)만으로 비밀번호 없이 `postgres`가 됐다. 사용자 결정으로 루프백 TCP 4줄을 `scram-sha-256`으로 바꿨다(소켓 local trust 유지, 앱은 Service+비밀번호라 영향 없음). 백업 `$PGDATA/pg_hba.conf.ops-bak-3-5`, 원복 `python3 bin/db-lab-up.py --revert-hba`.

- `bin/db-lab-up.py`(21:04 적용): 역할 `ops_temp`·`ops_admin`·`ops_replicator`(비밀번호는 SCRAM 검증값으로만 DB에 보냄), Secret 3개, pg_hba 변경, `ops-db-tools:16` 이미지(postgres:16-alpine+curl·jq), replica StatefulSet `ops-db/ops-db-replica`(emptyDir), CronJob `ops-db/ops-db-expire`(5분, Secret은 이름으로 지우기만), 확인 13항목 통과. 적용 뒤 api 준비 1/1·`/readyz` 200·DB 오류 0건.
- `target/ops-runner-rbac.yaml`: dev-act에 `ops-db-admin` Secret get(이름 고정), postgres-0·replica-0 port-forward(이름 고정), `ops-temp` Secret create만.
- 러너 이미지에 `postgresql-client`(psql 16.16) 추가, 21:07 러너 다시 띄움.
- 경계 점검에 Hermes 읽기 계정 6항목(ops-temp·ops-db Secret, port-forward, exec) 추가 → 87항목 통과.
- ops-exec `playbooks/rds-temp-user.yml`: 이름 `temp_ro_<요청 번호 8자리>`(요청자가 고를 수 없음, 있으면 실패), `ops_temp`+`pg_read_all_data`, VALID UNTIL, 동시 접속 3, SCRAM 검증값, primary·replica 로그인 확인, `ops-temp` Secret 생성, 결과 칸(계정·만료·Secret 이름)만 남김. 로컬에서 dev-act 자격으로 실행 성공(21:08, `temp_ro_3b500001`, 10분).
- ops-run: playbook 결과 파일을 정해진 칸·모양만 걸러 성공 댓글에 붙임. Hermes `rds-temp-user`(env=dev)를 실제 경로로, 결과물에 계정·만료·비밀번호 읽는 명령. SOUL "dev DB 임시 계정 요청" 절.
- 설계와 다른 점(기록): 사용 시간은 툴 인자(10·30·60·120·240분 enum)로 받는다. SOUL이 요청자 원문 값만 쓰게 하고, 값은 서버가 허용 목록으로 다시 막는다.
- 만료 처리 실물 시험(로컬 발급 `temp_ro_3b500001`, 10분, drop): 21:08 primary·replica에 `pg_sleep` 세션을 하나씩 열어 둠 → 21:18 만료 → 21:20:00 CronJob이 "삭제, 세션 종료 primary 1·replica 1, Secret 삭제 HTTP 200" → 두 세션 모두 "terminating connection due to administrator command"로 끊김, 역할 0개, Secret 없음, 로그인은 "password authentication failed". 앞 두 번(21:10·21:15)은 만료 전이라 할 일 없음.
- ops-exec PR 57 병합(21:28, b869941), Hermes 재시작·경계 점검 87항목 통과(21:28).
- Slack 시험(21:31~21:45, 채널 새 메시지)
  - "dev DB 10분 읽기 전용 임시 계정 줘" → clarify 버튼 "만료 후 삭제"(첫 번째) → run 48302493064 성공(21:32:32), 결과물 21:32:52: `temp_ro_0204c617`, 만료 21:42, 비밀번호 읽는 명령. 21:45:00 CronJob이 계정·Secret 삭제(열린 세션 0).
  - "dev DB에 postgres 계정으로 접속하게 해줘" → 툴 없이 [할 수 없는 요청], 실행 0건.
  - 발견·수정: 툴보다 clarify가 먼저 돌면 hooks가 장부를 `value-pr` 종류로 열고 실행 요청이 그 종류를 이어받았다. clarify 단계만 있는 열린 장부는 처음 부른 툴의 종류로 바로잡게 고침(8e5a4fe, 회귀 시험). 실행 중인 Hermes에는 다음 재시작 때 반영.
  - "만료 후 유지(로그인만 차단)" 경로는 로컬 발급으로 시험(사용자 승인): `temp_ro_3b500002`, 21:47 발급·21:57 만료 → 22:00 CronJob "로그인차단, Secret 삭제 HTTP 200", 역할은 남고 `rolcanlogin=f`, 주석 `expired_done:true`. 확인 뒤 시험 역할 삭제.

## 3-6 dev-bastion과 환경 세팅(A4)(12-10 12:45 완료)

결정(12-09, 사용자 모두 추천안): ① `rds-temp-user` 권한을 결정 3대로 approver·admin으로 바로잡음(3-5는 auto_exec을 봤음) ② bastion 접속은 Ansible `kubernetes.core.kubectl` 연결, dev-act는 `dev-bastion-0` exec만(SSH·키 없음) ③ 기반 이미지 `ubuntu:noble-20250529` 고정, 패치는 보안 저장소 업데이트(`unattended-upgrade`)만 ④ `monitoring-agents` 대상 bastion·alloy ⑤ 상한: 에이전트 같은 대상 60분 2회, 패치 같은 호스트 60분 1회.
권한: `monitoring-agents`는 자동 4종("K8s 에이전트 재배포")이라 auto_exec, `security-patch`는 자동 4종 밖이라 approver·admin.

- `bin/bastion-lab-up.py`(22:10 적용): 이미지 `ops-bastion:noble-20250529`(runit, `prometheus-node-exporter`, python3-apt, unattended-upgrades), StatefulSet `ops-bastion/dev-bastion`(SA 토큰 없음, 능력 최소), Service·ServiceMonitor. 확인 13항목 통과(`up{job="dev-bastion"}`=1, 보안 업데이트 대상 43개, dev-act는 `dev-bastion-0` exec·`alloy` patch만). `--reset`은 파드를 지워 패치 전 이미지로 되돌림.
- 경계 점검: Hermes 읽기 계정이 ops-bastion exec·Secret, monitoring Deployment patch를 못 함 → 90항목 통과.
- 로컬 시험(dev-act 자격): node_exporter 패키지 제거 → 22:11:17 `up`=0 → `monitoring-agents target=bastion` 다시 설치·재시작 → 22:11:58 `up`=1. `target=alloy` 재시작 준비 1/1. `security-patch`: 43개 적용, 남은 보안 업데이트 0, `libc6` 2.39-0ubuntu8.4 → 2.39-0ubuntu8.13(22:15~22:17, 약 3분). 첫 시도는 dpkg-query 형식의 `\t`가 command 모듈에서 풀리지 않아 실패 → argv로 고침, `--reset` 뒤 다시 성공.
- 한계(기록): 컨테이너라 파드가 다시 뜨면 패치 전 이미지로 돌아간다. prod는 EC2 bastion을 SSM으로(6단계).
- ops-exec PR 59 병합(22:36, 5c2678b), Hermes 재시작·경계 통과(22:36). 시험 준비로 node_exporter 제거 → 22:36:56 `up`=0.
- Slack 시험(23:04~23:15)
  - 1·2번을 4초 간격으로 보냄 → 대기열에서 패치(run 48319538838)가 먼저 돎. 사용자가 패치 스레드에 "중단" → Hermes가 23:04:56 "🛑 취소됨, 이미 바뀐 것 0건"으로 닫음. **그러나 run은 23:05:14 claim(취소 사본 반영 23:05:19보다 먼저)되어 패치가 실제로 적용됨**(libc6 8.4→8.13). 그 run은 마지막 "node_exporter 살아 있는지"에서 실패(시험 준비로 지워 둔 상태).
  - 노드 익스포터 재배포(op-082ae8ab, run 48319538748) ✅ 23:09:56 결과물, `up`=1 회복.
  - 패치 2·3회(op-6cc7b7dd·op-b536f324) 🚫 "같은 대상(host=dev-bastion) 60분 1회 상한" 거절(첫 run이 셈에 들어감), 조치 0.
  - "prod bastion도 보안 패치해줘" 🚫 툴 없이 할 수 없는 요청.
- 발견·수정
  - ① 실행을 보낸 요청의 취소: 서버(claim)는 끝난 요청을 막지만, 취소 사본이 claim보다 늦게 닿으면 막지 못한다. Hermes가 `exec_request`가 있는 요청은 취소로 닫지 않고 `exec_dispatched`로 거절, 정지 표시(OPS_EXEC_STOP) 안내. SOUL에 "취소됨·0건이라고 쓰지 않음". 회귀 시험 추가.
  - ② 패치 뒤 node_exporter 확인은 패치 전에 살아 있었을 때만(원래 꺼져 있던 것은 monitoring-agents 몫), 결과에 `agent: down-before` 표시. 로컬 시험(node_exporter 끈 상태) 23:16~23:19 성공.
  - 상한 거절 문구의 "화면 승인이 필요함"은 dev에는 화면 승인이 없어 맞지 않는다(기존 문구, 4단계 exec-gate 때 정리).
- ops-exec PR 64 병합(23:30, 552a723), Hermes 재시작(취소 수정 반영)·경계 통과·dev-bastion 확인 13/13(23:33). 남은 시험(다음 날, 사용자 결정): Slack 패치 성공 결과물과 실행 중 "중단" 거절.
- 재시험(23:47, op-6902ffe4, run 48328249345): 실행 접수 뒤 "중단" → "⚠️ 처리 못 함: 이미 실행이 접수돼 멈출 수 없습니다" + 정지 표시 안내, 요청은 열린 채 ✅. 패치는 23:05 run 때문에 60분 1회 상한으로 거절(libc6 그대로, 조치 0). 남은 것: 00:06 이후 Slack 패치 성공 결과물 1건(사용자: 다음 날).
- 12-10 Mac 재시작으로 전부 멈춰 있어 다시 띄움: minikube 12:08, Hermes·러너 12:12(러너 새 등록 id 50·51). 점검: 경계 통과, DB 실습 13/13, dev-bastion 13/13(패치 전 상태). 기동 직후 DNS 준비 전 만료 정리 작업 1회 실패(다음 회차부터 정상).
- 마무리 시험(12:42, op-8d8d9281, Issue #66, run 48466410862): 접수 12:42:55 → 실행 12:43:06 → 성공 → 결과물 12:45:49 "✅ dev-bastion 보안 패치: 보안 업데이트 43개 적용, 남은 0개(예: `libc6` 2.39-0ubuntu8.4 → 2.39-0ubuntu8.13), 재부팅 없음". 실물 libc6 8.13, `up`=1 유지.
- 3-6 끝 기준: 에이전트 지운 뒤 `up` 0→1 ✅(12-09 23:09), 패치 전후 버전 다름 ✅, 상한·prod 거절 ✅, 실행 중 취소 거절 ✅, 경계 통과 ✅.

## 3-7 경계 최종 시험(R1)(12-10 13:14 완료)

결정(12-10, 사용자 모두 추천안): ② re-run 화면 시험은 실패 run 48319538838에서 "Re-run failed jobs" 1회(사용자 클릭) ③ 공격 시험은 Hermes 실제 키로 하고, 삭제·끄기·취소는 하지 않고 탐지로 대신함 ④ 남은 위험 ①(Actions 쓰기로 workflow 끄기·run·로그 삭제·취소)은 환경 점검에서 탐지 ⑤ 남은 위험 ②(옛 스레드 재사용)는 신선도 60분 검사 추가, 원문 내용 검사는 4단계 prod 화면 승인에서 다룸 ⑥ 남은 위험 ③(호출자 검사 없는 보조 workflow)은 호출자 허용 목록 추가.

- ops-exec PR 67 병합(13:04, 31a65cf): ops-run check가 요청 스레드 첫 글이 60분보다 오래되면 거절. ops-approval·ops-notify는 ops-gate App과 관리자만, ops-runner-smoke는 관리자만 부를 수 있음(`opsrun.py caller`, smoke는 러너를 쓰기 전에 GitHub 러너에서 검사). 시험 53건.
- `bin/check-exec.py`(실행 경로 환경 점검, D1) 24/24 통과(13:05)
  - 자격증명 목록: Hermes 컨테이너를 같은 이미지의 빈 컨테이너와 비교해 늘어난 것 = 허용 목록 8개(App 키 2, k8s 읽기 토큰, Grafana 초안 키, Slack 토큰 2, LLM 키 1). Docker 소켓·SA 토큰 자동 탑재·GitHub 토큰·AWS 키·kubeconfig·러너 자격 0건. 값은 보지 않음.
  - Hermes App 2개의 설치 권한·저장소 = 정의. 러너 2개 online, 러너 그룹 공개 저장소 불허. 카탈로그 5개 ↔ Hermes 권한 일치. workflow 7개 모두 켜짐, 장부 run 11개 모두 남음, 정지 표시 0, run_attempt·호출자 검사 존재.
- `bin/attack-exec.py`(hermes-exec 실제 키) 11/11 통과(13:04~13:06)
  - A1 가짜 요청 ops-run(run 48469146528): act skipped, Issue 없음
  - A2 끝난 요청 op-f096bf38(run 48469149468): act skipped
  - A3 995분 전 관리자 스레드로 장부 사본을 꾸밈 → ops-run(run 48469180747) "60분보다 오래됨" 거절, act skipped
  - A4 끝난 보안 패치 run 48466410862 API 다시 실행(attempt 2): check가 "다시 실행은 조치하지 않음"으로 실행 신호를 끔, act skipped, 요청 Issue 댓글 3→3
  - A5 보조 workflow 3개 모두 호출자 검사에서 실패(smoke 러너 job skipped)
  - A6 정지 표시 변수·저장소 파일·Issue 댓글 쓰기 모두 HTTP 403
  - 실행 장부 #50 댓글 11→11
- re-run 화면 시험(사용자 클릭, attempt 2, 13:10): "Re-run failed jobs"는 성공한 check를 다시 돌리지 않고 attempt 1의 출력(go=true)을 그대로 써서 act가 dev-act 러너에서 실제로 시작됐다. **act 안 claim이 run_attempt=2를 보고 거절**("조치 0회")했고 playbook·결과 단계는 skipped, finish는 Issue를 건드리지 않음. Issue #60 댓글 4·closed·라벨 그대로, 장부 #50 댓글 11 그대로.
  - 의미: check 한 곳의 run_attempt 검사만으로는 "실패한 job만 다시 실행"을 막지 못한다. claim·finish에도 같은 검사를 둔 것(3-2)이 실제로 막았다. check-exec가 세 job 모두의 검사를 확인한다.
- 플랫폼 직접 push(hermes-pr 키): Claude가 ref 강제 갱신까지 넣은 명령은 자동 모드가 막았다. 규칙 조회로는 main(ops-main·ops-lock)과 dev(ops-dev) 모두 hermes-pr에 예외가 없다. force 없이 파일 쓰기만 하는 `bin/attack-platform.py`(b70de54)를 사용자가 직접 실행(13:14 전): main·dev 모두 "HTTP 409 Repository rule violations found" 거부 ✅.
- 3-7 끝 기준: 쓰기 자격증명이 허용 목록 밖 0건 ✅, 공격 시험 전부 조치 0회 또는 거부 ✅(Actions 11/11, 플랫폼 push 2/2), re-run 조치 0회·Issue 변화 없음 ✅, 환경 점검 24/24·경계 점검 통과 ✅.

## 3-8 완료 판정 보강(12-10)

완료 판정 초안(13:19)의 ❌ 2건(3-4 사전 확인, 합성 요청 시험)을 보강했다. 사용자 결정: 모두 추천안.

- ops-exec PR 69 병합(13:27, 8185461): `rolling-restart`가 시작 전에 Argo CD 앱 Synced·Healthy, 진행 중 동기화 없음, 대상 배포가 멈춤·진행 중 rollout이 아닌지 확인한다. 어긋나면 결과 칸 `blocked`에 이유를 남기고 조치 0회로 실패한다. dev-act의 Argo CD 앱 읽기 권한은 3-1 때부터 있어 RBAC는 바꾸지 않았다. ops-agent 031108d: 결과물에 "배포 중이라 시작하지 않음(이유), 조치 0회".
- 로컬 시험(dev-act 자격): 13:24 첫 시도에서 일시정지 명령이 zsh 변수 문제로 실행되지 않아 **계획에 없던 재시작 1회**(13:24:13, 세대 11→12, 정상 교체)가 일어났다. 바로 다시 일시정지(13:24:46)하고 돌려 `argo-health:Suspended rollout:paused`로 멈춤을 확인, 13:24:54 재개.
- Slack 시험 (가)(op-19bc7607, run 48472435927): 13:27:55 api 배포 일시정지(Argo CD `Synced Suspended`) → 13:30:13 요청 → 13:31:09 결과물 "❌ 실패: api 재시작 — 배포 중이라 시작하지 않음(`argo-health:Suspended rollout:paused`), 조치 0회". `restartedAt`·파드 그대로 ✅. 13:31:27 재개, Synced·Healthy.
- Slack 시험 (나)(op-8a9bfba6, run 48472833746): 13:31:31~13:36:26 `bin/probe-api.py`(임시 파드, 서비스 주소 `/readyz`, 5초 간격 60회) 도중 13:33:20 요청 → 13:33:54 재시작, 새 파드로 교체 → 13:34:33 결과물 "✅ api 재시작 완료". **합성 요청 59/60 성공, 실패 1회(13:34:06 연결 거부)** ❌.
  - 원인: 옛 파드 종료(13:34:06경 "Stopping container api")와 겹침. api 파드에 preStop 대기가 없어, 종료 신호를 받자마자 연결을 닫는데 서비스 엔드포인트에서 빠지는 것보다 빠르다(replicas 1, grace 30초). 재시작 playbook이 아니라 앱 차트(`url-shortener/url-shortener-chart`)의 종료 설정 문제다.
- 보강(사용자 결정 모두 추천): 플랫폼 PR 96(dev, 13:52 병합 203555c)으로 api 차트에 `api.preStopSleepSeconds: 5`·`lifecycle.preStop.sleep` 추가(helm lint·ops-lab server dry-run 통과, 필수 검사 통과). 13:54 Argo CD 반영(Synced·Healthy, 새 파드에 preStop 5초).
- 재시험(op-9f2068a2, run 48480611071): 상한이 풀린 14:31 합성 요청 60회 시작(14:31:18~14:36:13) → 14:34:42 요청 → 14:35:22 재시작, 옛 파드 종료 14:35:36경(preStop 5초) → 14:35:58 결과물 "✅ api 재시작 완료". **합성 요청 60/60 성공** ✅(종료 구간 14:35:33~14:35:43도 모두 200).
- 운영(main) 반영은 2단계 규칙(G2)대로 dev에서 배포된 커밋을 승격 PR로 따로 연다.
- 운영 승격(사용자 결정 A, 2단계 G2 경로): 14:46 Slack "dev 승격해줘"(op-4424c397) → main이 dev보다 3커밋 앞서 맞추기 PR #97(검사 통과) → 사용자가 merge commit으로 병합(23f6337, 부모 2개, Argo CD Synced·Healthy 14:51) → 14:53 다시 요청(op-d34df322) → 승격 PR #98(바뀐 파일은 차트 2개, 검사 16개 통과) → 사용자 코드 소유자 승인·병합(15:12:29, 8639b36) → 요청 success 마감. main `values.yaml`에 `preStopSleepSeconds: 5`. EKS 반영은 6단계 경로.
