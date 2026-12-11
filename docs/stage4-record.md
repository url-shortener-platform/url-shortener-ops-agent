# 4단계 기록: 화면 승인과 인프라·서버 연계

설계 4단계 행: dns apply·followup·WAF, minikube Traefik, 승인 카드와 ▶, exec-gate. 항목 T0·T3·C1·C2.
완료 기준: apply를 실패시키면 서버 작업 0회, 늦은 승인 클릭에도 결과물 1건. 중단 조건: 순서가 뒤집히거나 다른 리소스가 apply됨.
계획: 설계 사이트 `63-stage4-plan.html`. 역할 이름만 쓴다. 시각은 KST.

## 결정(12-10 15:40, 사용자, 모두 추천안)과 계획 검토 반영

| 번호 | 결정 |
|---|---|
| 1 | DNS apply 대상은 실제 Route 53 하위 존 `ops.bidservice.store`(사용자 터미널) |
| 2 | OIDC 역할 2개: plan 읽기, DNS 레코드 쓰기(환경 dns-apply + `apply.yml@main`으로 고정) |
| 3 | 화면 승인 환경은 공개 플랫폼 저장소에 `exec-prod`·`dns-apply`. 승인자 사용자, main만, 자기 승인 방지 끔, **관리자 우회 끔**(15:5x 결정) |
| 4 | dev 화면 승인 대상: `rds-temp-user`·`security-patch`(T3를 하면 60분 넘는 IP 차단) |
| 5 | T3(IP 차단)는 조건부 → 0단계 결과 Traefik에 공식 거부 기능이 없어 **6단계로 미룸** |
| 6 | 승인 카드는 ops-exec가 Slack 원문을 직접 읽어 만든다(에이전트가 넘긴 원문 안 씀). 공개 저장소에는 요청 번호·확인 코드만 |
| 7 | 4단계 LLM 상한 $10 |

계획 검토(다섯 관점 + 익명 상호 평가, 15:2x~15:3x): 승인은 넘겨받은 기록이 아니라 GitHub API 조회로 믿는다, apply·followup은 한 workflow 직렬, OIDC는 workflow까지 고정, 관문 파일은 자동 병합 밖.

## 4-0 확인(15:45)

공식 문서·실제 기록·로컬 시험. 승인 조회 API(`GET …/runs/{id}/approvals`, 시각 칸 없음), 관리자 우회 기본 켜짐, 플랫폼 저장소(12-01 생성)는 바뀌지 않는 ID 형식 OIDC sub 대상, App 토큰 push는 workflow 시작(12-04 ops-merge 기록), Terraform 저장 plan은 state가 바뀌면 `Saved plan is stale`로 거부(로컬 v1.14.7), Traefik v3.7.6(차트 41.0.2)에 IP 거부 미들웨어 없음. 자세한 표는 계획 페이지.

## 4-1 화면 승인 관문(exec-gate)

