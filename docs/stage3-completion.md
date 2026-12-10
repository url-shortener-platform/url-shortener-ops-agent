# 3단계 완료 기준과 판정 기록

3단계 목표: 에이전트는 **정해진 실행 경로를 부르기만** 하고, 실제 조치는 별도 러너가 카탈로그에 있는 playbook으로만 한다(dev, 설계 구현 순서 3단계).
기준은 두 곳에서 가져왔다: 3단계 계획(설계 사이트 `62-stage3-plan.html`)의 0~8단계 완료 기준, 로드맵(`31-roadmap.html`) 3단계 행(항목 P3·R1·R3·A0·A1·A3·A4, 완료 기준 "같은 id 2회에 실행 1회, TTL 차단, 재실행 거부", 중단 조건 "Hermes가 러너 자격증명에 닿음", 비용 $0).

시각은 KST. 판정 명령은 이 저장소 루트에서 실행한다(ops-exec 시험은 ops-exec main).
**판정 상태: 확정(12-10 14:36), ❌ 0건. 3단계 완료 선언: 사용자 12-10 14:37 KST 확인.** 남은 일: 차트 preStop의 운영(main) 승격(2단계 G2 경로, Slack 승격 요청).

## 지금 다시 돌린 판정 명령(12-10 13:15~13:19)

| 명령 | 결과 |
|---|---|
| `python3 bin/check-boundary.py` | 90항목 통과(러너 컨테이너 경계·Hermes 읽기 계정 금지 항목 포함) |
| `python3 bin/check-exec.py` | 24/24 통과(자격증명 = 허용 목록 8개, App 권한, 러너 2개·그룹, 카탈로그↔Hermes, workflow 켜짐, 장부 run 존재, 정지 표시, 가드) |
| `python3 bin/check-apps.py` · `check-people.py` | 통과 |
| `python3 bin/verify-audit.py` | 이상 없음 |
| `python3 bin/check-grafana-key.py` | 36항목 통과 |
| `python3 bin/db-lab-up.py --check` | 13/13 통과 |
| `python3 bin/bastion-lab-up.py --check` | 12/13. 실패 1건은 "보안 업데이트 대상 0개(패치 시험 재료)"로, 12-10 12:45 Slack 패치가 모두 적용해 생긴 결과다(시험 재료가 소진됨, 결함 아님). 다시 시험하려면 `--reset` |
| 시험 | ops-agent 201건(건너뜀 3: Hermes 이미지 안 전용), ops-exec 53건 통과 |
| `python3 bin/llm-spend.py --since 2026-12-09 --cap 10` | 추정 $0.894 / 3단계 상한 $10(8.9%, 12-09 2단계 끝부분 포함한 위쪽 추정) |

## 계획 0~8단계 완료 기준

