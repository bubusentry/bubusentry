"""
Cross-Entry Asynchronous Interactive Card In-Place Sync Engine (S19-02).

Guarantees (AGENTS.md Rules 3, 6, 9, 11 & Backend Pitfalls 1, 2, 4):
  - ZERO vendor conditionals: delegates strictly to `plugin.update_incident_card(...)`
    when `plugin.has_capability("card_update")`.
  - Transaction-safe scheduling: `enqueue_incident_card_sync(...)` always defers Celery
    dispatch via `schedule_after_commit` (`transaction.on_commit`).
  - Lock-free external I/O: plugin HTTP/WS calls run completely outside DB locks;
    writebacks use a short `select_for_update()` transaction guarded by monotonic
    `card_version` so out-of-order stale tasks NEVER overwrite fresher card state.
  - Per-channel failure isolation & secret redaction: one channel failure never blocks
    other receipts, and errors are scrubbed via `sanitize_secret_text`.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common.reliability import schedule_after_commit
from apps.common.secrets import sanitize_secret_text
from apps.notifications.card_spec import build_incident_card_spec
from apps.notifications.models import (
    CardSyncStatus,
    IncidentMessageReceipt,
    NotificationChannel,
)
from apps.notifications.plugins import channel_plugin_registry

logger = logging.getLogger(__name__)

_SYNCABLE_STATUSES = (
    CardSyncStatus.ACTIVE,
    CardSyncStatus.SYNCED,
    CardSyncStatus.FAILED,
)
_VERSION_LOCK = threading.Lock()
_LAST_ISSUED_VERSION = 0


def next_monotonic_card_version() -> int:
    """Issue a strictly monotonic microsecond-resolution version (zero same-ms collisions, P2-3)."""
    global _LAST_ISSUED_VERSION
    with _VERSION_LOCK:
        candidate = time.time_ns() // 1000
        if candidate <= _LAST_ISSUED_VERSION:
            candidate = _LAST_ISSUED_VERSION + 1
        _LAST_ISSUED_VERSION = candidate
        return candidate


def _compute_monotonic_version(incident, explicit_version: int | None = None, now=None) -> int:
    if explicit_version is not None:
        return int(explicit_version)
    return next_monotonic_card_version()


def record_incident_message_receipt(
    *,
    incident,
    channel: NotificationChannel,
    external_message_id: str,
    platform: str = "",
    target_kind: str = "chat",
    chat_id: str = "",
    recipient_external_id: str = "",
    notification_log=None,
    card_version: int | None = None,
    content_hash: str = "",
    meta: dict[str, Any] | None = None,
) -> IncidentMessageReceipt | None:
    """Persist or refresh an `IncidentMessageReceipt` after a channel delivers an interactive card."""
    ext_id = str(external_message_id or "").strip()[:191]
    if not ext_id or incident is None or channel is None:
        return None
    if incident.workspace_id != channel.workspace_id:
        logger.warning(
            "Refusing cross-workspace card receipt: incident ws=%s != channel ws=%s",
            incident.workspace_id,
            channel.workspace_id,
        )
        return None

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    eff_platform = (platform or (plugin.platform_key() if plugin else channel.channel_type) or "internal")[:32]
    eff_version = _compute_monotonic_version(incident, card_version)
    clean_meta = dict(meta or {})

    defaults = {
        "workspace_id": incident.workspace_id,
        "incident": incident,
        "notification_log": notification_log,
        "platform": eff_platform,
        "target_kind": str(target_kind or "chat")[:16],
        "chat_id": str(chat_id or "")[:191],
        "recipient_external_id": str(recipient_external_id or "")[:191],
        "card_version": eff_version,
        "last_content_hash": str(content_hash or "")[:64],
        "sync_status": CardSyncStatus.ACTIVE,
        "last_sync_error": "",
        "meta": clean_meta,
    }
    try:
        with transaction.atomic():
            receipt, created = IncidentMessageReceipt.objects.get_or_create(
                channel=channel,
                external_message_id=ext_id,
                defaults=defaults,
            )
            if not created:
                locked = (
                    IncidentMessageReceipt.objects.select_for_update()
                    .filter(pk=receipt.pk, workspace_id=incident.workspace_id)
                    .first()
                )
                if locked is not None and locked.card_version <= eff_version:
                    locked.incident = incident
                    locked.card_version = eff_version
                    if content_hash:
                        locked.last_content_hash = str(content_hash)[:64]
                    if chat_id:
                        locked.chat_id = str(chat_id)[:191]
                    if clean_meta:
                        merged_meta = dict(locked.meta or {})
                        merged_meta.update(clean_meta)
                        locked.meta = merged_meta
                    locked.sync_status = CardSyncStatus.ACTIVE
                    locked.last_sync_error = ""
                    locked.save(
                        update_fields=[
                            "incident",
                            "card_version",
                            "last_content_hash",
                            "chat_id",
                            "meta",
                            "sync_status",
                            "last_sync_error",
                            "updated_at",
                        ]
                    )
                    receipt = locked
            return receipt
    except IntegrityError:
        return IncidentMessageReceipt.objects.filter(
            channel=channel,
            external_message_id=ext_id,
            workspace_id=incident.workspace_id,
        ).first()


def enqueue_incident_card_sync(
    incident_id: int,
    workspace_id: int | None = None,
    *,
    card_version: int | None = None,
) -> None:
    """Schedule async in-place card sync AFTER the enclosing DB transaction commits."""
    if not incident_id:
        return
    eff_version = int(card_version) if card_version is not None else next_monotonic_card_version()

    def _dispatch() -> None:
        try:
            from apps.pipeline.tasks import sync_incident_cards

            sync_incident_cards.delay(int(incident_id), workspace_id, eff_version)
        except Exception:
            logger.warning(
                "Failed to enqueue sync_incident_cards for incident #%s",
                incident_id,
                exc_info=True,
            )

    schedule_after_commit(_dispatch)


def _is_stale_version(locked: IncidentMessageReceipt, target_version: int) -> bool:
    """Strict monotonicity guard (P2-3): reject older versions AND same-version overwrites of already-processed receipts."""
    if locked.card_version > target_version:
        return True
    if locked.card_version == target_version and locked.sync_status != CardSyncStatus.ACTIVE:
        return True
    return False


def _apply_receipt_sync_writeback(
    *,
    receipt_id: int,
    workspace_id: int,
    target_version: int,
    content_hash: str,
    new_status: str,
    reason: str = "",
    meta_updates: dict[str, Any] | None = None,
) -> bool:
    """Short atomic writeback guarded by strict monotonic `card_version` (never lets stale or same-version tasks win)."""
    now = timezone.now()
    with transaction.atomic():
        locked = (
            IncidentMessageReceipt.objects.select_for_update()
            .filter(pk=receipt_id, workspace_id=workspace_id)
            .first()
        )
        if locked is None:
            return False
        if _is_stale_version(locked, target_version):
            return False
        locked.card_version = target_version
        if new_status == CardSyncStatus.SYNCED:
            locked.last_content_hash = content_hash[:64]
            locked.last_synced_at = now
            locked.last_sync_error = ""
        else:
            locked.last_sync_error = str(reason or "")[:1000]
        locked.sync_status = new_status
        update_fields = [
            "card_version",
            "last_content_hash",
            "last_synced_at",
            "last_sync_error",
            "sync_status",
            "updated_at",
        ]
        if isinstance(meta_updates, dict) and meta_updates:
            merged_meta = dict(locked.meta) if isinstance(locked.meta, dict) else {}
            merged_meta.update(meta_updates)
            locked.meta = merged_meta
            update_fields.append("meta")
        locked.save(update_fields=update_fields)
        return True


def sync_incident_cards_impl(
    incident_id: int,
    workspace_id: int | None = None,
    target_version: int | None = None,
    *,
    _only_receipt_id: int | None = None,
    _force_content: bool = False,
    _calibration_depth: int = 0,
) -> dict[str, Any]:
    """Refresh all eligible `IncidentMessageReceipt` rows for an Incident without holding DB locks across I/O."""
    from apps.incidents.models import Incident

    qs = Incident.objects.select_related("workspace", "assignee", "team").filter(pk=incident_id)
    if workspace_id is not None:
        qs = qs.filter(workspace_id=workspace_id)
    incident = qs.first()
    if incident is None:
        return {"incident_id": incident_id, "status": "not_found", "synced": 0, "skipped": 0, "failed": 0, "expired": 0}

    now = timezone.now()
    eff_version = _compute_monotonic_version(incident, target_version, now=now)

    rcpt_qs = IncidentMessageReceipt.objects.select_related("channel").filter(
        workspace_id=incident.workspace_id,
        incident_id=incident.id,
        sync_status__in=_SYNCABLE_STATUSES,
    )
    if _only_receipt_id is not None:
        rcpt_qs = rcpt_qs.filter(pk=_only_receipt_id)
    receipts = list(rcpt_qs.order_by("id"))
    summary = {
        "incident_id": incident.id,
        "card_version": eff_version,
        "synced": 0,
        "skipped": 0,
        "failed": 0,
        "expired": 0,
        "stale_dropped": 0,
    }
    if not receipts:
        return summary

    for rcpt in receipts:
        # QA19-04: Re-read latest receipt state right before doing external I/O so overlapping
        # older jobs NEVER push stale state over a newer sync that finished while processing earlier receipts.
        fresh_rcpt = (
            IncidentMessageReceipt.objects.filter(pk=rcpt.pk, workspace_id=incident.workspace_id)
            .only("id", "card_version", "sync_status", "last_content_hash")
            .first()
        )
        if (
            fresh_rcpt is None
            or fresh_rcpt.sync_status not in _SYNCABLE_STATUSES
            or _is_stale_version(fresh_rcpt, eff_version)
        ):
            summary["stale_dropped"] += 1
            continue
        rcpt.card_version = fresh_rcpt.card_version
        rcpt.sync_status = fresh_rcpt.sync_status
        rcpt.last_content_hash = fresh_rcpt.last_content_hash

        channel = rcpt.channel
        if channel is None or not channel.is_active or channel.workspace_id != incident.workspace_id:
            _apply_receipt_sync_writeback(
                receipt_id=rcpt.id,
                workspace_id=incident.workspace_id,
                target_version=eff_version,
                content_hash=rcpt.last_content_hash,
                new_status=CardSyncStatus.SKIPPED,
                reason="关联通知渠道已停用或不可用，已停止原地刷新。",
            )
            summary["skipped"] += 1
            continue

        plugin = channel_plugin_registry.get_or_none(channel.channel_type)
        if plugin is None or not plugin.has_capability("card_update"):
            reason = (
                f"通知渠道「{channel.name}」未声明卡片原地刷新能力 (card_update)。"
                if plugin is not None
                else f"渠道类型「{channel.channel_type}」未注册插件。"
            )
            _apply_receipt_sync_writeback(
                receipt_id=rcpt.id,
                workspace_id=incident.workspace_id,
                target_version=eff_version,
                content_hash=rcpt.last_content_hash,
                new_status=CardSyncStatus.SKIPPED,
                reason=reason,
            )
            summary["skipped"] += 1
            continue

        cfg = channel.get_decrypted_config()
        extra_secrets = plugin.sensitive_values_from_config(cfg)
        spec = build_incident_card_spec(
            incident,
            channel_config=cfg,
            capabilities=plugin.manifest.capabilities,
            card_version=eff_version,
            now=now,
        )

        # Skip redundant remote call when already synced with identical semantic content
        if not _force_content and rcpt.sync_status == CardSyncStatus.SYNCED and rcpt.last_content_hash == spec.content_hash:
            summary["skipped"] += 1
            continue

        # External plugin I/O executes strictly outside any DB transaction/lock
        meta_updates: dict[str, Any] = {}
        try:
            res = plugin.update_incident_card(channel, cfg, receipt=rcpt, card_spec=spec)
            raw_status = str(getattr(res, "status", "failed") or "failed").lower()
            safe_reason = sanitize_secret_text(getattr(res, "reason", ""), max_len=500, extra_secrets=extra_secrets)
            raw_meta_updates = getattr(res, "meta_updates", None)
            if isinstance(raw_meta_updates, dict) and raw_meta_updates:
                meta_updates = dict(raw_meta_updates)
            if getattr(res, "ok", False) and raw_status == "synced":
                mapped_status = CardSyncStatus.SYNCED
            elif raw_status == "expired":
                mapped_status = CardSyncStatus.EXPIRED
            elif raw_status == "skipped":
                mapped_status = CardSyncStatus.SKIPPED
            else:
                mapped_status = CardSyncStatus.FAILED
                safe_reason = safe_reason or "平台卡片刷新返回失败"
        except Exception as exc:
            safe_reason = sanitize_secret_text(exc, max_len=500, extra_secrets=extra_secrets)
            logger.warning(
                "Card update failed for receipt #%s (inc=%s, ch=%s): %s",
                rcpt.id,
                incident.id,
                channel.id,
                safe_reason,
            )
            mapped_status = CardSyncStatus.FAILED

        applied = _apply_receipt_sync_writeback(
            receipt_id=rcpt.id,
            workspace_id=incident.workspace_id,
            target_version=eff_version,
            content_hash=spec.content_hash,
            new_status=mapped_status,
            reason=safe_reason,
            meta_updates=meta_updates,
        )
        if not applied:
            summary["stale_dropped"] += 1
            # QA19-04: If our stale job just completed a remote update AFTER a newer version wrote to DB,
            # the remote card may have regressed — run one bounded calibration push with the latest state.
            if mapped_status == CardSyncStatus.SYNCED and _calibration_depth == 0:
                sync_incident_cards_impl(
                    incident.id,
                    workspace_id=incident.workspace_id,
                    target_version=next_monotonic_card_version(),
                    _only_receipt_id=rcpt.id,
                    _force_content=True,
                    _calibration_depth=1,
                )
        elif mapped_status == CardSyncStatus.SYNCED:
            summary["synced"] += 1
        elif mapped_status == CardSyncStatus.EXPIRED:
            summary["expired"] += 1
        elif mapped_status == CardSyncStatus.SKIPPED:
            summary["skipped"] += 1
        else:
            summary["failed"] += 1

    return summary


def mark_incident_card_receipt_synced(
    *,
    channel_id: int,
    incident_id: int,
    content_hash: str,
    external_message_id: str = "",
    task_id: str = "",
) -> int:
    """
    Record an inline callback card refresh on strictly matching `IncidentMessageReceipt` rows (S19-R05 / QA19-05)
    WITHOUT consuming single-use initial delivery tokens (e.g. WeCom `response_code`).
    Fail-Closed: if neither `external_message_id` nor `task_id` matches a receipt, updates ZERO rows.
    """
    clean_ext_id = str(external_message_id or "").strip()
    clean_task_id = str(task_id or "").strip()
    if not (channel_id and incident_id and content_hash) or (not clean_ext_id and not clean_task_id):
        return 0
    now = timezone.now()
    eff_version = next_monotonic_card_version()
    updated = 0
    with transaction.atomic():
        qs = IncidentMessageReceipt.objects.select_for_update().filter(
            channel_id=channel_id,
            incident_id=incident_id,
            sync_status__in=_SYNCABLE_STATUSES,
        )
        if clean_ext_id:
            qs = qs.filter(external_message_id=clean_ext_id)
        rows = list(qs)
        if clean_task_id and not clean_ext_id:
            rows = [r for r in rows if isinstance(r.meta, dict) and str(r.meta.get("task_id") or "") == clean_task_id]
        for locked in rows:
            if _is_stale_version(locked, eff_version):
                continue
            locked.card_version = eff_version
            locked.last_content_hash = content_hash[:64]
            locked.last_synced_at = now
            locked.last_sync_error = ""
            locked.sync_status = CardSyncStatus.SYNCED
            locked.save(
                update_fields=[
                    "card_version",
                    "last_content_hash",
                    "last_synced_at",
                    "last_sync_error",
                    "sync_status",
                    "updated_at",
                ]
            )
            updated += 1
    return updated


def serialize_incident_card_receipts(
    incident_id: int,
    *,
    workspace_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return strictly whitelisted, secret-free card sync receipt summaries for UI inspection (S19-07).

    NEVER exposes `IncidentMessageReceipt.meta` (which may hold provider-specific single-use
    tokens such as WeCom `response_code`).
    """
    rows = (
        IncidentMessageReceipt.objects.select_related("channel")
        .filter(workspace_id=workspace_id, incident_id=incident_id)
        .order_by("-updated_at", "-id")[: max(1, min(int(limit), 100))]
    )
    items: list[dict[str, Any]] = []
    for r in rows:
        items.append(
            {
                "id": r.id,
                "channel_id": r.channel_id,
                "channel_name": r.channel.name if r.channel else "",
                "channel_type": r.channel.channel_type if r.channel else "",
                "platform": r.platform,
                "target_kind": r.target_kind,
                "target_id": r.chat_id or r.recipient_external_id,
                "external_message_id": r.external_message_id,
                "sync_status": r.sync_status,
                "card_version": r.card_version,
                "last_synced_at": r.last_synced_at,
                "last_sync_error": r.last_sync_error,
                "updated_at": r.updated_at,
            }
        )
    return items
