"""
Vendor-Agnostic War Room Dynamic Linkage Service (S19-02).

Handles:
  1. User-configurable `warroom_policy` resolution (`Workspace.settings["warroom_policy"]`,
     strictly conservative defaults — zero hardcoded business decisions).
  2. Incremental add-only responder sync (`sync_warroom_members_for_incident`) triggered after
     reassignment or escalation tier advancement (never auto-kicks prior responders).
  3. Post-resolution rename (`warroom_rename_group`, idempotent prefix check) and optional
     delayed archive scheduling (`auto_archive_after_days > 0`), plus automatic cancellation
     on `reopen_incident`.
  4. Beat sweep (`archive_due_warrooms_impl`) with in-lock re-verification (`incident.status == RESOLVED`
     and `warroom.status == ACTIVE`) so reopened incidents are never archived by a race.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.common.reliability import schedule_after_commit
from apps.common.secrets import sanitize_secret_text
from apps.notifications.plugins import channel_plugin_registry
from apps.workspace.org_resolver import resolve_team_effective_users

from .models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    TimelineActorType,
    TimelineEventType,
    WarRoomStatus,
)

logger = logging.getLogger(__name__)
User = get_user_model()

DEFAULT_WARROOM_POLICY: dict[str, Any] = {
    "auto_sync_members_on_reassign": True,
    "auto_sync_members_on_escalate": True,
    "rename_on_resolve": False,
    "resolved_name_prefix": "[已解决] ",
    "auto_archive_after_days": 0,
}


def resolve_warroom_policy(workspace_settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge user-configured workspace `warroom_policy` with conservative defaults."""
    merged = dict(DEFAULT_WARROOM_POLICY)
    raw = workspace_settings.get("warroom_policy") if isinstance(workspace_settings, dict) else None
    if not isinstance(raw, dict):
        return merged

    for key in ("auto_sync_members_on_reassign", "auto_sync_members_on_escalate", "rename_on_resolve"):
        if isinstance(raw.get(key), bool):
            merged[key] = raw[key]

    prefix = raw.get("resolved_name_prefix")
    if isinstance(prefix, str) and prefix.strip():
        merged["resolved_name_prefix"] = prefix[:32]

    days = raw.get("auto_archive_after_days")
    if isinstance(days, int) and not isinstance(days, bool) and 0 <= days <= 90:
        merged["auto_archive_after_days"] = days
    return merged


def enqueue_warroom_member_sync(
    incident_id: int,
    *,
    extra_user_ids: list[int] | None = None,
    reason: str = "reassign",
) -> None:
    """Defer War Room member sync until AFTER the enclosing DB transaction commits."""
    if not incident_id:
        return
    uids = sorted({int(uid) for uid in (extra_user_ids or []) if uid is not None})

    def _dispatch() -> None:
        try:
            from apps.pipeline.tasks import sync_warroom_members_task

            sync_warroom_members_task.delay(int(incident_id), uids, str(reason or "reassign"))
        except Exception:
            logger.warning(
                "Failed to enqueue sync_warroom_members_task for incident #%s",
                incident_id,
                exc_info=True,
            )

    schedule_after_commit(_dispatch)


def enqueue_incident_resolved_warroom_linkage(incident_id: int) -> None:
    """Defer post-resolution War Room rename/schedule-archive until AFTER DB commit."""
    if not incident_id:
        return

    def _dispatch() -> None:
        try:
            from apps.pipeline.tasks import handle_incident_resolved_warroom_task

            handle_incident_resolved_warroom_task.delay(int(incident_id))
        except Exception:
            logger.warning("Failed to enqueue resolved warroom linkage for incident #%s", incident_id, exc_info=True)

    schedule_after_commit(_dispatch)


def enqueue_incident_reopened_warroom_linkage(incident_id: int) -> None:
    """Defer reopen War Room archive-cancellation until AFTER DB commit."""
    if not incident_id:
        return

    def _dispatch() -> None:
        try:
            from apps.pipeline.tasks import handle_incident_reopened_warroom_task

            handle_incident_reopened_warroom_task.delay(int(incident_id))
        except Exception:
            logger.warning("Failed to enqueue reopened warroom linkage for incident #%s", incident_id, exc_info=True)

    schedule_after_commit(_dispatch)


