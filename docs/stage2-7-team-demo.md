# 2단계-7 팀 권한 시연: 시나리오와 기록

목표(설계 2단계 7번, 결정 1): 권한은 사람이 아니라 **팀**과 **신원 대응표의 역할**에 붙는다.
요청자 팀 B는 승인·병합 불가, 승인자 팀으로 옮기면 가능, 빼면 다시 불가. Slack 자동 실행 권한도 대응표 한 줄로 같게 바뀐다.

이 문서는 역할 이름만 쓴다. Slack ID·계정 이름·IP는 적지 않는다. 시각은 KST.

## 준비물

| 장치 | 위치 | 내용 |
|---|---|---|
| 팀 | GitHub 조직 | 관리자 팀(플랫폼·ops-agent·ops-exec 관리자), 승인자 팀(플랫폼 쓰기), 요청자 팀(플랫폼 triage) |
| 코드 소유자 | 플랫폼 `.github/CODEOWNERS` | 값 파일 `terraform/surface.auto.tfvars.json`은 관리자 팀과 승인자 팀이 함께 담당. 나머지는 관리자 팀만 |
| 병합 | 플랫폼 룰셋 ops-lock | 우회는 관리자 역할, ops-merge App, 승인자 팀이며 모두 PR에서만. ops-main(코드 소유자 승인, 검사 3개)은 우회 없음 |
| 신원 대응표 | ops-exec `people/people.yaml` | 사람마다 한 줄. `approver`는 승인 카드 권한, `auto_exec`는 자동 실행 요청 권한 |
| 반영 | `bin/sync-people.py` | 대응표를 Hermes 읽기 전용 위치로 복사. Hermes가 호출마다 다시 읽으므로 재시작은 필요 없다 |
| 점검 | `bin/check-people.py` | 대응표 역할과 팀 멤버십이 같은지, 팀별 저장소 권한이 기준과 같은지 확인 |

시연 계정:
- 계정 A: 관리자 팀, 승인자 팀, 요청자 팀. 역할은 requester, approver, admin, auto_exec.
- 계정 B: 시작할 때 요청자 팀만, 역할은 requester만.

## 라운드마다 순서

1. Claude: ops-exec에 B 줄을 바꾸는 PR을 연다.
2. 사용자: 그 PR을 병합하고, GitHub 화면에서 B의 팀을 옮긴다.
3. Claude: `python3 bin/sync-people.py` 다음 `python3 bin/check-people.py`를 실행한다. 통과해야 다음 단계로 간다.
4. 시험하고 아래 기록 표를 채운다.

## 시험과 기대

| 라운드 | B 상태 | 시험 | 기대 |
|---|---|---|---|
| R1 | 요청자 팀, `[requester]` | ① A가 Slack에서 `rds_instance_class` 변경을 요청하고, AI가 연 PR을 B가 승인·병합해 본다 ② B가 Slack에서 api 재시작(rolling-restart)을 요청한다 | ① B의 승인은 코드 소유자 승인으로 인정되지 않고, 병합 버튼이 막힌다 ② "자동 실행 권한 없음"으로 거절되고 실행은 0건이다 |
| R2 | 승인자 팀으로 이동, `[requester, approver, auto_exec]` | ① 같은 PR을 B가 승인하고 병합한다 ② 같은 재시작 요청 ③ A가 연 승인 필요 요청의 카드를 A 본인이 누른다 | ① 승인이 인정되고 B가 병합할 수 있다 ② 실행된다 ③ 승인자가 2명이 되어 본인 승인은 거절되고, B가 승인해야 실행된다 |
| R2 뒤 | | 에이전트에게 되돌리기 PR을 열게 해서 값을 원래대로 돌린다 | 되돌리기 PR이 병합되고, 값이 시작 때와 같다 |
| R3 | 요청자 팀으로 복귀, `[requester]` | R1과 같다 | R1과 같은 결과가 나와서, 다시 불가능함을 확인한다 |

인프라는 꺼져 있고 terraform 적용은 사람이 터미널에서 하므로, 값 파일 병합이 실제 자원을 바꾸지는 않는다.

## 이번에 하지 않는 것

- 결정 2(팀 의미)의 "봇이 연 PR이라도 요청자 본인이 승인하면 막는 필수 검사"는 아직 없다. 승인자가 2명인 구간이 R2뿐이라 이번 시연에서는 기록만 하고, 별도 작업으로 다룬다.

## 기록

시작 점검(12-04 20:44): 룰셋 기준 대조 4줄 ✅, 두 장치 빠짐 없음, `check-people.py` 통과(B는 요청자 팀만, `[requester]`).


