# 5단계 구현 기록

계획: 설계 사이트 `64-stage5-plan.html`(12-11 15:06 초안, 15:07 결정 9건, 15:11 다섯 관점 검토, 15:12 결정 3·4·6·7 변경과 순서 재편 확정). 시각은 KST.

## 5-0 공식 문서 확인(12-11 15:12~15:15)

| 항목 | 되는가 | 근거 |
|---|---|---|
| PagerDuty Free | 됨. 사용자 5명, 온콜 스케줄 1·에스컬레이션 정책 1, 휴대폰 앱 푸시·이메일 무제한, SMS·전화 월 100건, Events API v2 연동·Alert Deduplication 포함 | pagerduty.com/pricing/incident-management |
| Events API v2 | `https://events.pagerduty.com/v2/enqueue`. 필수 routing_key·event_action(trigger/acknowledge/resolve)·payload.summary·source·severity. 같은 dedup_key trigger는 열린 알림에 합쳐짐, resolve 뒤 같은 키는 새 알림. resolve는 같은 routing_key+dedup_key. 202 성공, 400 형식 오류, 429 속도 제한(백오프), 5xx 재시도 | docs.pagerduty.com/developer/send-alert-event, events-api-v2-overview |
| Alertmanager pagerduty_config | routing_key(또는 routing_key_file), send_resolved 기본 true, url 기본 v2/enqueue. **dedup_key = 그룹 키 해시**(소스 v0.32.0 `notify/pagerduty/pagerduty.go` 239행 `DedupKey: key.Hash()`). route group_wait 기본 30s(그 안에 풀리면 알림 없음), repeat_interval 기본 4h | prometheus.io/docs/alerting/latest/configuration, GitHub 소스 |
| ops-lab Alertmanager | v0.32.0(kube-prometheus-stack) | `kubectl get pods` |
| Healthchecks.io | Hobbyist $0, 체크 20개. 핑 `https://hc-ping.com/<uuid>`(GET·POST 모두 성공), `/fail`. 주기(timeout)+유예(grace) 넘으면 down. 분당 5회 넘는 핑은 제한. pause API(`/api/v3/checks/<uuid>/pause`), manual_resume=false면 다음 핑에 자동 재개. PagerDuty 연동(통합 키 붙여넣기 또는 OAuth), down이면 사건 생성·up이면 해소 | healthchecks.io/pricing, docs/http_api, docs/api, integrations/pagerduty |
| Hermes 스킬 자가 쓰기 | 이미 꺼짐: Slack 툴셋에서 `skills` disabled(실행 중 컨테이너 `hermes tools list --platform slack`), `skills.write_approval: true` | hermes/config.yaml, 실측 |
| 밖으로 나가는 연결 | 노트북·Hermes 컨테이너·ops-lab Alertmanager 파드에서 events.pagerduty.com, hc-ping.com HTTPS 응답 | curl·wget 실측 |

### 계획에 주는 영향
- **즉시 호출과 20분 호출의 합치기**: Alertmanager는 dedup_key를 그룹 키 해시로 정한다. Hermes는 이 값을 알 수 없어(Slack 알람 글·API에 없음) 두 경로를 사건 1건으로 합칠 수 없다. Hermes 호출은 alert fingerprint 기반 dedup_key로 자기 반복만 합치고, 20분 바닥은 "아직 안 풀림" 별도 사건 1건이 된다. 완료 기준을 "Hermes 반복 호출 1건 + 20분 바닥 1건(안 풀렸을 때만)"으로 바꾸기 제안(사용자 결정).
- **heartbeat**: Watchdog 전용 route의 webhook_config url을 hc-ping 주소로(값은 비밀 파일), repeat_interval로 주기 핑. 묵음 절차 = Healthchecks pause API(다음 핑에 자동 재개). PagerDuty 연동은 Healthchecks 화면에서 통합 키 붙여넣기.

## 5-0 보강: 비상 호출 서비스 변경(12-12)
- PagerDuty Free(요금표 Incident Management 절에 있음)는 가입 첫 단계가 "Work Email"이라 개인 메일로 가입할 수 없다(사용자 확인, 가입 화면 실측). 결정 1을 바꿈(사용자 결정: 다른 온콜 서비스 문서 확인 후 결정).
- **Grafana Cloud IRM**: Free 플랜 "Always free, No credit card", IRM 활성 사용자 월 3명(grafana.com/pricing). 가입은 Google·GitHub 로그인 가능(가입 화면 실측). Alertmanager 연동은 IRM 통합 URL을 `webhook_configs.url`에(끝 슬래시 필요), `send_resolved: true`면 Alertmanager의 그룹·해소를 그대로 따라 자동 해소, `max_alerts` 100 미만 권장(docs …/integrations/alert-sources/alertmanager). 커스텀 발신용 Incoming webhook 있음. 휴대폰 앱 푸시는 문서에 있으나 Free 포함 여부는 문서로 확인 못 함 → 가입 뒤 실측.
- **ilert**(후보): Free 5명, 에스컬레이션·스케줄 1, 푸시 무제한, heartbeat 1, 인바운드 연동 포함(ilert.com/pricing). 가입 메일 조건은 확인 못 함.
- **Healthchecks.io**: 사용자가 이미 가입.
- 비상 호출 기준 변경(사용자 결정): "Hermes 반복 호출 1건 + 안 풀렸을 때만 20분 바닥 1건".

## 5-0 끝: Grafana Cloud IRM 바닥 시험(12-12 KST)
- 설정(사용자): Grafana Cloud Free(Google 가입), IRM 통합 `ops-lab`(Alertmanager 형식), 에스컬레이션 체인 `ops-lab-oncall`(Notify users → 본인, Default) 을 Default 경로에 연결, 휴대폰 IRM 앱 연결. 통합 URL은 `~/.local/share/ops-agent/oncall/irm-alertmanager.url`(600, 107바이트, 끝 슬래시, *.grafana.net) — 출력하지 않음.
- 17:56:29·17:56:34 firing 2회 → 통합 화면 `2/1`(알람 2, 그룹 1). 체인이 없어서 푸시 없음 → 원인 확인 후 체인 연결.
- 18:41:23 그룹 #1 resolved + 새 fingerprint로 firing → **18:41 휴대폰 푸시 도착**(무료 플랜 푸시 동작 확인).
- 18:45:40 같은 알람 firing, 18:45:41 resolved → 그룹 #2 Resolved, Grouped alerts 3(firing 2 + resolved 1), 추가 푸시 없음. 모두 HTTP 200 "Ok.".
- 남은 확인: 앱 목록에 #1이 보이지 않음(체인 없이 만든 그룹이라 앱 기본 목록에서 빠진 것으로 추정). 웹 Alert groups에서 5-2 때 확인.
- 판정: ✅ 비상 호출 바닥(푸시·묶음·자동 해소) 확인. 결정 1을 "Grafana Cloud IRM Free"로 바꿈.
