"""Zabbix 5/6/7 Webhook Adapter."""
from typing import Any

from .base import BaseAlertAdapter


class ZabbixAdapter(BaseAlertAdapter):
    adapter_type = "zabbix"
    display_name = "Zabbix 监控"
    description = "适配 Zabbix 5.x/6.x/7.x Webhook Media Type JSON 推送，支持问题与恢复事件、严重级别及 Tag 解析。"
    category = "基础设施监控"
    icon_key = "server"
    accent_color = "#D40000"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            if isinstance(payload.get("events"), list):
                return [item for item in payload["events"] if isinstance(item, dict)]
            return [payload]
        return []

    def default_mapping(self) -> dict[str, Any]:
        return {
            "fields": {
                "title": "event_name || trigger_name || subject",
                "description": "message || operational_data || trigger_description",
                "severity": "event_nseverity || severity || trigger_severity",
                "status": "event_status || status",
                "host": "host_ip || host_name || host",
                "external_url": "event_url || trigger_url",
                "occurred_at": "event_time || timestamp",
            },
            "severity_map": {
                "5": "P0",
                "disaster": "P0",
                "4": "P1",
                "high": "P1",
                "3": "P2",
                "average": "P2",
                "2": "P3",
                "warning": "P3",
                "1": "P4",
                "information": "P4",
                "0": "P4",
            },
            "default_severity": "P2",
            "status_map": {
                "1": "firing",
                "problem": "firing",
                "0": "resolved",
                "ok": "resolved",
                "resolved": "resolved",
            },
            "default_status": "firing",
            "dedup_key_exprs": ["trigger_id || event_id", "host_name || host"],
            "labels_expr": "tags",
            "label_mappings": {
                "host_ip": "host_ip",
                "host_name": "host_name || host",
                "event_id": "event_id",
            },
            "static_labels": {"source": "zabbix"},
            "regex_extractors": [],
        }

    def sample_payload(self) -> dict[str, Any]:
        return {
            "event_id": "482910",
            "trigger_id": "19023",
            "event_name": "[prod] payment-api CPU utilization > 95% on 10.182.32.10",
            "event_status": "PROBLEM",
            "event_nseverity": "4",
            "host_name": "prod-payment-01",
            "host_ip": "10.182.32.10",
            "operational_data": "Current value: 97.4%",
            "message": "High CPU utilization detected for 5m on prod-payment-01",
            "event_url": "https://zabbix.example.com/tr_events.php?triggerid=19023&eventid=482910",
            "event_time": "2026-11-26T12:00:00+08:00",
            "tags": [
                {"tag": "env", "value": "prod"},
                {"tag": "service", "value": "payment-api"},
            ],
        }
