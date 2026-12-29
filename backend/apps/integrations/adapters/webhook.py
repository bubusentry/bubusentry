"""Generic JSON Webhook Adapter (Splunk / ELK / SkyWalking / Custom Systems)."""
from typing import Any

from .base import BaseAlertAdapter


class GenericWebhookAdapter(BaseAlertAdapter):
    adapter_type = "webhook"
    display_name = "通用 Webhook"
    description = "适配任意自定义 JSON 监控/日志平台（Splunk、ELK、SkyWalking 等），支持单条或 events/alerts/items 批量拆包。"
    category = "通用协议"
    icon_key = "webhook"
    accent_color = "#18181B"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for list_key in ("events", "alerts", "items"):
                if isinstance(payload.get(list_key), list):
                    return [item for item in payload[list_key] if isinstance(item, dict)]
            return [payload]
        return []

    def default_mapping(self) -> dict[str, Any]:
        return {
            "fields": {
                "title": "title || name || summary || alert_name",
                "description": "description || message || detail",
                "severity": "severity || level || priority",
                "status": "status || state",
                "host": "host || instance || ip",
                "external_url": "url || external_url || link",
                "occurred_at": "timestamp || occurred_at || time",
            },
            "severity_map": {
                "p0": "P0",
                "critical": "P0",
                "p1": "P1",
                "high": "P1",
                "p2": "P2",
                "warning": "P2",
                "p3": "P3",
                "info": "P3",
                "p4": "P4",
            },
            "default_severity": "P2",
            "status_map": {
                "firing": "firing",
                "triggered": "firing",
                "resolved": "resolved",
                "ok": "resolved",
            },
            "default_status": "firing",
            "dedup_key_exprs": ["dedup_key || id", "title || name", "host || instance"],
            "labels_expr": "labels || tags",
            "label_mappings": {},
            "static_labels": {"source": "webhook"},
            "regex_extractors": [],
        }

    def sample_payload(self) -> dict[str, Any]:
        return {
            "id": "evt-20261126-001",
            "title": "[prod] gateway-nginx upstream timeout on 10.182.10.5",
            "description": "Upstream checkout-svc timed out after 5000ms (count=42 in 1m).",
            "severity": "high",
            "status": "firing",
            "host": "10.182.10.5",
            "external_url": "https://logs.example.com/search?id=evt-20261126-001",
            "timestamp": "2026-11-26T12:00:00+08:00",
            "labels": {"env": "prod", "component": "gateway"},
        }
