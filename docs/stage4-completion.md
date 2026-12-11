# 4단계 완료 기준과 판정 기록

4단계 목표: 자동 4종 밖의 조치와 인프라 변경은 **사람이 GitHub 화면에서 승인한 run만** 실행한다(화면 승인 관문 exec-gate, DNS apply T0). 승인은 넘겨받은 기록이 아니라 GitHub API 조회로 믿는다.
기준은 두 곳에서 가져왔다: 4단계 계획(설계 사이트 `63-stage4-plan.html`)의 0~7단계 완료 기준, 로드맵(`31-roadmap.html`) 4단계 행(완료 기준 "apply를 실패시키면 서버 작업 0회, 늦은 승인 클릭에도 결과물 1건", 중단 조건 "순서가 뒤집히거나 다른 리소스가 apply됨").
범위 변경 2건은 사용자 결정이다: T3(IP 차단)는 6단계로(12-10, 0단계 결과), 인프라 뒤 서버 작업 연쇄(C1·C2)는 6단계 T3로(12-11 09:4x, 다섯 관점 검토 뒤).

시각은 KST. 판정 명령은 이 저장소 루트에서 실행한다(ops-exec·플랫폼 시험은 각 main).
**판정 상태: 판정 대기(사용자 확인 전). ❌ 0건, ⚠️ 2건(실물 대신 단위 시험으로 확인한 경로).**

## 지금 다시 돌린 판정 명령(12-11 12:28)

| 명령 | 결과 |
|---|---|
| `python3 bin/check-boundary.py` | 통과 |
| `python3 bin/check-exec.py` | 48/48 통과(3단계 24항목 + dns-notify 호출자 + 4단계 관문 23항목: 환경 exec-prod·dns-apply, CODEOWNERS 관문 파일, apply.yml 검사, OIDC 신뢰 조건) |
| `python3 bin/check-apps.py` · `check-people.py` | 통과 |
| `python3 bin/verify-audit.py` | 이상 없음 |
| 시험 | ops-agent 222건(건너뜀 3: Hermes 이미지 안 전용), ops-exec 84건, 플랫폼 `ops/checks` 75건(건너뜀 1) 통과 |
| `python3 bin/llm-spend.py --since 2026-12-10 --cap 10` | 추정 $1.303 / 4단계 상한 $10(13.0%) |

## 계획 0~7단계 완료 기준