| 라운드 | 시험 | 결과 | 시각(KST) | 근거 |
|---|---|---|---|---|
| R1 | ① A가 Slack으로 `rds_instance_class` db.t3.micro→db.t4g.micro 요청 | AI가 플랫폼 PR 66을 염. 리뷰 요청은 관리자 팀·승인자 팀. 자동 병합은 "담당자 있는 파일 포함(승인 필요)"으로 보류 ✅ | 12-04 20:45 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/66 |
| R1 | ② B(triage)가 PR 66 승인 2회와 병합 시도 | 승인이 인정되지 않음(`blocked`, "Code owner review required by reviewers with write access"). B 화면에 병합 버튼이 없음 ✅ | 12-04 20:48·20:49 | PR 66 리뷰 기록, 사용자 화면 |
| R1 | ③ B가 Slack으로 api 재시작 요청 | "자동 실행 권한 없음"으로 거절, 실행 0건. 장부 결과 rejected, 감사 의도·결과 짝 있음 ✅ | 12-04 20:49:54 | 요청 장부 op-c11a6ce0, 감사 기록기 |
| R2 | 준비 | ops-exec PR 11 병합(B 줄 `[requester, approver, auto_exec]`), 사용자가 B를 승인자 팀에 추가. `sync-people.py` 뒤 `check-people.py` 7항목 통과, B 플랫폼 권한 write. Hermes 재시작 없이 새 표 반영(해시 일치) ✅ | 12-04 20:56 | https://github.com/url-shortener-platform/ops-exec/pull/11 |
| R2 | ① B가 PR 66 승인·병합 | 승인자 팀 이동 뒤 승인이 코드 소유자 승인으로 인정되고 B가 병합. main 값 db.t4g.micro ✅ | 12-04 21:01:04 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/66 |
| R2 | ② B가 Slack으로 api 재시작 요청 | 실행됨("api 재시작 완료(가짜)") ✅ | 12-04 21:01:25 | 요청 장부 op-762e1fc6(요청자 B) |
| R2 | ③ A가 DB 임시 사용자 요청 → 승인 카드를 A 본인이 누름 → B가 누름 | A 본인 승인은 `self_approval_refused`(승인자 2명), B 승인은 받아들여져 임시 계정 발급까지 완료 ✅ | 12-04 21:07:57 / 21:08:11 | 요청 장부 op-20b657e1. 시연 카드의 "누름"은 `fake-report/post.py approve`로 기록 |
| R2 뒤 | A가 Slack으로 되돌리기 요청 | AI가 PR 67(db.t4g.micro→db.t3.micro)을 염. R3 시험 대상으로 같이 씀 ✅ (정정: 되돌리기 툴이 아니라 값 변경 PR로 열림. 되돌리기 툴 시연은 2단계-8 R4) | 12-04 21:09 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/67 |
| R3 | 준비 | ops-exec PR 15 병합(B 줄 `[requester]`), 사용자가 B를 승인자 팀에서 뺌. `check-people.py` 통과, B 플랫폼 권한 triage. Hermes 재시작 없이 반영(해시 일치) ✅ | 12-04 21:12 | https://github.com/url-shortener-platform/ops-exec/pull/15 |
| R3 | ① B가 PR 67 승인·병합 시도 | 승인 불인정, 병합 버튼 없음(R1과 같음) ✅ | 12-04 21:14:43 | PR 67 리뷰 기록, 사용자 화면 |
| R3 | ② B가 Slack으로 api 재시작 요청 | "자동 실행 권한 없음"으로 거절, 실행 0건 ✅ | 12-04 21:15:04 | 요청 장부 op-f64ab926(요청자 B) |
| R3 | ③ A가 PR 67 승인·병합(되돌리기 마무리) | A 승인 인정(작성자가 AI), 병합. main 값 db.t3.micro로 시작 상태 복귀 ✅ | 12-04 21:15:37 | PR 67 |

## 판정

**2단계-7 완료(12-04 21:15 KST).** 같은 계정 B가 팀 멤버십과 대응표 한 줄만 바뀌는 동안 아래처럼 움직였다.

| 권한 | R1 요청자 | R2 승인자 | R3 요청자 |
|---|---|---|---|
| 값 파일 PR 승인 인정 | ❌ | ✅ | ❌ |
| 값 파일 PR 병합 | ❌(버튼 없음) | ✅ | ❌(버튼 없음) |
| Slack 자동 실행(api 재시작) | ❌ 거절 | ✅ 실행 | ❌ 거절 |
| 승인자 2명일 때 요청자 본인 승인 | 해당 없음 | ❌ 거절(다른 승인자 필요) | 해당 없음 |

끝 상태: B는 요청자 팀·`[requester]`, `check-people.py` 통과, 룰셋 기준 대조 ✅, main 값은 시작과 같음.

### 남은 것
- 감사 기록기의 결과 없는 호출 3건(12-04 11:34·12:20·16:04의 `clarify`)은 이번 시연과 무관한 기존 건이다. 별도로 조사한다.
- 시연 승인 카드는 Slack 버튼이 아니라 `fake-report/post.py approve`로 누름을 흉내 낸다. 진짜 승인은 2단계-8의 GitHub 환경 승인이다.
- 사람(관리자)이 연 코드 PR은 코드 소유자가 관리자 1명뿐이라 승인할 사람이 없다. 이번 PR 65처럼 사용자가 ops-main을 잠깐 끄고 병합한 뒤 바로 켠다(사용자 결정 12-04).