def sync_warroom_members_for_incident(
    incident_id: int,
    *,
    extra_user_ids: list[int] | None = None,
    reason: str = "reassign",
) -> dict[str, Any]:
    """
    Incrementally add newly assigned or escalated responders into an ACTIVE War Room.
    Strictly add-only (never auto-removes existing members) and runs external I/O outside locks.
    """
    wr = (
        IncidentWarRoom.objects.select_related("incident", "incident__workspace", "incident__assignee", "incident__team", "channel")
        .filter(incident_id=incident_id, status=WarRoomStatus.ACTIVE)
        .first()
    )
    if wr is None or wr.incident is None or wr.channel is None:
        return {"incident_id": incident_id, "status": "no_active_warroom", "added": 0}

    incident = wr.incident
    policy = resolve_warroom_policy(getattr(incident.workspace, "settings", None))
    if reason == "reassign" and not policy["auto_sync_members_on_reassign"]:
        return {"incident_id": incident_id, "status": "disabled_by_policy", "added": 0}
    if reason == "escalate" and not policy["auto_sync_members_on_escalate"]:
        return {"incident_id": incident_id, "status": "disabled_by_policy", "added": 0}

    channel = wr.channel
    if not channel.is_active or channel.workspace_id != incident.workspace_id:
        return {"incident_id": incident_id, "status": "channel_inactive", "added": 0}

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None or not plugin.has_capability("warroom_sync_members"):
        return {"incident_id": incident_id, "status": "unsupported", "added": 0}

    if not wr.chat_id or wr.chat_id.startswith("wr_"):
        return {"incident_id": incident_id, "status": "local_warroom_only", "added": 0}

    target_channel_id = wr.channel_id
    target_chat_id = wr.chat_id
    existing_ids = {int(uid) for uid in (wr.member_user_ids or []) if str(uid).isdigit()}
    candidate_users: dict[int, Any] = {}
    if incident.assignee and getattr(incident.assignee, "is_active", True):
        candidate_users[incident.assignee.id] = incident.assignee
    if incident.team:
        for u in resolve_team_effective_users(incident.team):
            if getattr(u, "is_active", True):
                candidate_users[u.id] = u
    if extra_user_ids:
        for u in User.objects.filter(pk__in=list(extra_user_ids), is_active=True):
            candidate_users[u.id] = u

    new_members = [u for uid, u in candidate_users.items() if uid not in existing_ids]
    if not new_members:
        return {"incident_id": incident_id, "status": "noop_already_present", "added": 0}

    cfg = channel.get_decrypted_config()
    extra_secrets = plugin.sensitive_values_from_config(cfg)
    try:
        res = plugin.sync_warroom_members(channel, cfg, chat_id=wr.chat_id, members=new_members)
        safe_reason = sanitize_secret_text(getattr(res, "reason", ""), max_len=400, extra_secrets=extra_secrets)
    except Exception as exc:
        safe_reason = sanitize_secret_text(exc, max_len=400, extra_secrets=extra_secrets)
        logger.warning("sync_warroom_members failed for wr #%s: %s", wr.id, safe_reason)
        return {"incident_id": incident_id, "status": "failed", "added": 0, "reason": safe_reason}

    if not getattr(res, "ok", False) or getattr(res, "status", "") != "synced":
        return {
            "incident_id": incident_id,
            "status": str(getattr(res, "status", "failed") or "failed"),
            "added": 0,
            "reason": safe_reason,
        }

    # QA19-02: Only persist users explicitly confirmed by the plugin (NEVER slice candidates by count!)
    candidate_by_id = {u.id: u for u in new_members}
    raw_confirmed = getattr(res, "confirmed_user_ids", None)
    if isinstance(raw_confirmed, list) and (
        len(raw_confirmed) > 0 or int(getattr(res, "skipped_count", 0) or 0) > 0
    ):
        added_ids = [int(uid) for uid in raw_confirmed if str(uid).isdigit() and int(uid) in candidate_by_id]
        # Deduplicate preserving order
        added_ids = list(dict.fromkeys(added_ids))
    elif (
        int(getattr(res, "skipped_count", 0) or 0) == 0
        and int(getattr(res, "added_count", 0) or 0) == len(new_members)
    ):
        # Backward compatibility for minimal plugins returning full-batch success without explicit IDs
        added_ids = [u.id for u in new_members]
    else:
        added_ids = []

    if not added_ids:
        return {
            "incident_id": incident_id,
            "status": "skipped",
            "added": 0,
            "skipped": len(new_members),
            "reason": safe_reason or "未能确认任何成员成功加入远端群聊，保留待重试状态",
        }

    added_names = ", ".join(
        getattr(candidate_by_id[uid], "name", "") or candidate_by_id[uid].username for uid in added_ids
    )
    skipped_ids = [u.id for u in new_members if u.id not in set(added_ids)]
    with transaction.atomic():
        locked_wr = IncidentWarRoom.objects.select_for_update().filter(pk=wr.pk, status=WarRoomStatus.ACTIVE).first()
        if locked_wr is None:
            return {"incident_id": incident_id, "status": "archived_concurrently", "added": 0}
        # QA19-02: Never write late confirmations from an old (channel_id, chat_id) onto a switched target
        if locked_wr.channel_id != target_channel_id or locked_wr.chat_id != target_chat_id:
            return {"incident_id": incident_id, "status": "target_changed_concurrently", "added": 0}
        merged_ids = sorted({int(uid) for uid in (locked_wr.member_user_ids or []) if str(uid).isdigit()} | set(added_ids))
        meta = dict(locked_wr.meta or {})
        meta["last_member_sync_at"] = timezone.now().isoformat()
        meta["last_member_sync_reason"] = reason
        if skipped_ids:
            meta["unconfirmed_member_user_ids"] = skipped_ids
        else:
            meta.pop("unconfirmed_member_user_ids", None)
        locked_wr.member_user_ids = merged_ids
        locked_wr.meta = meta
        locked_wr.save(update_fields=["member_user_ids", "meta"])

    reason_label = "超时升级" if reason == "escalate" else "转派分派"
    partial_hint = f"（另有 {len(skipped_ids)} 人待绑定或未确认，后续将自动补拉）" if skipped_ids else ""
    IncidentTimeline.objects.create(
        incident=incident,
        actor_type=TimelineActorType.SYSTEM,
        actor_name="system",
        event_type=TimelineEventType.COMMENTED,
        content=f"作战室已随{reason_label}自动补拉新成员入群：{added_names}{partial_hint}",
        meta={
            "warroom_id": wr.id,
            "added_user_ids": added_ids,
            "skipped_user_ids": skipped_ids,
            "sync_reason": reason,
        },
    )
    return {
        "incident_id": incident_id,
        "status": "synced",
        "added": len(added_ids),
        "skipped": len(skipped_ids),
    }


