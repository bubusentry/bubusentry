"""Outbound event bus, matcher filtering, HTTP delivery, retry & external reference linkage."""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import timedelta
from typing import Any

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.common.metrics_store import incr_runtime_counter
from apps.common.reliability import (
    DeliveryDisposition,
    claim_leased_row,
    classify_http_delivery_exception,
    finalize_leased_row,
    schedule_after_commit,
)
from apps.common.matchers import evaluate_matchers

from .crypto import decrypt_connector_config, mask_request_headers
from .models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus
from .plugins.registry import outbound_plugin_registry

logger = logging.getLogger(__name__)


def _actor_payload(actor) -> dict[str, Any]:
    if not actor or not getattr(actor, "is_authenticated", False):
        return {"id": None, "username": "system", "name": "BubuSentry 系统"}
    return {
        "id": actor.id,
        "username": actor.username,
        "name": getattr(actor, "name", "") or actor.username,
    }


def build_incident_event_context(incident, actor=None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    ws = getattr(incident, "workspace", None)
    return {
        "timestamp": timezone.now().isoformat(),
        "workspace": {
            "id": incident.workspace_id,
            "name": ws.name if ws else "",
            "slug": ws.slug if ws else "",
        },
        "actor": _actor_payload(actor),
        "incident": {
            "id": incident.id,
            "incident_no": incident.incident_no,
            "title": incident.title,
            "description": incident.description or "",
            "severity": incident.severity,
            "status": incident.status,
            "team_id": incident.team_id,
            "team_name": incident.team.name if incident.team_id and incident.team else "",
            "assignee_id": incident.assignee_id,
            "assignee_name": (
                (getattr(incident.assignee, "name", "") or incident.assignee.username)
                if incident.assignee_id and incident.assignee
                else ""
            ),
            "alert_count": incident.alert_count,
            "labels_json": incident.labels_json or {},
            "triggered_at": incident.triggered_at.isoformat() if incident.triggered_at else None,
            "acknowledged_at": incident.acknowledged_at.isoformat() if incident.acknowledged_at else None,
            "resolved_at": incident.resolved_at.isoformat() if incident.resolved_at else None,
        },
        "alert": None,
        "meta": meta or {},
    }


def build_alert_event_context(alert, actor=None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    ws = getattr(alert, "workspace", None)
    integration = getattr(alert, "integration", None) if getattr(alert, "integration_id", None) else None
    return {
        "timestamp": timezone.now().isoformat(),
        "workspace": {
            "id": alert.workspace_id,
            "name": ws.name if ws else "",
            "slug": ws.slug if ws else "",
        },
        "actor": _actor_payload(actor),
        "incident": None,
        "alert": {
            "id": alert.id,
            "fingerprint": alert.fingerprint,
            "title": alert.title,
            "description": alert.description or "",
            "severity": alert.severity,
            "host": alert.host or "",
            "status": alert.status,
            "handling_status": alert.handling_status,
            "incident_id": alert.incident_id,
            "source": getattr(integration, "name", "") if integration else "",
            "adapter_type": getattr(integration, "adapter_type", "") if integration else "",
            "labels_json": alert.labels_json or {},
            "trigger_count": alert.trigger_count,
            "first_fired_at": alert.first_fired_at.isoformat() if alert.first_fired_at else None,
            "last_fired_at": alert.last_fired_at.isoformat() if alert.last_fired_at else None,
        },
        "meta": meta or {},
    }


def _context_to_matcher_view(context: dict[str, Any]) -> dict[str, Any]:
    inc = context.get("incident") or {}
    alert = context.get("alert") or {}
    labels = dict(inc.get("labels_json") or alert.get("labels_json") or {})
    if inc.get("incident_no"):
        labels.setdefault("incident_no", inc["incident_no"])
    return {
        "title": inc.get("title") or alert.get("title") or "",
        "description": inc.get("description") or alert.get("description") or "",
        "severity": inc.get("severity") or alert.get("severity") or "",
        "status": inc.get("status") or alert.get("status") or "",
        "host": alert.get("host") or labels.get("host", ""),
        "fingerprint": alert.get("fingerprint") or "",
        "source": alert.get("source") or "",
        "adapter_type": alert.get("adapter_type") or "",
        "incident_no": inc.get("incident_no") or "",
        "labels": labels,
    }


def _schedule_delivery(delivery_id: int):
    from .tasks import deliver_outbound_event_task

    try:
        if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
            deliver_outbound_event_task.apply(args=[delivery_id])
        else:
            deliver_outbound_event_task.delay(delivery_id)
    except Exception as exc:
        incr_runtime_counter("outbound_enqueue_failed_total")
        logger.warning(
            "Celery dispatch failed for OutboundDelivery #%s (durable PENDING row will be recovered by Beat): %s",
            delivery_id,
            exc,
        )


def stage_outbound_deliveries(
    *,
    workspace_id: int,
    event_type: str,
    context: dict[str, Any],
    resource_type: str = "system",
    resource_id: int | None = None,
    event_id_prefix: str = "",
    preloaded_connectors: list[OutboundConnector] | None = None,
) -> list[int]:
    """
    Transactional Outbox staging (G1): create durable PENDING OutboundDelivery rows INSIDE the caller's
    DB transaction with deterministic `event_id` deduplication (ZERO network I/O, ZERO broker calls).
    """
    if preloaded_connectors is not None:
        connectors = preloaded_connectors
    else:
        connectors = list(
            OutboundConnector.objects.filter(workspace_id=workspace_id, is_active=True)
        )
    if not connectors:
        return []

    matcher_view = _context_to_matcher_view(context)
    delivery_ids: list[int] = []

    for conn in connectors:
        if event_type not in (conn.subscribed_events or []):
            continue
        if conn.matchers and not evaluate_matchers(conn.matchers, matcher_view):
            continue
        if event_id_prefix:
            det_event_id = f"{event_id_prefix}_c{conn.id}"[:64]
        else:
            det_event_id = f"evt_{uuid.uuid4().hex[:16]}"
        try:
            with transaction.atomic():
                delivery = OutboundDelivery.objects.create(
                    workspace_id=workspace_id,
                    connector=conn,
                    event_id=det_event_id,
                    event_type=event_type,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    status=OutboundDeliveryStatus.PENDING,
                    context_snapshot=context,
                )
            delivery_ids.append(delivery.id)
        except IntegrityError:
            # Only treat IntegrityError as an idempotent duplicate if the exact (connector, event_id)
            # row genuinely exists; re-raise any other write/constraint error so the outer tx rolls back (G1-A).
            if OutboundDelivery.objects.filter(connector_id=conn.id, event_id=det_event_id).exists():
                continue
            raise

    return delivery_ids


def emit_outbound_event(
    *,
    workspace_id: int,
    event_type: str,
    context: dict[str, Any],
    resource_type: str = "system",
    resource_id: int | None = None,
    event_id_prefix: str = "",
    preloaded_connectors: list[OutboundConnector] | None = None,
) -> list[int]:
    """
    Stage durable PENDING OutboundDelivery rows inside the current transaction (G1)
    and schedule post-commit async worker wakeups (no network I/O inside transaction).
    """
    delivery_ids = stage_outbound_deliveries(
        workspace_id=workspace_id,
        event_type=event_type,
        context=context,
        resource_type=resource_type,
        resource_id=resource_id,
        event_id_prefix=event_id_prefix,
        preloaded_connectors=preloaded_connectors,
    )
    if delivery_ids:
        def _dispatch_all(ids=list(delivery_ids)):
            for did in ids:
                _schedule_delivery(did)

        schedule_after_commit(_dispatch_all)

    return delivery_ids


def emit_outbound_events_batch(items: list[dict[str, Any]]) -> list[int]:
    """
    Batch transactional outbox staging (Q1): loads active OutboundConnectors ONCE across all
    involved workspaces (O(1) connector query regardless of batch size), evaluates per-item matchers
    independently, stages all PENDING rows inside the caller's active transaction, and registers a
    single post-commit wakeup callback.
    """
    if not items:
        return []
    ws_ids = {int(it["workspace_id"]) for it in items if it.get("workspace_id") is not None}
    if not ws_ids:
        return []

    by_ws: dict[int, list[OutboundConnector]] = {wid: [] for wid in ws_ids}
    for conn in OutboundConnector.objects.filter(workspace_id__in=ws_ids, is_active=True):
        by_ws.setdefault(conn.workspace_id, []).append(conn)

    all_delivery_ids: list[int] = []
    for it in items:
        wid = int(it["workspace_id"])
        ws_conns = by_ws.get(wid) or []
        if not ws_conns:
            continue
        staged = stage_outbound_deliveries(
            workspace_id=wid,
            event_type=str(it["event_type"]),
            context=it["context"],
            resource_type=str(it.get("resource_type") or "system"),
            resource_id=it.get("resource_id"),
            event_id_prefix=str(it.get("event_id_prefix") or ""),
            preloaded_connectors=ws_conns,
        )
        all_delivery_ids.extend(staged)

    if all_delivery_ids:
        def _dispatch_batch(ids=list(all_delivery_ids)):
            for did in ids:
                _schedule_delivery(did)

        schedule_after_commit(_dispatch_batch)

    return all_delivery_ids


def _find_existing_external_ref(delivery: OutboundDelivery) -> str:
    if not delivery.resource_id or delivery.resource_type == "system":
        return ""
    return (
        OutboundDelivery.objects.filter(
            connector_id=delivery.connector_id,
            resource_type=delivery.resource_type,
            resource_id=delivery.resource_id,
            status__in=(OutboundDeliveryStatus.SUCCESS, OutboundDeliveryStatus.ACCEPTED),
        )
        .exclude(external_ref="")
        .order_by("-created_at")
        .values_list("external_ref", flat=True)
        .first()
        or ""
    )


def _record_incident_external_link(delivery: OutboundDelivery, external_ref: str, external_url: str):
    if delivery.resource_type != "incident" or not delivery.resource_id or not external_ref:
        return
    try:
        from apps.incidents.models import IncidentTimeline, TimelineActorType, TimelineEventType

        already_logged = OutboundDelivery.objects.filter(
            connector_id=delivery.connector_id,
            resource_type="incident",
            resource_id=delivery.resource_id,
            external_ref=external_ref,
        ).exclude(pk=delivery.pk).exists()
        if already_logged:
            return
        link_suffix = f" ({external_url})" if external_url else ""
        IncidentTimeline.objects.create(
            incident_id=delivery.resource_id,
            actor_type=TimelineActorType.SYSTEM,
            actor_name=delivery.connector.name,
            event_type=TimelineEventType.NOTIFIED,
            content=f"出站生态集成「{delivery.connector.name}」已关联外部单号 {external_ref}{link_suffix}",
            meta={"connector_id": delivery.connector_id, "external_ref": external_ref, "external_url": external_url},
        )
    except Exception as exc:
        logger.debug("Failed writing incident timeline for external ref %s: %s", external_ref, exc)


def _max_attempts_for_connector(connector: OutboundConnector) -> int:
    return 1 + max(0, min(5, int(getattr(connector, "max_retries", 0) or 0)))


def _compute_retry_backoff_seconds(attempt_count: int) -> int:
    return 10 * (3 ** max(0, int(attempt_count or 1) - 1))


def _is_auto_retriable_delivery(delivery: OutboundDelivery) -> bool:
    if delivery.event_type == "connector.ping":
        return False
    if (delivery.event_id or "").startswith("wf_"):
        return False
    return True


def _execute_outbound_delivery_internal(
    delivery_id: int,
    *,
    lease_seconds: int = 60,
    enforce_retry_schedule: bool = True,
) -> tuple[OutboundDelivery | None, bool]:
    """
    Internal lease-fenced HTTP delivery executor returning `(delivery, claimed)` (G2, R1, R1-A, R1-B):
      - Atomically claims the row via a single-table conditional UPDATE (`Exists` for active connector,
        NO cross-table JOINs so PostgreSQL READ COMMITTED re-evaluates `status`/`attempt_count` under lock).
      - Finalizes expired-lease SENDING rows whose retry budget is exhausted into `UNKNOWN` (R1-A)
        so rows never remain wedged in `sending` and stale tokens cannot write back.
      - Enforces unified persisted retry budget (`attempt_count < 1 + connector.max_retries`) AND
        `next_retry_at <= now` schedule gating (R1-B) by default.
      - Result writeback is strictly fenced on `(pk, status=SENDING, lease_token)`.
    """
    now = timezone.now()
    existing = (
        OutboundDelivery.objects.select_related("connector", "workspace")
        .filter(pk=delivery_id)
        .first()
    )
    if not existing:
        return None, False
    if existing.status in (
        OutboundDeliveryStatus.SUCCESS,
        OutboundDeliveryStatus.ACCEPTED,
        OutboundDeliveryStatus.SKIPPED,
        OutboundDeliveryStatus.UNKNOWN,
    ):
        return existing, False

    # Handle disabled connector cleanly before attempting claim
    if not existing.connector.is_active:
        OutboundDelivery.objects.filter(pk=delivery_id).filter(
            Q(status__in=[OutboundDeliveryStatus.PENDING, OutboundDeliveryStatus.FAILED])
            | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__lte=now)
            | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__isnull=True)
        ).update(
            status=OutboundDeliveryStatus.SKIPPED,
            lease_token="",
            lease_expires_at=None,
            next_retry_at=None,
            error_msg="出站连接器已停用，已跳过投递",
            completed_at=now,
        )
        existing.refresh_from_db()
        return existing, False

    max_attempts = _max_attempts_for_connector(existing.connector)

    # R1-A: If the final allowed attempt crashed in-flight and its lease expired, transition cleanly
    # to `UNKNOWN` (clearing lease_token so any stale worker writeback affects 0 rows).
    if (
        existing.status == OutboundDeliveryStatus.SENDING
        and int(existing.attempt_count or 0) >= max_attempts
        and (existing.lease_expires_at is None or existing.lease_expires_at <= now)
    ):
        OutboundDelivery.objects.filter(
            pk=delivery_id,
            status=OutboundDeliveryStatus.SENDING,
            attempt_count__gte=max_attempts,
        ).filter(
            Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True)
        ).update(
            status=OutboundDeliveryStatus.UNKNOWN,
            lease_token="",
            lease_expires_at=None,
            next_retry_at=None,
            error_msg="末次投递中断且租约过期，接收结果未知，请核对目标系统或手动重放",
            completed_at=now,
        )
        existing.refresh_from_db()
        return existing, False

    failed_q = Q(status=OutboundDeliveryStatus.FAILED)
    if enforce_retry_schedule:
        failed_q &= Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)

    claimable_q = (
        Q(status=OutboundDeliveryStatus.PENDING)
        | failed_q
        | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__lte=now)
        | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__isnull=True)
    )
    active_connector_exists = Exists(
        OutboundConnector.objects.filter(pk=OuterRef("connector_id"), is_active=True)
    )
    claim = claim_leased_row(
        OutboundDelivery,
        delivery_id,
        running_status=OutboundDeliveryStatus.SENDING,
        claimable_q=claimable_q,
        lease_seconds=lease_seconds,
        max_attempts=max_attempts,
        exists_checks=[active_connector_exists],
        extra_updates={"next_retry_at": None},
        now=now,
    )
    if not claim.claimed:
        # Already terminal, disabled, budget exhausted, backoff pending, or actively leased -> 0 HTTP calls
        return (
            OutboundDelivery.objects.select_related("connector", "workspace").filter(pk=delivery_id).first(),
            False,
        )

    delivery = OutboundDelivery.objects.select_related("connector", "workspace").get(pk=delivery_id)
    connector = delivery.connector
    if not connector.is_active:
        finalize_leased_row(
            OutboundDelivery,
            delivery.pk,
            claim.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.SKIPPED,
            extra_updates={
                "next_retry_at": None,
                "error_msg": "出站连接器已停用，已跳过投递",
                "completed_at": timezone.now(),
            },
        )
        delivery.refresh_from_db()
        return delivery, True

    plugin = outbound_plugin_registry.get(connector.plugin_type)
    if not plugin:
        finalize_leased_row(
            OutboundDelivery,
            delivery.pk,
            claim.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.FAILED,
            extra_updates={
                "next_retry_at": None,
                "error_msg": f"未找到已注册的出站插件：{connector.plugin_type}",
                "completed_at": timezone.now(),
            },
        )
        delivery.refresh_from_db()
        return delivery, True

    decrypted_cfg = decrypt_connector_config(connector.config)
    existing_ref = _find_existing_external_ref(delivery)
    context = delivery.context_snapshot or {}

    try:
        req = plugin.build_request(
            config=decrypted_cfg,
            event_type=delivery.event_type,
            context=context,
            event_id=delivery.event_id,
            existing_external_ref=existing_ref,
        )
    except Exception as exc:
        finalize_leased_row(
            OutboundDelivery,
            delivery.pk,
            claim.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.FAILED,
            extra_updates={
                "next_retry_at": None,
                "error_msg": f"构造请求失败：{exc}"[:2000],
                "completed_at": timezone.now(),
            },
        )
        delivery.refresh_from_db()
        return delivery, True

    body_preview = req.body
    if not body_preview and req.form_data:
        from apps.common.secrets import mask_sensitive_kv_dict

        body_preview = json.dumps(mask_sensitive_kv_dict(req.form_data), ensure_ascii=False)
    elif not body_preview and req.params:
        from apps.common.secrets import mask_sensitive_kv_dict

        body_preview = json.dumps(mask_sensitive_kv_dict(req.params), ensure_ascii=False)

    req_meta_updates = {
        "target_url": req.url[:1024],
        "request_headers": mask_request_headers(req.headers),
        "request_body": (body_preview or "")[:8000],
    }

    t0 = time.monotonic()
    try:
        timeout_sec = max(1, min(30, int(connector.timeout_seconds or 5)))
        kwargs: dict[str, Any] = {
            "method": req.method,
            "url": req.url,
            "headers": req.headers,
        }
        if req.params:
            kwargs["params"] = req.params
        if req.form_data is not None:
            kwargs["data"] = req.form_data
        elif req.body:
            kwargs["data"] = req.body.encode("utf-8")
        if req.auth:
            kwargs["auth"] = req.auth

        resp = requests.request(**kwargs, timeout=timeout_sec)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        resp_text = (resp.text or "")[:4000]
        raw_resp_headers = getattr(resp, "headers", None)
        resp_headers = (
            {str(k): str(v) for k, v in raw_resp_headers.items()}
            if raw_resp_headers is not None and hasattr(raw_resp_headers, "items")
            else None
        )
        parse_kwargs = {
            "config": decrypted_cfg,
            "status_code": resp.status_code,
            "response_text": resp_text,
            "event_type": delivery.event_type,
            "context": context,
            "existing_external_ref": existing_ref,
        }
        import inspect

        try:
            sig = inspect.signature(plugin.parse_response)
            if "response_headers" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                parse_kwargs["response_headers"] = resp_headers
        except (TypeError, ValueError) as exc:
            logger.debug("Skipping response_headers inspection for plugin %s: %s", type(plugin).__name__, exc)
        parsed = plugin.parse_response(**parse_kwargs)

        raw_ds = str(getattr(parsed, "delivery_status", "") or "").strip().lower()
        if raw_ds in (
            OutboundDeliveryStatus.SUCCESS,
            OutboundDeliveryStatus.ACCEPTED,
            OutboundDeliveryStatus.FAILED,
            OutboundDeliveryStatus.UNKNOWN,
        ):
            final_status = raw_ds
        elif parsed.ok:
            from apps.common.reliability import classify_http_delivery_receipt

            fallback_receipt = classify_http_delivery_receipt(resp.status_code, resp_text, resp_headers)
            if fallback_receipt.delivery_status in (
                OutboundDeliveryStatus.SUCCESS,
                OutboundDeliveryStatus.ACCEPTED,
                OutboundDeliveryStatus.FAILED,
                OutboundDeliveryStatus.UNKNOWN,
            ):
                final_status = fallback_receipt.delivery_status
            else:
                final_status = OutboundDeliveryStatus.ACCEPTED
        else:
            final_status = OutboundDeliveryStatus.FAILED

        done_ts = timezone.now()
        next_retry_at = None
        if (
            final_status == OutboundDeliveryStatus.FAILED
            and _is_auto_retriable_delivery(delivery)
            and int(delivery.attempt_count or 0) < max_attempts
        ):
            next_retry_at = done_ts + timedelta(seconds=_compute_retry_backoff_seconds(delivery.attempt_count))

        finalized = finalize_leased_row(
            OutboundDelivery,
            delivery.pk,
            claim.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=final_status,
            extra_updates={
                **req_meta_updates,
                "http_status": resp.status_code,
                "response_body": resp_text,
                "latency_ms": elapsed_ms,
                "external_ref": parsed.external_ref[:128],
                "external_url": parsed.external_url[:1024],
                "error_msg": (
                    parsed.error_msg[:2000]
                    if final_status in (OutboundDeliveryStatus.FAILED, OutboundDeliveryStatus.UNKNOWN)
                    else ""
                ),
                "next_retry_at": next_retry_at,
                "completed_at": done_ts,
            },
        )
        delivery.refresh_from_db()
        if (
            finalized
            and final_status in (OutboundDeliveryStatus.SUCCESS, OutboundDeliveryStatus.ACCEPTED)
            and parsed.external_ref
        ):
            _record_incident_external_link(delivery, parsed.external_ref, parsed.external_url)
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        done_ts = timezone.now()
        disposition = classify_http_delivery_exception(exc)
        if disposition == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            # Request may have reached the external peer (e.g. ReadTimeout / mid-flight disconnect):
            # enter UNKNOWN without auto-retry to prevent duplicate tickets/pipelines (BE-P1-2).
            target_status = OutboundDeliveryStatus.UNKNOWN
            next_retry_at = None
            err_msg = f"请求已发出但等待响应超时/中断，接收状态未知（请人工核对后再决定是否重试）：{exc}"[:2000]
        else:
            target_status = OutboundDeliveryStatus.FAILED
            next_retry_at = None
            if (
                _is_auto_retriable_delivery(delivery)
                and int(delivery.attempt_count or 0) < max_attempts
            ):
                next_retry_at = done_ts + timedelta(seconds=_compute_retry_backoff_seconds(delivery.attempt_count))
            err_msg = str(exc)[:2000]
        finalize_leased_row(
            OutboundDelivery,
            delivery.pk,
            claim.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=target_status,
            extra_updates={
                **req_meta_updates,
                "latency_ms": elapsed_ms,
                "error_msg": err_msg,
                "next_retry_at": next_retry_at,
                "completed_at": done_ts,
            },
        )
        delivery.refresh_from_db()

    return delivery, True


