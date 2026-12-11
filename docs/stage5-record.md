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