def _is_owned_exclusive_warroom_group(
    warroom: IncidentWarRoom,
    channel,
    plugin,
    cfg: dict[str, Any],
) -> tuple[bool, str]:
    """
    Shared P0 safety invariant (S19-R01):
    Remote destructive/mutating group actions (`rename_warroom_group`, `archive_warroom_group`)
    are ONLY allowed on platform-created dedicated War Room groups that are NOT shared with
    another active incident and NOT the channel's default bound group.
    """
    if warroom is None or channel is None or plugin is None:
        return False, "缺少作战室或渠道上下文"
    chat_id = str(warroom.chat_id or "").strip()
    if not chat_id or chat_id.startswith("wr_"):
        return False, "站内虚拟作战室无远端群"
    meta = warroom.meta if isinstance(warroom.meta, dict) else {}
    if meta.get("remote_group_created") is not True:
        return False, "非平台自建专属群（复用绑定群），已禁止远端改名或解散"
    bound_chat = str(plugin.resolve_bound_chat_id(cfg) or "").strip()
    if bound_chat and bound_chat == chat_id:
        return False, "目标会话为渠道默认绑定群，已禁止远端改名或解散"
    shared_exists = (
        IncidentWarRoom.objects.filter(
            channel_id=channel.id,
            chat_id=chat_id,
            status=WarRoomStatus.ACTIVE,
        )
        .exclude(pk=warroom.pk)
        .exists()
    )
    if shared_exists:
        return False, "目标群仍被其他活跃故障作战室共享，已禁止远端改名或解散"
    return True, ""


