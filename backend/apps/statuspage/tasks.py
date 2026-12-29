"""Celery async tasks for StatusPage subscriber delivery & stalled/failed delivery recovery (#08)."""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.common.reliability import expire_stale_leased_rows

from .models import StatusNotice, StatusSubscriberDelivery, SubscriberDeliveryStatus
from .services import execute_status_subscriber_deliveries

logger = logging.getLogger(__name__)


@shared_task(name="apps.statuspage.tasks.deliver_status_notice_subscribers")
def deliver_status_notice_subscribers_task(
    notice_id: int,
    publish_version: int,
    delivery_id: int | None = None,
) -> dict[str, int]:
    """Deliver `(notice_id, publish_version)` (or a single targeted `delivery_id` #04) asynchronously."""
    return execute_status_subscriber_deliveries(notice_id, publish_version, delivery_id=delivery_id)


@shared_task(name="apps.statuspage.tasks.recover_pending_status_deliveries")
def recover_pending_status_deliveries(
    stale_seconds: int = 60,
    max_attempts: int = 3,
    limit: int = 100,
) -> dict[str, int]:
    """
    Periodic recovery scanner (#02, #08, #09):
      - Transitions exhausted expired-lease SENDING rows (`attempt_count >= max_attempts`) to UNKNOWN
        so a crash on the final attempt NEVER wedges permanently in `sending`.
      - Cancels unstarted/expired rows whose notice is unpublished or version invalidated.
      - Re-enqueues stale PENDING, FAILED, and retriable expired-lease SENDING pairs.
    """
    now = timezone.now()
    stale_cutoff = now - timedelta(seconds=max(5, int(stale_seconds)))

    # 1. Cancel stale rows belonging to unpublished or retracted versions (#02) via single-table UPDATE + Exists
    invalid_notice_exists = Exists(
        StatusNotice.objects.filter(pk=OuterRef("notice_id")).filter(
            Q(is_published=False) | Q(min_valid_publish_version__gt=OuterRef("publish_version"))
        )
    )
    cancelled_invalid = (
        StatusSubscriberDelivery.objects.filter(invalid_notice_exists)
        .filter(
            Q(status__in=[SubscriberDeliveryStatus.PENDING, SubscriberDeliveryStatus.FAILED])
            | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__lte=now)
            | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__isnull=True, created_at__lte=stale_cutoff)
        )
        .update(
            status=SubscriberDeliveryStatus.SKIPPED,
            lease_expires_at=None,
            lease_token="",
            revision=F("revision") + 1,
            error_msg="通报已撤回或版本已作废，已取消投递",
            attempted_at=now,
        )
    )

    # 2. G3: ANY expired-lease SENDING row has ambiguous receipt (even on attempt 1) -> mark UNKNOWN
    #    for operator review instead of blindly resending to a subscriber that may have already received it!
    marked_unknown = expire_stale_leased_rows(
        StatusSubscriberDelivery,
        running_status=SubscriberDeliveryStatus.SENDING,
        target_status=SubscriberDeliveryStatus.UNKNOWN,
        now=now,
        stale_cutoff=stale_cutoff,
        extra_updates={
            "revision": F("revision") + 1,
            "error_msg": "投递过程在结果写回前中断且租约过期，接收状态未知，已暂停自动重发并等待人工核对",
            "attempted_at": now,
        },
    )

    # 3. Re-enqueue ONLY stale PENDING or explicitly auto-retriable FAILED pairs (NEVER manually stopped rows!)
    pairs = list(
        StatusSubscriberDelivery.objects.filter(
            attempt_count__lt=max_attempts,
            notice__is_published=True,
            publish_version__gte=F("notice__min_valid_publish_version"),
            subscriber__is_active=True,
        )
        .filter(
            Q(status=SubscriberDeliveryStatus.PENDING, created_at__lte=stale_cutoff)
            | Q(status=SubscriberDeliveryStatus.FAILED, auto_retry_disabled=False)
        )
        .values_list("notice_id", "publish_version")
        .distinct()[:limit]
    )
    enqueued = 0
    for notice_id, publish_version in pairs:
        try:
            deliver_status_notice_subscribers_task.delay(notice_id, publish_version)
            enqueued += 1
        except Exception as exc:
            logger.warning(
                "Failed to recover status subscriber delivery (notice=%s, v=%s): %s",
                notice_id,
                publish_version,
                exc,
            )
    return {
        "scanned": len(pairs),
        "enqueued": enqueued,
        "marked_unknown": int(marked_unknown),
        "cancelled_invalid": int(cancelled_invalid),
    }
