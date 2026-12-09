"""minikube Grafana(kps-grafana)에 Mac에서 붙는 도우미(2단계-8-5 R5). grafana-up·check-grafana-key가 같이 쓴다.

- 주소: `kubectl port-forward`로 127.0.0.1의 빈 포트를 잡는다(NodePort는 Docker 네트워크 안에서만 보임).
- 관리자 계정: 차트가 무작위로 만든 Secret kps-grafana에서 읽어 메모리에만 둔다. 출력하지 않는다.
- 응답 본문에 토큰(`key`)이 있으면 호출한 쪽만 쓰고, 여기서는 어떤 값도 출력하지 않는다.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

CTX = "ops-lab"
NS = "monitoring"
SVC = "svc/kps-grafana"


class Forward:
    """with Forward() as base: base == 'http://127.0.0.1:<port>'"""

    def __enter__(self) -> str:
        self.p = subprocess.Popen(["kubectl", "--context", CTX, "-n", NS, "port-forward", SVC, "0:80"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert self.p.stdout is not None
        for line in self.p.stdout:
            m = re.search(r"Forwarding from 127\.0\.0\.1:(\d+)", line)
            if m:
                return f"http://127.0.0.1:{m.group(1)}"
        raise SystemExit("port-forward 실패(Grafana 파드가 떠 있는지 확인)")

    def __exit__(self, *a: Any) -> None:
        self.p.terminate()
        self.p.wait(timeout=10)


def admin_auth() -> str:
    """Basic 인증 헤더 값. Secret 값은 이 프로세스 메모리에만 둔다."""
    out = subprocess.run(["kubectl", "--context", CTX, "-n", NS, "get", "secret", "kps-grafana", "-o", "json"],
                         capture_output=True, text=True, check=True).stdout
    data = json.loads(out)["data"]
    user = base64.b64decode(data["admin-user"]).decode()
    pw = base64.b64decode(data["admin-password"]).decode()
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


def call(base: str, method: str, path: str, auth: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": auth, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode() or "null"
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode() or "null"
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw[:200]
