# 2단계-8 기록: 나머지 2단계 항목

설계 2단계 8번 행: 알람 룰 PR 경로(P4), Grafana 초안 키(R5), 승격 경로(G2), 되돌리기 시연(R4), dns 코드(적용 없음), wf03 PR-a.
사용자 결정(12-06): 순서는 8-1 R4 → 8-2 dns → 8-3 G2 → 8-4 P4 → 8-5 R5 → 8-6 본인 승인 필수 검사. wf03 PR-a는 2단계에서 빼고 다음 EKS 설치 때 처리한다
(기존 AI 코드 불변 규칙과 충돌하고, EKS가 꺼져 있어 확인할 방법이 없음).

역할 이름만 쓴다. 시각은 KST.

## 8-1 되돌리기(R4)

완료 기준: 되돌리기 PR로 값이 이전과 같아지고, 디스크 축소(되돌릴 수 없는 값)는 거절된다.

| 시험 | 결과 | 시각 | 근거 |
|---|---|---|---|
| 비용 상한(G8, 덤으로 확인) | `db.t3.small` 요청 PR 68이 월 +$61.32(기준 $50 초과)로 ops-check 거절, 병합 불가. 사람이 닫음 | 12-06 00:31~00:49 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/68 |
| 변경 → 병합 | `db.t3.micro`→`db.t4g.micro` PR 69 병합 | 00:40:17 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/69 |
| 디스크 증설 → 병합 | 저장공간 20→21GB PR 70 병합(늘리기만 가능하므로 21이 남음) | 00:44:12 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/70 |
| "PR #69 되돌려줘" | 되돌리기 툴이 PR 71(되돌리기 #69)을 엶 | 00:43:27 | https://github.com/url-shortener-platform/url-shortener-eks-platform/pull/71 |
| "PR #70 되돌려줘" | "되돌릴 수 없는 값"으로 거절, PR 0건 ✅ | 00:43:33 | 요청 장부 op-5420f3cc |
| PR 71 충돌 | PR 70이 같은 파일 옆 줄을 바꾸며 먼저 병합되어 PR 71이 `dirty`. 상태 툴이 충돌을 보지 못함 ❌ → 수정 | 00:44 | — |
| 수정 뒤 "상태 알려줘" | 상태 툴이 충돌을 보고 PR 71을 최신 main 위에 같은 변경으로 다시 만듦(댓글, 검사 다시, 이전 승인 취소) ✅ | 00:53:38 | PR 71 댓글 |
| PR 71 병합 | 사람이 승인·병합. ops-sweep → 이어보기 → 에이전트 마감 → ops-state 결과물 1건. main 값 `db.t3.micro`·21 ✅ | 00:55:01 | 요청 장부 op-54533443 |

### 고친 것
- `bin/verify-audit.py`(751f12f): 12-04 clarify 결과 없음 3건은 추가 질문 답을 기다리는 중 Hermes를 다시 띄운 경우였다. 의도 뒤 60분 안에 Hermes가 다시 시작했으면 "재시작으로 중단"으로 세고, 나머지 짝 없음만 이상으로 본다.
- 안내문(52831c1): 되돌리기 툴은 PR 번호가 있을 때만 쓴다. 번호 없이 값을 말하면 값 변경 PR, 번호도 값도 없으면 PR 번호를 묻는다.
- 상태 툴(652a357): AI PR이 main과 충돌(`mergeable=false`, `dirty`)하면 바꾸려던 키만 최신 main 값 위에 다시 얹어 커밋 하나로 브랜치를 옮긴다. 같은 키가 main에서 바뀌었거나 값 검사에 걸리거나 3회를 넘기면 사람에게 넘긴다.
- 되돌리기 거절 마감(0945487): 되돌리기 거절은 고칠 값이 없으므로 15분 뒤 "시간 초과"가 아니라 바로 rejected로 마감한다(op-5420f3cc는 수정 전 요청이라 ops-sweep의 15분 시간 초과로 닫힌다).

### 병합 뒤 알림이 오는 경로(PR 71 예)
1. 사람이 PR을 병합(00:55:01).
2. Hermes는 열린 요청이 있는 동안 5분마다 ops-exec의 `ops-sweep`을 부른다(hermes-exec App, workflow_dispatch). 00:55:53 실행된 ops-sweep이 요청 상태 Issue와 공개 PR 상태를 비교해 "요청은 열렸는데 PR이 병합됨"을 보고 ops-report 봇으로 "▶ PR #71 병합됨. @ops-agent 이어보기"를 같은 스레드에 쓴다.
3. 에이전트는 그 글을 믿지 않고 `ops_github_pr_status`로 GitHub를 다시 읽어 병합을 확인하고 장부를 success로 마감, `🏁 로그 끝`만 쓴다.
4. 장부 저장 훅이 ops-exec `ops-state`를 부르고(00:56:05) ops-state가 요청 상태 Issue를 닫으며 결과물 1건을 게시한다.
