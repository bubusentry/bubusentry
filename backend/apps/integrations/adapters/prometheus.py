"""Prometheus Alertmanager v4 Webhook Adapter."""
import copy
from typing import Any

from .base import BaseAlertAdapter


class PrometheusAdapter(BaseAlertAdapter):
    adapter_type = "prometheus"
    display_name = "Prometheus Alertmanager"
    description = "适配 Alertmanager Webhook v4 协议，自动拆包 alerts 数组并合并 commonLabels / commonAnnotations。"
    category = "云原生监控"
    icon_key = "radar"
    accent_color = "#E6522C"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if not isinstance(payload, dict):
            return []

        alerts = payload.get("alerts")
        if not isinstance(alerts, list):
            return [payload]

        common_labels = payload.get("commonLabels") if isinstance(payload.get("commonLabels"), dict) else {}
        common_annotations = (
            payload.get("commonAnnotations") if isinstance(payload.get("commonAnnotations"), dict) else {}
        )
        receiver = payload.get("receiver", "")
        external_url = payload.get("externalURL", "")
        group_key = payload.get("groupKey", "")

        events: list[dict[str, Any]] = []
        for alert in alerts:
            if not isinstance(alert, dict):
                continue
            item = copy.deepcopy(alert)
            merged_labels = dict(common_labels)
            if isinstance(item.get("labels"), dict):
                merged_labels.update(item["labels"])
            item["labels"] = merged_labels

            merged_annotations = dict(common_annotations)
            if isinstance(item.get("annotations"), dict):
                merged_annotations.update(item["annotations"])
            item["annotations"] = merged_annotations

            item.setdefault("receiver", receiver)
            item.setdefault("externalURL", external_url)
            item.setdefault("groupKey", group_key)
            events.append(item)
        return events

    def default_mapping(self) -> dict[str, Any]:
        return {
            "fields": {
                "title": "annotations.summary || labels.alertname",
                "description": "annotations.description || annotations.message",
                "severity": "labels.severity",
                "status": "status",
                "host": "labels.instance || labels.host || labels.pod",
                "external_url": "generatorURL || externalURL",
                "occurred_at": "startsAt",
            },
            "severity_map": {
                "critical": "P0",
                "page": "P0",
                "high": "P1",
                "error": "P1",
                "warning": "P2",
                "warn": "P2",
                "info": "P3",
            },
            "default_severity": "P2",
            "status_map": {
                "firing": "firing",
                "resolved": "resolved",
            },
            "default_status": "firing",
            "dedup_key_exprs": ["fingerprint", "labels.alertname", "labels.instance"],
            "labels_expr": "labels",
            "label_mappings": {
                "alertname": "labels.alertname",
                "receiver": "receiver",
            },
            "static_labels": {"source": "prometheus"},
            "regex_extractors": [],
        }

    def sample_payload(self) -> dict[str, Any]:
        return {
            "version": "4",
            "groupKey": '{}:{alertname="HighErrorRate", env="prod"}',
            "status": "firing",
            "receiver": "bubusentry-webhook",
            "commonLabels": {"env": "prod", "cluster": "cn-shanghai-k8s-01"},
            "commonAnnotations": {"runbook": "https://wiki.example.com/runbooks/http-5xx"},
            "externalURL": "https://alertmanager.example.com",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "HighErrorRate",
                        "service": "order-gateway",
                        "instance": "10.182.40.21:8080",
                        "severity": "critical",
                    },
                    "annotations": {
                        "summary": "order-gateway 5xx error rate > 5%",
                        "description": "Instance 10.182.40.21:8080 returned 8.3% HTTP 5xx over the last 3m.",
                    },
                    "startsAt": "2026-11-26T11:58:00Z",
                    "generatorURL": "https://prometheus.example.com/graph?g0.expr=http_5xx_rate",
                    "fingerprint": "9f86d081884c7d65",
                },
                {
                    "status": "resolved",
                    "labels": {
                        "alertname": "PodCrashLooping",
                        "service": "billing-worker",
                        "instance": "10.182.40.35:9090",
                        "severity": "warning",
                    },
                    "annotations": {
                        "summary": "billing-worker pod recovered",
                        "description": "Restart count stabilized.",
                    },
                    "startsAt": "2026-11-26T11:40:00Z",
                    "endsAt": "2026-11-26T11:59:00Z",
                    "fingerprint": "4b227777d4dd1fc6",
                },
            ],
        }
