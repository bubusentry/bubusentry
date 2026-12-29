"""Aliyun CloudMonitor 1.0 (CMS Metric + System Event) Webhook Adapter."""
from typing import Any

from ._aliyun_common import (
    base_aliyun_mapping,
    enrich_cms1_metric,
    enrich_sls_alert,
    enrich_system_event,
    is_cms2_payload,
    is_sls_payload,
    is_system_event,
    split_cms2_events,
)
from .base import BaseAlertAdapter


class AliyunAdapter(BaseAlertAdapter):
    adapter_type = "aliyun"
    display_name = "阿里云云监控 1.0 (CMS)"
    description = (
        "适配阿里云云监控 1.0 多维度指标报警（application/x-www-form-urlencoded 表单/JSON，推荐 Token Query 鉴权）"
        "及 1.0 系统事件订阅（RDS/ECS/SLB/Redis/DTS 等）。"
    )
    category = "云厂商监控"
    icon_key = "cloud"
    accent_color = "#FF6A00"
    capabilities = ("webhook_ingest", "dry_run", "form_urlencoded", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            raw_list = [item for item in payload if isinstance(item, dict)]
        elif isinstance(payload, dict):
            # Backward-compatible fallback if CMS 2.0 or SLS payloads are sent to an existing `aliyun` integration
            if is_sls_payload(payload):
                return [enrich_sls_alert(payload)]
            if is_cms2_payload(payload):
                return split_cms2_events(payload, mode_tag="cms2")
            if isinstance(payload.get("events"), list) and not is_system_event(payload):
                raw_list = [item for item in payload["events"] if isinstance(item, dict)]
            else:
                raw_list = [payload]
        else:
            return []

        enriched: list[dict[str, Any]] = []
        for item in raw_list:
            if is_sls_payload(item):
                enriched.append(enrich_sls_alert(item))
            elif is_cms2_payload(item):
                enriched.extend(split_cms2_events(item, mode_tag="cms2"))
            elif is_system_event(item):
                enriched.append(enrich_system_event(item))
            else:
                enriched.append(enrich_cms1_metric(item))
        return enriched

    def default_mapping(self) -> dict[str, Any]:
        return base_aliyun_mapping(source_label="aliyun_cms")

    def sample_payload(self) -> dict[str, Any]:
        return {
            "alertName": "RDS MySQL CPU 使用率过高",
            "ruleId": "cms-rule-90218",
            "alertState": "ALERT",
            "triggerLevel": "CRITICAL",
            "namespace": "acs_rds_dashboard",
            "metricName": "CpuUsage",
            "instanceName": "rm-bp1prodmysql01",
            "regionId": "cn-hangzhou",
            "curValue": "94.6",
            "expression": "Average(CpuUsage) >= 85% for 3 cycles (current: 94.6%)",
            "dimensions": '{"instanceId": "rm-bp1prodmysql01", "userId": "1098231"}',
            "timestamp": "1732593600000",
        }
