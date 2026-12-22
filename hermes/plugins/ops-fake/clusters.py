"""클러스터 표(6단계-3f, 결정 ㉣). 어느 클러스터를 읽고 어느 IRM 통합으로 부를지는 Slack 채널 하나로만 정한다.

지키는 것:
- 채널 ID는 Slack이 정하는 사실이다. 모델 인자·알람 글·사람 말로는 클러스터를 바꿀 수 없다(툴에 cluster 인자가 없다).
- prod 알람 채널($OPS_PROD_CHANNEL_ID, bin/run-hermes.sh가 .env에서 넘김)만 EKS다. 그 밖의 채널은 지금처럼 lab이다.
- 서비스 이름·네임스페이스는 여기 고정 목록뿐이다. EKS 값은 플랫폼 cluster-addons/ops-access의 resourceNames와 같아야 한다
  (tests/test_clusters.py가 플랫폼 체크아웃이 있으면 대조한다).
- strict: 계정 ID가 섞일 수 있는 클러스터. 결과에서 맥락 없는 12자리 수와 노드 이름 속 사설 IP까지 가린다(guard).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from . import context


def _proxy(ns: str, svc: str) -> str:
    return f"/api/v1/namespaces/{ns}/services/{svc}/proxy"


@dataclass(frozen=True)
class Cluster:
    id: str                      # 알람 이름표 cluster_id와 같은 값
    title: str
    auth: str                    # "sa": ops-read/token, "eks": ops-read-eks/ 임시 자격으로 서명(ekstoken)
    prom: str
    am: str
    loki: str
    namespaces: Tuple[str, ...]
    irm_file: str                # $OPS_ONCALL_DIR 안 IRM 통합 URL 파일
    strict: bool
    app: str = ""                # 앱에 직접 묻는 길. 비면 probe를 읽는다
    probe: str = ""              # 클러스터 안 확인 파드의 이름표 조건(PromQL)


LAB = Cluster(id="ops-lab", title="minikube ops-lab(dev)", auth="sa",
              prom=_proxy("monitoring", "kps-kube-prometheus-stack-prometheus:9090"),
              am=_proxy("monitoring", "kps-kube-prometheus-stack-alertmanager:9093"),
              loki=_proxy("monitoring", "loki:3100"),
              namespaces=("url-shortener", "monitoring", "kube-system", "ops-agent"),
              irm_file="irm-alertmanager.url", strict=False, app=_proxy("url-shortener", "url-shortener-svc:80"))
EKS = Cluster(id="urlshortener", title="EKS urlshortener(prod)", auth="eks",
              prom=_proxy("monitoring", "kube-prometheus-stack-prometheus:9090"),
              am=_proxy("monitoring", "kube-prometheus-stack-alertmanager:9093"),
              loki=_proxy("monitoring", "loki-gateway:80"),
              namespaces=("url-shortener", "monitoring", "kube-system"),
              irm_file="irm-eks-alertmanager.url", strict=True,
              # 앱 NetworkPolicy가 API 서버를 거친 요청을 막는다. 플랫폼 cluster-addons/ops-probe가 4초마다 부른 결과를 읽는다
              probe='job="ops-probe",namespace="monitoring"')
ALL = {c.id: c for c in (LAB, EKS)}


class UnknownChannel(RuntimeError):
    """prod 채널이 정해져 있는데 이번 턴의 채널을 알 수 없다. lab으로 짐작하지 않는다."""


def for_channel(chat: Any, unknown: Optional[Cluster] = None) -> Cluster:
    """채널의 클러스터. 채널을 모르면 멈추고, 사람을 부르는 길처럼 멈추면 안 되는 곳만 unknown으로 갈 곳을 준다."""
    prod, chat = os.environ.get("OPS_PROD_CHANNEL_ID", "").strip(), str(chat or "")
    if prod and not chat:
        if unknown is None:
            raise UnknownChannel("이번 턴의 Slack 채널을 알 수 없어 클러스터를 정하지 못함")
        return unknown
    return EKS if prod and chat == prod else LAB


def current() -> Cluster:
    """이번 턴의 채널이 가리키는 클러스터."""
    return for_channel(context.get().get("chat"))


def runs_here(entry: Dict[str, Any], cluster: Cluster) -> bool:
    """실행 카탈로그 항목이 이 클러스터에서 돌 수 있나. clusters 칸이 없으면 lab만."""
    return cluster.id in entry.get("clusters", (LAB.id,))


def strict_here(chat: Optional[Any] = None) -> bool:
    """이번 글·답을 엄격하게 가릴지. 채널을 알 수 없으면 엄격한 쪽으로 둔다."""
    try:
        return (for_channel(chat) if chat is not None else current()).strict
    except Exception:
        return True
