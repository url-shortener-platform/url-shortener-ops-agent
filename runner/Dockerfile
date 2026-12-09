# ops-lab 실행 러너 이미지(3단계-1). GitHub 공식 러너 이미지에 Ansible·kubectl과 psql(3단계-5 DB 임시 계정)만 더한다.
# - 공식 이미지는 runner 계정을 sudo·docker 그룹에 넣어 두므로 둘 다 뺀다(실행은 --security-opt no-new-privileges로도 막음).
# - 버전은 모두 고정한다. 바꿀 때는 이 파일만 고치고 다시 만든다(bin/build-runner.sh).
# 공식 이미지 2.338.2(multi-arch 목록 digest). 받는 쪽 아키텍처(arm64/amd64)는 Docker가 고른다.
FROM ghcr.io/actions/actions-runner:2.338.2@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300

ARG TARGETARCH
ARG ANSIBLE_CORE=2.21.7
ARG K8S_PY=37.0.3
ARG K8S_CORE=6.6.0
ARG KUBECTL=v1.35.12

USER root
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3-venv postgresql-client; \
    rm -rf /var/lib/apt/lists/*; \
    python3 -m venv /opt/ansible; \
    /opt/ansible/bin/pip install --no-cache-dir "ansible-core==${ANSIBLE_CORE}" "kubernetes==${K8S_PY}"; \
    /opt/ansible/bin/ansible-galaxy collection install --no-cache -p /opt/ansible/collections "kubernetes.core==${K8S_CORE}"; \
    curl -fsSLo /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL}/bin/linux/${TARGETARCH}/kubectl"; \
    echo "$(curl -fsSL "https://dl.k8s.io/release/${KUBECTL}/bin/linux/${TARGETARCH}/kubectl.sha256")  /usr/local/bin/kubectl" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/kubectl; \
    gpasswd -d runner sudo; gpasswd -d runner docker; \
    rm -f /etc/sudoers.d/*; \
    mkdir -p /opt/actions-runner; \
    find /home/runner -mindepth 1 -maxdepth 1 -exec mv {} /opt/actions-runner/ \; ; \
    chown -R root:root /opt/actions-runner; chmod -R go-w /opt/actions-runner
# 루트를 읽기 전용으로 돌린다. 러너는 설치 폴더(/home/runner)에 등록 정보·로그·작업 폴더를 쓰므로
# 설치본은 /opt/actions-runner(읽기 전용, root 소유)에 두고, 실행 때 /home/runner를 빈 tmpfs로 띄운 뒤
# 설치본을 가리키는 링크만 깐다(ops-entry.sh). 컨테이너가 끝나면 등록 정보·작업 폴더가 함께 사라진다.
COPY --chmod=0755 ops-entry.sh /opt/ops-entry.sh

ENV PATH=/opt/ansible/bin:$PATH \
    ANSIBLE_COLLECTIONS_PATH=/opt/ansible/collections \
    ANSIBLE_LOCAL_TEMP=/tmp/ansible-local \
    ANSIBLE_REMOTE_TEMP=/tmp/ansible-remote \
    HOME=/home/runner
USER runner
WORKDIR /home/runner
