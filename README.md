# ops-agent — 첫 시연

Hermes v0.23.5에 가짜 툴 6개만 붙여 Slack 스레드 하나를 처음부터 끝까지 돌리는 시연이다. AWS와 GitHub는 부르지 않는다.
설계와 계획은 플랫폼 저장소의 로컬 사이트(`ops-agent-design-site/41-first-demo.html`)에 있다.

## 위치

| 무엇 | 어디 |
|---|---|
| 코드(이 저장소, 원격 없음) | `~/dev/ops-agent` |
| 키 파일(600, git 밖) | `~/.local/share/ops-agent/.env` |
| Hermes 데이터(`$HERMES_HOME`) | `~/.local/share/ops-agent/hermes-data` |
| 가짜 장부·감사 기록·대응표 | `~/.local/share/ops-agent/hermes-data/ops-fake/` |
| Hermes 소스(v0.23.5, 이미지 빌드용) | `~/.local/share/ops-agent/vendor/hermes-agent-v0.23.5` |
| Docker 이미지 | `ops-agent-hermes:v0.23.5` |

## 구성

| 경로 | 내용 |
|---|---|
| `hermes/plugins/ops-fake/` | 가짜 툴 6개, IP·비밀값 차단 훅, 감사 기록(해시 사슬), 최종 답 가림 |
| `hermes/config.yaml` | Slack 툴셋은 `ops-fake`·`clarify`만, 기억 끔, `approvals.approvers: []` 등 |
| `hermes/SOUL.md` | 에이전트 지시문(시나리오 순서) |
| `hermes/people.example.yaml` | 신원 대응표 틀 |
| `fake-report/post.py` | 가짜 ops-report: 승인 카드, ▶ 재개 멘션, 결과물 1회, 만료, 승인 클릭 흉내 |
| `alert-probe/` | 알람 멘션 형식 A~D 시험(로컬 Alertmanager v0.35.1) |
| `slack/*.manifest.json` | Slack 앱 3개 manifest |
| `bin/` | 데이터 준비·실행·중지, 키 점검, 봇 ID, 채점 |
| `tests/` | 단위 시험 |

## 1. Slack 앱 3개 만들기(사용자)

https://api.slack.com/apps → **Create New App** → **From a manifest** → 시험 워크스페이스 선택 → `slack/` 의 JSON을 붙여 넣기 → **Create** → **Install to Workspace**.

| 앱 | manifest | 키 파일에 넣을 값 |
|---|---|---|
| ops-agent | `slack/ops-agent.manifest.json` | **OAuth & Permissions**의 Bot User OAuth Token → `SLACK_BOT_TOKEN`. **Basic Information → App-Level Tokens → Generate**(scope `connections:write`) → `SLACK_APP_TOKEN` |
| ops-report | `slack/ops-report.manifest.json` | Bot User OAuth Token → `OPS_REPORT_BOT_TOKEN` |
| alert-sender | `slack/alert-sender.manifest.json` | 설치할 때 webhook 채널로 `#ops-agent-lab` 선택. **Incoming Webhooks**의 주소 → `ALERT_SENDER_WEBHOOK_URL`. Bot User OAuth Token → `ALERT_SENDER_BOT_TOKEN` |

그다음 `#ops-agent-lab`에서 `/invite @ops-agent @ops-report @alert-sender`.
채널 이름을 눌러 맨 아래 **채널 ID**를 `OPS_LAB_CHANNEL_ID`로 넣는다. 키 파일에 `SLACK_ALLOW_BOTS=mentions`도 넣는다.

## 2. 신원 대응표와 허용 목록

계정 A·B의 멤버 ID(프로필 → ⋮ → 멤버 ID 복사)를 넣어 실행한다.

```
python3 bin/bot-ids.py --write --a U…A --b U…B
```

출력된 `SLACK_ALLOWED_USERS=…` 줄을 키 파일에 넣는다. 점검: `python3 bin/check-env.py --need all`(값은 출력하지 않는다).

## 3. 실행

```
bin/run-hermes.sh                     # Hermes 게이트웨이(로그: docker logs -f ops-agent-hermes)
python3 fake-report/post.py run       # 다른 터미널에서. 가짜 ops-report
```

시험 순서와 합격 기준은 로컬 사이트의 "첫 시연 계획"을 따른다. 승인 클릭 흉내:

```
python3 fake-report/post.py status
python3 fake-report/post.py approve op-xxxxxxxx --by a
```

채점: `python3 bin/grade.py [op-id]`

## 4. 알람 멘션 형식 A~D

```
python3 alert-probe/render.py && alert-probe/run.sh
alert-probe/send.sh A    # B, C도 같은 방식
```

D는 데이터 폴더의 `ops-fake/people.yaml`에서 alert-sender 항목을 잠시 뺀 뒤 `alert-probe/send.sh D`(다시 띄울 필요 없음, 훅이 매번 파일을 읽는다). 끝나면 되돌린다.

봇 글은 `SLACK_ALLOWED_USERS`로 걸러지지 않는다. `SLACK_ALLOW_BOTS=mentions`이면 멘션하는 봇은 누구든(보낸 사람 ID가 없는 Webhook 포함) 사람용 허용 목록을 건너뛴다(v0.23.5 `gateway/authz_mixin.py`, 12-02 시험 C·D에서 확인). 그래서 ops-fake 플러그인의 `pre_gateway_dispatch` 훅이 인증 전에 **신원 대응표에 없는 Slack 발신자의 글을 버린다**. 훅에서 오류가 나도 버린다. 버린 글은 `logs/gateway.log`에 `pre_gateway_dispatch skip: reason=ops-fake: …`로 남는다.

## 5. 단위 시험과 정리

```
python3 -m unittest discover -s tests -v        # 호스트
docker run --rm --network none --entrypoint /opt/hermes/.venv/bin/python -e PYTHONPATH=/opt/hermes \
  -v "$PWD:/work:ro" -w /work ops-agent-hermes:v0.23.5 -m unittest discover -s tests   # Hermes 이미지 안
bin/stop-hermes.sh; docker rm -f ops-agent-alertmanager
```

## 시나리오 바꾸기

`~/.local/share/ops-agent/hermes-data/ops-fake/scenario.json`:
`{"infra": "on"|"off", "allow_test_net": true, "approval_deadline_min": 40, "asking_expire_min": 15}`.
`allow_test_net`이 true면 실제 IP 대신 시험용 대역(203.0.113.0/24 등)을 받는다.
