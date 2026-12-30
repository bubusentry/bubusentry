"""
Vendor-agnostic War Room ChatOps command execution (S19-01 extracted from warroom.py).

Handles @bot / slash commands inside active War Rooms with strict tenant, channel,
authoritative external identity, and RBAC checks, delegating ALL Incident mutations
to `apps.incidents.commands` (AGENTS.md Rule 3, 7, 11 & Gate 9).
"""
from __future__ import annotations

import re
from typing import Any

from application.url_utils import build_web_url
from apps.notifications.models import (
    NotificationChannel,
    resolve_external_identity,
)
from apps.notifications.plugins import channel_plugin_registry
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import has_workspace_role

from .models import (
    IncidentStatus,
    IncidentWarRoom,
    WarRoomStatus,
)

_INCIDENT_NO_RE = re.compile(r"\b(INC-[A-Za-z0-9_-]+)\b", re.IGNORECASE)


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
