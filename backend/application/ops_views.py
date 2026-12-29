"""Operational endpoints: /healthz readiness probe & /metrics Prometheus exporter."""
from __future__ import annotations

import hmac
import time
from typing import Any

from django.conf import settings
from django.db import connection
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.views import View


def _check_database() -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return {
            "ok": True,
            "vendor": connection.vendor,
            "latency_ms": round((time.monotonic() - t0) * 1000, 2),
        }
    except Exception as exc:
        return {
            "ok": False,
            "vendor": getattr(connection, "vendor", "unknown"),
            "latency_ms": round((time.monotonic() - t0) * 1000, 2),
            "error": str(exc)[:200],
        }


def _check_redis() -> dict[str, Any]:
    redis_url = (getattr(settings, "REDIS_URL", "") or "").strip()
    if not redis_url:
        return {"ok": True, "configured": False, "latency_ms": 0.0}
    t0 = time.monotonic()
    try:
        import redis

        client = redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
        try:
            client.ping()
        finally:
            client.close()
        return {
            "ok": True,
            "configured": True,
            "latency_ms": round((time.monotonic() - t0) * 1000, 2),
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "latency_ms": round((time.monotonic() - t0) * 1000, 2),
            "error": str(exc)[:200],
        }


class LivenessView(View):
    """Pure process liveness probe (/livez): verifies Python/ASGI process responsiveness with zero external I/O."""

    def get(self, request):
        return JsonResponse({"status": "ok", "probe": "liveness", "service": "bubusentry"}, status=200)


class HealthzView(View):
    """Dependency health probe (/healthz) for Docker, Kubernetes, and Load Balancers."""

    def get(self, request):
        db_status = _check_database()
        redis_status = _check_redis()
        # Require DB healthy; require Redis healthy when explicitly configured
        healthy = db_status["ok"] and (not redis_status.get("configured") or redis_status["ok"])
        payload = {
            "status": "ok" if healthy else "degraded",
            "probe": "health",
            "service": "bubusentry",
            "database": db_status,
            "redis": redis_status,
        }
        return JsonResponse(payload, status=200 if healthy else 503)


class ReadinessView(View):
    """Deep readiness probe (/readiness & /readyz): checks DB, Redis & end-to-end ingestion backlog health."""

    def get(self, request):
        from django.db.models import Q
        from django.utils import timezone as dj_tz

        from apps.alerts.models import RawEvent, RawEventStatus
        from apps.pipeline.locks import get_lock_health_metrics

        db_status = _check_database()
        redis_status = _check_redis()
        pipeline_status: dict[str, Any] = {
            "ok": True,
            "pending_count": 0,
            "processing_stalled_count": 0,
            "oldest_pending_age_seconds": 0,
            "lock_degraded_total": 0,
        }
        if db_status["ok"]:
            try:
                now_ts = dj_tz.now()
                pending_qs = RawEvent.objects.filter(process_status=RawEventStatus.PENDING)
                pending_count = pending_qs.count()
                oldest_pending_ts = pending_qs.order_by("received_at").values_list("received_at", flat=True).first()
                oldest_age = max(0, int((now_ts - oldest_pending_ts).total_seconds())) if oldest_pending_ts else 0
                stalled_count = (
                    RawEvent.objects.filter(process_status=RawEventStatus.PROCESSING)
                    .filter(Q(lease_expires_at__lte=now_ts) | Q(lease_expires_at__isnull=True))
                    .count()
                )
                lock_health = get_lock_health_metrics()
                max_age = int(getattr(settings, "BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS", 0) or 0)
                pipeline_ok = True
                if max_age > 0 and oldest_age > max_age:
                    pipeline_ok = False
                pipeline_status = {
                    "ok": pipeline_ok,
                    "pending_count": pending_count,
                    "processing_stalled_count": stalled_count,
                    "oldest_pending_age_seconds": oldest_age,
                    "lock_degraded_total": lock_health["degraded_total"],
                }
            except Exception as exc:
                pipeline_status = {"ok": False, "error": str(exc)[:200]}

        ready = (
            db_status["ok"]
            and (not redis_status.get("configured") or redis_status["ok"])
            and pipeline_status.get("ok", True)
        )
        payload = {
            "status": "ok" if ready else "degraded",
            "probe": "readiness",
            "service": "bubusentry",
            "database": db_status,
            "redis": redis_status,
            "pipeline": pipeline_status,
        }
        return JsonResponse(payload, status=200 if ready else 503)