def handle_incident_resolved_warroom_linkage(incident_id: int) -> dict[str, Any]:
    """Apply user-configured post-resolution War Room actions (optional rename + optional delayed archive)."""
    wr = (
        IncidentWarRoom.objects.select_related("incident", "incident__workspace", "channel")
        .filter(incident_id=incident_id, status=WarRoomStatus.ACTIVE)
        .first()
    )
    if wr is None or wr.incident is None or wr.incident.status != IncidentStatus.RESOLVED:
        return {"incident_id": incident_id, "status": "noop"}

    policy = resolve_warroom_policy(getattr(wr.incident.workspace, "settings", None))
    renamed = False
    scheduled_at_iso = ""

    if policy["rename_on_resolve"] and wr.channel and wr.channel.is_active and wr.chat_id and not wr.chat_id.startswith("wr_"):
        plugin = channel_plugin_registry.get_or_none(wr.channel.channel_type)
        prefix = str(policy["resolved_name_prefix"] or "[已解决] ")
        if plugin is not None and plugin.has_capability("warroom_rename_group"):
            cfg = wr.channel.get_decrypted_config()
            owned_ok, guard_reason = _is_owned_exclusive_warroom_group(wr, wr.channel, plugin, cfg)
            if not owned_ok:
                logger.info("Skip rename_warroom_group for wr #%s: %s", wr.id, guard_reason)
            else:
                current_name = str(wr.chat_name or "")
                if not current_name.startswith(prefix):
                    new_name = f"{prefix}{current_name}"[:160]
                    extra_secrets = plugin.sensitive_values_from_config(cfg)
                    try:
                        res = plugin.rename_warroom_group(wr.channel, cfg, chat_id=wr.chat_id, new_name=new_name)
                        if res.ok and res.status == "applied":
                            with transaction.atomic():
                                locked = IncidentWarRoom.objects.select_for_update().filter(pk=wr.pk, status=WarRoomStatus.ACTIVE).first()
                                if locked is not None and locked.incident.status == IncidentStatus.RESOLVED:
                                    meta = dict(locked.meta or {})
                                    meta.setdefault("original_chat_name", locked.chat_name)
                                    meta["resolved_renamed"] = True
                                    locked.chat_name = new_name
                                    locked.meta = meta
                                    locked.save(update_fields=["chat_name", "meta"])
                                    renamed = True
                    except Exception as exc:
                        logger.warning(
                            "rename_warroom_group failed for wr #%s: %s",
                            wr.id,
                            sanitize_secret_text(exc, max_len=300, extra_secrets=extra_secrets),
                        )

    archive_days = int(policy["auto_archive_after_days"] or 0)
    if archive_days > 0:
        due_at = timezone.now() + timedelta(days=archive_days)
        scheduled_at_iso = due_at.isoformat()
        with transaction.atomic():
            locked = (
                IncidentWarRoom.objects.select_for_update()
                .select_related("incident")
                .filter(pk=wr.pk, status=WarRoomStatus.ACTIVE)
                .first()
            )
            if locked is not None and locked.incident.status == IncidentStatus.RESOLVED:
                meta = dict(locked.meta or {})
                meta["scheduled_archive_at"] = scheduled_at_iso
                locked.scheduled_archive_at = due_at
                locked.meta = meta
                locked.save(update_fields=["scheduled_archive_at", "meta"])

    return {"incident_id": incident_id, "renamed": renamed, "scheduled_archive_at": scheduled_at_iso}