def execute_outbound_delivery(
    delivery_id: int,
    *,
    lease_seconds: int = 60,
    enforce_retry_schedule: bool = True,
) -> OutboundDelivery | None:
    """Public entry point for lease-fenced OutboundDelivery execution (enforces retry schedule by default)."""
    delivery, _ = _execute_outbound_delivery_internal(
        delivery_id,
        lease_seconds=lease_seconds,
        enforce_retry_schedule=enforce_retry_schedule,
    )
    return delivery


def test_outbound_connector(connector: OutboundConnector, actor=None) -> OutboundDelivery:
    """Send an immediate synchronous sample ping/test event for live connector verification."""
    ws = connector.workspace
    sample_ctx = {
        "timestamp": timezone.now().isoformat(),
        "workspace": {"id": ws.id, "name": ws.name, "slug": ws.slug},
        "actor": _actor_payload(actor),
        "incident": {
            "id": 0,
            "incident_no": "INC-TEST-0001",
            "title": "[BubuSentry 连通性测试] 出站生态集成验证事件",
            "description": f"由出站集成「{connector.name}」发起的在线连通性测试。",
            "severity": "P2",
            "status": "triggered",
            "team_name": "SRE 测试团队",
            "assignee_name": _actor_payload(actor)["name"],
            "alert_count": 1,
            "labels_json": {"env": "test", "source": "bubusentry_ping", "host": "10.0.0.1"},
        },
        "alert": {
            "id": 0,
            "title": "[BubuSentry 连通性测试] 出站生态集成验证事件",
            "severity": "P2",
            "host": "10.0.0.1",
            "status": "firing",
            "handling_status": "unhandled",
            "labels_json": {"env": "test", "source": "bubusentry_ping"},
        },
        "meta": {"test": True, "comment": "在线测试事件触发"},
    }
    delivery = OutboundDelivery.objects.create(
        workspace_id=connector.workspace_id,
        connector=connector,
        event_id=f"ping_{uuid.uuid4().hex[:14]}",
        event_type="connector.ping",
        resource_type="system",
        resource_id=None,
        status=OutboundDeliveryStatus.PENDING,
        context_snapshot=sample_ctx,
    )
    execute_outbound_delivery(delivery.id)
    delivery.refresh_from_db()
    return delivery


