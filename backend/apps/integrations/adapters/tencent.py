"""Tencent Cloud Monitor Webhook Adapter."""
import copy
from typing import Any

from .base import BaseAlertAdapter


class TencentAdapter(BaseAlertAdapter):
    adapter_type = "tencent"
    display_name = "腾讯云云监控"
    description = "适配腾讯云监控 Webhook 回调，自动提取 alarmObjInfo / alarmPolicyInfo / dimensions 与恢复状态。"
    category = "公有云监控"
    icon_key = "cloud_alt"
    accent_color = "#0052D9"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [copy.deepcopy(item) for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            if isinstance(payload.get("events"), list):
                return [copy.deepcopy(item) for item in payload["events"] if isinstance(item, dict)]
            return [copy.deepcopy(payload)]
        return []

    def default_mapping(self) -> dict[str, Any]:
        return {
            "fields": {
                "title": "alarmPolicyInfo.policyName || alarmPolicyInfo.conditions.metricShowName",
                "description": "alarmPolicyInfo.conditions.metricShowName || alarmType",
                "severity": "alarmPolicyInfo.severity || alarmType",
                "status": "alarmStatus",
                "host": "alarmObjInfo.dimensions.unInstanceId || alarmObjInfo.dimensions.objName",
                "external_url": "detailUrl",
                "occurred_at": "firstOccurTime",
            },
            "severity_map": {
                "critical": "P0",
                "serious": "P1",
                "warning": "P2",
                "metric": "P2",
                "event": "P1",
            },
            "default_severity": "P2",
            "status_map": {
                "1": "firing",
                "0": "resolved",
            },
            "default_status": "firing",
            "dedup_key_exprs": [
                "alarmPolicyInfo.policyId",
                "alarmObjInfo.dimensions.unInstanceId || alarmObjInfo.dimensions.objId",
            ],
            "labels_expr": "alarmObjInfo.dimensions",
            "label_mappings": {
                "region": "alarmObjInfo.region",
                "namespace": "alarmObjInfo.namespace",
                "policy_id": "alarmPolicyInfo.policyId",
                "metric": "alarmPolicyInfo.conditions.metricName",
            },
            "static_labels": {"source": "tencent_monitor", "cloud": "tencent"},
            "regex_extractors": [],
        }

    def sample_payload(self) -> dict[str, Any]:
        return {
            "sessionId": "tc-sess-8829104",
            "alarmStatus": "1",
            "alarmType": "metric",
            "firstOccurTime": "2026-11-26 11:55:00",
            "durationTime": 300,
            "alarmObjInfo": {
                "region": "ap-shanghai",
                "namespace": "qce/cvm",
                "dimensions": {
                    "unInstanceId": "ins-8a9b10cd",
                    "objName": "10.0.12.8",
                },
            },
            "alarmPolicyInfo": {
                "policyId": "policy-55192",
                "policyName": "CVM 内存使用率超阈值",
                "severity": "serious",
                "conditions": {
                    "metricName": "mem_used",
                    "metricShowName": "内存使用率 > 90% (当前值 93.2%)",
                    "currentValue": "93.2",
                },
            },
        }
