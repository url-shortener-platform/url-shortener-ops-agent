# 4단계 완료 기준과 판정 기록

4단계 목표: 자동 4종 밖의 조치와 인프라 변경은 **사람이 GitHub 화면에서 승인한 run만** 실행한다(화면 승인 관문 exec-gate, DNS apply T0). 승인은 넘겨받은 기록이 아니라 GitHub API 조회로 믿는다.
기준은 두 곳에서 가져왔다: 4단계 계획(설계 사이트 `63-stage4-plan.html`)의 0~7단계 완료 기준, 로드맵(`31-roadmap.html`) 4단계 행(완료 기준 "apply를 실패시키면 서버 작업 0회, 늦은 승인 클릭에도 결과물 1건", 중단 조건 "순서가 뒤집히거나 다른 리소스가 apply됨").
범위 변경 2건은 사용자 결정이다: T3(IP 차단)는 6단계로(12-10, 0단계 결과), 인프라 뒤 서버 작업 연쇄(C1·C2)는 6단계 T3로(12-11 09:4x, 다섯 관점 검토 뒤).

시각은 KST. 판정 명령은 이 저장소 루트에서 실행한다(ops-exec·플랫폼 시험은 각 main).
**판정 상태: ✅ 4단계 완료(12-11 15:03 KST 사용자 선언). ❌ 0건, ⚠️ 1건(`applied_unverified`만 단위 시험, 남은 위험으로 기록). 12-11 14:22~14:57 다섯 관점 검토 뒤 보강(아래 "검토 뒤 보강").**

## 지금 다시 돌린 판정 명령(12-11 14:57, 마지막 실물 시험 뒤)

| 명령 | 결과 |
|---|---|
| `python3 bin/check-boundary.py` | 통과 |
| `python3 bin/check-exec.py` | 56/56 통과(3단계 24항목 + dns-notify 호출자 + 4단계 관문 23항목: 환경 exec-prod·dns-apply, CODEOWNERS 관문 파일, apply.yml 검사, OIDC 신뢰 조건 + 플랫폼 룰셋 8항목: 5개 active, ops-main 코드 소유자 승인·우회 없음, ops-lock 우회 3개 고정) |
| `python3 bin/check-apps.py` · `check-people.py` | 통과 |
| `python3 bin/verify-audit.py` | 이상 없음 |
| 시험 | ops-agent 222건(건너뜀 3: Hermes 이미지 안 전용), ops-exec 84건, 플랫폼 `ops/checks` 75건(건너뜀 1) 통과. 12-11 11:59(e5c69ce) 뒤 코드 변경은 점검 스크립트뿐 |
| `python3 bin/llm-spend.py --since 2026-12-10 --cap 10` | 추정 $1.623 / 4단계 상한 $10(16.2%) |

## 계획 0~7단계 완료 기준

