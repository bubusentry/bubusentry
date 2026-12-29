"""Aliyun ARMS (Application Real-Time Monitoring / Managed Prometheus) Webhook Adapter."""
from typing import Any

from ._aliyun_common import base_aliyun_mapping, split_cms2_events
from .base import BaseAlertAdapter


class AliyunARMSAdapter(BaseAlertAdapter):
    adapter_type = "aliyun_arms"
    display_name = "阿里云 ARMS (应用监控)"
    description = (
        "适配阿里云 ARMS 应用监控与托管 Prometheus 告警回调（支持 Alertmanager 兼容格式 alerts[] "
        "及 ARMS 原生告警 JSON，自动提取 _aliyun_arms_* 标签，推荐 Token Header 鉴权）。"
    )
    category = "云厂商监控"
    icon_key = "cloud"
    accent_color = "#EA580C"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            out: list[dict[str, Any]] = []
            for item in payload:
                if isinstance(item, dict):
                    out.extend(split_cms2_events(item, mode_tag="arms"))
            return out
        if isinstance(payload, dict):
            return split_cms2_events(payload, mode_tag="arms")
        return []

    def default_mapping(self) -> dict[str, Any]:
        return base_aliyun_mapping(source_label="aliyun_arms")

    def sample_payload(self) -> dict[str, Any]:
        return {
            "status": "firing",
            "receiver": "bubusentry-arms",
            "commonLabels": {"env": "prod", "region": "cn-beijing"},
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "ARMS_JVM_FullGC_High",
                        "severity": "critical",
                        "service": "order-service",
                        "_aliyun_arms_involvedObject_name": "order-service-7d9f8b6c4-x2k9p",
                        "_aliyun_arms_involvedObject_id": "pod/order-service-7d9f8b6c4-x2k9p",
                    },
                    "annotations": {
                        "summary": "order-service FullGC 次数超过阈值",
                        "message": "最近 3 分钟 FullGC 达到 6 次，平均耗时 1.4s",
                        "_aliyun_arms_alert_value": "6",
                    },
                    "startsAt": "2026-12-02T15:30:00Z",
                    "fingerprint": "arms-fp-91a2bc03",
                }
            ],
        }
