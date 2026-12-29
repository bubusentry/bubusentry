"""Aliyun CloudMonitor 2.0 (Unified CMS + SLS + ARMS Alert Center) Webhook Adapter."""
from typing import Any

from ._aliyun_common import (
    base_aliyun_mapping,
    enrich_sls_alert,
    enrich_system_event,
    is_sls_payload,
    is_system_event,
    split_cms2_events,
)
from .base import BaseAlertAdapter


class AliyunCMS2Adapter(BaseAlertAdapter):
    adapter_type = "aliyun_cms2"
    display_name = "阿里云云监控 2.0 (统一告警中心)"
    description = (
        "适配阿里云云监控 2.0（融合 CMS + SLS + ARMS 统一告警中心，API 2024-03-30）Webhook 推送，"
        "支持默认 Incident 聚合结构（incidentId + events[]）及自定义 Alertmanager 模板，推荐 Token Header 鉴权。"
    )
    category = "云厂商监控"
    icon_key = "cloud"
    accent_color = "#FB923C"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            out: list[dict[str, Any]] = []
            for item in payload:
                if isinstance(item, dict):
                    out.extend(self.split_events(item, headers))
            return out
        if isinstance(payload, dict):
            if is_sls_payload(payload):
                return [enrich_sls_alert(payload)]
            if is_system_event(payload) and "incidentId" not in payload and "alerts" not in payload:
                return [enrich_system_event(payload)]
            return split_cms2_events(payload, mode_tag="cms2")
        return []

    def default_mapping(self) -> dict[str, Any]:
        return base_aliyun_mapping(source_label="aliyun_cms2")

    def sample_payload(self) -> dict[str, Any]:
        return {
            "incidentId": "inc-cms2-20261202-001",
            "title": "云监控 2.0 支付链路异常聚合告警",
            "state": "firing",
            "severity": "P1",
            "labels": {
                "env": "prod",
                "service": "payment-api",
                "region": "cn-beijing",
                "project": "prod-sls-logs",
                "logstore": "app-error",
            },
            "annotations": {
                "message": "5 分钟内检测到 142 条 HTTP 502 错误日志，关联实例 172.24.21.183",
                "runbook_url": "https://wiki.example.com/runbooks/payment-502",
            },
            "events": [
                {
                    "alertName": "payment-502-burst",
                    "labels": {"instance": "172.24.21.183"},
                    "annotations": {"message": "5 分钟内检测到 142 条 HTTP 502 错误日志"},
                }
            ],
        }
