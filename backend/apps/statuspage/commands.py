"""Authoritative StatusPage Domain Command Service (S18.8-01).

Centralizes all transactional state-machine writes for StatusNotices and
StatusSubscriberDeliveries (optimistic concurrency, draft->publish gating,
retract delivery invalidation, component status recomputation, and manual
delivery resolution / retry scheduling).
"""
from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import APIException

from .models import (
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusSubscriberDelivery,
    SubscriberDeliveryStatus,
)
from .services import (
    invalidate_notice_deliveries_on_retract,
    notify_status_subscribers,
    recompute_components_status,
    schedule_status_delivery_task,
)

UNSET = object()


class NoticeRevisionConflictError(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "通报已被他人更新或撤回，请重新加载后再编辑。"
    default_code = "revision_conflict"


class StatusDeliveryResolutionError(Exception):
    """Structured domain error raised by `resolve_status_delivery` outside HTTP views."""

    def __init__(self, payload: dict[str, Any] | str, status_code: int = 400):
        self.payload = {"detail": payload} if isinstance(payload, str) else dict(payload)
        self.status_code = int(status_code)
        super().__init__(str(self.payload.get("detail") or self.payload))


def create_status_notice(
    *,
    validated_data: dict[str, Any],
    comp_ids: list[int],
    init_msg: str,
    sync_comp: bool,
    do_notify: bool,
    actor,
) -> StatusNotice:
    """Create a StatusNotice, attach components, record initial update, and optionally notify."""
    data = dict(validated_data)
    if data.get("status") == NoticeStatus.RESOLVED and not data.get("resolved_at"):
        data["resolved_at"] = timezone.now()

    with transaction.atomic():
        notice = StatusNotice.objects.create(created_by=actor, **data)
        if comp_ids:
            comps = list(StatusComponent.objects.filter(status_page=notice.status_page, id__in=comp_ids))
            notice.affected_components.set(comps)
            if sync_comp and notice.is_published:
                recompute_components_status(notice.status_page_id, [c.id for c in comps])
        if init_msg:
            StatusNoticeUpdate.objects.create(
                notice=notice,
                status=notice.status,
                message=init_msg,
                is_public=bool(notice.is_published),
                created_by=actor,
            )
        if do_notify and notice.is_published and init_msg:
            notify_status_subscribers(notice.status_page, notice, init_msg)
    return notice


def update_status_notice(
    instance: StatusNotice,
    *,
    validated_data: dict[str, Any],
    comp_ids: Any = UNSET,
    init_msg: str = "",
    publish_update_id: int | None = None,
    republish_existing: bool = False,
    expected_revision: int | None = None,
    sync_comp: bool = True,
    do_notify: bool = True,
    actor=None,
) -> StatusNotice:
    """Update a StatusNotice under row lock with revision check, draft->publish gate, and retract invalidation."""
    data = dict(validated_data)
    data.pop("publish_version", None)
    data.pop("min_valid_publish_version", None)
    data.pop("revision", None)

    published_msg = ""
    with transaction.atomic():
        locked = (
            StatusNotice.objects.select_for_update()
            .select_related("status_page")
            .get(pk=instance.pk)
        )
        if expected_revision is not None and int(locked.revision or 1) != int(expected_revision):
            raise NoticeRevisionConflictError(
                {
                    "detail": f"通报已被他人更新或撤回（当前版本 v{locked.revision}，提交版本 v{expected_revision}），请重新加载后再操作。",
                    "current_revision": locked.revision,
                }
            )

        was_published = bool(locked.is_published)
        target_published = bool(data.get("is_published", was_published))

        if not was_published and target_published and not init_msg and publish_update_id is None:
            has_prev_public = locked.updates.filter(is_public=True).exists()
            if not (republish_existing and has_prev_public):
                raise serializers.ValidationError(
                    {
                        "initial_message": (
                            "草稿转为公开发布前，必须明确填写最终对外正文或指定要公开的草稿修订 ID"
                            "（如需恢复此前已公开的历史版本，请显式传入 republish_existing=true）。"
                        )
                    }
                )

        old_comp_ids = set(locked.affected_components.values_list("id", flat=True))

        new_status = data.get("status", locked.status)
        if new_status == NoticeStatus.RESOLVED and not data.get("resolved_at") and not locked.resolved_at:
            data["resolved_at"] = timezone.now()
        elif (
            new_status != NoticeStatus.RESOLVED
            and "resolved_at" not in data
            and locked.resolved_at is not None
        ):
            data["resolved_at"] = None

        update_fields: list[str] = ["revision", "updated_at"]
        for k, v in data.items():
            setattr(locked, k, v)
            if k not in update_fields:
                update_fields.append(k)
        locked.revision = int(locked.revision or 1) + 1
        locked.save(update_fields=update_fields)

        if comp_ids is not UNSET:
            comps = (
                list(StatusComponent.objects.filter(status_page=locked.status_page, id__in=comp_ids))
                if comp_ids
                else []
            )
            locked.affected_components.set(comps)
            new_comp_ids = {c.id for c in comps}
        else:
            new_comp_ids = old_comp_ids

        if not locked.is_published:
            if was_published:
                invalidate_notice_deliveries_on_retract(locked)
            if init_msg:
                StatusNoticeUpdate.objects.create(
                    notice=locked,
                    status=locked.status,
                    message=init_msg,
                    is_public=False,
                    created_by=actor,
                )
        elif not was_published and locked.is_published:
            if publish_update_id is not None:
                chosen = locked.updates.filter(pk=publish_update_id).first()
                if chosen:
                    if not chosen.is_public:
                        chosen.is_public = True
                        chosen.save(update_fields=["is_public"])
                    published_msg = chosen.message
            elif init_msg:
                StatusNoticeUpdate.objects.create(
                    notice=locked,
                    status=locked.status,
                    message=init_msg,
                    is_public=True,
                    created_by=actor,
                )
                published_msg = init_msg
            elif republish_existing:
                latest_pub = locked.updates.filter(is_public=True).order_by("-created_at", "-id").first()
                published_msg = latest_pub.message if latest_pub else ""
        else:
            if publish_update_id is not None:
                chosen = locked.updates.filter(pk=publish_update_id).first()
                if chosen:
                    if not chosen.is_public:
                        chosen.is_public = True
                        chosen.save(update_fields=["is_public"])
                    published_msg = chosen.message
            if init_msg:
                StatusNoticeUpdate.objects.create(
                    notice=locked,
                    status=locked.status,
                    message=init_msg,
                    is_public=True,
                    created_by=actor,
                )
                published_msg = init_msg

        affected_union = old_comp_ids | new_comp_ids
        if sync_comp and affected_union and (was_published or locked.is_published):
            recompute_components_status(locked.status_page_id, affected_union)
        if do_notify and locked.is_published and published_msg:
            notify_status_subscribers(locked.status_page, locked, published_msg)
    return locked


def add_status_notice_update(
    notice: StatusNotice,
    *,
    requested_status: str | None,
    message: str,
    sync_comp: bool,
    do_notify: bool,
    expected_revision: int | None,
    actor,
) -> tuple[StatusNotice, dict[str, Any]]:
    """Append a timeline update to a StatusNotice under row lock with optimistic revision check."""
    notify_stats: dict[str, Any] = {
        "queued": 0,
        "task_enqueued": None,
        "enqueue_error": "",
        "sent": 0,
        "failed": 0,
    }
    with transaction.atomic():
        locked = (
            StatusNotice.objects.select_for_update()
            .select_related("status_page")
            .get(pk=notice.pk)
        )
        if expected_revision is not None and int(locked.revision or 1) != int(expected_revision):
            raise NoticeRevisionConflictError(
                {
                    "detail": f"通报已被他人更新或撤回（当前版本 v{locked.revision}），请重新加载后再追加进展。",
                    "current_revision": locked.revision,
                }
            )
        new_status = requested_status if requested_status is not None else locked.status
        locked.status = new_status
        if new_status == NoticeStatus.RESOLVED and not locked.resolved_at:
            locked.resolved_at = timezone.now()
        elif new_status != NoticeStatus.RESOLVED:
            locked.resolved_at = None
        locked.revision = int(locked.revision or 1) + 1
        locked.save(update_fields=["status", "resolved_at", "revision", "updated_at"])

        StatusNoticeUpdate.objects.create(
            notice=locked,
            status=new_status,
            message=message,
            is_public=bool(locked.is_published),
            created_by=actor,
        )
        if sync_comp and locked.is_published:
            comp_ids = list(locked.affected_components.values_list("id", flat=True))
            if comp_ids:
                recompute_components_status(locked.status_page_id, comp_ids)
        if do_notify and locked.is_published:
            notify_stats = notify_status_subscribers(locked.status_page, locked, message)
    return locked, notify_stats


def delete_status_notice(instance: StatusNotice) -> None:
    """Atomically lock, re-read committed publication state & affected components, delete, and recompute."""
    with transaction.atomic():
        locked = (
            StatusNotice.objects.select_for_update()
            .filter(pk=instance.pk)
            .first()
        )
        if locked is None:
            return
        page_id = locked.status_page_id
        was_published = bool(locked.is_published)
        comp_ids = list(locked.affected_components.values_list("id", flat=True))
        locked.delete()
        if was_published and comp_ids:
            recompute_components_status(page_id, comp_ids)


def resolve_status_delivery(
    notice: StatusNotice,
    *,
    delivery_id: int,
    resolution: str,
    expected_revision: int | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Manually reconcile an unknown/failed subscriber delivery record and optionally enqueue a single retry."""
    if resolution not in ("confirm_sent", "mark_failed", "retry"):
        raise StatusDeliveryResolutionError("action 仅支持 confirm_sent / mark_failed / retry。", status_code=400)

    now = timezone.now()
    should_enqueue = False
    target_ver = 0
    final_status = ""
    final_error = ""
    final_revision = 1

    with transaction.atomic():
        locked_notice = StatusNotice.objects.select_for_update().get(pk=notice.pk)
        delivery = (
            StatusSubscriberDelivery.objects.select_for_update()
            .select_related("subscriber")
            .filter(pk=delivery_id, notice=locked_notice, workspace_id=locked_notice.workspace_id)
            .first()
        )
        if not delivery:
            raise StatusDeliveryResolutionError("投递记录不存在或不属于当前通报。", status_code=404)

        cur_rev = int(delivery.revision or 1)
        if expected_revision is not None and expected_revision != cur_rev:
            raise StatusDeliveryResolutionError(
                {
                    "detail": f"投递记录 #{delivery.id} 已被他人更新（当前版本 v{cur_rev}），请刷新后重试。",
                    "current_revision": cur_rev,
                    "current_status": delivery.status,
                },
                status_code=409,
            )

        if delivery.status in (SubscriberDeliveryStatus.SUCCESS, SubscriberDeliveryStatus.SKIPPED):
            raise StatusDeliveryResolutionError(
                f"投递记录 #{delivery.id} 已处于终态 ({delivery.status})，不允许重复人工处置。",
                status_code=409,
            )
        if delivery.status == SubscriberDeliveryStatus.PENDING:
            raise StatusDeliveryResolutionError(
                f"投递记录 #{delivery.id} 已处于待投递队列 (pending)，拒绝施加过期核对决定。",
                status_code=409,
            )
        if (
            delivery.status == SubscriberDeliveryStatus.SENDING
            and delivery.lease_expires_at is not None
            and delivery.lease_expires_at > now
        ):
            raise StatusDeliveryResolutionError(
                f"投递记录 #{delivery.id} 仍在有效投递租约期内，请稍后再试。",
                status_code=409,
            )

        next_rev = cur_rev + 1
        if resolution == "confirm_sent":
            final_status = SubscriberDeliveryStatus.SUCCESS
            final_error = "人工核对确认已送达"
            updated = StatusSubscriberDelivery.objects.filter(
                pk=delivery.pk, status=delivery.status, revision=delivery.revision
            ).update(
                status=final_status,
                lease_expires_at=None,
                lease_token="",
                revision=next_rev,
                error_msg=final_error,
                attempted_at=now,
            )
        elif resolution == "mark_failed":
            final_status = SubscriberDeliveryStatus.FAILED
            final_error = str(reason or "人工核对标记为失败（已终止自动重试）")[:300]
            updated = StatusSubscriberDelivery.objects.filter(
                pk=delivery.pk, status=delivery.status, revision=delivery.revision
            ).update(
                status=final_status,
                auto_retry_disabled=True,
                lease_expires_at=None,
                lease_token="",
                revision=next_rev,
                error_msg=final_error,
                attempted_at=now,
            )
        else:
            if (
                not locked_notice.is_published
                or int(delivery.publish_version) < int(locked_notice.min_valid_publish_version or 0)
            ):
                raise StatusDeliveryResolutionError("该通报已撤回或该版本已作废，无法重新投递。", status_code=409)
            if not delivery.subscriber.is_active:
                raise StatusDeliveryResolutionError("该订阅者已停用，无法重新投递。", status_code=409)
            final_status = SubscriberDeliveryStatus.PENDING
            final_error = ""
            target_ver = int(delivery.publish_version)
            updated = StatusSubscriberDelivery.objects.filter(
                pk=delivery.pk, status=delivery.status, revision=delivery.revision
            ).update(
                status=final_status,
                auto_retry_disabled=False,
                attempt_count=0,
                lease_expires_at=None,
                lease_token="",
                revision=next_rev,
                error_msg="",
            )
            should_enqueue = bool(updated)

        if not updated:
            raise StatusDeliveryResolutionError("投递记录状态已发生并发变更，请刷新后重试。", status_code=409)
        final_revision = next_rev

    enqueued = False
    enqueue_error = ""
    if should_enqueue:
        enqueued, enqueue_error = schedule_status_delivery_task(
            notice.id,
            target_ver,
            delivery_id=delivery_id,
        )
    return {
        "id": delivery_id,
        "status": final_status,
        "revision": final_revision,
        "error_msg": final_error,
        "enqueued": enqueued if should_enqueue else None,
        "enqueue_error": enqueue_error,
        "message": (
            "已记录单条重试请求并入队"
            if (should_enqueue and enqueued)
            else ("已记录重试请求，队列暂不可用，将由后台巡检自动补投" if should_enqueue else "人工核对已生效")
        ),
    }
