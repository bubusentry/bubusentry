"""
Vendor-agnostic War Room / ChatOps automation (AGENTS.md Rule 11).

Business logic in this module depends ONLY on the unified Channel Plugin Registry contract
(`warroom`, `warroom_create_group`, `DeliveryTarget`, `platform_key`, `identity_provider`),
never on concrete IM vendor names, channel_type if/else chains, or direct vendor HTTP APIs.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from django.utils import timezone

from application.url_utils import build_web_url
from apps.common.secrets import sanitize_secret_text
from apps.notifications.models import (
    NotificationChannel,
    NotificationLogStatus,
)
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import DeliveryTarget
from apps.workspace.org_resolver import resolve_team_effective_users

from .models import (
    Incident,
    IncidentTimeline,
    IncidentWarRoom,
    TimelineActorType,
    TimelineEventType,
    WarRoomStatus,
)
from .warroom_chatops import (  # noqa: F401 - re-exported for caller compatibility
    _INCIDENT_NO_RE,
    _extract_target_incident_no,
    handle_warroom_chatops_command,
)

logger = logging.getLogger(__name__)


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
) -> tuple[str, str, str, bool, list[int] | None]:
    """
    Delegate War Room group creation or bound-chat resolution strictly to the channel plugin (AGENTS.md Rule 11).
    Returns `(chat_id, join_url, note, remote_group_created, confirmed_member_user_ids)`. Never raises unhandled exceptions.
    """
    if not _is_channel_active(channel):
        return "", "", "所选 IM 通知渠道已停用，未发起远端建群", False, []

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    if plugin is None:
        return "", "", f"通知渠道类型「{channel.channel_type}」未注册插件", False, []
    if not plugin.has_capability("warroom"):
        return "", "", f"通知渠道「{channel.name}」未声明作战室能力 (warroom)", False, []

    cfg = channel.get_decrypted_config()
    extra_secrets = plugin.sensitive_values_from_config(cfg)
    try:
        res = plugin.create_warroom_group(
            channel=channel,
            config=cfg,
            chat_name=chat_name,
            members=members,
        )
        raw_confirmed = getattr(res, "confirmed_member_user_ids", None)
        confirmed_ids = (
            [int(uid) for uid in raw_confirmed if str(uid).isdigit()]
            if isinstance(raw_confirmed, list)
            else None
        )
        return (
            str(res.chat_id or ""),
            str(res.join_url or ""),
            _sanitize_warroom_error(res.note, max_len=300, extra_secrets=extra_secrets),
            bool(res.remote_created),
            confirmed_ids,
        )
    except Exception as exc:
        safe_exc = _sanitize_warroom_error(exc, max_len=300, extra_secrets=extra_secrets)
        logger.info("Plugin warroom group creation fell back to local binding (ch=%s): %s", channel.id, safe_exc)
        return "", "", f"远端建群异常（已降级为本地/绑定作战室）：{safe_exc}", False, []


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
            extra={
                "prefer_markdown": True,
                "warroom_id": warroom.id,
                "skip_card_receipt": kind == "archived",
            },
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


def _unpack_remote_group_result(res: Any) -> tuple[str, str, str, bool, list[int] | None]:
    """Accept 5-tuple, legacy 4-tuple, or dict payload from plugins/mocks (QA19-02)."""
    if isinstance(res, dict):
        raw_conf = res.get("confirmed_member_user_ids")
        conf = [int(uid) for uid in raw_conf if str(uid).isdigit()] if isinstance(raw_conf, list) else None
        return (
            str(res.get("chat_id") or ""),
            str(res.get("chat_url") or res.get("join_url") or ""),
            str(res.get("note") or res.get("error") or ""),
            bool(res.get("remote_created", False)),
            conf,
        )
    if isinstance(res, tuple) and len(res) >= 5:
        chat_id, remote_url, note, remote_created, raw_conf = res[:5]
        conf = [int(uid) for uid in raw_conf if str(uid).isdigit()] if isinstance(raw_conf, list) else None
        return str(chat_id or ""), str(remote_url or ""), str(note or ""), bool(remote_created), conf
    chat_id, remote_url, note, remote_created = res
    return str(chat_id or ""), str(remote_url or ""), str(note or ""), bool(remote_created), None


def _resolve_confirmed_warroom_members(
    channel: NotificationChannel | None,
    candidate_member_ids: list[int],
    *,
    remote_created: bool,
    confirmed_member_ids: list[int] | None,
) -> list[int]:
    """
    QA19-02 invariant: member confirmation belongs strictly to the active (channel_id, chat_id).
    Never infer membership from UserExternalIdentity; only trust explicit plugin confirmation.
    """
    if channel is None:
        return list(dict.fromkeys(candidate_member_ids))
    if not remote_created or confirmed_member_ids is None:
        return []
    return list(dict.fromkeys(int(uid) for uid in confirmed_member_ids if str(uid).isdigit()))


def _apply_target_member_reset(
    meta: dict[str, Any],
    candidate_ids: list[int],
    confirmed_ids: list[int],
) -> None:
    meta["invited_candidate_user_ids"] = list(dict.fromkeys(candidate_ids))
    meta.pop("last_member_sync_at", None)
    meta.pop("last_member_sync_reason", None)
    unconfirmed = [uid for uid in candidate_ids if uid not in set(confirmed_ids)]
    if unconfirmed:
        meta["unconfirmed_member_user_ids"] = unconfirmed
    else:
        meta.pop("unconfirmed_member_user_ids", None)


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
) -> tuple[str, str, str, bool, list[int] | None]:
    """
    Resolve the persisted War Room `(chat_id, join_url, note, remote_created, confirmed_member_ids)`
    consistently across initial creation AND channel switching (S17.1-01 / QA19-02).
    """
    chat_id = (custom_chat_id or "").strip()
    join_url = (custom_join_url or "").strip()
    if chat_id:
        return chat_id, join_url, "已绑定指定 IM 作战群", False, []
    if channel is None:
        return "", join_url, "已创建站内作战室", False, None

    chat_id, remote_url, note, remote_created, confirmed_ids = _unpack_remote_group_result(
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
                confirmed_ids = []

    return chat_id, join_url, note, remote_created, confirmed_ids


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
            # WR-03 & S17.1-01 & QA19-02: Reset stale chat_id, join_url & member confirmations for new target
            existing.channel = channel
            existing.platform = _infer_platform(channel)
            members = _collect_warroom_members(incident)
            cand_ids = [u.id for u in members if getattr(u, "id", None) is not None]
            room_title = existing.chat_name or f"[{incident.severity}] {incident.incident_no} {incident.title[:32]}"
            new_chat_id, new_join_url, switch_note, remote_created, new_conf_ids = _resolve_warroom_chat_target(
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
            existing.member_user_ids = _resolve_confirmed_warroom_members(
                channel, cand_ids, remote_created=remote_created, confirmed_member_ids=new_conf_ids
            )
            _apply_target_member_reset(meta, cand_ids, existing.member_user_ids)
            meta["create_note"] = switch_note
            meta["remote_group_created"] = remote_created
            meta.pop("welcome_sent_at", None)
            meta["im_push_status"] = ""
            meta["im_push_ok"] = None
            meta["im_push_error"] = ""
            existing.meta = meta
            changed_fields.extend(["channel", "platform", "chat_id", "join_url", "member_user_ids", "meta"])
            channel_changed = True
        elif clean_custom_chat and clean_custom_chat != existing.chat_id:
            # Allow explicit rebinding of a different real group ID & reset old chat's member confirmations (QA19-02)
            members = _collect_warroom_members(incident)
            cand_ids = [u.id for u in members if getattr(u, "id", None) is not None]
            existing.chat_id = clean_custom_chat
            existing.join_url = (custom_join_url or "").strip()[:512]
            existing.member_user_ids = []
            _apply_target_member_reset(meta, cand_ids, [])
            meta["create_note"] = "已绑定指定 IM 作战群"
            meta["remote_group_created"] = False
            meta.pop("welcome_sent_at", None)
            meta["im_push_status"] = ""
            meta["im_push_ok"] = None
            meta["im_push_error"] = ""
            existing.meta = meta
            changed_fields.extend(["chat_id", "join_url", "member_user_ids", "meta"])
            chat_rebound = True
        elif (
            existing.channel is not None
            and (existing.chat_id or "").startswith("wr_")
            and (fallback_to_bound_chat or retry_create_group)
        ):
            active_ch = channel or existing.channel
            new_chat_id = ""
            new_join_url = ""
            rec_note = ""
            remote_created = False
            rec_conf_ids: list[int] | None = []
            members = _collect_warroom_members(incident)
            cand_ids = [u.id for u in members if getattr(u, "id", None) is not None]
            if retry_create_group:
                room_title = existing.chat_name or f"[{incident.severity}] {incident.incident_no} {incident.title[:32]}"
                new_chat_id, new_join_url, rec_note, remote_created, rec_conf_ids = _resolve_warroom_chat_target(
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
                existing.member_user_ids = _resolve_confirmed_warroom_members(
                    active_ch, cand_ids, remote_created=remote_created, confirmed_member_ids=rec_conf_ids
                )
                _apply_target_member_reset(meta, cand_ids, existing.member_user_ids)
                meta["create_note"] = rec_note
                meta["remote_group_created"] = remote_created
                meta.pop("welcome_sent_at", None)
                meta["im_push_status"] = ""
                meta["im_push_ok"] = None
                meta["im_push_error"] = ""
                existing.meta = meta
                changed_fields.extend(["chat_id", "join_url", "member_user_ids", "meta"])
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

    chat_id, join_url, note, remote_group_created, confirmed_member_ids = _resolve_warroom_chat_target(
        channel,
        room_name=room_name,
        members=members,
        custom_chat_id=custom_chat_id,
        custom_join_url=custom_join_url,
        fallback_to_bound_chat=fallback_to_bound_chat,
    )
    if not chat_id:
        chat_id = f"wr_{incident.incident_no}_{uuid.uuid4().hex[:6]}"

    candidate_member_ids = [u.id for u in members if getattr(u, "id", None) is not None]
    initial_member_ids = _resolve_confirmed_warroom_members(
        channel,
        candidate_member_ids,
        remote_created=remote_group_created,
        confirmed_member_ids=confirmed_member_ids,
    )
    initial_meta: dict[str, Any] = {
        "create_note": note,
        "remote_group_created": remote_group_created,
        "im_push_ok": None,
        "im_push_status": "",
        "im_push_error": "",
    }
    _apply_target_member_reset(initial_meta, candidate_member_ids, initial_member_ids)

    wr = IncidentWarRoom.objects.create(
        workspace_id=incident.workspace_id,
        incident=incident,
        channel=channel,
        platform=platform,
        chat_id=chat_id,
        chat_name=room_name[:160],
        join_url=join_url[:512],
        status=WarRoomStatus.ACTIVE,
        member_user_ids=initial_member_ids,
        meta=initial_meta,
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
    from apps.notifications.card_sync import enqueue_incident_card_sync

    enqueue_incident_card_sync(incident.id, incident.workspace_id)
    return wr, True


def archive_incident_warroom(incident: Incident, *, actor=None, request=None) -> IncidentWarRoom | None:
    """Archive an active War Room atomically and push Postmortem quick-link prompt outside DB locks."""
    from django.db import transaction

    with transaction.atomic():
        wr = (
            IncidentWarRoom.objects.select_for_update()
            .filter(incident=incident)
            .first()
        )
        if not wr:
            return None
        if wr.status == WarRoomStatus.ARCHIVED:
            return wr
        meta = dict(wr.meta or {})
        meta.pop("scheduled_archive_at", None)
        wr.status = WarRoomStatus.ARCHIVED
        wr.archived_at = timezone.now()
        wr.scheduled_archive_at = None
        wr.meta = meta
        wr.save(update_fields=["status", "archived_at", "scheduled_archive_at", "meta"])
        channel_id = wr.channel_id

    channel = NotificationChannel.objects.filter(pk=channel_id).first() if channel_id else None
    pm_url = build_web_url(f"/bubusentry/postmortems?incident_id={incident.id}", request=request)
    actor_name = (getattr(actor, "name", "") or actor.username) if actor else "system"

    arch_ok, arch_err, arch_status = _unpack_announcement_result(
        _dispatch_warroom_im_announcement(
            channel,
            incident,
            wr,
            kind="archived",
            actor_name=actor_name,
            request=request,
            postmortem_url=pm_url,
        )
    )
    with transaction.atomic():
        locked = IncidentWarRoom.objects.select_for_update().filter(pk=wr.pk).first()
        if locked is not None:
            m2 = dict(locked.meta or {})
            m2["archive_push_ok"] = arch_ok
            m2["archive_push_status"] = arch_status
            m2["archive_push_error"] = arch_err
            locked.meta = m2
            locked.save(update_fields=["meta"])
            wr = locked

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
    from apps.notifications.card_sync import enqueue_incident_card_sync

    enqueue_incident_card_sync(incident.id, incident.workspace_id)
    return wr