def _prom_escape(val: Any) -> str:
    return str(val or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _prom_labels(labels: dict[str, Any]) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{_prom_escape(v)}"' for k, v in labels.items()]
    return "{" + ",".join(parts) + "}"


class PrometheusMetricsView(View):
    """
    Prometheus text exposition endpoint (`/metrics`) for BubuSentry self-monitoring.
    Optional bearer/query token auth controlled by `BUBUSENTRY_METRICS_TOKEN`.
    """

    def get(self, request):
        expected_token = (getattr(settings, "BUBUSENTRY_METRICS_TOKEN", "") or "").strip()
        if expected_token:
            auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
            provided = ""
            if auth_header.lower().startswith("bearer "):
                provided = auth_header[7:].strip()
            if not provided:
                provided = (request.GET.get("token") or "").strip()
            if not provided or not hmac.compare_digest(provided, expected_token):
                return HttpResponse("Unauthorized\n", status=401, content_type="text/plain; charset=utf-8")

        lines: list[str] = [
            "# HELP bubusentry_up BubuSentry API process availability.",
            "# TYPE bubusentry_up gauge",
            "bubusentry_up 1",
        ]

        db_status = _check_database()
        redis_status = _check_redis()
        lines.extend(
            [
                "# HELP bubusentry_db_up Database connectivity (1=up, 0=down).",
                "# TYPE bubusentry_db_up gauge",
                f'bubusentry_db_up{_prom_labels({"vendor": db_status["vendor"]})} {1 if db_status["ok"] else 0}',
                "# HELP bubusentry_db_latency_ms Database ping latency in milliseconds.",
                "# TYPE bubusentry_db_latency_ms gauge",
                f'bubusentry_db_latency_ms{_prom_labels({"vendor": db_status["vendor"]})} {db_status["latency_ms"]}',
                "# HELP bubusentry_redis_up Redis connectivity (1=up, 0=down).",
                "# TYPE bubusentry_redis_up gauge",
                f'bubusentry_redis_up{_prom_labels({"configured": str(bool(redis_status.get("configured"))).lower()})} {1 if redis_status["ok"] else 0}',
            ]
        )

        if db_status["ok"]:
            try:
                from apps.aiops.models import AiDiagnosisRun
                from apps.alerts.models import Alert, RawEvent, RawEventStatus
                from apps.enrichments.models import CmdbAsset
                from apps.incidents.models import Incident
                from apps.notifications.models import ChannelGatewayState, NotificationLog
                from apps.openplatform.models import OutboundDelivery

                lines.append("# HELP bubusentry_alerts_total Total alerts grouped by status, handling_status, and severity.")
                lines.append("# TYPE bubusentry_alerts_total gauge")
                for row in Alert.objects.values("status", "handling_status", "severity").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_alerts_total{_prom_labels({"status": row["status"], "handling_status": row["handling_status"], "severity": row["severity"]})} {row["c"]}'
                    )

                lines.append("# HELP bubusentry_incidents_total Total incidents grouped by status and severity.")
                lines.append("# TYPE bubusentry_incidents_total gauge")
                for row in Incident.objects.values("status", "severity").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_incidents_total{_prom_labels({"status": row["status"], "severity": row["severity"]})} {row["c"]}'
                    )

                from django.db.models import Q
                from django.utils import timezone as dj_tz

                from apps.alerts.broadcaster import get_sse_health_metrics
                from apps.common.metrics_store import get_runtime_counter
                from apps.pipeline.locks import get_lock_health_metrics

                now_ts = dj_tz.now()
                pending_raw = RawEvent.objects.filter(process_status=RawEventStatus.PENDING).count()
                processing_raw = RawEvent.objects.filter(process_status=RawEventStatus.PROCESSING).count()
                stalled_raw = (
                    RawEvent.objects.filter(process_status=RawEventStatus.PROCESSING)
                    .filter(Q(lease_expires_at__lte=now_ts) | Q(lease_expires_at__isnull=True))
                    .count()
                )
                failed_raw = RawEvent.objects.filter(process_status=RawEventStatus.FAILED).count()
                lock_health = get_lock_health_metrics()
                sse_health = get_sse_health_metrics()
                outbound_enqueue_failed = get_runtime_counter("outbound_enqueue_failed_total")
                lines.extend(
                    [
                        "# HELP bubusentry_raw_events_backlog Pending/processing/stalled/failed raw webhook events.",
                        "# TYPE bubusentry_raw_events_backlog gauge",
                        f'bubusentry_raw_events_backlog{{status="pending"}} {pending_raw}',
                        f'bubusentry_raw_events_backlog{{status="processing"}} {processing_raw}',
                        f'bubusentry_raw_events_backlog{{status="processing_stalled"}} {stalled_raw}',
                        f'bubusentry_raw_events_backlog{{status="failed"}} {failed_raw}',
                        "# HELP bubusentry_pipeline_lock_degraded_total Total Redis distributed lock degradation events across workers.",
                        "# TYPE bubusentry_pipeline_lock_degraded_total counter",
                        f'bubusentry_pipeline_lock_degraded_total {lock_health["degraded_total"]}',
                        "# HELP bubusentry_outbound_enqueue_failed_total Total failed outbound delivery broker enqueue attempts.",
                        "# TYPE bubusentry_outbound_enqueue_failed_total counter",
                        f"bubusentry_outbound_enqueue_failed_total {outbound_enqueue_failed}",
                        "# HELP bubusentry_sse_publish_failed_total Total publisher-side Redis SSE publish failures.",
                        "# TYPE bubusentry_sse_publish_failed_total counter",
                        f'bubusentry_sse_publish_failed_total {sse_health["publish_failed_total"]}',
                    ]
                )

                lines.append("# HELP bubusentry_notifications_total Notification dispatch logs grouped by status and channel_type.")
                lines.append("# TYPE bubusentry_notifications_total gauge")
                for row in NotificationLog.objects.values("status", "channel_type").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_notifications_total{_prom_labels({"status": row["status"], "channel_type": row["channel_type"]})} {row["c"]}'
                    )

                lines.append("# HELP bubusentry_ai_runs_total AI diagnosis runs grouped by status and scenario.")
                lines.append("# TYPE bubusentry_ai_runs_total gauge")
                for row in AiDiagnosisRun.objects.values("status", "scenario").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_ai_runs_total{_prom_labels({"status": row["status"], "scenario": row["scenario"]})} {row["c"]}'
                    )

                lines.append("# HELP bubusentry_cmdb_assets_total Synced local CMDB assets grouped by staleness.")
                lines.append("# TYPE bubusentry_cmdb_assets_total gauge")
                for row in CmdbAsset.objects.values("is_stale").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_cmdb_assets_total{_prom_labels({"stale": str(bool(row["is_stale"])).lower()})} {row["c"]}'
                    )

                lines.append("# HELP bubusentry_outbound_deliveries_total Outbound connector deliveries grouped by status.")
                lines.append("# TYPE bubusentry_outbound_deliveries_total gauge")
                for row in OutboundDelivery.objects.values("status").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_outbound_deliveries_total{_prom_labels({"status": row["status"]})} {row["c"]}'
                    )

                lines.append("# HELP bubusentry_im_gateway_channels_total Long-connection IM gateway states grouped by status.")
                lines.append("# TYPE bubusentry_im_gateway_channels_total gauge")
                for row in ChannelGatewayState.objects.values("status").annotate(c=Count("id")):
                    lines.append(
                        f'bubusentry_im_gateway_channels_total{_prom_labels({"status": row["status"]})} {row["c"]}'
                    )
            except Exception as exc:
                lines.append(f"# Metrics collection partial error: {_prom_escape(exc)}")

        body = "\n".join(lines) + "\n"
        return HttpResponse(body, status=200, content_type="text/plain; version=0.0.4; charset=utf-8")
