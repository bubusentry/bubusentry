"""Incident SSE broadcasts, durable initial escalation enqueueing, transactional outbound events, and IM lifecycle notifications."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.alerts.broadcaster import publish_alert_event
from apps.alerts.models import Alert
from apps.notifications.models import NotificationChannel

from .models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentTimeline,
    RoutingRule,
    TimelineActorType,
    TimelineEventType,
    TopologyCrossTeamPolicy,
)
from .routing_decision import _actor_name, resolve_routing_rule_targets

logger = logging.getLogger(__name__)


def _broadcast_incident(incident: Incident, event_type: str):
    from .serializers import IncidentSerializer

    refreshed = (
        Incident.objects.select_related("team", "assignee", "escalation_policy", "routing_rule")
        .get(pk=incident.pk)
    )
    payload = IncidentSerializer(refreshed).data
    publish_alert_event(refreshed.workspace_id, event_type, {"incident": payload})


def _broadcast_alert_updated(alert_id: int):
    from apps.alerts.serializers import AlertSerializer

    refreshed = (
        Alert.objects.select_related(
            "integration", "incident", "handled_by", "silenced_by_rule", "inhibited_by_rule"
        )
        .filter(pk=alert_id)
        .first()
    )
    if refreshed is not None:
        publish_alert_event(
            refreshed.workspace_id,
            "alert.updated",
            {"alert": AlertSerializer(refreshed).data},
        )


def _enqueue_incident_initial_dispatch(incident: Incident, *, wait_seconds: int = 0) -> IncidentEscalationExecution:
    """
    Persist a durable PENDING `IncidentEscalationExecution` inside the active transaction so a
    broker outage on commit can NEVER orphan an incident without initial dispatch (#02), then
    schedule `dispatch_incident_initial.apply_async(...)` safely inside `transaction.on_commit`.
    """
    now = timezone.now()
    wait_sec = max(0, int(wait_seconds or 0))
    epoch = int(incident.escalation_epoch or 1)
    if incident.escalation_policy_id:
        first_step_order = (
            incident.escalation_policy.steps.order_by("step_order").values_list("step_order", flat=True).first()
            or 1
        )
    else:
        first_step_order = 0

    exec_row, _ = IncidentEscalationExecution.objects.get_or_create(
        incident=incident,
        escalation_epoch=epoch,
        repeat_round=0,
        step_order=first_step_order,
        defaults={
            "workspace_id": incident.workspace_id,
            "is_initial_dispatch": True,
            "status": EscalationExecutionStatus.PENDING,
            "due_at": now + timedelta(seconds=wait_sec),
            "attempt_count": 0,
        },
    )

    from apps.common.reliability import schedule_after_commit

    def _schedule_on_commit(
        inc_id: int = incident.id,
        ep: int = epoch,
        w: int = wait_sec,
        exec_id: int = exec_row.id,
    ):
        from apps.pipeline.tasks import dispatch_incident_initial

        dispatch_incident_initial.apply_async(args=[inc_id, ep], countdown=w)
        IncidentEscalationExecution.objects.filter(
            pk=exec_id, enqueued_at__isnull=True
        ).update(enqueued_at=timezone.now())

    schedule_after_commit(_schedule_on_commit)
    return exec_row


def _emit_incident_outbound(
    incident: Incident,
    event_type: str,
    actor=None,
    meta: dict[str, Any] | None = None,
    *,
    raise_on_error: bool = False,
    persist_outbound_in_tx: bool = False,
    event_id_prefix: str = "",
):
    """
    Transactional incident event emitter (#03 + #05):
      - Inline workflow mutations (`set_severity`, `set_labels`) execute inside the active DB tx and
        persist external workflow steps as `WorkflowExecutionLog(status=PENDING)` in the same tx.
      - External side effects (deferred workflows, outbound connectors, auto-AI diagnosis) run
        STRICTLY inside `transaction.on_commit` so any transaction rollback leaks ZERO external calls.
      - When `persist_outbound_in_tx=True` (used by durable `emit_pending_escalation_event`),
        `OutboundDelivery(PENDING)` rows are ALSO created inside the caller's tx (with deterministic
        `event_id_prefix` dedup) so downstream intents commit atomically with the emitted marker.
    """
    try:
        from apps.openplatform.dispatcher import build_incident_event_context, emit_outbound_event

        refreshed = (
            Incident.objects.select_related("workspace", "team", "assignee")
            .filter(pk=incident.pk)
            .first()
        )
        if not refreshed:
            return

        pending_wf_log_ids: list[int] = []
        if event_type in ("incident.created", "incident.acknowledged", "incident.resolved", "incident.escalated"):
            try:
                from apps.workflows.engine import dispatch_event_workflows
                from apps.workflows.models import WorkflowExecutionStatus

                wf_logs = dispatch_event_workflows(
                    refreshed.workspace_id,
                    event_type,
                    incident=refreshed,
                    actor=actor,
                    defer_external=True,
                    dedup_key=event_id_prefix,
                    raise_on_error=raise_on_error,
                )
                pending_wf_log_ids = [
                    lg.id for lg in wf_logs if lg.status == WorkflowExecutionStatus.PENDING
                ]
                if wf_logs:
                    refreshed.refresh_from_db()
                    incident.severity = refreshed.severity
                    incident.labels_json = refreshed.labels_json
            except Exception:
                logger.exception(
                    "Failed to dispatch inline/deferred workflows for incident #%s (%s)",
                    refreshed.id,
                    event_type,
                )
                if raise_on_error:
                    raise

        ctx = build_incident_event_context(refreshed, actor=actor, meta=meta)
        ws_id = refreshed.workspace_id
        inc_id = refreshed.id

        emit_outbound_event(
            workspace_id=ws_id,
            event_type=event_type,
            context=ctx,
            resource_type="incident",
            resource_id=inc_id,
            event_id_prefix=event_id_prefix,
        )

        def _run_post_commit(
            _inc_id: int = inc_id,
            _ev: str = event_type,
            _wf_ids: list[int] = pending_wf_log_ids,
        ):
            if _wf_ids:
                from apps.workflows.tasks import execute_deferred_workflow_task

                for lid in _wf_ids:
                    try:
                        execute_deferred_workflow_task.delay(lid)
                    except Exception as exc:
                        logger.warning(
                            "Failed to enqueue deferred WorkflowExecutionLog #%s (recoverable by Beat): %s",
                            lid,
                            exc,
                        )
            if _ev == "incident.created":
                try:
                    from apps.aiops.engine import maybe_trigger_auto_diagnosis_for_incident

                    fresh_inc = Incident.objects.filter(pk=_inc_id).first()
                    if fresh_inc is not None:
                        maybe_trigger_auto_diagnosis_for_incident(fresh_inc)
                except Exception as exc:
                    logger.warning(
                        "Post-commit auto AI diagnosis failed for incident #%s: %s",
                        _inc_id,
                        exc,
                        exc_info=True,
                    )

        from apps.common.reliability import schedule_after_commit

        schedule_after_commit(_run_post_commit)
    except Exception:
        logger.exception(
            "_emit_incident_outbound failed for incident #%s (%s)",
            getattr(incident, "pk", None),
            event_type,
        )
        raise


def emit_pending_escalation_event(exec_row_id: int) -> bool:
    """
    Atomically emit a pending `incident.escalated` event for a completed escalation execution (#05):
      - Locks the execution row and verifies `escalated_event_pending=True` & `escalated_event_emitted_at IS NULL`.
      - Persists all downstream workflow (`PENDING`) & outbound (`PENDING`) intents in the SAME transaction
        using a deterministic dedup prefix BEFORE stamping `escalated_event_emitted_at` and clearing pending.
      - Any error rolls back the entire transaction so Beat recovery deterministically retries ONLY event
        dispatch without ever re-sending IM channels.
    """
    from . import service as _inc_service

    with transaction.atomic():
        exec_row = (
            IncidentEscalationExecution.objects.select_for_update()
            .select_related("incident")
            .filter(
                pk=exec_row_id,
                escalated_event_pending=True,
                escalated_event_emitted_at__isnull=True,
            )
            .first()
        )
        if exec_row is None:
            return False

        dedup_prefix = (
            f"esc_{exec_row.incident_id}_e{exec_row.escalation_epoch}"
            f"_r{exec_row.repeat_round}_L{exec_row.step_order}"
        )
        _inc_service._emit_incident_outbound(
            exec_row.incident,
            "incident.escalated",
            meta={
                "step_order": exec_row.step_order,
                "repeat_round": exec_row.repeat_round,
                "epoch": exec_row.escalation_epoch,
            },
            raise_on_error=True,
            persist_outbound_in_tx=True,
            event_id_prefix=dedup_prefix,
        )
        exec_row.escalated_event_pending = False
        exec_row.escalated_event_emitted_at = timezone.now()
        exec_row.save(update_fields=["escalated_event_pending", "escalated_event_emitted_at", "updated_at"])
        return True


def _dispatch_cross_team_topology_notification(
    incident_id: int,
    incoming_rule_id: int,
    alert_id: int,
    topology_path: str,
):
    """Best-effort supplementary notification to incoming rule's targets under `merge_notify_both` (S15-02)."""
    try:
        from apps.notifications.dispatcher import (
            build_incident_notification_context,
            dispatch_channel_notification,
        )

        inc = (
            Incident.objects.select_related("routing_rule", "team", "assignee")
            .filter(pk=incident_id)
            .first()
        )
        incoming_rule = (
            RoutingRule.objects.select_related("escalation_policy", "target_schedule", "target_team")
            .filter(pk=incoming_rule_id)
            .first()
        )
        if not inc or not incoming_rule:
            return

        _, _, recipients, channel_ids = resolve_routing_rule_targets(incoming_rule)
        if not channel_ids:
            return

        channels = list(
            NotificationChannel.objects.filter(
                workspace_id=inc.workspace_id, id__in=set(channel_ids), is_active=True
            )
        )
        if not channels:
            return

        comment = (
            f"跨团队拓扑协同提醒：告警 #{alert_id} 命中规则「{incoming_rule.name}」，"
            f"通过拓扑路径（{topology_path}）并入已有故障 {inc.incident_no}"
            f"（当前负责人：{_actor_name(inc.assignee) if inc.assignee else '待认领'}）"
        )
        ctx = build_incident_notification_context(
            inc,
            event_type="incident.topology_linked",
            actor_name="system",
            action_comment=comment,
        )
        sent_channels: list[str] = []
        for ch in channels:
            log = dispatch_channel_notification(
                ch,
                context=ctx,
                recipients=recipients,
                incident=inc,
                schedule_retry=False,
            )
            if log is not None:
                sent_channels.append(ch.name)
        if sent_channels:
            IncidentTimeline.objects.create(
                incident=inc,
                actor_type=TimelineActorType.SYSTEM,
                actor_name="system",
                event_type=TimelineEventType.NOTIFIED,
                content=(
                    f"已向跨团队规则「{incoming_rule.name}」协同通知渠道"
                    f"（{'、'.join(sent_channels)}）发送拓扑归并通知"
                ),
                meta={
                    "alert_id": alert_id,
                    "incoming_rule_id": incoming_rule.id,
                    "channels": sent_channels,
                    "recipients": [_actor_name(u) for u in recipients],
                    "topology_cross_team_policy": TopologyCrossTeamPolicy.MERGE_NOTIFY_BOTH,
                },
            )
    except Exception:
        logger.warning(
            "Cross-team topology notification failed for incident #%s rule #%s",
            incident_id,
            incoming_rule_id,
            exc_info=True,
        )


def _dispatch_lifecycle_notification(
    incident_id: int,
    event_type: str,
    actor_label: str,
    comment: str = "",
):
    """Best-effort IM sync notification on ack / resolve when enabled on the incident's RoutingRule."""
    inc = None
    try:
        from apps.notifications.dispatcher import (
            build_incident_notification_context,
            dispatch_channel_notification,
        )
        from apps.notifications.models import NotificationLog

        inc = (
            Incident.objects.select_related(
                "routing_rule", "routing_rule__target_schedule", "routing_rule__escalation_policy", "assignee"
            )
            .filter(pk=incident_id)
            .first()
        )
        if not inc or not inc.routing_rule:
            return
        rule = inc.routing_rule
        if event_type == "incident.acknowledged" and not rule.notify_on_ack:
            return
        if event_type == "incident.resolved" and not rule.notify_on_resolve:
            return

        channel_ids = list(
            NotificationLog.objects.filter(incident=inc, channel__isnull=False)
            .values_list("channel_id", flat=True)
            .distinct()
        )
        if not channel_ids:
            _, _, _, channel_ids = resolve_routing_rule_targets(rule)
        if not channel_ids:
            return

        channels = list(
            NotificationChannel.objects.filter(
                workspace_id=inc.workspace_id, id__in=set(channel_ids), is_active=True
            )
        )
        if not channels:
            return

        ctx = build_incident_notification_context(
            inc,
            event_type=event_type,
            actor_name=actor_label,
            action_comment=comment,
        )
        recipients = [inc.assignee] if inc.assignee else []
        for ch in channels:
            dispatch_channel_notification(
                ch,
                context=ctx,
                recipients=recipients,
                incident=inc,
                schedule_retry=False,
            )
    except Exception as exc:
        logger.warning(
            "Lifecycle notification dispatch failed for incident #%s (%s): %s",
            getattr(inc, "pk", None) or incident_id,
            event_type,
            exc,
        )
