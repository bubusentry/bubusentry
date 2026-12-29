"""Celery async delivery task with lease-fenced execution and durable outbox recovery (G1, G2)."""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.common.reliability import expire_stale_leased_rows

from .dispatcher import (
    _compute_retry_backoff_seconds,
    _execute_outbound_delivery_internal,
    _is_auto_retriable_delivery,
    _max_attempts_for_connector,
    execute_outbound_delivery,
)
from .models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus

logger = logging.getLogger(__name__)


@shared_task(bind=True, name="apps.openplatform.tasks.deliver_outbound_event")
def deliver_outbound_event_task(self, delivery_id: int) -> dict:
    delivery, claimed = _execute_outbound_delivery_internal(
        delivery_id,
        enforce_retry_schedule=True,
    )
    if not delivery:
        return {"delivery_id": delivery_id, "status": "missing"}

    if (
        claimed
        and delivery.status == OutboundDeliveryStatus.FAILED
        and delivery.connector.is_active
        and _is_auto_retriable_delivery(delivery)
        and not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False)
    ):
        max_attempts = _max_attempts_for_connector(delivery.connector)
        max_retries = max(0, max_attempts - 1)
        if int(delivery.attempt_count or 0) < max_attempts:
            countdown = _compute_retry_backoff_seconds(delivery.attempt_count)
            raise self.retry(countdown=countdown, max_retries=max_retries)

    return {
        "delivery_id": delivery.id,
        "status": delivery.status,
        "claimed": claimed,
        "http_status": delivery.http_status,
        "external_ref": delivery.external_ref,
    }


@shared_task(name="apps.openplatform.tasks.recover_pending_outbound_deliveries")
def recover_pending_outbound_deliveries(stale_seconds: int = 30, limit: int = 100) -> dict:
    """
    Durable outbox recovery scanner for OutboundDelivery (G1, G2 & R1):
      - Skips pending/failed/expired rows whose connector has been disabled.
      - Excludes synchronous test pings (`connector.ping`) and workflow-managed deliveries (`wf_*`).
      - Re-enqueues stale PENDING outbox rows whose post-commit broker wakeup failed.
      - Re-enqueues expired-lease SENDING rows and due FAILED rows strictly respecting persisted
        `attempt_count <= connector.max_retries` AND `next_retry_at <= now` (unified retry arbitration).
    """
    now = timezone.now()
    cutoff = now - timedelta(seconds=max(5, int(stale_seconds)))

    inactive_connector_exists = Exists(
        OutboundConnector.objects.filter(pk=OuterRef("connector_id"), is_active=False)
    )
    skipped_inactive = (
        OutboundDelivery.objects.filter(inactive_connector_exists)
        .filter(
            Q(status__in=[OutboundDeliveryStatus.PENDING, OutboundDeliveryStatus.FAILED])
            | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__lte=now)
            | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__isnull=True, created_at__lte=cutoff)
        )
        .update(
            status=OutboundDeliveryStatus.SKIPPED,
            lease_token="",
            lease_expires_at=None,
            next_retry_at=None,
            error_msg="出站连接器已停用，已跳过投递",
            completed_at=now,
        )
    )

    # R1-A: Transition expired-lease SENDING rows whose retry budget is already exhausted into UNKNOWN
    # (single-table conditional UPDATE + Exists; clears lease_token so stale writebacks affect 0 rows).
    exhausted_connector_exists = Exists(
        OutboundConnector.objects.filter(
            pk=OuterRef("connector_id"),
            is_active=True,
            max_retries__lt=OuterRef("attempt_count"),
        )
    )
    marked_unknown = expire_stale_leased_rows(
        OutboundDelivery,
        running_status=OutboundDeliveryStatus.SENDING,
        target_status=OutboundDeliveryStatus.UNKNOWN,
        now=now,
        stale_cutoff=cutoff,
        exists_checks=[exhausted_connector_exists],
        extra_updates={
            "next_retry_at": None,
            "error_msg": "末次投递中断且租约过期，接收结果未知，请核对目标系统或手动重放",
            "completed_at": now,
        },
    )

    candidates = list(
        OutboundDelivery.objects.select_related("connector")
        .filter(connector__is_active=True)
        .exclude(event_type="connector.ping")
        .exclude(event_id__startswith="wf_")
        .filter(
            Q(status=OutboundDeliveryStatus.PENDING, created_at__lte=cutoff)
            | (
                Q(status=OutboundDeliveryStatus.FAILED, attempt_count__lte=F("connector__max_retries"))
                & (Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
            )
            | (
                Q(status=OutboundDeliveryStatus.SENDING, attempt_count__lte=F("connector__max_retries"))
                & (
                    Q(lease_expires_at__lte=now)
                    | Q(lease_expires_at__isnull=True, created_at__lte=cutoff)
                )
            )
        )
        .order_by("created_at", "id")[:limit]
    )
    enqueued = 0
    for row in candidates:
        try:
            deliver_outbound_event_task.delay(row.id)
            enqueued += 1
        except Exception as exc:
            logger.warning("Failed to recover OutboundDelivery #%s: %s", row.id, exc)
    return {
        "scanned": len(candidates),
        "enqueued": enqueued,
        "skipped_inactive": int(skipped_inactive),
        "marked_unknown": int(marked_unknown),
    }