| # | 기준 | 근거(`docs/stage3-record.md`) | 상태 |
|---|---|---|---|
| 0 | 공식 문서 확인 결과와 결정 6건이 결정 기록에 있음 | 3-0 확인, 결정 표(12-09 16:48) | ✅ |
| 1 | 러너 2개 Idle, 경계 점검 통과, 공개 저장소에는 러너 0개 | 3-1(17:35), 오늘 check-exec 러너 2개 online·그룹 공개 불허 | ✅ |
| 2 | 정지 표시 켜고 끄기 1회, 같은 id 2회에 실행 1회, 동시 3건 모두 최종 종료, re-run 조치 0회, 정지 표시 켜면 조치 0회 | 3-2 실물 시험 4종(12-09 17:50~18:17) | ✅ |
| 3 | Slack 요청 → 요청 상태 Issue → run → 결과물 1건이 한 request_id로 이어짐 | 3-3 op-f096bf38(Issue #52, run 48291943030) | ✅ |
| 4a | 재시작이 실제로 되고 파드 이름이 바뀜 | 3-4 1·2회(세대 9→10→11, 새 파드만 준비), 3회째 상한 거절 조치 0 | ✅ |
| 4b | **배포 중이면 시작 안 함**(Argo CD Synced·Healthy, 진행 중 rollout 없음 확인 뒤 교체) | 3-8 보강: ops-exec PR 69, Slack 시험 (가) op-19bc7607 "배포 중이라 시작하지 않음, 조치 0회" | ✅ |
| 4c | **5분간 합성 요청 60회(5초 간격) 실패 0회** | 1차(13:33, op-8a9bfba6) 59/60: 옛 파드 종료 순간 연결 거부(앱 차트에 preStop 없음) → 플랫폼 PR 96(dev)로 preStop sleep 5초 → 재시험(14:34, op-9f2068a2) **60/60** | ✅ |
| 5 | 만료 뒤 로그인 거부, 기존 세션 종료, 비밀번호 값 삭제, 앱 계정 이름 요청 거절 | 3-5: `temp_ro_3b500001` primary·replica 세션 종료·삭제, Secret 삭제, "만료 후 유지"는 로그인 차단. 계정 이름은 요청 번호로만 정해져 고를 수 없고, "postgres 계정 줘"는 툴 없이 거절 | ✅ |
| 6 | 에이전트를 지운 뒤 up이 다시 1, 패치 전후 패키지 버전이 다름 | 3-6: 12-09 23:09 `up` 0→1, 12-10 12:45 패치 43개(`libc6` 등 버전 변경) | ✅ |
| 7 | 쓰기 자격증명(허용 목록 밖) 0건, re-run 조치 0회, 점검 통과 | 3-7: check-exec 24/24, 공격 11/11·플랫폼 push 2/2 거부, 사용자 re-run(run 48319538838 attempt 2) claim 거절·Issue 변화 없음 | ✅ |
| 8 | 이 문서와 구현 기록, 기준 전부 통과 | 이 문서, 설계 사이트 impl-s28~s36 | ✅(선언은 사용자 확인) |

## 로드맵 3단계 항목

| 항목 | 기준(설계) | 근거 | 상태 |
|---|---|---|---|
| P3 playbook 실행 툴 | Slack 요청→Issue→run→결과물 1건이 한 request_id, 재실행 거부 | 3-3, 3-4 같은 스레드 재요청 거부, 3-7 re-run·API 다시 실행 거부 | ✅ |
| R1 요청과 실행 사이 레이어 | Hermes 컨테이너의 쓰기 자격증명 0건(PR·dispatch App 키 외), 과거 run 재실행해도 조치 0회 | 3-7 자격증명 목록 = 허용 8개, re-run 2종(API·화면) 조치 0 | ✅ |
| R3 같은 요청은 같은 상태로 | 같은 request_id 2회에 재시작·Issue·결과물 1건, 동시 3건 모두 최종 종료 | 3-2(noop), 3-6 실행 접수 뒤 "중단" 거절(exec_dispatched) | ✅ |
| A0 요청→playbook→dispatch→러너 | dev에서 요청→파드 변화→결과물, 정지 표시 켜면 조치 0회 | 3-2 정지 표시, 3-4 파드 교체 | ✅ |
| A1 rolling-restart | rollout·합성 요청 | 4a·4b·4c ✅(재시험 60/60) | ✅ |
| A3 rds-temp-user | 로그인 성공, dev 일회용 Secret, 만료 처리 | 3-5 | ✅ |
| A4 monitoring-agents·security-patch | `up`=1, 버전 변화 | 3-6 | ✅ |

## 중단 조건·비용

| 기준 | 근거 | 상태 |
|---|---|---|
| Hermes가 러너 자격증명에 닿지 않음(러너 토큰·kubeconfig·Docker 소켓) | check-boundary·check-exec: 0건 | ✅ |
| 정지 표시를 켰는데 조치가 일어나지 않음 | 3-2 정지 표시 시험 조치 0 | ✅ |
| 인프라 비용 $0 | minikube, 자체 호스팅 러너, GitHub 러너 판정 job(Free 한도) | ✅ |
| LLM 3단계 상한 $10 | $0.894 | ✅ |

## 남은 위험(기록, 다음 단계에서 다룸)

- hermes-exec의 Actions 쓰기로 workflow 끄기·run·로그 삭제·실행 취소는 막을 수 없다. check-exec가 탐지한다(workflow 켜짐, 장부 run 존재).
- 요청 스레드는 첫 글 작성자와 60분 신선도만 본다. 원문 내용 검사는 4단계 prod 화면 승인에서 다룬다.
- dev-bastion은 컨테이너라 파드가 다시 뜨면 패치 전 이미지로 돌아간다. prod는 EC2 bastion·SSM(6단계).

## 보강 계획(❌ 2건)

1. `rolling-restart.yml` 사전 확인: Argo CD Application이 Synced·Healthy이고 대상 Deployment에 진행 중 rollout이 없을 때만 restartedAt을 바꾼다. 아니면 조치 0회로 실패하고 이유를 결과에 남긴다. dev-act에 Argo CD Application 읽기 권한을 더한다(`target/ops-runner-rbac.yaml`).
2. 시험: (가) 배포 중(이미지 태그를 바꿔 rollout 진행 중이거나 Argo CD OutOfSync)일 때 재시작 요청 → 조치 0회. (나) 재시작 중 5분간 5초 간격 HTTP 합성 요청 60회 → 실패 0회.
