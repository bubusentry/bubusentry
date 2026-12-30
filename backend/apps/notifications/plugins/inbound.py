"""
Platform-agnostic inbound & runtime state helpers shared by all long-connection IM plugins.

Every IM plugin (WeCom AI Bot, future Feishu WS, DingTalk Stream, Telegram, custom OA) translates
its vendor-specific inbound events into calls to these helpers so business logic never duplicates.
"""
from __future__ import annotations

import logging
import os
import socket
from typing import Any

from django.utils import timezone

from apps.notifications.models import (
    ChannelGatewayState,
    GatewayCommandStatus,
    GatewayConnectionStatus,
    GatewayOutboundCommand,
    NotificationChannel,
    resolve_external_identity,
)
from apps.pipeline.locks import sqlite_write_lock
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import has_workspace_role

logger = logging.getLogger(__name__)


def update_gateway_state(
    channel_id: int,
    *,
    status: str | None = None,
    last_error: str | None = None,
    heartbeat: bool = False,
    meta: dict[str, Any] | None = None,
) -> ChannelGatewayState | None:
    """Upsert runtime connection status & heartbeat for a long-connection channel."""
    with sqlite_write_lock():
        if not NotificationChannel.objects.filter(pk=channel_id).exists():
            return None
        state, _ = ChannelGatewayState.objects.get_or_create(channel_id=channel_id)
        update_fields = ["updated_at"]
        if status is not None:
            state.status = status
            update_fields.append("status")
        if last_error is not None:
            state.last_error = str(last_error)[:1000]
            update_fields.append("last_error")
        if heartbeat:
            state.last_heartbeat_at = timezone.now()
            update_fields.append("last_heartbeat_at")
        if meta is not None:
            merged = dict(state.meta or {})
            merged.update(meta)
            merged.setdefault("host", socket.gethostname())
            merged.setdefault("pid", os.getpid())
            state.meta = merged
            update_fields.append("meta")
        state.save(update_fields=update_fields)
        return state


def record_discovered_session(
    channel_id: int,
    *,
    chat_id: str,
    chat_type: int,
    label: str = "",
    from_user: str = "",
) -> list[dict[str, Any]]:
    """
    Record or refresh a chat session discovered from an inbound bot message/event.
    Solves WeCom/Feishu pain point where group chat_ids are only visible via callback events.
    """
    chat_id = (chat_id or "").strip()
    if not chat_id:
        return []

    now_iso = timezone.now().isoformat()
    with sqlite_write_lock():
        if not NotificationChannel.objects.filter(pk=channel_id).exists():
            return []
        state, _ = ChannelGatewayState.objects.get_or_create(channel_id=channel_id)
        sessions = list(state.discovered_sessions or [])
        existing = next((s for s in sessions if s.get("chat_id") == chat_id), None)
        display_label = label or (f"群聊 ({chat_id[:16]})" if chat_type == 2 else f"单聊 · {chat_id}")
        if existing:
            existing["chat_type"] = chat_type
            if label:
                existing["label"] = label
            if from_user:
                existing["last_from"] = from_user
            existing["last_seen_at"] = now_iso
        else:
            sessions.insert(
                0,
                {
                    "chat_id": chat_id,
                    "chat_type": chat_type,
                    "label": display_label,
                    "last_from": from_user,
                    "last_seen_at": now_iso,
                },
            )
            sessions = sessions[:50]
        state.discovered_sessions = sessions
        state.save(update_fields=["discovered_sessions", "updated_at"])
        return sessions


def resolve_user_by_external_id(provider: str, external_user_id: str):
    """
    Resolve an active, uniquely bound BubuSentry user strictly from explicit `UserNotificationProfile` binding (WR-01).
    Supports built-in IM platforms and any custom plugin via `external_identities`, rejecting duplicates & inactive users.
    """
    user, _ = resolve_external_identity(provider, external_user_id)
    return user


