# ops-db-expire CronJob 이미지(3단계-5). 공식 postgres:16-alpine(psql)에 curl·jq만 더한다.
# 받는 곳: bin/db-lab-up.py가 Mac에서 만들어 minikube ops-lab에 넣는다(minikube image load).
FROM postgres:16-alpine@sha256:20edbde7749f822887a1a022ad526fde0a47d6b2be9a8364433605cf65099416
RUN apk add --no-cache curl jq
USER 70
