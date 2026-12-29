"""
Vendor-agnostic War Room / ChatOps automation (AGENTS.md Rule 11).

Business logic in this module depends ONLY on the unified Channel Plugin Registry contract
(`warroom`, `warroom_create_group`, `DeliveryTarget`, `platform_key`, `identity_provider`),
never on concrete IM vendor names, channel_type if/else chains, or direct vendor HTTP APIs.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from django.utils import timezone

from application.url_utils import build_web_url
from apps.common.secrets import sanitize_secret_text
from apps.notifications.models import (
    NotificationChannel,
    NotificationLogStatus,
    resolve_external_identity,
)
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import DeliveryTarget
from apps.workspace.models import WorkspaceRole
from apps.workspace.org_resolver import resolve_team_effective_users
from apps.workspace.permissions import has_workspace_role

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

_INCIDENT_NO_RE = re.compile(r"\b(INC-[A-Za-z0-9_-]+)\b", re.IGNORECASE)


def _channel_extra_secrets(channel: NotificationChannel | None) -> list[str]:
    if channel is None:
        return []
    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None:
        return []
    try:
        return plugin.sensitive_values_from_config(channel.get_decrypted_config())
    except Exception:
        return []


def _sanitize_warroom_error(
    exc_or_text: Any,
    max_len: int = 300,
    *,
    extra_secrets: list[str] | None = None,
) -> str:
    """Scrub URL query/path secrets, structured dict/JSON tokens, and Bearer credentials via common layer (WR-05)."""
    return sanitize_secret_text(exc_or_text, max_len=max_len, extra_secrets=extra_secrets)


def _is_channel_active(channel: NotificationChannel | None) -> bool:
    return bool(channel is not None and getattr(channel, "is_active", False))


def _infer_platform(channel: NotificationChannel | None) -> str:
    """Resolve canonical platform identifier solely from the registered plugin manifest."""
    if not channel:
        return "internal"
    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is not None:
        return plugin.platform_key()
    return str(channel.channel_type or "internal")


def _require_warroom_channel(channel: NotificationChannel | None) -> None:
    """Validate that an attached NotificationChannel is active and declares `warroom` capability."""
    if channel is None:
        return
    if not _is_channel_active(channel):
        raise ValueError("所选 IM 通知渠道已停用，无法用于拉起作战室。")
    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None:
        raise ValueError(f"通知渠道类型「{channel.channel_type}」未注册插件，无法用于拉起作战室。")
    if not plugin.has_capability("warroom"):
        raise ValueError(
            f"通知渠道「{channel.name}」（{plugin.manifest.name}）未声明作战室能力 (warroom)，请改选支持作战室的 IM 渠道。"
        )


def _collect_warroom_members(incident: Incident) -> list[Any]:
    users_by_id: dict[int, Any] = {}
    if incident.assignee:
        users_by_id[incident.assignee.id] = incident.assignee
    if incident.team:
        for u in resolve_team_effective_users(incident.team):
            users_by_id[u.id] = u
    return list(users_by_id.values())


def _try_create_remote_im_group(
    channel: NotificationChannel,
    chat_name: str,
    members: list[Any],
) -> tuple[str, str, str, bool]:
    """
    Delegate War Room group creation or bound-chat resolution strictly to the channel plugin (AGENTS.md Rule 11).
    Returns `(chat_id, join_url, note, remote_group_created)`. Never raises unhandled exceptions.
    """
    if not _is_channel_active(channel):
        return "", "", "所选 IM 通知渠道已停用，未发起远端建群", False

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None:
        return "", "", f"通知渠道类型「{channel.channel_type}」未注册插件", False
    if not plugin.has_capability("warroom"):
        return "", "", f"通知渠道「{channel.name}」未声明作战室能力 (warroom)", False

    cfg = channel.get_decrypted_config()
    extra_secrets = plugin.sensitive_values_from_config(cfg)
    try:
        res = plugin.create_warroom_group(
            channel=channel,
            config=cfg,
            chat_name=chat_name,
            members=members,
        )
        return (
            str(res.chat_id or ""),
            str(res.join_url or ""),
            _sanitize_warroom_error(res.note, max_len=300, extra_secrets=extra_secrets),
            bool(res.remote_created),
        )
    except Exception as exc:
        safe_exc = _sanitize_warroom_error(exc, max_len=300, extra_secrets=extra_secrets)
        logger.info("Plugin warroom group creation fell back to local binding (ch=%s): %s", channel.id, safe_exc)
        return "", "", f"远端建群异常（已降级为本地/绑定作战室）：{safe_exc}", False


def _dispatch_warroom_im_announcement(
    channel: NotificationChannel | None,
    incident: Incident,
    warroom: IncidentWarRoom,
    *,
    kind: str = "created",
    actor_name: str = "system",
    request=None,
    postmortem_url: str = "",
) -> tuple[bool | None, str, str]:
    """
    Push a War Room launch or archive announcement through the unified `dispatch_channel_notification`
    service using platform-agnostic `DeliveryTarget(kind="chat", chat_id=...)`.
    Returns `(im_push_ok, im_push_error, delivery_status)`.
    """
    if channel is None:
        return None, "", ""
    if not _is_channel_active(channel):
        return False, "所选 IM 通知渠道已停用，未发送群通知", NotificationLogStatus.SKIPPED

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None or not plugin.has_capability("warroom"):
        return False, "所选通知渠道未声明作战室能力 (warroom)，未发送群通知", NotificationLogStatus.SKIPPED

    target_chat_id = (
        warroom.chat_id if (warroom.chat_id and not warroom.chat_id.startswith("wr_")) else ""
    )
    requires_explicit_chat = plugin.has_capability("warroom_create_group") or plugin.has_capability(
        "chatops_inbound"
    )
    if requires_explicit_chat and not target_chat_id:
        create_note = str((warroom.meta or {}).get("create_note") or "").strip()
        reason = (
            f"作战室未绑定真实 IM 群聊（{create_note}），已停止外发以避免误发至默认会话。"
            if create_note
            else "作战室未绑定真实 IM 群聊，已停止外发以避免误发至默认会话。"
        )
        return False, reason[:300], NotificationLogStatus.SKIPPED

    from apps.notifications.dispatcher import (
        build_incident_notification_context,
        dispatch_channel_notification,
    )

    extra_secrets = _channel_extra_secrets(channel)
    detail_url = build_web_url(f"/bubusentry/incidents?incident_id={incident.id}", request=request)
    if kind == "archived":
        pm_link = postmortem_url or build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}", request=request)
        md_text = (
            f"### 📦 故障作战室已归档\n"
            f"- **作战室**：{warroom.chat_name}\n"
            f"- **故障单号**：`{incident.incident_no}` ({incident.severity})\n"
            f"- **操作人**：{actor_name}\n"
            f"- **下一步**：请及时开展无指责复盘 → [打开故障复盘]({pm_link})"
        )
        ev_type = "warroom.archived"
    else:
        assignee_name = (
            (getattr(incident.assignee, "name", "") or incident.assignee.username)
            if getattr(incident, "assignee", None)
            else "待认领"
        )
        md_text = (
            f"### 🔥 故障专属作战室已启动\n"
            f"- **作战室**：{warroom.chat_name}\n"
            f"- **故障单号**：`{incident.incident_no}` · **{incident.severity}**\n"
            f"- **故障标题**：{incident.title}\n"
            f"- **当前负责人**：{assignee_name} · **关联告警**：{incident.alert_count} 条\n"
            f"- **拉起人**：{actor_name}\n\n"
            f"**群内快捷指令（@机器人 发送即可同步回故障时间线）：**\n"
            f"- `/ack [单号]` 或 `认领`：认领接手故障\n"
            f"- `/note [单号] <进展>` 或 `备注 <进展>`：记录排查结论到时间线\n"
            f"- `/resolve [单号] <恢复说明>` 或 `解决 <说明>`：标记故障解决（加 `--keep-alerts` 可保留关联告警）\n"
            f"- `/status [单号]`：查看当前故障状态\n\n"
            f"[👉 进入 BubuSentry 故障作战台]({detail_url})"
        )
        ev_type = "warroom.created"

    try:
        ctx = build_incident_notification_context(
            incident,
            event_type=ev_type,
            actor_name=actor_name,
            action_comment=warroom.chat_name,
            request=request,
        )
        target = DeliveryTarget(
            kind="chat" if target_chat_id else "default",
            chat_id=target_chat_id,
            extra={"prefer_markdown": True, "warroom_id": warroom.id},
        )
        log = dispatch_channel_notification(
            channel=channel,
            context=ctx,
            recipients=[],
            incident=incident,
            schedule_retry=False,
            target=target,
            template_override=md_text,
        )
        if log.status in (NotificationLogStatus.SUCCESS, NotificationLogStatus.ACCEPTED):
            return True, "", log.status
        if log.status == NotificationLogStatus.UNKNOWN:
            return (
                False,
                _sanitize_warroom_error(
                    log.response_body or "IM 推送结果未知（待人工核对）", extra_secrets=extra_secrets
                ),
                NotificationLogStatus.UNKNOWN,
            )
        return (
            False,
            _sanitize_warroom_error(log.response_body or "IM 通知推送失败", extra_secrets=extra_secrets),
            log.status,
        )
    except Exception as exc:
        safe_exc = _sanitize_warroom_error(exc, extra_secrets=extra_secrets)
        logger.warning("WarRoom IM announcement dispatch failed (ch=%s): %s", channel.id, safe_exc)
        return False, f"IM 群通知发送异常：{safe_exc}"[:300], NotificationLogStatus.FAILED


def _unpack_announcement_result(res: Any) -> tuple[bool | None, str, str]:
    """
    Accept both 3-tuple `(ok, err, delivery_status)` and legacy 2-tuple `(ok, err)` (e.g. test mocks).
    Preserves `None` for pure internal War Rooms with no IM channel attached (WR-07).
    """
    if isinstance(res, tuple):
        if len(res) >= 3:
            raw_ok = res[0]
            return (None if raw_ok is None else bool(raw_ok)), str(res[1] or ""), str(res[2] or "")
        if len(res) == 2:
            raw_ok = res[0]
            err = str(res[1] or "")
            if raw_ok is None:
                return None, err, ""
            ok = bool(raw_ok)
            return ok, err, (NotificationLogStatus.SUCCESS if ok else NotificationLogStatus.FAILED)
    return False, "unexpected announcement result", NotificationLogStatus.FAILED


def _unpack_remote_group_result(res: Any) -> tuple[str, str, str, bool]:
    """Accept 4-tuple `(chat_id, join_url, note, remote_created)` or dict payload from mocks."""
    if isinstance(res, dict):
        return (
            str(res.get("chat_id") or ""),
            str(res.get("chat_url") or res.get("join_url") or ""),
            str(res.get("note") or res.get("error") or ""),
            bool(res.get("remote_created", False)),
        )
    chat_id, remote_url, note, remote_created = res
    return str(chat_id or ""), str(remote_url or ""), str(note or ""), bool(remote_created)


def notify_warroom_im(warroom: IncidentWarRoom, *, actor=None, request=None) -> tuple[bool, str]:
    """Re-push the War Room launch announcement card into its bound IM channel."""
    if not warroom.channel:
        return False, "当前作战室未绑定 IM 通知渠道，请先关联一个 IM 渠道。"
    try:
        _require_warroom_channel(warroom.channel)
    except ValueError as exc:
        return False, str(exc)

    actor_name = (getattr(actor, "name", "") or actor.username) if actor else "system"
    ok, err, delivery_status = _unpack_announcement_result(
        _dispatch_warroom_im_announcement(
            warroom.channel,
            warroom.incident,
            warroom,
            kind="created",
            actor_name=actor_name,
            request=request,
        )
    )
    meta = dict(warroom.meta or {})
    meta["im_push_ok"] = bool(ok)
    meta["im_push_status"] = delivery_status
    meta["im_push_error"] = err
    if ok:
        meta["welcome_sent_at"] = timezone.now().isoformat()
    warroom.meta = meta
    warroom.save(update_fields=["meta"])
    return bool(ok), err


def _resolve_warroom_chat_target(
    channel: NotificationChannel | None,
    *,
    room_name: str,
    members: list[Any],
    custom_chat_id: str = "",
    custom_join_url: str = "",
    fallback_to_bound_chat: bool = False,
) -> tuple[str, str, str, bool]:
    """
    Resolve the persisted War Room `(chat_id, join_url, note, remote_created)` consistently across
    initial creation AND channel switching (S17.1-01):
      1. Explicit `custom_chat_id` is always persisted verbatim.
      2. Otherwise, ask the registered plugin (`_try_create_remote_im_group`):
         - Auto-group plugins return real created `chat_id` on success, or `""` on failure.
         - Bound-group plugins (without `warroom_create_group`) return their configured bound `chat_id`.
      3. When an auto-group plugin fails, NEVER silently redirect to a default group unless the caller
         explicitly set `fallback_to_bound_chat=True` — and even then, persist the real bound `chat_id`
         so announcements, archives, retries, and ChatOps commands always match the exact same session.
    """
    chat_id = (custom_chat_id or "").strip()
    join_url = (custom_join_url or "").strip()
    if chat_id:
        return chat_id, join_url, "已绑定指定 IM 作战群", False
    if channel is None:
        return "", join_url, "已创建站内作战室", False

    chat_id, remote_url, note, remote_created = _unpack_remote_group_result(
        _try_create_remote_im_group(channel, room_name, members)
    )
    if remote_url and not join_url:
        join_url = remote_url

    if not chat_id and fallback_to_bound_chat:
        plugin = channel_plugin_registry.get_or_none(channel.channel_type)
        if plugin is not None:
            bound_chat = str(plugin.resolve_bound_chat_id(channel.get_decrypted_config()) or "").strip()
            if bound_chat:
                chat_id = bound_chat
                note = f"远端建群未成功，已按显式授权绑定渠道已有群聊（{bound_chat}）"

    return chat_id, join_url, note, remote_created


def create_incident_warroom(
    incident: Incident,
    *,
    channel: NotificationChannel | None = None,
    actor=None,
    custom_chat_id: str = "",
    custom_join_url: str = "",
    chat_name: str = "",
    request=None,
    force_reannounce: bool = False,
    fallback_to_bound_chat: bool = False,
    retry_create_group: bool = False,
) -> tuple[IncidentWarRoom, bool]:
    """Create or return an active IncidentWarRoom; serializes concurrent multi-entry calls via lock (S14-03 / WR-09)."""
    from apps.pipeline.locks import fingerprint_lock

    _require_warroom_channel(channel)

    with fingerprint_lock(incident.workspace_id, f"warroom:{incident.id}", ttl_seconds=35):
        return _create_incident_warroom_locked(
            incident,
            channel=channel,
            actor=actor,
            custom_chat_id=custom_chat_id,
            custom_join_url=custom_join_url,
            chat_name=chat_name,
            request=request,
            force_reannounce=force_reannounce,
            fallback_to_bound_chat=fallback_to_bound_chat,
            retry_create_group=retry_create_group,
        )


def _create_incident_warroom_locked(
    incident: Incident,
    *,
    channel: NotificationChannel | None = None,
    actor=None,
    custom_chat_id: str = "",
    custom_join_url: str = "",
    chat_name: str = "",
    request=None,
    force_reannounce: bool = False,
    fallback_to_bound_chat: bool = False,
    retry_create_group: bool = False,
) -> tuple[IncidentWarRoom, bool]:
    actor_name = (getattr(actor, "name", "") or actor.username) if actor else "system"
    existing = IncidentWarRoom.objects.select_related("channel").filter(incident=incident).first()
    if existing:
        changed_fields: list[str] = []
        channel_changed = False
        chat_rebound = False
        prev_channel_name = existing.channel.name if existing.channel else "站内默认"
        meta = dict(existing.meta or {})

        if existing.status == WarRoomStatus.ARCHIVED:
            existing.status = WarRoomStatus.ACTIVE
            existing.archived_at = None
            changed_fields.extend(["status", "archived_at"])

        clean_custom_chat = (custom_chat_id or "").strip()
        if channel is not None and existing.channel_id != channel.id:
            # WR-03 & S17.1-01: Reset stale chat_id & join_url from previous channel and resolve cleanly
            existing.channel = channel
            existing.platform = _infer_platform(channel)
            members = _collect_warroom_members(incident)
            room_title = existing.chat_name or f"[{incident.severity}] {incident.incident_no} {incident.title[:32]}"
            new_chat_id, new_join_url, switch_note, remote_created = _resolve_warroom_chat_target(
                channel,
                room_name=room_title,
                members=members,
                custom_chat_id=clean_custom_chat,
                custom_join_url=custom_join_url,
                fallback_to_bound_chat=fallback_to_bound_chat,
            )
            if not new_chat_id:
                new_chat_id = f"wr_{incident.incident_no}_{uuid.uuid4().hex[:6]}"
            existing.chat_id = new_chat_id
            existing.join_url = new_join_url[:512]
            meta["create_note"] = switch_note
            meta["remote_group_created"] = remote_created
            meta.pop("welcome_sent_at", None)
            meta["im_push_status"] = ""
            meta["im_push_ok"] = None
            meta["im_push_error"] = ""
            existing.meta = meta
            changed_fields.extend(["channel", "platform", "chat_id", "join_url", "meta"])
            channel_changed = True
        elif clean_custom_chat and clean_custom_chat != existing.chat_id:
            # Allow explicit rebinding of an existing real group ID & ALWAYS clear/replace stale join_url (WR-03)
            existing.chat_id = clean_custom_chat
            existing.join_url = (custom_join_url or "").strip()[:512]
            meta["create_note"] = "已绑定指定 IM 作战群"
            meta["remote_group_created"] = False
            meta.pop("welcome_sent_at", None)
            meta["im_push_status"] = ""
            meta["im_push_ok"] = None
            meta["im_push_error"] = ""
            existing.meta = meta
            changed_fields.extend(["chat_id", "join_url", "meta"])
            chat_rebound = True
        elif (
            existing.channel is not None
            and (existing.chat_id or "").startswith("wr_")
            and (fallback_to_bound_chat or retry_create_group)
        ):
            # Explicit recovery from a previous auto-group failure on the same channel (P2 WR-03):
            #   - `fallback_to_bound_chat=True` binds the channel's configured group immediately without re-creating.
            #   - `retry_create_group=True` explicitly retries remote group creation.
            active_ch = channel or existing.channel
            new_chat_id = ""
            new_join_url = ""
            rec_note = ""
            remote_created = False
            if retry_create_group:
                members = _collect_warroom_members(incident)
                room_title = existing.chat_name or f"[{incident.severity}] {incident.incident_no} {incident.title[:32]}"
                new_chat_id, new_join_url, rec_note, remote_created = _resolve_warroom_chat_target(
                    active_ch,
                    room_name=room_title,
                    members=members,
                    custom_chat_id="",
                    custom_join_url=custom_join_url,
                    fallback_to_bound_chat=fallback_to_bound_chat,
                )
            elif fallback_to_bound_chat:
                plugin = channel_plugin_registry.get_or_none(active_ch.channel_type)
                if plugin is not None:
                    bound_chat = str(plugin.resolve_bound_chat_id(active_ch.get_decrypted_config()) or "").strip()
                    if bound_chat:
                        new_chat_id = bound_chat
                        new_join_url = (custom_join_url or "").strip()
                        rec_note = f"已按显式授权绑定渠道已有群聊（{bound_chat}）"
            if new_chat_id and new_chat_id != existing.chat_id:
                existing.chat_id = new_chat_id
                existing.join_url = new_join_url[:512]
                meta["create_note"] = rec_note
                meta["remote_group_created"] = remote_created
                meta.pop("welcome_sent_at", None)
                meta["im_push_status"] = ""
                meta["im_push_ok"] = None
                meta["im_push_error"] = ""
                existing.meta = meta
                changed_fields.extend(["chat_id", "join_url", "meta"])
                chat_rebound = True

        if changed_fields:
            existing.save(update_fields=list(dict.fromkeys(changed_fields)))

        push_status = str(meta.get("im_push_status") or "")
        already_announced_or_ambiguous = bool(
            (meta.get("im_push_ok") is True and meta.get("welcome_sent_at"))
            or push_status in (NotificationLogStatus.SUCCESS, NotificationLogStatus.ACCEPTED, NotificationLogStatus.UNKNOWN)
        )
        # Recovery/retry & same-channel multi-entry MUST NOT re-send opening welcome card or blind-retry UNKNOWN (WR-07)
        if _is_channel_active(existing.channel) and (
            force_reannounce or channel_changed or chat_rebound or not already_announced_or_ambiguous
        ):
            ok, err, delivery_status = _unpack_announcement_result(
                _dispatch_warroom_im_announcement(
                    existing.channel,
                    incident,
                    existing,
                    kind="created",
                    actor_name=actor_name,
                    request=request,
                )
            )
            meta["im_push_ok"] = bool(ok)
            meta["im_push_status"] = delivery_status
            meta["im_push_error"] = err
            if ok:
                meta["welcome_sent_at"] = timezone.now().isoformat()
            existing.meta = meta
            existing.save(update_fields=["meta"])

        if channel_changed:
            IncidentTimeline.objects.create(
                incident=incident,
                actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
                actor=actor if actor and getattr(actor, "is_authenticated", False) else None,
                actor_name=actor_name,
                event_type=TimelineEventType.COMMENTED,
                content=(
                    f"作战室 IM 渠道已从「{prev_channel_name}」切换为"
                    f"「{existing.channel.name if existing.channel else '站内默认'}」（会话：{existing.chat_id}）"
                ),
                meta={
                    "warroom_id": existing.id,
                    "channel_id": existing.channel_id,
                    "chat_id": existing.chat_id,
                    "channel_changed": True,
                },
            )
        return existing, False

    members = _collect_warroom_members(incident)
    room_name = (chat_name or "").strip() or f"[{incident.severity}] {incident.incident_no} {incident.title[:32]}"
    platform = _infer_platform(channel)

    chat_id, join_url, note, remote_group_created = _resolve_warroom_chat_target(
        channel,
        room_name=room_name,
        members=members,
        custom_chat_id=custom_chat_id,
        custom_join_url=custom_join_url,
        fallback_to_bound_chat=fallback_to_bound_chat,
    )
    if not chat_id:
        chat_id = f"wr_{incident.incident_no}_{uuid.uuid4().hex[:6]}"

    wr = IncidentWarRoom.objects.create(
        workspace_id=incident.workspace_id,
        incident=incident,
        channel=channel,
        platform=platform,
        chat_id=chat_id,
        chat_name=room_name[:160],
        join_url=join_url[:512],
        status=WarRoomStatus.ACTIVE,
        member_user_ids=[u.id for u in members if getattr(u, "id", None) is not None],
        meta={
            "create_note": note,
            "remote_group_created": remote_group_created,
            "im_push_ok": None,
            "im_push_status": "",
            "im_push_error": "",
        },
        created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
    )

    im_push_ok, im_push_err, im_push_status = _unpack_announcement_result(
        _dispatch_warroom_im_announcement(
            channel,
            incident,
            wr,
            kind="created",
            actor_name=actor_name,
            request=request,
        )
    )
    if channel is not None:
        meta = dict(wr.meta or {})
        meta["im_push_ok"] = bool(im_push_ok)
        meta["im_push_status"] = im_push_status
        meta["im_push_error"] = im_push_err
        if im_push_ok:
            meta["welcome_sent_at"] = timezone.now().isoformat()
        wr.meta = meta
        wr.save(update_fields=["meta"])

    push_summary = ""
    if channel is not None:
        if im_push_ok:
            push_summary = " · IM 群开场通知已推送"
        elif im_push_status == NotificationLogStatus.UNKNOWN:
            push_summary = f" · IM 群推送结果未知（待核对）: {im_push_err}"
        elif im_push_status == NotificationLogStatus.SKIPPED:
            push_summary = f" · 已跳过 IM 外发: {im_push_err}"
        else:
            push_summary = f" · IM 群推送失败: {im_push_err}"

    IncidentTimeline.objects.create(
        incident=incident,
        actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
        actor=actor if actor and getattr(actor, "is_authenticated", False) else None,
        actor_name=actor_name,
        event_type=TimelineEventType.WARROOM_CREATED,
        content=f"已拉起故障作战室「{wr.chat_name}」（平台: {platform} · 会话: {wr.chat_id} · {note}{push_summary}）",
        meta={
            "warroom_id": wr.id,
            "chat_id": wr.chat_id,
            "platform": platform,
            "remote_group_created": remote_group_created,
            "im_push_ok": im_push_ok,
            "im_push_status": im_push_status,
            "im_push_error": im_push_err,
        },
    )
    return wr, True


def archive_incident_warroom(incident: Incident, *, actor=None, request=None) -> IncidentWarRoom | None:
    """Archive an active War Room and push a Postmortem quick-link prompt to both IM and Incident timeline."""
    wr = IncidentWarRoom.objects.select_related("channel").filter(incident=incident).first()
    if not wr:
        return None
    if wr.status != WarRoomStatus.ARCHIVED:
        wr.status = WarRoomStatus.ARCHIVED
        wr.archived_at = timezone.now()
        wr.save(update_fields=["status", "archived_at"])

        pm_url = build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}", request=request)
        actor_name = (getattr(actor, "name", "") or actor.username) if actor else "system"

        arch_ok, arch_err, arch_status = _unpack_announcement_result(
            _dispatch_warroom_im_announcement(
                wr.channel,
                incident,
                wr,
                kind="archived",
                actor_name=actor_name,
                request=request,
                postmortem_url=pm_url,
            )
        )
        meta = dict(wr.meta or {})
        meta["archive_push_ok"] = arch_ok
        meta["archive_push_status"] = arch_status
        meta["archive_push_error"] = arch_err
        wr.meta = meta
        wr.save(update_fields=["meta"])

        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor if actor and getattr(actor, "is_authenticated", False) else None,
            actor_name=actor_name,
            event_type=TimelineEventType.WARROOM_ARCHIVED,
            content=f"作战室「{wr.chat_name}」已归档。请及时开展故障复盘：{pm_url}",
            meta={
                "warroom_id": wr.id,
                "postmortem_url": pm_url,
                "archive_push_ok": arch_ok,
                "archive_push_status": arch_status,
                "archive_push_error": arch_err,
            },
        )
    return wr


def _extract_target_incident_no(arg: str) -> tuple[str, str]:
    """Extract optional leading `INC-...` token from command arguments so shared chats can disambiguate (WR-02)."""
    if not arg:
        return "", ""
    first_tok = arg.split(None, 1)
    m = _INCIDENT_NO_RE.fullmatch(first_tok[0].strip())
    if m:
        rest = first_tok[1].strip() if len(first_tok) > 1 else ""
        return m.group(1).upper(), rest
    return "", arg


def handle_warroom_chatops_command(
    *,
    channel_id: int | None = None,
    chat_id: str = "",
    incident_id: int | None = None,
    text: str = "",
    external_user_id: str = "",
    platform: str = "",
    actor=None,
) -> dict[str, Any]:
    """
    Execute a ChatOps @bot / slash command inside an ACTIVE War Room with full tenant/RBAC checks (WR-01/02/06/08/10):
      - `/ack [INC-xxx] [说明]` or `认领` -> ack_incident
      - `/resolve [INC-xxx] [说明] [--keep-alerts]` or `解决` -> resolve_incident
      - `/note [INC-xxx] <内容>` or `备注` -> record message into IncidentTimeline
      - `/status [INC-xxx]` or `状态` -> return live incident status summary
      - `/postmortem [INC-xxx]` or `复盘` -> return postmortem link
    """
    from .commands import ack_incident, add_incident_comment, resolve_incident

    # Strip @mentions (e.g. `@BubuSentry 认领`)
    cleaned = re.sub(r"@[^\s]+\s*", "", (text or "").strip()).strip()
    parts = cleaned.split(None, 1) if cleaned else []
    cmd = parts[0].lower().lstrip("/") if parts else ""
    raw_arg = parts[1].strip() if len(parts) > 1 else ""
    explicit_inc_no, arg = _extract_target_incident_no(raw_arg)

    wr: IncidentWarRoom | None = None
    eff_platform = platform

    is_readonly_cmd = cmd in ("status", "状态", "postmortem", "pm", "复盘")
    is_write_cmd = cmd in ("ack", "认领", "接手", "resolve", "解决", "恢复", "关单", "note", "comment", "备注", "记录", "同步")
    required_role = WorkspaceRole.MEMBER if is_write_cmd else WorkspaceRole.VIEWER

    def _verify_actor_and_role(workspace_id: int, identity_ns: str) -> tuple[Any | None, dict[str, Any] | None]:
        nonlocal actor
        ident_err = ""
        if actor is None and external_user_id:
            actor, ident_err = resolve_external_identity(identity_ns, external_user_id)
        if actor is None or not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
            return None, {
                "ok": False,
                "matched": True,
                "reply": (
                    ident_err
                    or f"未绑定有效的 BubuSentry 账号（{external_user_id or '未知用户'}），无法执行作战室指令。"
                    "请先在「通知中心 → 个人通知身份」绑定并确认账号已启用。"
                ),
            }
        if not has_workspace_role(actor, workspace_id, required_role):
            return None, {
                "ok": False,
                "matched": True,
                "reply": "当前账号无该协作空间的操作权限，指令已拒绝。",
            }
        return actor, None

    if incident_id is not None:
        wr = IncidentWarRoom.objects.select_related("incident", "channel").filter(incident_id=incident_id).first()
        if not wr or not wr.incident:
            return {"ok": False, "matched": False, "reply": "未找到与当前故障绑定的作战室。"}
        eff_platform = eff_platform or wr.platform
        _, auth_err = _verify_actor_and_role(wr.workspace_id, eff_platform)
        if auth_err is not None:
            return auth_err
        # WR-08: Archived warroom MUST reject commands
        if wr.status != WarRoomStatus.ACTIVE:
            return {
                "ok": False,
                "matched": True,
                "reply": "该故障作战室已归档，无法继续执行指令；如需协作请先重新拉起作战室。",
            }
        # WR-02: Web ChatOps MUST reject conflicting explicit incident_no targeting another incident
        if explicit_inc_no and explicit_inc_no.upper() != wr.incident.incident_no.upper():
            return {
                "ok": False,
                "matched": True,
                "reply": (
                    f"指令指定的故障单 `{explicit_inc_no}` 与当前作战室故障单 `{wr.incident.incident_no}` 不一致，"
                    "已拒绝执行以避免误操作。"
                ),
            }
    elif chat_id:
        # WR-01: IM group commands MUST be bound to an active NotificationChannel for strict tenant & channel isolation
        if not channel_id:
            return {"ok": False, "matched": False, "reply": "缺少来源通知渠道标识，拒绝执行作战室指令。"}
        channel = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
        if not channel:
            return {"ok": False, "matched": False, "reply": "来源通知渠道不存在或已停用。"}
        plugin = channel_plugin_registry.get_or_none(channel.channel_type)
        ch_platform = plugin.platform_key() if plugin else channel.channel_type
        identity_ns = (plugin.identity_provider() or ch_platform) if plugin else (platform or ch_platform)
        eff_platform = eff_platform or ch_platform

        base_qs = IncidentWarRoom.objects.select_related("incident").filter(
            workspace_id=channel.workspace_id,
            channel_id=channel.id,
            platform=ch_platform,
            chat_id=chat_id,
            status=WarRoomStatus.ACTIVE,
        )
        if not base_qs.exists():
            return {"ok": False, "matched": False, "reply": "未找到与当前群和来源渠道绑定的活跃故障作战室。"}

        # WR-01: Authenticate & authorize BEFORE revealing ANY candidate incident metadata (titles/severities/nos)
        _, auth_err = _verify_actor_and_role(channel.workspace_id, identity_ns)
        if auth_err is not None:
            return auth_err

        if explicit_inc_no:
            # WR-02: Query exact incident_no directly without [:10] truncation
            wr = base_qs.filter(incident__incident_no__iexact=explicit_inc_no).first()
            if wr is None:
                preview = list(base_qs.order_by("-created_at")[:10])
                total_active = base_qs.count()
                cand_txt = "、".join(c.incident.incident_no for c in preview if c.incident)
                more_txt = f" 等共 {total_active} 单" if total_active > len(preview) else ""
                return {
                    "ok": False,
                    "matched": True,
                    "reply": f"未在当前群活跃作战室中找到故障单 `{explicit_inc_no}`（当前活跃：{cand_txt}{more_txt}）。",
                }
        else:
            total_active = base_qs.count()
            if total_active > 1:
                # WR-02: Never silently pick newest when multiple active incidents share the same IM group
                preview = list(base_qs.order_by("-created_at")[:10])
                cand_lines = "\n".join(
                    f"- `{c.incident.incident_no}` [{c.incident.severity}] {c.incident.title[:40]}"
                    for c in preview
                    if c.incident
                )
                if total_active > len(preview):
                    cand_lines += f"\n- …其余 {total_active - len(preview)} 条活跃故障请通过单号指定"
                return {
                    "ok": False,
                    "matched": True,
                    "reply": (
                        f"当前群关联了 {total_active} 个活跃故障单，为避免误操作请在指令中指定单号"
                        f"（例如 `/resolve {preview[0].incident.incident_no} 恢复说明`）：\n{cand_lines}"
                    ),
                }
            wr = base_qs.first()
            if wr is None:
                return {"ok": False, "matched": False, "reply": "未找到与当前群和来源渠道绑定的活跃故障作战室。"}
    else:
        return {"ok": False, "matched": False, "reply": "未找到与当前群绑定的活跃故障作战室。"}

    incident = wr.incident

    if not cleaned:
        return {
            "ok": False,
            "matched": True,
            "reply": "指令为空。支持：/ack [单号] / /resolve [单号] <说明> / /note [单号] <进展> / /status [单号] / /postmortem [单号]",
        }

    if not (is_readonly_cmd or is_write_cmd):
        # WR-10: Never silently pollute IncidentTimeline with unknown/casual @bot chat messages
        return {
            "ok": False,
            "matched": True,
            "command": "help",
            "incident_status": incident.status,
            "reply": (
                f"未识别的指令 `{cmd}`（不会自动写入时间线）。支持快捷指令：\n"
                f"- `/ack [单号] [说明]`（认领）\n"
                f"- `/note [单号] <进展>`（写入排查备注）\n"
                f"- `/resolve [单号] [说明] [--keep-alerts]`（标记解决）\n"
                f"- `/status [单号]`（查看状态） / `/postmortem [单号]`（复盘入口）"
            ),
        }

    actor_label = getattr(actor, "name", "") or actor.username

    if cmd in ("ack", "认领", "接手"):
        incident.refresh_from_db()
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "matched": True,
                "command": "ack",
                "incident_status": incident.status,
                "reply": f"故障单 {incident.incident_no} 已处于「已解决」状态，无法再次认领。",
            }
        if incident.status == IncidentStatus.ACKNOWLEDGED and incident.assignee_id == actor.id:
            return {
                "ok": True,
                "matched": True,
                "command": "ack",
                "incident_status": incident.status,
                "reply": f"ℹ️ 故障单 {incident.incident_no} 已由您（{actor_label}）认领，无需重复操作。",
            }
        ack_incident(incident, actor=actor, comment=arg or f"通过作战室指令认领 ({eff_platform or wr.platform})")
        incident.refresh_from_db()
        return {
            "ok": True,
            "matched": True,
            "command": "ack",
            "incident_status": incident.status,
            "reply": f"✅ 故障单 {incident.incident_no} 已认领，当前负责人：{actor_label}。",
        }

    if cmd in ("resolve", "解决", "恢复", "关单"):
        incident.refresh_from_db()
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "matched": True,
                "command": "resolve",
                "incident_status": incident.status,
                "reply": f"故障单 {incident.incident_no} 已处于「已解决」状态，未重复关闭或重算 MTTR。",
            }
        sync_close = True
        clean_note = arg
        if "--keep-alerts" in clean_note or "保留告警" in clean_note:
            sync_close = False
            clean_note = clean_note.replace("--keep-alerts", "").replace("保留告警", "").strip()
        resolve_incident(
            incident,
            actor=actor,
            comment=clean_note or f"通过作战室指令标记解决 ({eff_platform or wr.platform})",
            sync_close_alerts=sync_close,
        )
        incident.refresh_from_db()
        pm_url = build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}")
        return {
            "ok": True,
            "matched": True,
            "command": "resolve",
            "incident_status": incident.status,
            "reply": (
                f"🎉 故障单 {incident.incident_no} 已标记解决"
                + ("（保留关联告警未同步关闭）" if not sync_close else "")
                + f"！请按需开展复盘并归档作战室：{pm_url}"
            ),
        }

    if cmd in ("note", "comment", "备注", "记录", "同步"):
        if not arg:
            return {
                "ok": False,
                "matched": True,
                "command": "note",
                "incident_status": incident.status,
                "reply": "请在 `/note` 后附上排查进展内容，例如：`/note 已定位为主库连接池耗尽，正在切换备库`",
            }
        add_incident_comment(incident, actor=actor, content=f"[作战室同步] {arg}")
        return {
            "ok": True,
            "matched": True,
            "command": "note",
            "incident_status": incident.status,
            "reply": f"📝 已将进展沉淀至故障单 {incident.incident_no} 审计时间线。",
        }

    if cmd in ("status", "状态"):
        assignee = (getattr(incident.assignee, "name", "") or incident.assignee.username) if incident.assignee else "待认领"
        return {
            "ok": True,
            "matched": True,
            "command": "status",
            "incident_status": incident.status,
            "reply": f"📊 {incident.incident_no} [{incident.severity}] {incident.title} | 状态：{incident.get_status_display()} | 负责人：{assignee} | 聚合告警：{incident.alert_count} 条",
        }

    pm_url = build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}")
    return {
        "ok": True,
        "matched": True,
        "command": "postmortem",
        "incident_status": incident.status,
        "reply": f"📑 故障复盘入口：{pm_url}",
    }