def _execute_incident_card_action(
    channel_id: int,
    *,
    action_key: str,
    external_user_id: str,
    provider: str = "",
    source_label: str = "IM 机器人交互卡片",
) -> dict[str, Any]:
    """
    Internal detailed incident card action executor (Card-First, S19-02).
    Supported `action_key` formats:
      - `ack:<incident_id>`
      - `resolve:<incident_id>`
      - `snooze:<incident_id>:<minutes>`
      - `severity:<incident_id>:<P0|P1|P2|P3|P4>`
      - `reassign:<incident_id>:user:<user_id>` | `reassign:<incident_id>:team:<team_id>`
      - `create_warroom:<incident_id>`
      - `ai_triage:<incident_id>` (read-only; requires VIEWER+)
    Enforces active channel, authoritative unique external identity, workspace RBAC,
    workspace isolation, terminal-state protection, and idempotent no-op semantics.
    """
    if not action_key or ":" not in action_key:
        return {"ok": False, "status_text": "未识别的操作指令", "applied": False, "incident_status": ""}

    parts = [p.strip() for p in action_key.split(":")]
    action_name = parts[0].lower()
    raw_id = parts[1] if len(parts) > 1 else ""
    extra_parts = parts[2:]
    if not raw_id.isdigit():
        return {"ok": False, "status_text": "无效的故障单编号", "applied": False, "incident_status": ""}

    channel = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
    if not channel:
        return {"ok": False, "status_text": "通知渠道不存在或已停用", "applied": False, "incident_status": ""}

    from apps.notifications.plugins.registry import channel_plugin_registry

    plugin = channel_plugin_registry.get_or_none(channel.channel_type)
    eff_provider = provider
    if not eff_provider:
        eff_provider = (plugin.identity_provider() or plugin.platform_key()) if plugin else channel.channel_type

    user, ident_err = resolve_external_identity(eff_provider, external_user_id)
    if not user:
        return {
            "ok": False,
            "status_text": ident_err or f"未绑定 BubuSentry 账号 ({external_user_id})",
            "applied": False,
            "incident_status": "",
        }

    # P1-2 invariant: ALL card actions (including `ai_triage`, which persists AiDiagnosisRun & consumes LLM quota)
    # require WorkspaceRole.MEMBER to stay consistent with Web/REST `POST /api/v1/aiops/runs/run/`.
    if not has_workspace_role(user, channel.workspace_id, WorkspaceRole.MEMBER):
        return {"ok": False, "status_text": "当前账号无该空间操作权限", "applied": False, "incident_status": ""}

    from apps.incidents.commands import (
        ack_incident,
        reassign_incident,
        resolve_incident,
        snooze_incident,
        update_incident_details,
    )
    from apps.incidents.models import Incident, IncidentStatus

    incident = Incident.objects.filter(pk=int(raw_id), workspace_id=channel.workspace_id).first()
    if not incident:
        return {"ok": False, "status_text": f"故障单 #{raw_id} 不存在", "applied": False, "incident_status": ""}

    actor_label = getattr(user, "name", "") or user.username
    if action_name == "ack":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "status_text": "该故障单已解决，无法再次认领",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        if incident.status == IncidentStatus.ACKNOWLEDGED and incident.assignee_id == user.id:
            return {
                "ok": True,
                "status_text": f"已由 {actor_label} 认领（重复操作已幂等忽略）",
                "applied": False,
                "idempotent_replay": True,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.ACKNOWLEDGED,
            }
        updated = ack_incident(incident, actor=user, comment=f"通过{source_label}认领 ({external_user_id})")
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 认领",
            "applied": True,
            "incident_id": updated.id,
            "incident_status": updated.status,
        }
    if action_name == "resolve":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": True,
                "status_text": "该故障单已解决（重复操作已幂等忽略）",
                "applied": False,
                "idempotent_replay": True,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        updated = resolve_incident(
            incident,
            actor=user,
            comment=f"通过{source_label}标记解决 ({external_user_id})",
            sync_close_alerts=True,
        )
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 解决",
            "applied": True,
            "incident_id": updated.id,
            "incident_status": updated.status,
        }
    if action_name == "snooze":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "status_text": "该故障单已解决，无法暂缓通知",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        raw_mins = extra_parts[0] if extra_parts else "60"
        if not raw_mins.isdigit() or not (1 <= int(raw_mins) <= 1440):
            return {
                "ok": False,
                "status_text": "暂缓时长需为 1–1440 分钟内的整数",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        mins = int(raw_mins)
        updated = snooze_incident(
            incident,
            actor=user,
            minutes=mins,
            comment=f"通过{source_label}暂缓 {mins} 分钟 ({external_user_id})",
        )
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 暂缓通知 {mins} 分钟",
            "applied": True,
            "incident_id": updated.id,
            "incident_status": updated.status,
        }
    if action_name == "severity":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "status_text": "该故障单已解决，无法调整严重级别",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        target_sev = (extra_parts[0].upper() if extra_parts else "")
        if target_sev not in ("P0", "P1", "P2", "P3", "P4"):
            return {
                "ok": False,
                "status_text": f"无效的严重级别: {target_sev or '空'}",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        if incident.severity == target_sev:
            return {
                "ok": True,
                "status_text": f"故障单当前已是 {target_sev}（幂等忽略）",
                "applied": False,
                "idempotent_replay": True,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        updated = update_incident_details(incident, actor=user, severity=target_sev)
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 调整级别为 {target_sev}",
            "applied": True,
            "incident_id": updated.id,
            "incident_status": updated.status,
        }
    if action_name == "reassign":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "status_text": "该故障单已解决，无法转派",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        target_kind = extra_parts[0].lower() if len(extra_parts) >= 2 else ""
        target_raw_id = extra_parts[1] if len(extra_parts) >= 2 else ""
        if target_kind not in ("user", "team") or not target_raw_id.isdigit():
            return {
                "ok": False,
                "status_text": "无效的转派目标参数",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        if target_kind == "user":
            from django.contrib.auth import get_user_model

            target_user = get_user_model().objects.filter(pk=int(target_raw_id), is_active=True).first()
            if not target_user or not has_workspace_role(target_user, channel.workspace_id, WorkspaceRole.MEMBER):
                return {
                    "ok": False,
                    "status_text": "目标处理人不存在、不属于当前协作空间或无故障处置权限（需 MEMBER 及以上）",
                    "applied": False,
                    "incident_id": incident.id,
                    "incident_status": incident.status,
                }
            if incident.assignee_id == target_user.id:
                target_label = getattr(target_user, "name", "") or target_user.username
                return {
                    "ok": True,
                    "status_text": f"当前负责人已是 {target_label}（幂等忽略）",
                    "applied": False,
                    "idempotent_replay": True,
                    "incident_id": incident.id,
                    "incident_status": incident.status,
                }
            updated = reassign_incident(
                incident,
                actor=user,
                assignee=target_user,
                comment=f"通过{source_label}转派 ({external_user_id})",
            )
            target_label = getattr(target_user, "name", "") or target_user.username
            return {
                "ok": True,
                "status_text": f"已由 {actor_label} 转派给 {target_label}",
                "applied": True,
                "incident_id": updated.id,
                "incident_status": updated.status,
            }
        from apps.workspace.models import Team

        target_team = Team.objects.filter(pk=int(target_raw_id), workspace_id=channel.workspace_id).first()
        if not target_team:
            return {
                "ok": False,
                "status_text": "目标团队不存在或不属于当前协作空间",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        if incident.team_id == target_team.id:
            return {
                "ok": True,
                "status_text": f"当前负责团队已是「{target_team.name}」（幂等忽略）",
                "applied": False,
                "idempotent_replay": True,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        updated = reassign_incident(
            incident,
            actor=user,
            team=target_team,
            comment=f"通过{source_label}转派至团队「{target_team.name}」({external_user_id})",
        )
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 转派给团队「{target_team.name}」",
            "applied": True,
            "incident_id": updated.id,
            "incident_status": updated.status,
        }
    if action_name == "create_warroom":
        if incident.status == IncidentStatus.RESOLVED:
            return {
                "ok": False,
                "status_text": "该故障单已解决，无需拉起作战室",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": IncidentStatus.RESOLVED,
            }
        if plugin is None or not plugin.has_capability("warroom"):
            return {
                "ok": False,
                "status_text": f"当前渠道「{channel.name}」不支持拉起作战室",
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        from apps.incidents.warroom import create_incident_warroom

        try:
            wr, created = create_incident_warroom(incident, channel=channel, actor=user)
        except ValueError as exc:
            return {
                "ok": False,
                "status_text": str(exc),
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        return {
            "ok": True,
            "status_text": (
                f"已由 {actor_label} 拉起作战室「{wr.chat_name}」"
                if created
                else f"作战室「{wr.chat_name}」已存在（幂等复用）"
            ),
            "applied": bool(created),
            "idempotent_replay": not created,
            "incident_id": incident.id,
            "incident_status": incident.status,
            "warroom_id": wr.id,
            "join_url": wr.join_url,
        }
    if action_name == "ai_triage":
        from apps.aiops.engine import create_and_run_diagnosis
        from apps.aiops.models import AiDiagnosisRun, AiRunStatus, AiTargetType, AiTriggerMode

        in_flight = (
            AiDiagnosisRun.objects.filter(
                workspace_id=channel.workspace_id,
                incident_id=incident.id,
                status__in=(AiRunStatus.PENDING, AiRunStatus.RUNNING),
            )
            .order_by("-id")
            .first()
        )
        if in_flight is not None:
            return {
                "ok": True,
                "status_text": f"AI 只读研判正在进行中 (Run #{in_flight.id})，请稍候查看刷新结果",
                "applied": False,
                "idempotent_replay": True,
                "incident_id": incident.id,
                "incident_status": incident.status,
                "ai_run_id": in_flight.id,
            }
        try:
            run = create_and_run_diagnosis(
                workspace_id=channel.workspace_id,
                target_type=AiTargetType.INCIDENT,
                incident=incident,
                trigger_mode=AiTriggerMode.MANUAL,
                trigger_source="im_card",
                actor=user,
                async_mode=True,
            )
        except ValueError as exc:
            return {
                "ok": False,
                "status_text": str(exc),
                "applied": False,
                "incident_id": incident.id,
                "incident_status": incident.status,
            }
        return {
            "ok": True,
            "status_text": f"已由 {actor_label} 触发只读 AI 研判 (Run #{run.id})",
            "applied": True,
            "incident_id": incident.id,
            "incident_status": incident.status,
            "ai_run_id": run.id,
        }

    return {
        "ok": False,
        "status_text": f"不支持的操作: {action_name}",
        "applied": False,
        "incident_id": incident.id,
        "incident_status": incident.status,
    }


def handle_incident_card_action(
    channel_id: int,
    *,
    action_key: str,
    external_user_id: str,
    provider: str = "",
    source_label: str = "IM 机器人交互卡片",
) -> tuple[bool, str]:
    """
    Unified inbound incident action handler (`ack:<incident_id>` / `resolve:<incident_id>`).
    Returns (handled_ok, human_readable_status_text) for immediate card button update.
    """
    res = _execute_incident_card_action(
        channel_id,
        action_key=action_key,
        external_user_id=external_user_id,
        provider=provider,
        source_label=source_label,
    )
    return bool(res.get("ok")), str(res.get("status_text") or "")


def _normalize_mobile_digits(raw: str) -> str:
    val = str(raw or "").strip().replace(" ", "").replace("-", "")
    if val.startswith("+86"):
        val = val[3:]
    elif val.startswith("86") and len(val) == 13:
        val = val[2:]
    return val


def _voice_log_matches_mobile(call_log, clean_mob: str) -> bool:
    """
    Match a DTMF callback's `called_number` strictly against TRUSTED ACTUAL outbound call evidence
    (NEVER candidate mobile lists!).
    """
    if not clean_mob:
        return False
    payload = call_log.payload if isinstance(call_log.payload, dict) else {}
    retry_meta = payload.get("_retry_meta") if isinstance(payload.get("_retry_meta"), dict) else {}
    snap = retry_meta.get("target_snapshot") if isinstance(retry_meta.get("target_snapshot"), dict) else {}
    actual_targets: list[str] = []
    # Prefer actual_mobiles recorded by provider target resolution & actual transport payload
    for item in (snap.get("actual_mobiles") or []):
        actual_targets.append(str(item))
    if payload.get("called_number"):
        actual_targets.append(str(payload["called_number"]))
    for item in (payload.get("called_numbers") or []):
        actual_targets.append(str(item))
    if getattr(call_log, "recipient", ""):
        actual_targets.extend(str(call_log.recipient).split(","))
    return any(_normalize_mobile_digits(c) == clean_mob for c in actual_targets if str(c).strip())


def _audit_inbound_denial(
    *,
    channel_id: int,
    workspace_id: int | None,
    plugin_type: str,
    intent_kind: str,
    reason: str,
    incident_id: int | None = None,
    caller_hint: str = "",
) -> None:
    logger.warning(
        "[INBOUND_AUTH_DENIED] plugin=%s kind=%s ws=%s ch=%s inc=%s caller=%s reason=%s",
        plugin_type,
        intent_kind,
        workspace_id,
        channel_id,
        incident_id,
        caller_hint[:64],
        reason,
    )


def execute_inbound_intent(
    channel_or_id: NotificationChannel | int,
    plugin,
    intent,
) -> dict[str, Any]:
    """
    Single domain-layer executor for ALL inbound intents (HTTP callbacks + long-connection WS/Stream frames)
    (AGENTS.md Rule 11).
    Enforces active channel, workspace isolation, authoritative unique identity binding, RBAC `MEMBER`,
    and security audit logging before invoking any incident mutation.
    """
    if isinstance(channel_or_id, NotificationChannel):
        channel = channel_or_id if channel_or_id.is_active else None
        raw_ch_id = channel_or_id.id
    else:
        raw_ch_id = int(channel_or_id or 0)
        channel = NotificationChannel.objects.filter(pk=raw_ch_id, is_active=True).first()

    if channel is None:
        return {"ok": False, "detail": "通知渠道不存在或已停用。", "http_status": 404}

    if intent.kind == "card_action":
        action_res = _execute_incident_card_action(
            channel.id,
            action_key=intent.action_key,
            external_user_id=intent.external_user_id,
            provider=(plugin.identity_provider() or plugin.platform_key()),
            source_label=intent.source_label or plugin.manifest.name,
        )
        ok = bool(action_res.get("ok"))
        status_text = str(action_res.get("status_text") or "")
        if not ok:
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="card_action",
                reason=status_text,
                incident_id=action_res.get("incident_id"),
                caller_hint=intent.external_user_id,
            )
        return {
            "ok": ok,
            "status_text": status_text,
            "applied": bool(action_res.get("applied")),
            "idempotent_replay": bool(action_res.get("idempotent_replay")),
            "incident_id": action_res.get("incident_id"),
            "incident_status": str(action_res.get("incident_status") or ""),
            "warroom_id": action_res.get("warroom_id"),
            "join_url": action_res.get("join_url") or "",
            "ai_run_id": action_res.get("ai_run_id"),
            "http_status": 200,
        }

    if intent.kind == "evidence_capture":
        from apps.incidents.warroom_chatops import ingest_warroom_evidence

        res = ingest_warroom_evidence(
            channel_id=channel.id,
            chat_id=intent.chat_id,
            incident_id=intent.incident_id,
            content=intent.text,
            source_message_id=getattr(intent, "source_message_id", "") or "",
            capture_target=getattr(intent, "capture_target", "timeline") or "timeline",
            external_user_id=intent.external_user_id,
            platform=plugin.platform_key(),
            source_label=intent.source_label or plugin.manifest.name,
        )
        if not res.get("ok"):
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="evidence_capture",
                reason=str(res.get("reply") or ""),
                incident_id=res.get("incident_id"),
                caller_hint=intent.external_user_id,
            )
        return {**res, "http_status": 200}

    if intent.kind == "chatops_command":
        from apps.incidents.warroom import handle_warroom_chatops_command

        res = handle_warroom_chatops_command(
            channel_id=channel.id,
            chat_id=intent.chat_id,
            text=intent.text,
            external_user_id=intent.external_user_id,
            platform=plugin.platform_key(),
        )
        return {**res, "http_status": 200}

    if intent.kind == "voice_dtmf":
        from django.contrib.auth import get_user_model
        from django.db.models import Q

        from apps.incidents.models import Incident
        from apps.incidents.commands import ack_incident, resolve_incident
        from apps.notifications.models import NotificationLog, NotificationLogStatus

        incident = Incident.objects.filter(
            pk=int(intent.incident_id or 0), workspace_id=channel.workspace_id
        ).first()
        if not incident:
            return {"ok": False, "detail": "故障单不存在。", "http_status": 404}

        dtmf = str(intent.dtmf_digit or "").strip()
        if dtmf not in ("1", "2"):
            return {
                "ok": False,
                "detail": f"未识别的 DTMF 按键: {dtmf}（1=认领, 2=解决）",
                "http_status": 400,
            }

        caller_mobile = str(intent.caller_mobile or "").strip()
        clean_mob = _normalize_mobile_digits(caller_mobile)
        if not clean_mob:
            reason = "缺少被叫手机号，无法核验接听人身份，已拒绝执行按键处置。"
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="voice_dtmf",
                reason=reason,
                incident_id=incident.id,
            )
            return {"ok": False, "detail": reason, "http_status": 403}

        # Verify trusted outbound voice call correlation for this workspace, channel, incident, and called number
        recent_calls = list(
            NotificationLog.objects.filter(
                workspace_id=channel.workspace_id,
                channel_id=channel.id,
                channel_type=channel.channel_type,
                incident_id=incident.id,
                status__in=(
                    NotificationLogStatus.SUCCESS,
                    NotificationLogStatus.ACCEPTED,
                    NotificationLogStatus.UNKNOWN,
                ),
            ).order_by("-created_at")[:20]
        )
        if not any(_voice_log_matches_mobile(call_log, clean_mob) for call_log in recent_calls):
            reason = "未找到与当前故障单、渠道及被叫号码匹配的语音外呼记录，已拒绝执行按键处置。"
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="voice_dtmf",
                reason=reason,
                incident_id=incident.id,
                caller_hint=clean_mob,
            )
            return {"ok": False, "detail": reason, "http_status": 403}

        # Strict unique active user resolution (reject unknown, inactive, or ambiguous mobile numbers)
        UserModel = get_user_model()
        mob_variants = list(dict.fromkeys([clean_mob, caller_mobile, f"+86{clean_mob}"]))
        matched_users = list(UserModel.objects.filter(mobile__in=mob_variants, is_active=True)[:2])
        if len(matched_users) == 0:
            reason = "被叫号码未匹配到启用中的 BubuSentry 账号，已拒绝执行按键处置。"
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="voice_dtmf",
                reason=reason,
                incident_id=incident.id,
                caller_hint=clean_mob,
            )
            return {"ok": False, "detail": reason, "http_status": 403}
        if len(matched_users) > 1:
            reason = "被叫号码匹配到多个冲突系统账号（歧义），已拒绝执行按键处置，请联系管理员清理重复手机号。"
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="voice_dtmf",
                reason=reason,
                incident_id=incident.id,
                caller_hint=clean_mob,
            )
            return {"ok": False, "detail": reason, "http_status": 403}

        actor = matched_users[0]
        if not has_workspace_role(actor, channel.workspace_id, WorkspaceRole.MEMBER):
            reason = "当前接听人账号无该空间故障处置权限，已拒绝执行按键处置。"
            _audit_inbound_denial(
                channel_id=channel.id,
                workspace_id=channel.workspace_id,
                plugin_type=plugin.manifest.channel_type,
                intent_kind="voice_dtmf",
                reason=reason,
                incident_id=incident.id,
                caller_hint=f"user#{actor.id}:{clean_mob}",
            )
            return {"ok": False, "detail": reason, "http_status": 403}

        try:
            if dtmf == "1":
                ack_incident(
                    incident,
                    actor=actor,
                    comment=f"通过语音电话按键 [1] 认领 ({clean_mob})",
                )
                return {
                    "ok": True,
                    "action": "ack",
                    "incident_id": incident.id,
                    "status": "acknowledged",
                    "http_status": 200,
                }
            resolve_incident(
                incident,
                actor=actor,
                comment=f"通过语音电话按键 [2] 标记解决 ({clean_mob})",
                sync_close_alerts=True,
            )
            return {
                "ok": True,
                "action": "resolve",
                "incident_id": incident.id,
                "status": "resolved",
                "http_status": 200,
            }
        except Exception as exc:
            from apps.common.secrets import sanitize_secret_text

            logger.warning("Voice DTMF callback failed (channel=%s, inc=%s): %s", channel.id, incident.id, exc)
            return {
                "ok": False,
                "detail": f"执行按键处置失败: {sanitize_secret_text(exc)}",
                "http_status": 502,
            }

    return {"ok": True, "http_status": 200}