def replay_outbound_delivery(source: OutboundDelivery) -> OutboundDelivery:
    """Clone an existing OutboundDelivery snapshot and re-execute it immediately."""
    replayed = OutboundDelivery.objects.create(
        workspace_id=source.workspace_id,
        connector=source.connector,
        event_id=f"replay_{uuid.uuid4().hex[:14]}",
        event_type=source.event_type,
        resource_type=source.resource_type,
        resource_id=source.resource_id,
        status=OutboundDeliveryStatus.PENDING,
        context_snapshot=source.context_snapshot or {},
    )
    execute_outbound_delivery(replayed.id)
    replayed.refresh_from_db()
    return replayed


def verify_outbound_delivery(
    delivery: OutboundDelivery,
    *,
    actor,
    outcome: str,
    note: str = "",
    trigger_retry: bool = False,
) -> tuple[OutboundDelivery, OutboundDelivery | None]:
    """
    Manual delivery verification for UNKNOWN / ACCEPTED / FAILED outbound connector deliveries (V11-01):
      - Resolves delivery status to `success` (`delivered`) or `failed` with audited operator note.
      - When `outcome == "failed"` and `trigger_retry=True`, safely replays once if connector is active.
    """
    from django.db import transaction

    norm = str(outcome or "").strip().lower()
    if norm in ("delivered", "success"):
        new_status = OutboundDeliveryStatus.SUCCESS
    elif norm == "failed":
        new_status = OutboundDeliveryStatus.FAILED
    else:
        raise ValueError("核对结论必须为 delivered（确认送达）或 failed（确认失败）。")

    if new_status == OutboundDeliveryStatus.FAILED and trigger_retry and not delivery.connector.is_active:
        raise ValueError("关联出站连接器已停用，无法在核对后触发重放。")

    now = timezone.now()
    actor_name = (getattr(actor, "name", "") or getattr(actor, "username", "")) if actor else "system"
    clean_note = str(note or "").strip()[:1000]

    with transaction.atomic():
        locked = OutboundDelivery.objects.select_for_update().select_related("connector").get(pk=delivery.pk)
        old_status = locked.status
        locked.status = new_status
        locked.next_retry_at = None
        locked.lease_token = ""
        locked.lease_expires_at = None
        locked.completed_at = locked.completed_at or now
        if new_status == OutboundDeliveryStatus.SUCCESS:
            locked.error_msg = ""
        elif clean_note:
            locked.error_msg = f"人工核对失败 ({actor_name}): {clean_note}"[:2000]
        locked.save(
            update_fields=[
                "status",
                "next_retry_at",
                "lease_token",
                "lease_expires_at",
                "completed_at",
                "error_msg",
            ]
        )

        if locked.resource_type == "incident" and locked.resource_id:
            from apps.incidents.models import IncidentTimeline, TimelineActorType, TimelineEventType

            status_txt = "确认已送达" if new_status == OutboundDeliveryStatus.SUCCESS else "确认投递失败"
            IncidentTimeline.objects.create(
                incident_id=locked.resource_id,
                actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
                actor=actor if getattr(actor, "is_authenticated", False) else None,
                actor_name=actor_name,
                event_type=TimelineEventType.COMMENTED,
                content=(
                    f"人工核对出站投递 #{locked.id}（{locked.connector.name}）：{status_txt}"
                    + (f"（说明：{clean_note}）" if clean_note else "")
                ),
                meta={
                    "outbound_delivery_id": locked.id,
                    "from_status": old_status,
                    "to_status": new_status,
                },
            )

    replayed: OutboundDelivery | None = None
    if new_status == OutboundDeliveryStatus.FAILED and trigger_retry:
        replayed = replay_outbound_delivery(locked)
    return locked, replayed
