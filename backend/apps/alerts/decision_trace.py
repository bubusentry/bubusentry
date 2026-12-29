"""S15-01: Read-only full-pipeline Decision Trace builder for Alert detail views.

Synthesizes recorded evidence from existing Alert, RawEvent, AlertActionLog, Incident,
IncidentTimeline, NotificationLog & WorkflowExecutionLog records — explicitly labeling
evidence status (`recorded` | `inferred` | `missing`) so responders can explain:
  - Why an alert did NOT create an Incident
  - Why an alert/incident did NOT send notifications
  - How an alert re-entered routing after silence expiry, inhibition recovery, or flapping cooldown
"""
from __future__ import annotations

from typing import Any

from apps.alerts.models import Alert, AlertActionLog, AlertActionType, AlertHandlingStatus, AlertStatus


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def build_alert_decision_trace(alert: Alert) -> dict[str, Any]:
    """Assemble a structured 7-stage pipeline decision trace for a single Alert."""
    from apps.enrichments.engine import run_tag_rules
    from apps.incidents.models import Incident, IncidentTimeline, TimelineEventType
    from apps.incidents.service import preview_routing_decision
    from apps.notifications.models import NotificationLog, NotificationLogStatus
    from apps.workflows.models import WorkflowExecutionLog
    from apps.workspace.policy import get_workspace_alert_policy

    # Load related records in bounded O(1) queries
    logs = list(
        AlertActionLog.objects.filter(alert_id=alert.id)
        .select_related("actor")
        .order_by("created_at", "id")[:100]
    )
    raw_count = alert.raw_events.count()
    latest_raw = alert.raw_events.order_by("-received_at").only("id", "received_at").first()

    incident: Incident | None = None
    inc_timelines: list[IncidentTimeline] = []
    notif_logs: list[NotificationLog] = []
    if alert.incident_id:
        incident = (
            Incident.objects.select_related("routing_rule", "escalation_policy", "team", "assignee")
            .filter(pk=alert.incident_id)
            .first()
        )
        if incident is not None:
            inc_timelines = list(
                IncidentTimeline.objects.filter(incident_id=incident.id)
                .order_by("created_at", "id")[:80]
            )
            notif_logs = list(
                NotificationLog.objects.select_related("channel")
                .filter(incident_id=incident.id)
                .order_by("-created_at", "-id")[:30]
            )

    wf_logs = list(
        WorkflowExecutionLog.objects.filter(
            workspace_id=alert.workspace_id,
            target_type="alert",
            target_id=alert.id,
            is_dry_run=False,
        )
        .order_by("created_at", "id")[:20]
    )

    event_dict = {
        "title": alert.title,
        "description": alert.description,
        "severity": alert.severity,
        "status": alert.status,
        "host": alert.host,
        "fingerprint": alert.fingerprint,
        "labels": dict(alert.labels_json or {}),
    }

    # Helpers to inspect action log history
    logs_by_type: dict[str, list[AlertActionLog]] = {}
    for lg in logs:
        logs_by_type.setdefault(lg.action_type, []).append(lg)

    stages: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Stage 1: Ingestion & Normalization
    # ------------------------------------------------------------------
    if alert.integration_id and alert.integration:
        src_label = f"{alert.integration.name} ({alert.integration.adapter_type})"
        ingest_evidence = "recorded" if raw_count > 0 else "missing"
        ingest_summary = (
            f"来自接入源「{alert.integration.name}」，关联 {raw_count} 条原始报文，"
            f"去重指纹 {alert.fingerprint[:12]}…，累计触发 {alert.trigger_count} 次。"
        )
    else:
        src_label = "心跳监控 / 系统合成"
        ingest_evidence = "recorded" if raw_count > 0 or logs_by_type.get(AlertActionType.CREATED) else "missing"
        ingest_summary = (
            f"未关联外部 Webhook 接入源（{src_label}），去重指纹 {alert.fingerprint[:12]}…，"
            f"累计触发 {alert.trigger_count} 次。"
        )
    if raw_count == 0 and alert.integration_id:
        ingest_summary += "（原始报文记录已清理或未留存）"

    stages.append(
        {
            "key": "ingest",
            "title": "1. 接入与标准化",
            "outcome": "passed",
            "outcome_label": "已入库标准化",
            "evidence_status": ingest_evidence,
            "summary": ingest_summary,
            "details": {
                "source": src_label,
                "integration_id": alert.integration_id,
                "fingerprint": alert.fingerprint,
                "raw_events_count": raw_count,
                "latest_raw_at": _iso(latest_raw.received_at) if latest_raw else None,
                "first_fired_at": _iso(alert.first_fired_at),
                "last_fired_at": _iso(alert.last_fired_at),
                "trigger_count": alert.trigger_count,
            },
        }
    )

    # ------------------------------------------------------------------
    # Stage 2: Label Enrichment & Inline Mutations
    # ------------------------------------------------------------------
    labels_dict = dict(alert.labels_json or {})
    label_add_logs = logs_by_type.get(AlertActionType.LABEL_ADDED, [])
    tag_preview = run_tag_rules(alert.workspace_id, dict(event_dict))
    matched_tag_rule_names = [r.get("name", "") for r in (tag_preview.get("matched_rules") or []) if r.get("name")]
    if label_add_logs or wf_logs:
        enrich_evidence = "recorded"
    elif matched_tag_rule_names:
        enrich_evidence = "inferred"
    else:
        enrich_evidence = "missing" if not labels_dict else "inferred"

    enrich_parts: list[str] = [f"当前保留 {len(labels_dict)} 个标签"]
    if matched_tag_rule_names:
        enrich_parts.append(f"按当前规则可命中动态标签规则：{'、'.join(matched_tag_rule_names[:5])}")
    if label_add_logs:
        enrich_parts.append(f"含 {len(label_add_logs)} 次人工/系统加标记录")
    if wf_logs:
        enrich_parts.append(f"触发过 {len(wf_logs)} 次告警级响应自动化")
    if enrich_evidence != "recorded":
        enrich_parts.append("（历史入库时的逐条富化快照未单独落表，以上含当前规则推演参考）")

    stages.append(
        {
            "key": "enrichment",
            "title": "2. 标签与资产富化",
            "outcome": "applied" if (labels_dict or label_add_logs or matched_tag_rule_names) else "neutral",
            "outcome_label": "已富化/打标" if labels_dict else "无附加标签",
            "evidence_status": enrich_evidence,
            "summary": "；".join(enrich_parts),
            "details": {
                "label_count": len(labels_dict),
                "current_matched_tag_rules": matched_tag_rule_names,
                "manual_label_logs_count": len(label_add_logs),
                "alert_workflow_runs_count": len(wf_logs),
            },
        }
    )

    # ------------------------------------------------------------------
    # Stage 3: Silence & Maintenance Window
    # ------------------------------------------------------------------
    silenced_logs = logs_by_type.get(AlertActionType.SILENCED, [])
    unsilenced_logs = logs_by_type.get(AlertActionType.UNSILENCED, [])
    re_routed_reasons: list[str] = []

    if alert.is_silenced:
        s_rule = alert.silenced_by_rule
        s_outcome = "blocked"
        s_outcome_label = "静默拦截中"
        s_evidence = "recorded"
        s_summary = (
            f"当前命中静默/维护规则「{s_rule.name}」（ID #{s_rule.id}），已拦截建单与通知。"
            if s_rule
            else "当前处于静默状态（关联静默规则已被删除），已拦截建单与通知。"
        )
    elif unsilenced_logs or silenced_logs:
        last_un = unsilenced_logs[-1] if unsilenced_logs else None
        s_outcome = "recovered"
        s_outcome_label = "静默已解除"
        s_evidence = "recorded"
        s_summary = (
            f"曾命中静默规则（{len(silenced_logs)} 次），已于 {_iso(last_un.created_at)} 解除"
            f"（{last_un.comment or '静默到期/手工解除'}），恢复参与后续路由。"
            if last_un
            else f"历史存在 {len(silenced_logs)} 次静默记录，当前已非静默态。"
        )
        re_routed_reasons.append("静默/维护窗口到期或解除后重新参与路由")
    else:
        s_outcome = "passed"
        s_outcome_label = "未命中静默"
        s_evidence = "recorded"
        s_summary = "未命中任何静默或计划维护窗口，放行进入抑制检查。"

    stages.append(
        {
            "key": "silence",
            "title": "3. 静默与维护窗口",
            "outcome": s_outcome,
            "outcome_label": s_outcome_label,
            "evidence_status": s_evidence,
            "summary": s_summary,
            "details": {
                "is_silenced": alert.is_silenced,
                "rule_id": alert.silenced_by_rule_id,
                "rule_name": alert.silenced_by_rule.name if alert.silenced_by_rule else "",
                "silenced_events": [
                    {"at": _iso(l.created_at), "comment": l.comment} for l in silenced_logs[-5:]
                ],
                "unsilenced_events": [
                    {"at": _iso(l.created_at), "comment": l.comment} for l in unsilenced_logs[-5:]
                ],
            },
        }
    )

    # ------------------------------------------------------------------
    # Stage 4: Root-Cause Inhibition
    # ------------------------------------------------------------------
    inhibit_logs = logs_by_type.get(AlertActionType.INHIBITED, [])
    uninhibit_logs = logs_by_type.get(AlertActionType.UNINHIBITED, [])
    if alert.is_inhibited:
        i_rule = alert.inhibited_by_rule
        i_src = alert.inhibited_by_alert
        i_outcome = "blocked"
        i_outcome_label = "根因抑制中"
        i_evidence = "recorded"
        src_hint = f"（源告警 #{i_src.id}: {i_src.title[:60]}）" if i_src else ""
        i_summary = (
            f"当前命中抑制规则「{i_rule.name}」{src_hint}，已抑制建单与通知。"
            if i_rule
            else f"当前处于抑制状态{src_hint}，已抑制建单与通知。"
        )
    elif uninhibit_logs or inhibit_logs:
        last_uni = uninhibit_logs[-1] if uninhibit_logs else None
        i_outcome = "recovered"
        i_outcome_label = "抑制已解封"
        i_evidence = "recorded"
        i_summary = (
            f"曾被根因抑制（{len(inhibit_logs)} 次），已于 {_iso(last_uni.created_at)} 解封"
            f"（{last_uni.comment or '源告警恢复自动解封'}），重新参与后续路由。"
            if last_uni
            else f"历史存在 {len(inhibit_logs)} 次抑制记录，当前已解除抑制。"
        )
        re_routed_reasons.append("抑制源恢复自动解封后重新参与路由")
    else:
        i_outcome = "passed"
        i_outcome_label = "未命中抑制"
        i_evidence = "recorded"
        i_summary = "未命中任何根因抑制规则，放行进入去重与抖动判断。"

    stages.append(
        {
            "key": "inhibit",
            "title": "4. 根因抑制",
            "outcome": i_outcome,
            "outcome_label": i_outcome_label,
            "evidence_status": i_evidence,
            "summary": i_summary,
            "details": {
                "is_inhibited": alert.is_inhibited,
                "rule_id": alert.inhibited_by_rule_id,
                "rule_name": alert.inhibited_by_rule.name if alert.inhibited_by_rule else "",
                "source_alert_id": alert.inhibited_by_alert_id,
                "source_alert_title": alert.inhibited_by_alert.title if alert.inhibited_by_alert else "",
                "inhibited_events": [
                    {"at": _iso(l.created_at), "comment": l.comment} for l in inhibit_logs[-5:]
                ],
                "uninhibited_events": [
                    {"at": _iso(l.created_at), "comment": l.comment} for l in uninhibit_logs[-5:]
                ],
            },
        }
    )

    # ------------------------------------------------------------------
    # Stage 5: Deduplication & Flapping Protection
    # ------------------------------------------------------------------
    ws_policy = get_workspace_alert_policy(alert.workspace_id)
    flap_suppress = bool(ws_policy.get("flapping_suppress_notifications", True))
    flap_det_logs = logs_by_type.get(AlertActionType.FLAPPING_DETECTED, [])
    flap_clr_logs = logs_by_type.get(AlertActionType.FLAPPING_CLEARED, [])
    transitions = list(alert.state_transitions_json or [])

    if alert.is_flapping:
        f_outcome = "blocked" if flap_suppress else "warning"
        f_outcome_label = "抖动保护拦截" if flap_suppress else "抖动标记（放行）"
        f_summary = (
            f"处于抖动保护期（自 {_iso(alert.flapping_since)}，近期记录 {len(transitions)} 次状态翻转）；"
            + (
                "空间策略已开启抖动抑制，暂不新建故障单或重复通知。"
                if flap_suppress
                else "空间策略未开启抖动抑制，仍允许路由建单。"
            )
        )
    elif flap_clr_logs:
        last_clr = flap_clr_logs[-1]
        f_outcome = "recovered"
        f_outcome_label = "抖动已解除"
        f_summary = (
            f"曾触发抖动保护（{len(flap_det_logs)} 次），已于 {_iso(last_clr.created_at)} 稳定解除；"
            f"指纹去重累计合并 {alert.trigger_count} 次触发。"
        )
        re_routed_reasons.append("抖动冷却解除后恢复参与路由")
    else:
        f_outcome = "passed"
        f_outcome_label = "去重正常"
        f_summary = (
            f"同指纹累计触发 {alert.trigger_count} 次，状态翻转 {len(transitions)} 次，未触发抖动保护。"
        )

    stages.append(
        {
            "key": "dedup_flapping",
            "title": "5. 去重与抖动保护",
            "outcome": f_outcome,
            "outcome_label": f_outcome_label,
            "evidence_status": "recorded",
            "summary": f_summary,
            "details": {
                "trigger_count": alert.trigger_count,
                "is_flapping": alert.is_flapping,
                "flapping_since": _iso(alert.flapping_since),
                "transition_count": len(transitions),
                "flapping_suppress_notifications": flap_suppress,
            },
        }
    )

    # ------------------------------------------------------------------
    # Stage 6: Routing & Incident Grouping
    # ------------------------------------------------------------------
    no_incident_reason = ""
    current_preview = preview_routing_decision(alert.workspace_id, event_dict)

    if incident is not None:
        # Look for exact recorded timeline evidence for this alert
        matched_tl = None
        for tl in inc_timelines:
            meta = tl.meta if isinstance(tl.meta, dict) else {}
            if meta.get("alert_id") == alert.id and tl.event_type in (
                TimelineEventType.CREATED,
                TimelineEventType.GROUPED,
                TimelineEventType.REOPENED,
            ):
                matched_tl = tl
                break

        inc_owner = (
            (getattr(incident.assignee, "name", "") or incident.assignee.username)
            if incident.assignee
            else "待认领"
        )
        inc_team = incident.team.name if incident.team else ""
        r_rule = incident.routing_rule
        tl_meta = (matched_tl.meta if matched_tl and isinstance(matched_tl.meta, dict) else {})

        if matched_tl is not None:
            r_evidence = "recorded"
            if matched_tl.event_type == TimelineEventType.REOPENED:
                r_outcome_label = "重开原故障单"
                re_routed_reasons.append(f"在重开窗口内自动重开故障单 {incident.incident_no}")
            elif tl_meta.get("topology_correlated"):
                r_outcome_label = "拓扑关联归并"
            elif matched_tl.event_type == TimelineEventType.GROUPED:
                r_outcome_label = "同分组键归并"
            else:
                r_outcome_label = "路由新建故障单"
            r_summary = (
                f"已关联故障单 {incident.incident_no}（{r_outcome_label}）：{matched_tl.content}；"
                f"当前负责人：{inc_owner}" + (f"（{inc_team}）" if inc_team else "")
            )
        else:
            r_evidence = "inferred"
            r_outcome_label = "已关联故障单"
            r_summary = (
                f"已关联故障单 {incident.incident_no}"
                + (f"（命中路由「{r_rule.name}」）" if r_rule else "（手工建单或合并关联）")
                + f"，当前负责人：{inc_owner}（时间线未查到逐条 alert_id 归并明细）。"
            )

        r_outcome = "passed"
        r_details = {
            "incident_id": incident.id,
            "incident_no": incident.incident_no,
            "incident_title": incident.title,
            "incident_status": incident.status,
            "routing_rule_id": r_rule.id if r_rule else None,
            "routing_rule_name": r_rule.name if r_rule else "",
            "group_key": incident.group_key,
            "team": inc_team,
            "assignee": inc_owner,
            "topology_correlated": bool(tl_meta.get("topology_correlated")),
            "topology_path": str(tl_meta.get("topology_path") or ""),
            "topology_hops": tl_meta.get("topology_hops"),
            "timeline_event_type": matched_tl.event_type if matched_tl else "",
            "re_routed_reasons": re_routed_reasons,
        }
    else:
        # No linked Incident — explain exact blocker or unrouted reason!
        r_outcome = "not_routed"
        if alert.is_silenced:
            no_incident_reason = (
                f"告警处于静默状态（规则「{alert.silenced_by_rule.name}」），未进入路由建单。"
                if alert.silenced_by_rule
                else "告警处于静默状态，未进入路由建单。"
            )
            r_evidence = "recorded"
            r_outcome_label = "被静默拦截未建单"
        elif alert.is_inhibited:
            no_incident_reason = (
                f"告警处于根因抑制状态（规则「{alert.inhibited_by_rule.name}」），未进入路由建单。"
                if alert.inhibited_by_rule
                else "告警处于根因抑制状态，未进入路由建单。"
            )
            r_evidence = "recorded"
            r_outcome_label = "被抑制拦截未建单"
        elif alert.is_flapping and flap_suppress:
            no_incident_reason = "告警处于抖动保护期且空间策略开启抖动抑制，暂未新建故障单。"
            r_evidence = "recorded"
            r_outcome_label = "被抖动拦截未建单"
        elif alert.status == AlertStatus.RESOLVED or alert.handling_status == AlertHandlingStatus.CLOSED:
            no_incident_reason = (
                f"告警状态为 {alert.get_status_display()} / {alert.get_handling_status_display()}"
                + (f"（原因：{alert.closed_reason}）" if alert.closed_reason else "")
                + "，不再自动建单。"
            )
            r_evidence = "recorded"
            r_outcome_label = "已恢复/关闭未建单"
        elif current_preview is None:
            no_incident_reason = "当前空间没有匹配此告警的启用路由规则，按配置优先原则仅停留在实时告警台，不隐式建单。"
            r_evidence = "inferred"
            r_outcome_label = "无匹配路由未建单"
        else:
            no_incident_reason = (
                f"按当前规则集可命中路由「{current_preview['rule_name']}」（预计：{current_preview.get('merge_reason', '')}），"
                "但本告警尚未关联故障单——可能因为规则系告警入库后新增，或入库当时被前置静默/抑制/抖动拦截。"
            )
            r_evidence = "inferred"
            r_outcome_label = "未建单（规则后置或曾拦截）"

        r_summary = no_incident_reason
        r_details = {
            "incident_id": None,
            "incident_no": "",
            "current_routing_preview": current_preview,
            "re_routed_reasons": re_routed_reasons,
        }

    stages.append(
        {
            "key": "routing_grouping",
            "title": "6. 路由与归并决策",
            "outcome": r_outcome,
            "outcome_label": r_outcome_label,
            "evidence_status": r_evidence,
            "summary": r_summary,
            "details": r_details,
        }
    )

    # ------------------------------------------------------------------
    # Stage 7: Notification & Delivery Evidence
    # ------------------------------------------------------------------
    no_notification_reason = ""
    if incident is None:
        n_outcome = "skipped"
        n_outcome_label = "未建单无派单通知"
        n_evidence = "recorded"
        no_notification_reason = no_incident_reason or "告警未关联故障单，未触发值班派单通知。"
        n_summary = no_notification_reason
        n_details: dict[str, Any] = {"logs_count": 0, "success_count": 0, "failed_count": 0, "recent_logs": []}
    else:
        succ_cnt = sum(1 for nl in notif_logs if nl.status == NotificationLogStatus.SUCCESS)
        acc_cnt = sum(1 for nl in notif_logs if nl.status == NotificationLogStatus.ACCEPTED)
        skip_cnt = sum(1 for nl in notif_logs if nl.status == NotificationLogStatus.SKIPPED)
        unk_cnt = sum(1 for nl in notif_logs if nl.status == NotificationLogStatus.UNKNOWN)
        fail_cnt = sum(1 for nl in notif_logs if nl.status == NotificationLogStatus.FAILED)
        if notif_logs:
            if succ_cnt > 0 or acc_cnt > 0:
                n_outcome = "passed"
                n_outcome_label = (
                    f"确认送达 {succ_cnt} 条"
                    if succ_cnt > 0
                    else f"外部已受理 {acc_cnt} 条"
                )
            elif unk_cnt > 0:
                n_outcome = "warning"
                n_outcome_label = f"结果未知待核对 {unk_cnt} 条"
            elif skip_cnt > 0 and fail_cnt == 0:
                n_outcome = "skipped"
                n_outcome_label = f"策略/免打扰跳过 {skip_cnt} 条"
                no_notification_reason = f"关联故障 {incident.incident_no} 的 {skip_cnt} 条通知均被个人偏好或免打扰策略跳过。"
            else:
                n_outcome = "failed"
                n_outcome_label = f"投递失败 {fail_cnt} 条"
            n_evidence = "recorded"
            parts = []
            if succ_cnt:
                parts.append(f"确认送达 {succ_cnt}")
            if acc_cnt:
                parts.append(f"外部已受理 {acc_cnt}")
            if skip_cnt:
                parts.append(f"策略跳过 {skip_cnt}")
            if unk_cnt:
                parts.append(f"结果未知待核对 {unk_cnt}")
            if fail_cnt:
                parts.append(f"失败 {fail_cnt}")
            n_summary = (
                f"关联故障 {incident.incident_no} 共有 {len(notif_logs)} 条通知审计记录"
                f"（{'，'.join(parts) or '待发送'}）。"
            )
        else:
            # Inspect why no NotificationLog exists on the linked Incident
            n_outcome = "skipped"
            n_evidence = "inferred"
            r_rule = incident.routing_rule
            if r_rule and r_rule.escalation_policy and not r_rule.escalation_policy.is_active:
                no_notification_reason = (
                    f"路由「{r_rule.name}」绑定的升级策略「{r_rule.escalation_policy.name}」已停用，未发送派单通知。"
                )
                n_outcome_label = "升级策略停用跳过"
            elif current_preview and not current_preview.get("notify_channels"):
                no_notification_reason = "命中的路由规则/升级策略未绑定启用中的通知渠道，因此仅建单未发送外部通知。"
                n_outcome_label = "未绑渠道未通知"
            elif incident.snoozed_until:
                no_notification_reason = f"关联故障单已暂停通知至 {_iso(incident.snoozed_until)}。"
                n_outcome_label = "故障暂停通知"
            else:
                no_notification_reason = (
                    "关联故障单暂无通知发送日志（可能处于分组等待窗口 group_wait、全部收件人命中免打扰，"
                    "或后台异步派单任务尚未完成/日志已清理）。"
                )
                n_evidence = "missing"
                n_outcome_label = "暂无通知记录"
            n_summary = no_notification_reason

        n_details = {
            "logs_count": len(notif_logs),
            "success_count": succ_cnt,
            "failed_count": fail_cnt,
            "recent_logs": [
                {
                    "id": nl.id,
                    "channel_name": nl.channel.name if nl.channel else f"渠道 #{nl.channel_id}",
                    "channel_type": nl.channel.channel_type if nl.channel else "",
                    "status": nl.status,
                    "created_at": _iso(nl.created_at),
                    "response_body": (nl.response_body or "")[:200],
                }
                for nl in notif_logs[:8]
            ],
        }

    stages.append(
        {
            "key": "notification",
            "title": "7. 值班触达与通知",
            "outcome": n_outcome,
            "outcome_label": n_outcome_label,
            "evidence_status": n_evidence,
            "summary": n_summary,
            "details": n_details,
        }
    )

    return {
        "alert_id": alert.id,
        "fingerprint": alert.fingerprint,
        "status": alert.status,
        "handling_status": alert.handling_status,
        "has_incident": incident is not None,
        "incident_id": incident.id if incident else None,
        "incident_no": incident.incident_no if incident else "",
        "no_incident_reason": no_incident_reason,
        "no_notification_reason": no_notification_reason,
        "re_routed_after_recovery": bool(re_routed_reasons),
        "re_routed_reasons": re_routed_reasons,
        "stages": stages,
    }