def execute_http_callback_intent(channel: NotificationChannel, plugin, intent) -> dict[str, Any]:
    """Backward-compatible alias delegating to the single unified `execute_inbound_intent` choke point."""
    return execute_inbound_intent(channel, plugin, intent)


def claim_pending_commands(channel_id: int, limit: int = 10) -> list[GatewayOutboundCommand]:
    """Atomically claim pending outbound commands for a channel inside the gateway loop."""
    with sqlite_write_lock():
        cmds = list(
            GatewayOutboundCommand.objects.filter(
                channel_id=channel_id,
                status=GatewayCommandStatus.PENDING,
            ).order_by("created_at")[:limit]
        )
        if cmds:
            GatewayOutboundCommand.objects.filter(pk__in=[c.pk for c in cmds]).update(
                status=GatewayCommandStatus.PROCESSING
            )
        return cmds


def complete_outbound_command(
    command_id: int,
    *,
    success: bool,
    recipient: str = "",
    response_body: str = "",
    error: str = "",
    ambiguous: bool = False,
    extra_secrets: list[str] | None = None,
) -> None:
    from apps.common.secrets import sanitize_secret_text

    safe_err = sanitize_secret_text(error, max_len=950, extra_secrets=extra_secrets)
    if not success and ambiguous and not safe_err.startswith("[ambiguous_in_flight]"):
        safe_err = f"[ambiguous_in_flight] {safe_err}".strip()

    with sqlite_write_lock():
        GatewayOutboundCommand.objects.filter(pk=command_id).update(
            status=GatewayCommandStatus.SUCCEEDED if success else GatewayCommandStatus.FAILED,
            recipient=recipient[:255],
            response_body=sanitize_secret_text(response_body, max_len=2000, extra_secrets=extra_secrets),
            error=safe_err[:1000],
            completed_at=timezone.now(),
        )
