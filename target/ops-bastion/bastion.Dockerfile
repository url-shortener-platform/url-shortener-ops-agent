# dev-bastion(3단계-6, 설계 A4). 실습용 bastion 대역. prod는 EC2 bastion을 SSM으로 다룬다(6단계).
# 일부러 오래된 기반 이미지(2025-05-29)를 고정하고 패키지를 올리지 않는다. security-patch playbook이 보안 저장소 업데이트를 한다.
# 프로세스 감독은 runit(/etc/service). node_exporter는 Ubuntu 패키지 prometheus-node-exporter로 깔고, monitoring-agents가 다시 깐다.
# 접속은 SSH가 아니라 kubectl exec(Ansible kubernetes.core.kubectl 연결). sshd·키가 없다.
FROM ubuntu:noble-20250529@sha256:b59d21599a2b151e23eea5f6602f4af4d7d31c4e236d22bf0b62b86d2e386b8f
ENV DEBIAN_FRONTEND=noninteractive
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 python3-apt runit unattended-upgrades prometheus-node-exporter; \
    rm -rf /var/lib/apt/lists/*
COPY node-exporter.run /etc/service/node-exporter/run
RUN chmod 0755 /etc/service/node-exporter/run
CMD ["runsvdir", "-P", "/etc/service"]