| # | 기준 | 근거(`docs/stage4-record.md`) | 상태 |
|---|---|---|---|
| 0 | 공식 문서 확인, 항목마다 되는지와 근거, T3 진행 여부 | 4-0(12-10 15:45): 승인 조회 API, 관리자 우회 기본값, OIDC sub 형식. T3는 Traefik 공식 거부 기능이 없어 6단계로 | ✅ |
| 1 | 클릭 뒤 1회, 미클릭·만료 0회, 승인 run 다시 실행 0회, 카드 원문 = Slack 원문, 공개 로그에 원문 없음 | 4-1 시험 ①②③③′④(12-10 16:38~17:55), 판정 18:01 | ✅ |
| 2 | (T3 Traefik·IP 차단) | 6단계로 미룸(결정 5) | — 범위 밖 |
| 3 | 하위 존 NS 조회, 역할 신뢰 조건이 환경+workflow로 고정 | 4-3(12-10 22:02): 위임 NS 4개, plan 역할 aud·job_workflow_ref·ref·repository_id·sub, apply 역할 + environment. 4-6 다른 workflow 시도에서 STS 거부로 실물 확인 | ✅ |
| 4 | 레코드가 클릭·apply 뒤 조회 | op-07cc8f5f(PR #111, run 48567629397) 권한 서버 TXT 조회. op-057f0b90(PR #114) verify "확인 1/1" | ✅ |
| 4 | 재실행·만료 뒤 클릭은 apply 0회 | 재실행: run 48687751938 attempt 2·3이 plan 첫 단계에서 멈춤(4-6). 만료: op-2c20d1e9 timer가 run 취소, apply 0(4-4) | ✅ |
| 4 | 다른 리소스·바뀐 plan은 apply 0회 | 플랫폼 `ops/checks/tests/test_dns_apply.py` PlanTest(레코드 밖 주소·바뀌지 않은 이름 거절), apply job `--want` 해시 대조(불일치면 `failed`). **실물 run으로는 만들지 않음**(레코드 밖 변경은 값 PR 검사에서 먼저 막혀 main까지 갈 수 없음) | ⚠️ 단위 시험 |
| 4 | 원복 PR로 레코드 삭제 확인 | op-ca482f87(PR #116, run 48702148817): status 삭제 → verify "확인 1/1"(답 없음). 남은 값 되돌리기 op-5a74d625(#110)·op-788cc1c7(#119) `noop` | ✅ |
| 5 | 성공·확인 결과물 1건·Issue 기록 | op-057f0b90 run 48687751938 `applied`, Issue #90 카드·결과 표식 각 1, Slack 결과 1 | ✅ |
| 5 | 거절·만료 결과물 1건·Issue 기록 | 거절 op-abeea0a0(PR #118, run 48702979805) `rejected`, Issue #94, Slack 되돌리기 안내. 만료 op-2c20d1e9(4-4) | ✅ |
| 5 | 성공·미확인, 늦은 클릭 | `applied_unverified`: 플랫폼 VerifyTest·OutcomeTest, ops-exec `test_applied_unverified_is_recorded`, ops-agent `test_applied_unverified_settles_success_with_warning`. 늦은 클릭: timer가 기한에 run을 취소해 버튼이 사라지고, 그 사이 승인은 guard가 기한을 다시 봐 `expired`(OutcomeTest "늦은 클릭"). **실물로는 만들지 않음**(권한 서버가 바로 응답해 미확인이 나오지 않음) | ⚠️ 단위 시험 |
| 6 | 에이전트 키 직접 호출, 승인 기록 위조, 승인 run 다시 실행, 관문 workflow PR, 다른 workflow 역할, run 겹침 → 모두 조치·apply·병합 0회, 점검 통과 | 4-6(12-11 11:18~12:17): `attack-stage4.py` 14/14, PR #115 ops-scope S4 거절·자동 병합 0건, run 48698308080 STS 거부, attempt 2·3 멈춤, 겹침 결함 수정(d8a9653·e5c69ce) 뒤 재시험 Q1 거절, check-exec 48/48 | ✅ |
| 7 | 완료 판정 문서, 구현 기록, 하위 존 유지·삭제 결정 안내 | 이 문서, 설계 사이트 `60-impl-log.html` 4-1~4-6, 아래 "하위 존" | ✅(선언 대기) |

## 로드맵 4단계 행

| 항목 | 판정 |
|---|---|
| 완료 기준 "apply를 실패시키면 서버 작업 0회" | 4단계에는 apply 뒤 서버 작업이 없다(연쇄는 6단계 T3로, 12-11 결정). apply 실패·거절·만료 모두 결과물 1건이고 다른 실행 0회 ✅ |
| 완료 기준 "늦은 승인 클릭에도 결과물 1건" | 만료 op-2c20d1e9 결과물 1건(4-4). 화면 승인 관문 쪽은 4-1 ③′ ✅ |
| 중단 조건 "순서가 뒤집히거나 다른 리소스가 apply됨" | 발생 0. apply는 plan 해시가 카드와 같을 때만, 역할은 하위 존 A·CNAME·TXT만 |
| 비용 | LLM $1.303/$10. AWS는 하위 존 1개(월 $0.50)와 쿼리 요금, 역할 무료 |

## 남은 위험과 다음 단계로 넘기는 것

- **한 번에 하나 자리 잡기**는 한 Hermes 프로세스 안의 잠금이다. Hermes를 여러 개 띄우면 다시 검토해야 한다(지금은 하나).
- **main 값과 실제 레코드 차이**: 거절·만료 뒤에는 되돌리기 PR 전까지 다음 DNS 변경이 plan에서 막힌다(의도). 결과물에 되돌리기 안내가 나간다.
- **6단계로 넘김**: T3(IP 차단), C1·C2 연쇄. 연쇄 설계 요구(후속 해시를 PR·카드에 표시하고 대조, 후속 기한, 요청 ID 1회 실행, 최신 main 확인·직렬화, ops-gate 권한 경계, then 값 지어내기 거절 시험)는 `63-stage4-plan.html#s45-council`.
- **사람 PR로만 main에 가는 관문 파일**: 반영할 때마다 룰셋을 잠시 해제해야 한다(승인자 1명). 다시 켰는지는 사람이 확인한다(검토에서 나온 지적).

## 하위 존 유지·삭제

`ops.bidservice.store` 하위 존과 위임 NS, OIDC 역할 2개(gha-dns-plan·gha-dns-apply)는 지금 레코드 0건이다. 유지 비용은 월 $0.50 정도다.
- 유지(추천): 6단계 T3·연쇄 시험에 그대로 쓴다. 지금 상태로 위험이 늘지 않는다(쓰기 역할은 화면 승인 + `apply.yml@main`에서만).
- 삭제: 사용자 터미널에서 `terraform/github-oidc`의 두 역할과 `terraform/dns/zone`을 destroy. 6단계에서 다시 만들어야 한다.