def handle_incident_reopened_warroom_linkage(incident_id: int) -> dict[str, Any]:
    """Cancel any pending delayed archive (and restore original name if renamed) when an Incident reopens."""
    with transaction.atomic():
        locked = (
            IncidentWarRoom.objects.select_for_update()
            .filter(incident_id=incident_id, status=WarRoomStatus.ACTIVE)
            .first()
        )
        if locked is None:
            return {"incident_id": incident_id, "cancelled_archive": False, "restored_name": False}

        meta = dict(locked.meta or {})
        popped_meta = meta.pop("scheduled_archive_at", None)
        cancelled = bool(locked.scheduled_archive_at is not None or popped_meta)
        original_name = str(meta.get("original_chat_name") or "").strip()
        was_renamed = bool(meta.get("resolved_renamed"))
        channel_id = locked.channel_id
        current_chat_name = locked.chat_name
        current_chat_id = locked.chat_id
        wr_pk = locked.pk
        if cancelled:
            locked.scheduled_archive_at = None
            locked.meta = meta
            locked.save(update_fields=["scheduled_archive_at", "meta"])

    restored = False
    if was_renamed and original_name and current_chat_name != original_name and channel_id:
        from apps.notifications.models import NotificationChannel

        channel = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
        plugin = channel_plugin_registry.get_or_none(channel.channel_type) if channel else None
        if channel and plugin is not None and plugin.has_capability("warroom_rename_group") and current_chat_id and not current_chat_id.startswith("wr_"):
            cfg = channel.get_decrypted_config()
            owned_ok, guard_reason = _is_owned_exclusive_warroom_group(locked, channel, plugin, cfg)
            if not owned_ok:
                logger.info("Skip restore warroom name for wr #%s: %s", wr_pk, guard_reason)
            else:
                extra_secrets = plugin.sensitive_values_from_config(cfg)
                try:
                    res = plugin.rename_warroom_group(channel, cfg, chat_id=current_chat_id, new_name=original_name)
                    if res.ok and res.status == "applied":
                        with transaction.atomic():
                            re_locked = IncidentWarRoom.objects.select_for_update().filter(pk=wr_pk, status=WarRoomStatus.ACTIVE).first()
                            if re_locked is not None:
                                m2 = dict(re_locked.meta or {})
                                m2["resolved_renamed"] = False
                                re_locked.chat_name = original_name
                                re_locked.meta = m2
                                re_locked.save(update_fields=["chat_name", "meta"])
                                restored = True
                except Exception as exc:
                    logger.warning(
                        "restore warroom name failed for wr #%s: %s",
                        wr_pk,
                        sanitize_secret_text(exc, max_len=300, extra_secrets=extra_secrets),
                    )

    return {"incident_id": incident_id, "cancelled_archive": cancelled, "restored_name": restored}


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    dt = parse_datetime(raw)
    if dt is not None and timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def archive_due_warrooms_impl(*, limit: int = 100, now=None) -> dict[str, int]:
    """Beat sweep: indexed query for due resolved War Rooms + atomic in-lock transition before lock-free remote I/O."""
    from application.url_utils import build_web_url
    from apps.notifications.card_sync import enqueue_incident_card_sync
    from apps.notifications.models import NotificationChannel
    from .warroom import _dispatch_warroom_im_announcement, _unpack_announcement_result

    now = now or timezone.now()
    # Indexed query filters strictly to due resolved rooms — zero starvation behind non-scheduled active rooms.
    due_ids = list(
        IncidentWarRoom.objects.filter(
            status=WarRoomStatus.ACTIVE,
            incident__status=IncidentStatus.RESOLVED,
            scheduled_archive_at__isnull=False,
            scheduled_archive_at__lte=now,
        )
        .order_by("scheduled_archive_at", "id")
        .values_list("id", flat=True)[:limit]
    )
    archived = 0
    skipped = 0
    for wr_id in due_ids:
        # Single atomic row-lock: re-verify incident is still RESOLVED & due, then claim & transition to ARCHIVED.
        # Eliminates the race window where a concurrent reopen could happen between lock release and local archive.
        with transaction.atomic():
            locked_wr = (
                IncidentWarRoom.objects.select_for_update()
                .select_related("incident")
                .filter(pk=wr_id, status=WarRoomStatus.ACTIVE)
                .first()
            )
            if (
                locked_wr is None
                or locked_wr.incident is None
                or locked_wr.incident.status != IncidentStatus.RESOLVED
                or locked_wr.scheduled_archive_at is None
                or locked_wr.scheduled_archive_at > now
            ):
                skipped += 1
                continue

            meta = dict(locked_wr.meta or {})
            meta.pop("scheduled_archive_at", None)
            locked_wr.status = WarRoomStatus.ARCHIVED
            locked_wr.archived_at = now
            locked_wr.scheduled_archive_at = None
            locked_wr.meta = meta
            locked_wr.save(update_fields=["status", "archived_at", "scheduled_archive_at", "meta"])

            target_inc = locked_wr.incident
            target_ch_id = locked_wr.channel_id
            target_chat_id = locked_wr.chat_id
            target_chat_name = locked_wr.chat_name
            archived_wr = locked_wr

        # Lock-free external I/O (S19-R01): ALWAYS push archive/postmortem announcement FIRST
        # while the group is still open, THEN archive/disband ONLY if it is a platform-owned exclusive group.
        target_ch = NotificationChannel.objects.filter(pk=target_ch_id, is_active=True).first() if target_ch_id else None
        pm_url = build_web_url(f"/bubusentry/postmortems?incident_id={target_inc.id}")
        arch_ok, arch_err, arch_status = _unpack_announcement_result(
            _dispatch_warroom_im_announcement(
                target_ch,
                target_inc,
                archived_wr,
                kind="archived",
                actor_name="system",
                postmortem_url=pm_url,
            )
        )

        remote_archive_note = ""
        if target_ch and target_chat_id and not target_chat_id.startswith("wr_"):
            plugin = channel_plugin_registry.get_or_none(target_ch.channel_type)
            if plugin is not None and plugin.has_capability("warroom_archive_group"):
                cfg = target_ch.get_decrypted_config()
                owned_ok, guard_reason = _is_owned_exclusive_warroom_group(archived_wr, target_ch, plugin, cfg)
                if not owned_ok:
                    remote_archive_note = f"已跳过远端归档/解散：{guard_reason}"
                    logger.info("Skip archive_warroom_group for wr #%s: %s", wr_id, guard_reason)
                else:
                    extra_secrets = plugin.sensitive_values_from_config(cfg)
                    try:
                        res = plugin.archive_warroom_group(target_ch, cfg, chat_id=target_chat_id)
                        remote_archive_note = sanitize_secret_text(res.reason, max_len=300, extra_secrets=extra_secrets)
                    except Exception as exc:
                        remote_archive_note = sanitize_secret_text(exc, max_len=300, extra_secrets=extra_secrets)
                        logger.warning("Remote archive_warroom_group failed for wr #%s: %s", wr_id, remote_archive_note)
        with transaction.atomic():
            final_wr = IncidentWarRoom.objects.select_for_update().filter(pk=wr_id).first()
            if final_wr is not None:
                m3 = dict(final_wr.meta or {})
                m3["archive_push_ok"] = arch_ok
                m3["archive_push_status"] = arch_status
                m3["archive_push_error"] = arch_err
                if remote_archive_note:
                    m3["remote_archive_note"] = remote_archive_note
                final_wr.meta = m3
                final_wr.save(update_fields=["meta"])

        IncidentTimeline.objects.create(
            incident=target_inc,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.WARROOM_ARCHIVED,
            content=f"作战室「{target_chat_name}」已按计划自动归档。请及时开展故障复盘：{pm_url}",
            meta={
                "warroom_id": wr_id,
                "postmortem_url": pm_url,
                "auto_archived": True,
                "archive_push_ok": arch_ok,
                "archive_push_status": arch_status,
                "archive_push_error": arch_err,
            },
        )
        enqueue_incident_card_sync(target_inc.id, target_inc.workspace_id)
        archived += 1

    return {"archived": archived, "skipped": skipped}
