"""Workflow single-step action executor delegating domain writes to unified command services."""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from django.db import transaction

from .graph import build_subject_payload
from .models import ACTION_ALLOWED_TRIGGERS

logger = logging.getLogger(__name__)

INLINE_MUTATION_ACTIONS = frozenset({"set_severity", "set_labels"})
# External actions that carry stable idempotency keys or DB uniqueness so post-crash retry is safe (#06).
# Non-idempotent actions (e.g. `send_notification`, `trigger_ai_diagnosis`) enter `needs_review` if a
# crash occurs while `in_flight` so operators can verify & decide without blind duplicate notifications.
IDEMPOTENT_RETRY_SAFE_ACTIONS = frozenset(
    {
        "set_severity",
        "set_labels",
        "assign_owner",
        "launch_warroom",
        "dispatch_outbound",
        "create_status_draft",
    }
)


def _execute_single_step(
    workspace_id: int,
    step: dict[str, Any],
    *,
    trigger_event: str = "incident.created",
    alert=None,
    incident=None,
    sample: dict[str, Any] | None = None,
    is_dry_run: bool = False,
    actor=None,
    request=None,
    idempotency_key: str = "",
    workflow_id: int | None = None,
    workflow_name: str = "",
    broadcast_mutations: bool = False,
) -> dict[str, Any]:
    t0 = time.monotonic()
    action_type = str(step.get("type") or "").strip()
    step_id = str(step.get("id") or "")
    step_name = str(step.get("name") or action_type)
    cfg = step.get("config") if isinstance(step.get("config"), dict) else {}

    def _finish(
        ok: bool,
        summary: str,
        error: str = "",
        simulated: bool = False,
        skipped: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if skipped:
            st = "skipped"
        elif ok and simulated:
            st = "simulated"
        elif ok:
            st = "succeeded"
        else:
            st = "failed"
        out = {
            "id": step_id,
            "type": action_type,
            "name": step_name,
            "status": st,
            "summary": summary,
            "error": error,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
        if idempotency_key:
            out["idempotency_key"] = idempotency_key
        if extra:
            out.update(extra)
        return out

    try:
        allowed_triggers = ACTION_ALLOWED_TRIGGERS.get(action_type)
        if allowed_triggers is not None and trigger_event and trigger_event not in allowed_triggers:
            return _finish(False, "", f"动作「{action_type}」不支持在触发事件「{trigger_event}」下执行")

        if action_type == "set_severity":
            target_sev = str(cfg.get("severity") or "").upper()
            if target_sev not in ("P0", "P1", "P2", "P3", "P4"):
                return _finish(False, "", f"无效的目标级别：{target_sev}")
            if is_dry_run:
                return _finish(True, f"[演练] 将目标严重级别调整为 {target_sev}", simulated=True)
            if incident is not None:
                from apps.incidents.commands import update_incident_details

                update_incident_details(
                    incident,
                    actor=actor,
                    severity=target_sev,
                    source_label="workflow",
                    record_timeline=False,
                    broadcast=broadcast_mutations,
                )
                return _finish(True, f"已将故障 {incident.incident_no} 级别调整为 {target_sev}")
            if alert is not None:
                from apps.alerts.commands import set_alert_severity

                set_alert_severity(alert, severity=target_sev, broadcast=broadcast_mutations)
                return _finish(True, f"已将告警 #{alert.id} 级别调整为 {target_sev}")
            return _finish(False, "", "缺少告警或故障对象")

        if action_type == "set_labels":
            raw_labels = cfg.get("labels")
            if not isinstance(raw_labels, dict) or not raw_labels:
                return _finish(False, "", "未配置要写入的标签键值对")
            clean_labels = {str(k).strip(): str(v).strip() for k, v in raw_labels.items() if str(k).strip()}
            if is_dry_run:
                return _finish(True, f"[演练] 写入标签：{clean_labels}", simulated=True)
            if incident is not None:
                from apps.incidents.commands import set_incident_labels

                set_incident_labels(incident, labels=clean_labels, broadcast=broadcast_mutations)
                return _finish(True, f"已向故障 {incident.incident_no} 写入 {len(clean_labels)} 个标签")
            if alert is not None:
                from apps.alerts.commands import add_alert_labels

                add_alert_labels(
                    alert,
                    labels=clean_labels,
                    actor=actor,
                    record_log=False,
                    broadcast=broadcast_mutations,
                )
                return _finish(True, f"已向告警 #{alert.id} 写入 {len(clean_labels)} 个标签")
            return _finish(False, "", "缺少告警或故障对象")

        if action_type == "assign_owner":
            team_id = cfg.get("team_id")
            user_id = cfg.get("user_id")
            default_comment = f"由响应自动化「{workflow_name}」自动转派" if workflow_name else "由响应自动化自动转派"
            comment = str(cfg.get("comment") or default_comment).strip()
            if not team_id and not user_id:
                return _finish(False, "", "请至少配置目标团队或目标负责人")
            from django.contrib.auth import get_user_model
            from apps.workspace.models import Team, WorkspaceRole
            from apps.workspace.permissions import has_workspace_role

            UserModel = get_user_model()
            team_obj = None
            user_obj = None
            if team_id and str(team_id).isdigit():
                team_obj = Team.objects.filter(pk=int(team_id), workspace_id=workspace_id).first()
                if not team_obj:
                    return _finish(False, "", f"团队 #{team_id} 不存在或不属于当前空间")
            if user_id and str(user_id).isdigit():
                candidate = UserModel.objects.filter(pk=int(user_id), is_active=True).first()
                if not candidate or not has_workspace_role(candidate, workspace_id, WorkspaceRole.VIEWER):
                    return _finish(False, "", f"成员 #{user_id} 不属于当前空间")
                user_obj = candidate
            if is_dry_run:
                return _finish(
                    True,
                    f"[演练] 自动指派至团队={team_obj.name if team_obj else '-'} / 负责人={getattr(user_obj, 'name', None) or getattr(user_obj, 'username', '-')}",
                    simulated=True,
                )
            if incident is None:
                return _finish(False, "", "仅故障类触发事件支持自动指派负责人")
            incident.refresh_from_db(fields=["assignee_id", "team_id"])
            same_user = (user_obj is None) or (incident.assignee_id == user_obj.id)
            same_team = (team_obj is None) or (incident.team_id == team_obj.id)
            if same_user and same_team:
                return _finish(
                    True,
                    f"故障 {incident.incident_no} 当前负责人与团队已是目标值，跳过重复转派",
                    skipped=True,
                )
            from apps.incidents.commands import reassign_incident

            reassign_incident(incident, actor=actor, assignee=user_obj, team=team_obj, comment=comment)
            return _finish(True, f"已将故障 {incident.incident_no} 自动转派")

        if action_type == "launch_warroom":
            ch_id = cfg.get("channel_id")
            chat_name = str(cfg.get("chat_name") or "").strip()
            from apps.notifications.models import NotificationChannel
            from apps.notifications.plugins import channel_plugin_registry

            channel = None
            if ch_id and str(ch_id).isdigit():
                channel = NotificationChannel.objects.filter(
                    pk=int(ch_id), workspace_id=workspace_id, is_active=True
                ).first()
                if not channel:
                    return _finish(False, "", f"IM 渠道 #{ch_id} 不存在、已停用或不属于当前空间")
                plugin = channel_plugin_registry.get_or_none(channel.channel_type)
                if plugin is None or not plugin.has_capability("warroom"):
                    return _finish(
                        False,
                        "",
                        f"通知渠道「{channel.name}」（{channel.channel_type}）未声明作战室能力 (warroom)",
                    )
            if is_dry_run:
                return _finish(
                    True,
                    f"[演练] 拉起故障专属作战室（渠道={channel.name if channel else '站内默认'}）",
                    simulated=True,
                )
            if incident is None:
                return _finish(False, "", "仅故障类触发事件支持拉起作战室")
            from apps.incidents.warroom import create_incident_warroom

            wr, created = create_incident_warroom(
                incident, channel=channel, actor=actor, chat_name=chat_name, request=request
            )
            verb = "已新建作战室" if created else "已幂等复用现有作战室"
            return _finish(True, f"{verb}：{wr.chat_name} ({wr.chat_id})")

        if action_type == "trigger_ai_diagnosis":
            prov_id = cfg.get("provider_id")
            from apps.aiops.models import AiProvider, AiRunStatus, AiScenario, AiTargetType, AiTriggerMode

            prov = None
            if prov_id and str(prov_id).isdigit():
                prov = AiProvider.objects.filter(pk=int(prov_id), workspace_id=workspace_id, is_active=True).first()
                if not prov:
                    return _finish(False, "", f"AI 模型实例 #{prov_id} 不存在、未启用或不属于当前空间")
            if is_dry_run:
                return _finish(
                    True,
                    f"[演练] 按空间共享配额与冷却触发 AI 研判（来源=响应自动化，模型={prov.name if prov else '空间默认主模型'}）",
                    simulated=True,
                )
            from apps.aiops.engine import request_auto_diagnosis

            wf_source = f"automation:{trigger_event or 'unknown'}"
            if incident is not None:
                run, meta = request_auto_diagnosis(
                    workspace_id=workspace_id,
                    target_type=AiTargetType.INCIDENT,
                    incident=incident,
                    scenario=AiScenario.INCIDENT_TRIAGE,
                    provider_id=prov.id if prov else None,
                    trigger_mode=AiTriggerMode.AUTOMATION,
                    trigger_source=wf_source,
                    trigger_rule_id=workflow_id,
                    trigger_rule_name=workflow_name,
                    actor=None,
                    async_mode=False,
                )
                if not meta.get("allowed"):
                    return _finish(
                        True,
                        f"已跳过自动 AI 研判（{meta.get('message') or '命中空间配额/冷却护栏'}）",
                        skipped=True,
                        extra={
                            "skip_reason": meta.get("reason") or "",
                            "ai_run_id": run.id if run else None,
                        },
                    )
                ok = run is not None and run.status == AiRunStatus.SUCCEEDED
                return _finish(
                    ok,
                    f"已执行故障 AI 研判 Run #{run.id}（来源：响应自动化，状态：{run.status}）",
                    error="" if ok else str((run.error_msg if run else "") or f"AI 研判失败（状态：{run.status if run else 'unknown'}）")[:300],
                    extra={"ai_run_id": run.id if run else None},
                )
            if alert is not None:
                run, meta = request_auto_diagnosis(
                    workspace_id=workspace_id,
                    target_type=AiTargetType.ALERT,
                    alert=alert,
                    scenario=AiScenario.ALERT_TRIAGE,
                    provider_id=prov.id if prov else None,
                    trigger_mode=AiTriggerMode.AUTOMATION,
                    trigger_source=wf_source,
                    trigger_rule_id=workflow_id,
                    trigger_rule_name=workflow_name,
                    actor=None,
                    async_mode=False,
                )
                if not meta.get("allowed"):
                    return _finish(
                        True,
                        f"已跳过自动 AI 研判（{meta.get('message') or '命中空间配额/冷却护栏'}）",
                        skipped=True,
                        extra={
                            "skip_reason": meta.get("reason") or "",
                            "ai_run_id": run.id if run else None,
                        },
                    )
                ok = run is not None and run.status == AiRunStatus.SUCCEEDED
                return _finish(
                    ok,
                    f"已执行告警 AI 研判 Run #{run.id}（来源：响应自动化，状态：{run.status}）",
                    error="" if ok else str((run.error_msg if run else "") or f"AI 研判失败（状态：{run.status if run else 'unknown'}）")[:300],
                    extra={"ai_run_id": run.id if run else None},
                )
            return _finish(False, "", "缺少告警或故障对象")

        if action_type == "dispatch_outbound":
            conn_id = cfg.get("connector_id")
            if not conn_id or not str(conn_id).isdigit():
                return _finish(False, "", "未配置出站连接器 ID")

            from apps.openplatform.crypto import decrypt_connector_config
            from apps.openplatform.dispatcher import (
                build_alert_event_context,
                build_incident_event_context,
                execute_outbound_delivery,
            )
            from apps.openplatform.models import OutboundConnector, OutboundDelivery
            from apps.openplatform.plugins.registry import outbound_plugin_registry

            conn = OutboundConnector.objects.filter(pk=int(conn_id), workspace_id=workspace_id, is_active=True).first()
            if not conn:
                return _finish(False, "", f"出站连接器 #{conn_id} 不存在、未启用或不属于当前空间")
            plugin = outbound_plugin_registry.get(conn.plugin_type)
            if plugin is None:
                return _finish(False, "", f"出站连接器插件类型「{conn.plugin_type}」未注册")

            outbound_event_type = (
                "alert.created"
                if trigger_event == "alert.ingested"
                else (trigger_event or ("incident.created" if incident is not None else "alert.created"))
            )
            if incident is not None:
                ctx = build_incident_event_context(incident, actor=actor, meta={"workflow_trigger": trigger_event})
                res_type, res_id = "incident", incident.id
            elif alert is not None:
                ctx = build_alert_event_context(alert, actor=actor, meta={"workflow_trigger": trigger_event})
                res_type, res_id = "alert", alert.id
            else:
                subj = build_subject_payload(sample=sample)
                ctx = {
                    "workspace": {"id": workspace_id},
                    "incident": subj if trigger_event.startswith("incident.") else None,
                    "alert": subj if trigger_event.startswith("alert.") else None,
                    "meta": {"workflow_trigger": trigger_event, "dry_run": True},
                }
                res_type, res_id = ("incident" if trigger_event.startswith("incident.") else "alert"), 0

            try:
                decrypted_cfg = decrypt_connector_config(conn.config)
                built_req = plugin.build_request(
                    config=decrypted_cfg,
                    event_type=outbound_event_type,
                    context=ctx,
                    event_id=f"dryrun_{uuid.uuid4().hex[:12]}" if is_dry_run else f"wf_{uuid.uuid4().hex[:16]}",
                    existing_external_ref="",
                )
                if not str(getattr(built_req, "url", "") or "").strip():
                    raise ValueError("目标请求 URL 为空，请检查连接器配置")
            except Exception as exc:
                return _finish(False, "", f"出站连接器「{conn.name}」构造请求失败：{exc}")

            if is_dry_run:
                return _finish(
                    True,
                    f"[演练] 校验通过，将通过「{conn.name}」({conn.plugin_type} · {built_req.method} {built_req.url[:120]}) 投递事件 {outbound_event_type}",
                    simulated=True,
                )

            det_event_id = (
                f"wf_{idempotency_key}"[:64] if idempotency_key else f"wf_{uuid.uuid4().hex[:16]}"
            )
            existing_deliv = (
                OutboundDelivery.objects.filter(connector=conn, event_id=det_event_id).first()
                if idempotency_key
                else None
            )
            if existing_deliv is not None and existing_deliv.status in ("success", "accepted"):
                st_txt = "已确认送达" if existing_deliv.status == "success" else "已由外部受理"
                return _finish(
                    True,
                    f"出站连接器「{conn.name}」已幂等{st_txt} (事件 {outbound_event_type} · HTTP {existing_deliv.http_status or '-'})",
                    extra={"delivery_status": existing_deliv.status},
                )
            delivery = existing_deliv or OutboundDelivery.objects.create(
                workspace_id=workspace_id,
                connector=conn,
                event_id=det_event_id,
                event_type=outbound_event_type,
                resource_type=res_type,
                resource_id=res_id,
                context_snapshot=ctx,
            )
            delivery = execute_outbound_delivery(delivery.id) or delivery
            ok = delivery.status in ("success", "accepted")
            st_txt = "确认送达" if delivery.status == "success" else "外部已受理（待确认送达）"
            return _finish(
                ok,
                f"出站连接器「{conn.name}」{st_txt} (事件 {outbound_event_type} · HTTP {delivery.http_status or '-'})",
                error="" if ok else (delivery.error_msg or f"投递状态：{delivery.status}"),
                extra={"delivery_status": delivery.status},
            )

        if action_type == "create_status_draft":
            page_id = cfg.get("status_page_id")
            use_ai = bool(cfg.get("use_ai_polish", False))
            if not page_id or not str(page_id).isdigit():
                return _finish(False, "", "未配置目标状态页")
            from apps.statuspage.models import NoticeImpact, NoticeStatus, StatusNotice, StatusNoticeUpdate, StatusPage
            from apps.statuspage.services import polish_incident_for_status_page

            page = StatusPage.objects.filter(pk=int(page_id), workspace_id=workspace_id).first()
            if not page:
                return _finish(False, "", f"状态页 #{page_id} 不存在或不属于当前空间")

            title_tpl = str(cfg.get("title_template") or "").strip()
            msg_tpl = str(cfg.get("message_template") or "").strip()
            cfg_impact = str(cfg.get("impact") or "").strip().lower()
            raw_impact_map = cfg.get("impact_mapping") if isinstance(cfg.get("impact_mapping"), dict) else {}
            impact_mapping = {
                str(k).upper(): str(v).strip().lower()
                for k, v in raw_impact_map.items()
                if str(v).strip().lower() in NoticeImpact.values
            }

            def _resolve_configured_impact(sev_val: str) -> str:
                mapped = impact_mapping.get(str(sev_val or "").upper(), "")
                if mapped in NoticeImpact.values:
                    return mapped
                if cfg_impact in NoticeImpact.values:
                    return cfg_impact
                return ""

            sample_sev = str(
                (incident.severity if incident is not None else (sample or {}).get("severity", "")) or ""
            ).upper()
            resolved_cfg_impact = _resolve_configured_impact(sample_sev)
            has_explicit_fallback = bool(
                title_tpl and msg_tpl and (resolved_cfg_impact or bool(impact_mapping) or cfg_impact in NoticeImpact.values)
            )

            if not use_ai:
                if not title_tpl or not msg_tpl:
                    return _finish(
                        False,
                        "",
                        "关闭 AI 脱敏润色时必须显式配置草稿标题模板 (title_template) 与正文模板 (message_template)",
                    )
                if not resolved_cfg_impact and not impact_mapping:
                    return _finish(
                        False,
                        "",
                        f"关闭 AI 脱敏润色时必须显式配置有效的影响等级 (impact 或 impact_mapping)，可选：{', '.join(NoticeImpact.values)}",
                    )
            else:
                from apps.aiops.engine import resolve_provider_chain
                from apps.aiops.models import AiScenario

                ai_ready = bool(resolve_provider_chain(workspace_id, AiScenario.INCIDENT_TRIAGE))
                if not ai_ready and not has_explicit_fallback:
                    return _finish(
                        False,
                        "",
                        "已开启 AI 脱敏润色但当前空间尚未配置或未启用 AI 主模型，且未配置备用草稿模板与影响等级；请前往「AIOps 模型配置」启用主模型，或显式配置备用模板与影响等级。",
                    )

            if is_dry_run:
                impact_src = (
                    f"影响等级映射={resolved_cfg_impact}"
                    if resolved_cfg_impact
                    else ("由 AI 模型评估影响等级" if use_ai else "未配置影响等级")
                )
                return _finish(
                    True,
                    f"[演练] 在状态页「{page.name}」生成未发布的脱敏通报草稿（AI润色={use_ai}，{impact_src}）",
                    simulated=True,
                )
            if incident is None:
                return _finish(False, "", "仅故障类触发事件支持生成状态页通报草稿")

            live_cfg_impact = _resolve_configured_impact(incident.severity)

            def _render_user_template() -> tuple[str, str, str]:
                tpl_vars = {
                    "incident_no": incident.incident_no or "",
                    "severity": incident.severity or "",
                    "title": incident.title or "",
                }
                rendered_title = title_tpl
                rendered_msg = msg_tpl
                for k, v in tpl_vars.items():
                    rendered_title = rendered_title.replace(f"{{{k}}}", str(v))
                    rendered_msg = rendered_msg.replace(f"{{{k}}}", str(v))
                return rendered_title.strip()[:200], rendered_msg.strip(), live_cfg_impact

            if use_ai:
                draft = polish_incident_for_status_page(incident=incident, target_status=NoticeStatus.INVESTIGATING)
                if draft.get("used_ai"):
                    draft_title = str(draft.get("title") or "").strip()[:200]
                    draft_msg = str(draft.get("message") or "").strip()
                    ai_impact = str(draft.get("suggested_impact") or "").strip().lower()
                    draft_impact = (
                        live_cfg_impact
                        if live_cfg_impact in NoticeImpact.values
                        else (ai_impact if ai_impact in NoticeImpact.values else "")
                    )
                    if not draft_title or not draft_msg or draft_impact not in NoticeImpact.values:
                        if has_explicit_fallback and live_cfg_impact in NoticeImpact.values:
                            draft_title, draft_msg, draft_impact = _render_user_template()
                        else:
                            return _finish(
                                False,
                                "",
                                "AI 脱敏润色未生成有效标题、正文或影响等级，且未配置备用模板/影响等级映射",
                            )
                elif has_explicit_fallback and live_cfg_impact in NoticeImpact.values:
                    draft_title, draft_msg, draft_impact = _render_user_template()
                else:
                    reason = str(draft.get("fallback_reason") or "当前空间未配置或未启用 AI 主模型")
                    return _finish(
                        False,
                        "",
                        f"AI 脱敏润色未生效（{reason}），且未配置备用模板与影响等级；已拒绝使用内置默认文案。",
                    )
            else:
                draft_title, draft_msg, draft_impact = _render_user_template()
                if draft_impact not in NoticeImpact.values:
                    return _finish(
                        False,
                        "",
                        f"当前故障级别 {incident.severity} 未命中配置的影响等级 (impact / impact_mapping)",
                    )

            step_key = (idempotency_key or "")[:128]
            with transaction.atomic():
                if step_key:
                    existing_draft = (
                        StatusNotice.objects.select_for_update()
                        .filter(
                            workspace_id=workspace_id,
                            status_page=page,
                            source_idempotency_key=step_key,
                        )
                        .first()
                    )
                    if existing_draft is not None and existing_draft.updates.exists():
                        return _finish(
                            True,
                            f"已在状态页「{page.name}」复用脱敏通报草稿 #{existing_draft.id}（待人工发布）",
                        )
                    if existing_draft is not None:
                        StatusNoticeUpdate.objects.create(
                            notice=existing_draft,
                            status=NoticeStatus.INVESTIGATING,
                            message=draft_msg,
                            is_public=False,
                            created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                        )
                        return _finish(
                            True,
                            f"已在状态页「{page.name}」补全脱敏通报草稿 #{existing_draft.id}（待人工发布）",
                        )

                notice = StatusNotice.objects.create(
                    workspace_id=workspace_id,
                    status_page=page,
                    linked_incident=incident,
                    source_idempotency_key=step_key,
                    title=draft_title,
                    status=NoticeStatus.INVESTIGATING,
                    impact=draft_impact,
                    is_published=False,
                    created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                )
                StatusNoticeUpdate.objects.create(
                    notice=notice,
                    status=NoticeStatus.INVESTIGATING,
                    message=draft_msg,
                    is_public=False,
                    created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                )
            return _finish(True, f"已在状态页「{page.name}」生成脱敏通报草稿 #{notice.id}（待人工发布）")

        if action_type == "send_notification":
            ch_id = cfg.get("channel_id")
            custom_msg = str(cfg.get("message") or "").strip()
            if not ch_id or not str(ch_id).isdigit():
                return _finish(False, "", "未配置通知渠道")
            from apps.notifications.models import NotificationChannel

            ch = NotificationChannel.objects.filter(pk=int(ch_id), workspace_id=workspace_id, is_active=True).first()
            if not ch:
                return _finish(False, "", f"通知渠道 #{ch_id} 不存在、未启用或不属于当前空间")
            if is_dry_run:
                return _finish(True, f"[演练] 通过渠道「{ch.name}」发送工作流补充通知", simulated=True)
            from apps.notifications.dispatcher import (
                build_incident_notification_context,
                dispatch_channel_notification,
            )

            if incident is not None:
                ctx = build_incident_notification_context(
                    incident,
                    event_type="workflow.action",
                    actor_name="事件编排工作流",
                    action_comment=custom_msg,
                    request=request,
                )
            else:
                subj = build_subject_payload(alert=alert)
                ctx = {
                    "event_type": "workflow.action",
                    "assignee_name": "事件编排工作流",
                    "actor_name": "事件编排工作流",
                    "action_comment": custom_msg,
                    "detail_url": "",
                    "incident": {
                        "id": 0,
                        "incident_no": f"ALT-{alert.id}" if alert else "DRYRUN",
                        "title": subj["title"] or "工作流通知",
                        "description": custom_msg or subj["description"],
                        "severity": subj["severity"],
                        "status": subj["status"],
                        "alert_count": 1,
                        "current_escalation_level": 1,
                        "labels": subj["labels"],
                    },
                }
            if idempotency_key:
                ctx["idempotency_key"] = idempotency_key
            log = dispatch_channel_notification(ch, ctx, recipients=[], incident=incident, schedule_retry=False)
            raw_log_status = getattr(log, "status", None)
            log_status = raw_log_status if isinstance(raw_log_status, str) else ""
            raw_log_id = getattr(log, "id", None)
            safe_log_id = raw_log_id if isinstance(raw_log_id, int) and not isinstance(raw_log_id, bool) else None
            ok = log_status in ("success", "accepted")
            fail_reason = str(
                getattr(log, "response_body", "")
                or getattr(log, "error_msg", "")
                or f"发送状态：{log_status or 'failed'}"
            )[:300]
            st_txt = "确认送达" if log_status == "success" else "已由外部受理"
            extra_out: dict[str, Any] = {}
            if log_status:
                extra_out["delivery_status"] = log_status
            if safe_log_id is not None:
                extra_out["notification_log_id"] = safe_log_id
            return _finish(
                ok,
                f"已通过「{ch.name}」发送通知（{st_txt}）",
                error="" if ok else fail_reason,
                extra=extra_out or None,
            )

        return _finish(False, "", f"不支持的工作流动作类型：{action_type}")
    except Exception as exc:
        logger.warning("Workflow step %s failed: %s", action_type, exc)
        return _finish(False, "", str(exc)[:300])