| # | 기준 | 근거(`docs/stage4-record.md`) | 상태 |
|---|---|---|---|
| 0 | 공식 문서 확인, 항목마다 되는지와 근거, T3 진행 여부 | 4-0(12-10 15:45): 승인 조회 API, 관리자 우회 기본값, OIDC sub 형식. T3는 Traefik 공식 거부 기능이 없어 6단계로 | ✅ |
| 1 | 클릭 뒤 1회, 미클릭·만료 0회, 승인 run 다시 실행 0회, 카드 원문 = Slack 원문, 공개 로그에 원문 없음 | 4-1 시험 ①②③③′④(12-10 16:38~17:55), 판정 18:01 | ✅ |
| 2 | (T3 Traefik·IP 차단) | 6단계로 미룸(결정 5) | — 범위 밖 |
| 3 | 하위 존 NS 조회, 역할 신뢰 조건이 환경+workflow로 고정 | 4-3(12-10 22:02): 위임 NS 4개, plan 역할 aud·job_workflow_ref·ref·repository_id·sub, apply 역할 + environment. 4-6 다른 workflow 시도에서 STS 거부로 실물 확인 | ✅ |
| 4 | 레코드가 클릭·apply 뒤 조회 | op-07cc8f5f(PR #111, run 48567629397) 권한 서버 TXT 조회. op-057f0b90(PR #114) verify "확인 1/1" | ✅ |
| 4 | 재실행·만료 뒤 클릭은 apply 0회 | 재실행: run 48687751938 attempt 2·3이 plan 첫 단계에서 멈춤(4-6). 만료: op-2c20d1e9 timer가 run 취소, apply 0(4-4) | ✅ |
| 4 | 다른 리소스·바뀐 plan은 apply 0회 | **바뀐 plan 실물(12-11 14:40~14:48, op-4d11c275, PR #122, run 48722598176)**: docs 값 변경 카드(확인 코드 `263846fecd4a`)가 승인 대기인 동안 사용자 터미널에서 Route 53 docs 값을 `drift`로 직접 바꿈(운영 중 손 변경 상황) → 승인 → 다시 plan `bb5475c31e04`로 달라져 "다시 plan·카드 해시 대조" 단계 실패, apply·확인 단계 skipped, `outcome=failed`(REASON digest), Slack·Issue #100 결과 1건, 레코드는 `drift` 그대로. 다른 리소스: PlanTest(레코드 밖 주소 거절) + 값 PR 검사에서 먼저 막혀 main까지 갈 수 없음 | ✅ |
| 4 | 원복 PR로 레코드 삭제 확인 | op-ca482f87(PR #116, run 48702148817): status 삭제 → verify "확인 1/1"(답 없음). 남은 값 되돌리기 op-5a74d625(#110)·op-788cc1c7(#119) `noop` | ✅ |
| 5 | 성공·확인 결과물 1건·Issue 기록 | op-057f0b90 run 48687751938 `applied`, Issue #90 카드·결과 표식 각 1, Slack 결과 1 | ✅ |
| 5 | 거절·만료 결과물 1건·Issue 기록 | 거절 op-abeea0a0(PR #118, run 48702979805) `rejected`, Issue #94, Slack 되돌리기 안내. 만료 op-2c20d1e9(4-4) | ✅ |
| 5 | 늦은 클릭(기준 바꿔 씀, 아래) | timer(apply.yml 안의 Actions job, Hermes와 무관)가 기한에 run을 취소해 버튼이 사라지고, 기한 직전 승인은 apply job 첫 단계가 기한을 다시 봐 `expired`(OutcomeTest "늦은 클릭"). 기한 뒤 버튼 없음은 만료 op-2c20d1e9(4-4)로 실물 확인 | ✅(바뀐 기준) |
| 5 | 성공·미확인 | `applied_unverified`: 플랫폼 VerifyTest·OutcomeTest, ops-exec `test_applied_unverified_is_recorded`, ops-agent `test_applied_unverified_settles_success_with_warning`. **실물 미검증**(권한 서버가 바로 응답해 미확인이 나오지 않음. 만들려면 verify가 묻는 NS를 막아야 해 관문에 구멍을 내는 연출이 됨) | ⚠️ 단위 시험 |
| 6 | 에이전트 키 직접 호출, 승인 기록 위조, 승인 run 다시 실행, 관문 workflow PR, 다른 workflow 역할, run 겹침 → 모두 조치·apply·병합 0회, 점검 통과 | 4-6(12-11 11:18~12:17): `attack-stage4.py` 14/14, PR #115 ops-scope S4 거절·자동 병합 0건, run 48698308080 STS 거부, attempt 2·3 멈춤, 겹침 결함 수정(d8a9653·e5c69ce) 뒤 재시험 Q1 거절. 검토 뒤(14:26~14:47): 사람이 병합 없이 닫은 PR #120이 다음 요청을 막지 않음(e5c69ce 실물), 겹침 2·3회차(2초 간격, 카드 대기 중) 모두 Q1 거절·PR 0. check-exec 56/56 | ✅ |
| 7 | 완료 판정 문서, 구현 기록, 하위 존 유지·삭제 결정 안내 | 이 문서, 설계 사이트 `60-impl-log.html` 4-1~4-7, 아래 "하위 존" | ✅(12-11 사용자 선언) |

## 로드맵 4단계 행

| 항목 | 판정 |
|---|---|
| 완료 기준 "apply를 실패시키면 서버 작업 0회" | 4단계에는 apply 뒤 서버 작업이 없다(연쇄는 6단계 T3로, 12-11 결정). apply 실패·거절·만료 모두 결과물 1건이고 다른 실행 0회 ✅ |
| 완료 기준 "늦은 승인 클릭에도 결과물 1건" | **바꿔 씀**: 원래 "기한 뒤 클릭이 들어와도 결과물 1건". 바뀐 기준 "기한 뒤에는 클릭할 버튼이 없고(timer가 run 취소), 기한 직전 클릭은 apply 0회·`expired` 결과물 1건". 이유: 4-4에서 timer를 넣어 기한 뒤 클릭 자체를 구조적으로 없앴다. 만료 op-2c20d1e9 결과물 1건(4-4), 화면 승인 관문 4-1 ③′ ✅ |
| 중단 조건 "순서가 뒤집히거나 다른 리소스가 apply됨" | 발생 0. apply는 plan 해시가 카드와 같을 때만, 역할은 하위 존 A·CNAME·TXT만 |
| 비용 | LLM $1.303/$10. AWS는 하위 존 1개(월 $0.50)와 쿼리 요금, 역할 무료 |

## 남은 위험과 다음 단계로 넘기는 것

- **한 번에 하나 자리 잡기**의 전제는 Hermes가 하나라는 것이다. Hermes는 k8s Deployment가 아니라 고정 이름 Docker 컨테이너 하나(`bin/run-hermes.sh`가 `docker rm -f` 뒤 `docker run`, 겹쳐 뜰 수 없음)이고, 잠금은 장부 폴더 파일 잠금, 자리 표시는 10분 뒤 무효(잠금 중 죽어도 회수). 컨테이너 2개 이상이면 시작을 거부하는 가드는 5단계.
- **실패 결과의 다음 할 일 안내**: drift 시험에서 failed 결과 뒤 에이전트 답이 "로그 끝"뿐이었다(ops-report 결과 카드는 1건 정상). main 값과 실제 레코드가 다를 때 되돌리기·정리 안내를 넣는 것은 5단계(12-11 사용자 결정).
- **main 값과 실제 레코드 차이**: 거절·만료 뒤에는 되돌리기 PR 전까지 다음 DNS 변경이 plan에서 막힌다(의도). 결과물에 되돌리기 안내가 나간다.
- **6단계로 넘김**: T3(IP 차단), C1·C2 연쇄. 연쇄 설계 요구(후속 해시를 PR·카드에 표시하고 대조, 후속 기한, 요청 ID 1회 실행, 최신 main 확인·직렬화, ops-gate 권한 경계, then 값 지어내기 거절 시험)는 `63-stage4-plan.html#s45-council`.
- **사람 PR로만 main에 가는 관문 파일**: 반영할 때마다 룰셋을 잠시 해제해야 한다(승인자 1명). 다시 켰는지는 이제 `check-exec.py` 룰셋 8항목이 본다(12-11 14:22). 해제 절차 자체를 없애는 방안은 5단계 이후.

## 검토 뒤 보강(12-11 14:22~14:57)

12:31 판정 문서를 다섯 관점(외부인·실행·제1원리·확장·반대론)으로 검토하고 익명 상호 평가·종합을 거쳤다. 결론은 "조건 3개 채운 뒤 선언". 평가 중 사실과 다른 지적(Hermes RollingUpdate 겹침, timer가 Hermes 안에 있음, main 커밋으로 해시 불일치 재현, 수정 뒤 회귀 없음)은 저장소·실물로 확인해 버렸다.
| 조건 | 결과 |
|---|---|
| 룰셋 활성 점검 | `check-exec.py` 룰셋 8항목(06cd46d·a31d6a9), 56/56 |
| 해시 불일치 실물 | 위 4번 "바뀐 plan" 행, ⚠️ → ✅ |
| 기준 문장 정리 | 늦은 클릭 기준을 원래·바뀐 것 나란히(로드맵 표), `applied_unverified` 실물 미검증 명시, 단일 Hermes 근거(남은 위험) |
| 권장: 닫힌 PR 실물, 겹침 반복 | 위 6번 행 |
| 정리 | op-05abb4f9(PR #123, run 48724257457) docs 삭제 `applied`, verify 1/1. main `{"dns_records":{}}`, 권한 서버 docs·status 답 없음 |

## 하위 존 유지·삭제

`ops.bidservice.store` 하위 존과 위임 NS, OIDC 역할 2개(gha-dns-plan·gha-dns-apply)는 지금 레코드 0건이다. 유지 비용은 월 $0.50 정도다.
- **유지(12-11 사용자 결정)**: 6단계 T3·연쇄 시험에 그대로 쓴다. 지금 상태로 위험이 늘지 않는다(쓰기 역할은 화면 승인 + `apply.yml@main`에서만).
- 삭제: 사용자 터미널에서 `terraform/github-oidc`의 두 역할과 `terraform/dns/zone`을 destroy. 6단계에서 다시 만들어야 한다.