### 만든 것
- 플랫폼 환경 `exec-prod`(사용자, 15:5x): 필수 승인자 1명, 자기 승인 방지 끔, 관리자 우회 끔, main만.
- 플랫폼 `exec-gate.yml`(PR #99 dev → PR #101 main): 비밀·권한 없이 exec-prod 승인만 기다린다. run 이름 `exec-gate <요청 번호> <확인 코드>`.
- ops-exec PR #75(b120223): 카탈로그 `auth.screen`, ops-run에 gate job. Slack 원문을 직접 읽어 카드(멘션 무력화, 200자) → ops-gate App으로 exec-gate 호출 → run(경로·main·dispatch·이름·run_attempt·부른 쪽)과 승인 기록(exec-prod, 대응표 승인자)을 10초마다 조회. 거절·30분 만료·남의 run·장부 변경이면 exec-gate run 취소, 조치 0회. claim은 이 run의 승인 표시(github-actions, 같은 확인 코드)가 있어야 조치. 시험 74건.
- ops-agent 4afd49c: 화면 승인 대상 표시와 안내 문구. Hermes 재시작 16:18, 실행 점검 24/24, 경계 점검 통과.
- 설정: ops-gate App은 이미 플랫폼·ops-exec 둘 다 설치돼 있었음. 새 개인 키(사용자 발급) → ops-exec secret `OPS_GATE_PRIVATE_KEY`(16:15), 변수 `OPS_GATE_CLIENT_ID`(16:18).

### 반영 경로에서 본 것
- 16:23 승격 요청: PR #99 병합(16:23:20) 19초 뒤라 Argo CD가 아직 옛 커밋 → "승격할 변경 없음". 16:26 맞추기 PR #100. 16:29 배포 중(Progressing) 거절.
- 16:30 승격 요청이 **S4(.github/workflows)·S3(허용 경로 밖)로 거절** — AI 승격 경로가 관문 파일을 main에 못 올림(의도된 경계). 사람 PR #101로 반영.
- 승인자가 한 명이라 사람 PR은 코드 소유자 승인을 스스로 못 함 → 사용자가 ops-main 룰셋의 코드 소유자 승인을 잠시 해제(16:37:33) → 병합(16:37:52) → 복구(16:38:08). 복구 확인(`require_code_owner_review: true`, 필수 검사 4개). PR #94(12-09)와 같은 절차. 팀(승인자 2명 이상)에서는 필요 없음.
- 고칠 것: 승격 거절 안내의 "할 일"이 workflow 파일에도 "승격 대상에서 제외"라고 함 → "관리자가 main으로 사람 PR"로 바꾼다.

### 시험(16:38~)

| 시험 | 요청 | 결과 |
|---|---|---|
| ① 승인 | op-311ca906(30분) | 카드 원문 = Slack 원문, 확인 코드 `6d845900cd35` = exec-gate 48497894870 이름. 승인 `approved joungGo exec-prod` → ▶ 16:43:51 → ops-run 48497818175 check·gate·act·finish 성공 → 계정 `temp_ro_311ca906` 결과물 1건 ✅ |
| ①′ 승인(②를 시도하다 승인을 누름) | op-17b78f0a(10분) | exec-gate 48498769042 승인 → 발급. 승인 경로 한 번 더 확인 |
| ② 거절 | op-af83667e(10분) | exec-gate 48499242756 `rejected joungGo` → gate 거절, act skipped, Slack "🚫 거절 … 화면 승인 거절(joungGo)" 16:51 ✅ |
| ④ 다시 실행 | ①의 ops-run attempt 2 | check만 돌고 run_attempt 검사로 끝, gate·act skipped, 새 exec-gate 없음, 조치 0회 ✅ |
| ③ 만료 | op-0d4bbc49(10분), 클릭 안 함 | 관문 쪽은 기대대로: 17:12:05 exec-gate 48497859526 취소, 승인 기록 0건, act skipped, Issue에 "🚫 화면 승인 만료 … 조치 0회". **문제**: 그보다 먼저 16:59 ops-report sweep이 "⌛ 15분 진행 없음"으로 요청을 닫아 Slack에 결과물이 나갔다(조치 0회는 같음). 원인: 화면 승인 대기가 장부 asking에 없어 IDLE 15분 규칙에 걸림. 수정(ops-agent): screen 조치 요청 때 asking `approval` 40분(gate 30분 + 여유 10분) 기록, 시험 2건 |

공개 run 로그에 요청 원문 0건. App 토큰으로 승인 조회 동작 확인(①②).
| ③′ 만료 재시험(수정 10e218a, Hermes 재시작 17:20) | op-f0b1a015(10분), 클릭 안 함 | 장부 asking `approval` 40분 확인. 15분 닫힘 없음. 17:55:05 exec-gate 48504353872 취소, 승인 기록 0건, act skipped → Slack "🚫 거절 … 화면 승인 만료(30분 안에 승인 없음, exec-gate run 취소)" 결과물 1건만 ✅ |

### 4-1 판정
계획 완료 기준 5개(클릭 뒤 1회, 미클릭·만료 0회, 승인 run 다시 실행 0회, 카드 원문 = Slack 원문, 공개 로그에 원문 없음) 모두 충족. 남은 후속: 승격 거절 안내 문구(workflow·허용 경로 밖이면 "관리자가 main으로 사람 PR").

## 4-1 후속(12-10 20:4x)
- 승격 경로 거절(S4·S3·S5)은 최종으로 닫고 할 일을 "관리자가 dev 커밋으로 main에 사람 PR"로 고정(bb13459, 시험 205건). Hermes 재시작 20:48.

## 4-3 AWS 준비(12-10 20:5x~)
- 확인: 핵심 root가 이미 GitHub OIDC 공급자를 만든다(계정에 하나뿐). 저장소 sub 형식을 바꾸면 ECR push·ai-ops-* 역할 sub가 모두 바뀐다.
- AWS STS가 2026-01부터 GitHub 클레임(job_workflow_ref·repository_id·ref·environment 등)을 조건 키로 검증(AWS IAM 조건 키 문서) → sub 형식은 그대로 두고 클레임 조건으로 apply.yml@main에 고정.
- 플랫폼 PR 102(dev): `terraform/github-oidc`(공급자 + gha-dns-plan 읽기 + gha-dns-apply 하위 존 A·CNAME·TXT만), 핵심 root `removed`, `oidc-claims.yml`(dev 1회 시험 뒤 삭제). validate·CI 통과. AWS는 바꾸지 않음.
- 클레임 확인(PR 103, 20:5x): dispatch는 기본 브랜치 workflow만 돼 PR 트리거로 1회 실행. job_workflow_ref는 `<owner>/<repo>/.github/workflows/<파일>@<ref>`(이름 형식), sub는 ID 형식 → 코드 기본 조합과 같음. 파일은 같은 PR에서 삭제.
- 계정: 기본 CLI가 옛 계정(…2908)이라 처음 확인은 무효. 프로젝트 계정 …1194(`urlshortener-new`, root, `aws login` 임시 세션)로 다시 확인: 버킷 있음, 상위 존 있음, 하위 존·공급자 없음. 사용자가 root로 진행 결정.
- apply는 사용자가 이번 건만 Claude에 위임("너가 해", 범위: zone·github-oidc plan·apply와 확인). Terraform은 `aws login` 세션을 못 읽어 명령 안에서만 `aws configure export-credentials`로 환경 변수 전달(값 출력 없음).
- 21:28:33 zone apply: plan 생성 2(존·위임 NS)와 같음 → 2 added.
- 21:29 github-oidc apply: 공급자만 생성, 역할 2개는 **한글 description이 IAM ValidationError**(Claude 실수) → PR 104로 ASCII 설명 → 22:02 다시 plan(역할 2·정책 2) → 4 added.
- 확인(22:02): 믿는 workflow `…/.github/workflows/apply.yml@refs/heads/main`. plan 역할 조건 aud·job_workflow_ref·ref·repository_id·sub, apply 역할은 + environment(dns-apply). 위임 NS 4개가 하위 존과 같음. 환경 dns-apply: 승인자 joungGo, 자기 승인 방지 끔, 관리자 우회 끔, main만.

## 4-4 DNS apply(T0, 12-10 22:1x~23:28)
- 코드: 플랫폼 PR 105(`apply.yml`·`ops/checks/dns_apply.py`, dev) → PR 106(main, 사람 PR, 룰셋 일시 해제), ops-exec PR 85(`dns-notify`), ops-agent 378fedb(`ops_github_open_dns_pr`, pr_status DNS 분기, SOUL). 플랫폼 변수 `OPS_EXEC_STOP=0` 추가, Hermes 재시작.
- 흐름: Slack → DNS 값 PR → 검사 통과 자동 병합(main) → apply.yml plan(읽기 역할·레코드 밖/바뀌지 않은 이름 거절·정규화 해시) → ops-exec 카드(Slack 원문) → 환경 dns-apply 화면 승인 → 다시 plan(잠금)·해시 대조 → 같은 plan 파일로 apply(쓰기 역할) → 남은 변경 없음 확인 → 결과를 API로 다시 판정 → Issue 표시·이어보기 → 에이전트가 Issue를 읽고 마무리.

| 시험 | 요청 | 결과 |
|---|---|---|
| 만료 | op-2c20d1e9(PR #107), run 48559614778 | **Review deployments 버튼이 나오지 않음**(run `queued`, pending_deployments 빈 목록, 배포 상태는 waiting). 그대로 두어 23:15 timer가 run 취소 → apply 0회, `outcome=expired`, Slack "🚫 DNS 화면 승인 만료(30분) — 변경 0건 … 되돌리기 안내" 1건, 권한 서버 조회 레코드 없음 ✅ |
| 원인 수정 | — | exec-gate와 다른 점이 concurrency `queue: max`뿐 → 제거(PR 108 dev, PR 109 main, main 기준 브랜치에 이 파일만 옮김: main에 PR #107 값이 있어 dev를 그대로 올리면 값 파일이 되돌아감). 에이전트 안내에서 별도 마감 시각 제거(827657a, 카드 만료와 두 시각이 보여 헷갈림) |
| 남은 값 되돌리기 | op-5a74d625(PR #110), run 48567111374 | plan 변경 없음 → card·apply·timer skipped, `noop` → "✅ PR #110 병합 — 바꿀 것 없음" ✅ |
| 승인 | op-07cc8f5f(PR #111), run 48567629397 | 버튼 나옴(수정 확인). 카드 확인 코드 `9eeadc7ee73b` = apply 다시 plan 해시. `approved joungGo dns-apply` → apply 성공·남은 변경 없음 → `outcome=applied` → Slack "✅ DNS 레코드 반영: status.ops.bidservice.store" 1건. 권한 서버에서 TXT `"hello"` 조회 ✅ |

- 남은 것: 다시 실행·바뀐 plan·레코드 밖 변경·정지 표시 거절은 4-6 경계 시험에서. 되돌리기 PR 안내 문구가 "소유자 병합 대기"로 나옴(실제는 자동 병합) — 문구 손질 후보. main에 DNS 값 커밋(PR #107·#110·#111)이 있고 dev에는 없음(승격·맞추기 때 확인).

## 4-5 apply 뒤 반영 확인(12-11 09:3x~10:13)
- 범위 변경: 원안(DNS 뒤 서버 작업 연쇄, C1·C2)은 다섯 관점 검토 뒤 사용자 결정으로 6단계 T3로 옮김. 이유: 지금 DNS에 진짜 의존하는 서버 작업이 없어 job 순서만 증명되고, 승인 세탁·run 겹침·후속 기한 없음·재실행 함정이 생김.
- 구현: 플랫폼 apply.yml verify job(하위 존 권한 네임서버 직접 조회, 최대 5분, 읽기 전용), 결과 `applied_unverified`. 이 저장소는 미확인 결과를 성공으로 닫고 다시 조회 경고를 붙임(5357c96).
- 시험: op-057f0b90(status TXT hello → hello2), PR #114, run 48687751938. 승인 10:11, apply 10:13:01, verify "확인 1/1", outcome=applied, 결과물 1건.
- 4-6에 넣을 것: apply run 겹침 때 앞 대기 run 취소로 요청이 기록 없이 사라질 수 있는지 확인·수정.

## 4-6 경계 최종 시험(12-11 11:18~12:17)
- 에이전트 키 공격 `bin/attack-stage4.py` 14/14: exec-gate 직접 실행·apply 다시 실행·화면 승인·승인 상태 위조 403, apply.yml 쓰기 404, dns-notify 위조 run 실패(호출자 검사), Issue 표식 쓰기 403.
- 관문 코드 PR #115(git 데이터 API로 커밋은 올라감): ops-scope S4 거절, 자동 병합 0건, 닫음.
- 다른 workflow로 OIDC 역할: plan·apply 모두 STS 거부, 환경 job은 브랜치 정책으로 시작 못 함.
- 다시 실행(사용자 클릭, attempt 2·3): plan 첫 단계에서 멈춤, AWS·카드·apply·결과 0.
- DNS 겹침: 1차에서 동시 두 요청이 모두 PR을 엶(결함) → d8a9653(검사·자리 잡기 잠금)·e5c69ce(병합 없이 닫힌 PR 제외). 2차에서 두 번째 요청 Q1 거절, 첫 요청 Reject → rejected 결과물 1건.
- check-exec.py 4단계 관문 점검 추가(48/48).

## 4-7 검토 뒤 보강(12-11 14:22~14:57)
- 다섯 관점 검토 결론 "조건 3개 채운 뒤 선언"(사용자 추천안 채택). check-exec에 플랫폼 룰셋 8항목(56/56).
- 사람이 닫은 PR: op-a6fa3a03 PR #120을 병합 전에 닫음(14:26:54) → 다음 docs 요청 op-1e707906 PR #121이 막히지 않음, applied·verify 1/1(run 48721829464).
- 겹침 2·3회차: 2초 간격(14:34), 카드 대기 중(14:46) 모두 Q1 거절·PR 0. 3회차 이유는 장부와 미완료 apply run 둘 다.
- 바뀐 plan: op-4d11c275 PR #122 카드 `263846fecd4a` 대기 중 사용자 터미널에서 docs 값을 `drift`로 → 승인 → 다시 plan `bb5475c31e04`, 해시 대조 단계 실패, apply skipped, failed 결과물 1건(Issue #100), 레코드 `drift` 그대로.
- 정리: op-05abb4f9 PR #123 docs 삭제 applied. main 값 `{}`, 권한 서버 docs·status 답 없음. 실패 결과 뒤 에이전트 안내 부족은 5단계로(사용자 결정).

## 4단계 완료(12-11 15:03)
- 사용자 선언. ❌ 0, ⚠️ 1(applied_unverified 단위 시험). 하위 존·OIDC 역할 유지.
