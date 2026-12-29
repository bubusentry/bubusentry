"""Atomic fingerprint deduplication Upsert + AlertLabel sync + SSE broadcast."""
import logging
from typing import Any

from django.db import transaction

logger = logging.getLogger(__name__)
from django.db.models import F
from django.utils import timezone

from apps.alerts.broadcaster import publish_alert_event
from apps.alerts.flapping import evaluate_flapping_on_transition
from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertHandlingStatus,
    AlertStatus,
    InhibitRule,
    RawEvent,
    RawEventSubItem,
    RawEventSubItemOutcome,
    SilenceRule,
)
from apps.alerts.serializers import AlertSerializer
from apps.alerts.views import sync_alert_labels
from apps.pipeline.locks import fingerprint_lock, sqlite_write_lock


def upsert_alert_from_event(
    integration,
    raw_event: RawEvent | None,
    normalized: dict[str, Any],
    silence_rule: SilenceRule | None = None,
    inhibit_rule: InhibitRule | None = None,
    inhibit_source_alert: Alert | None = None,
    workspace_id_override: int | None = None,
    sub_index: int | None = None,
) -> tuple[Alert, str]:
    """
    Deduplicate and upsert a normalized alert under a per-fingerprint distributed lock:
      - When `(raw_event, sub_index)` is provided, commits `RawEventSubItem(ingested_at=...)` in
        the SAME transaction as Alert upsert so retries after downstream failures never double-count.
      - Runs ONLY fast local DB workflow mutations (`set_severity`, `set_labels`) inside the
        transaction so SSE/outbound/routing see final mutated fields, while deferring external
        side-effect workflow actions, outbound deliveries & AI diagnosis until AFTER both DB
        transaction commit and `fingerprint_lock` release.
    """
    workspace_id = workspace_id_override if workspace_id_override is not None else integration.workspace_id
    fingerprint = normalized["fingerprint"]
    incoming_status = normalized.get("status", AlertStatus.FIRING)
    labels = dict(normalized.get("labels") or {})
    now = timezone.now()

    deferred_wf_log_ids: list[int] = []
    serialized: dict[str, Any] | None = None
    outbound_ctx: dict[str, Any] | None = None
    duplicate_sub_alert: Alert | None = None

    with fingerprint_lock(workspace_id, fingerprint), sqlite_write_lock():
        with transaction.atomic():
            if raw_event is not None and sub_index is not None:
                existing_sub = (
                    RawEventSubItem.objects.select_related("alert")
                    .filter(raw_event=raw_event, sub_index=sub_index, ingested_at__isnull=False)
                    .first()
                )
                if existing_sub is not None and existing_sub.alert is not None:
                    duplicate_sub_alert = existing_sub.alert

            if duplicate_sub_alert is not None:
                return duplicate_sub_alert, "alert.duplicate_sub_item"

            open_alert = (
                Alert.objects.select_related(
                    "integration", "handled_by", "silenced_by_rule", "inhibited_by_rule"
                )
                .filter(
                    workspace_id=workspace_id,
                    fingerprint=fingerprint,
                )
                .exclude(handling_status=AlertHandlingStatus.CLOSED)
                .order_by("-last_fired_at")
                .first()
            )

            if incoming_status == AlertStatus.RESOLVED:
                if open_alert is not None:
                    merged_labels = dict(open_alert.labels_json or {})
                    merged_labels.update(labels)
                    flap = evaluate_flapping_on_transition(
                        workspace_id=workspace_id,
                        prev_status=open_alert.status,
                        incoming_status=AlertStatus.RESOLVED,
                        existing_transitions=open_alert.state_transitions_json,
                        currently_flapping=open_alert.is_flapping,
                        flapping_since=open_alert.flapping_since,
                        now=now,
                    )
                    open_alert.status = AlertStatus.RESOLVED
                    open_alert.resolved_at = now
                    open_alert.labels_json = merged_labels
                    open_alert.is_flapping = flap["is_flapping"]
                    open_alert.flapping_since = flap["flapping_since"]
                    open_alert.state_transitions_json = flap["transitions"]
                    open_alert.save(
                        update_fields=[
                            "status",
                            "resolved_at",
                            "labels_json",
                            "is_flapping",
                            "flapping_since",
                            "state_transitions_json",
                            "updated_at",
                        ]
                    )
                    sync_alert_labels(open_alert, merged_labels)
                    if raw_event is not None:
                        open_alert.raw_events.add(raw_event)
                    AlertActionLog.objects.create(
                        workspace_id=workspace_id,
                        alert=open_alert,
                        actor_name="system",
                        action_type=AlertActionType.AUTO_RESOLVED,
                        comment="监控源上报恢复事件",
                    )
                    if flap["just_detected"]:
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.FLAPPING_DETECTED,
                            comment=(
                                f"在 {flap['policy']['flapping_window_minutes']} 分钟内状态翻转 "
                                f"{flap['transition_count']} 次（阈值 {flap['policy']['flapping_threshold']}），"
                                "已进入抖动保护"
                            ),
                        )
                    elif flap["just_cleared"]:
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.FLAPPING_CLEARED,
                            comment="告警状态已稳定，解除抖动保护",
                        )
                    alert = open_alert
                    event_type = "alert.resolved"
                else:
                    alert = Alert.objects.create(
                        workspace_id=workspace_id,
                        integration=integration,
                        fingerprint=fingerprint,
                        title=normalized["title"],
                        description=normalized.get("description", ""),
                        severity=normalized.get("severity", "P2"),
                        host=normalized.get("host", ""),
                        external_url=normalized.get("external_url", ""),
                        status=AlertStatus.RESOLVED,
                        handling_status=AlertHandlingStatus.CLOSED,
                        closed_at=now,
                        closed_reason="监控源直接上报恢复",
                        is_silenced=silence_rule is not None,
                        silenced_by_rule=silence_rule,
                        labels_json=labels,
                        trigger_count=1,
                        first_fired_at=now,
                        last_fired_at=now,
                        resolved_at=now,
                    )
                    sync_alert_labels(alert, labels)
                    if raw_event is not None:
                        alert.raw_events.add(raw_event)
                    event_type = "alert.resolved"
            else:
                if open_alert is not None:
                    merged_labels = dict(open_alert.labels_json or {})
                    merged_labels.update(labels)
                    flap = evaluate_flapping_on_transition(
                        workspace_id=workspace_id,
                        prev_status=open_alert.status,
                        incoming_status=AlertStatus.FIRING,
                        existing_transitions=open_alert.state_transitions_json,
                        currently_flapping=open_alert.is_flapping,
                        flapping_since=open_alert.flapping_since,
                        now=now,
                    )
                    update_kwargs: dict[str, Any] = {
                        "title": normalized["title"],
                        "description": normalized.get("description", ""),
                        "severity": normalized.get("severity", open_alert.severity),
                        "host": normalized.get("host", open_alert.host),
                        "external_url": normalized.get("external_url", open_alert.external_url),
                        "status": AlertStatus.FIRING,
                        "resolved_at": None,
                        "last_fired_at": now,
                        "labels_json": merged_labels,
                        "is_flapping": flap["is_flapping"],
                        "flapping_since": flap["flapping_since"],
                        "state_transitions_json": flap["transitions"],
                        "trigger_count": F("trigger_count") + 1,
                        "updated_at": now,
                    }
                    unsilenced_prev_rule_name = ""
                    if silence_rule is not None:
                        update_kwargs["is_silenced"] = True
                        update_kwargs["silenced_by_rule"] = silence_rule
                    elif open_alert.is_silenced:
                        unsilenced_prev_rule_name = (
                            open_alert.silenced_by_rule.name if open_alert.silenced_by_rule else ""
                        )
                        update_kwargs["is_silenced"] = False
                        update_kwargs["silenced_by_rule"] = None
                    uninhibited_prev_rule_name = ""
                    if inhibit_rule is not None:
                        update_kwargs["is_inhibited"] = True
                        update_kwargs["inhibited_by_rule"] = inhibit_rule
                        update_kwargs["inhibited_by_alert"] = inhibit_source_alert
                    elif open_alert.is_inhibited:
                        uninhibited_prev_rule_name = (
                            open_alert.inhibited_by_rule.name if open_alert.inhibited_by_rule else ""
                        )
                        update_kwargs["is_inhibited"] = False
                        update_kwargs["inhibited_by_rule"] = None
                        update_kwargs["inhibited_by_alert"] = None

                    Alert.objects.filter(pk=open_alert.pk).update(**update_kwargs)
                    open_alert.refresh_from_db()
                    sync_alert_labels(open_alert, merged_labels)
                    if raw_event is not None:
                        open_alert.raw_events.add(raw_event)
                    if flap["just_detected"]:
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.FLAPPING_DETECTED,
                            comment=(
                                f"在 {flap['policy']['flapping_window_minutes']} 分钟内状态翻转 "
                                f"{flap['transition_count']} 次（阈值 {flap['policy']['flapping_threshold']}），"
                                "已进入抖动保护"
                            ),
                        )
                    elif flap["just_cleared"]:
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.FLAPPING_CLEARED,
                            comment="告警状态已稳定，解除抖动保护",
                        )
                    if unsilenced_prev_rule_name or (
                        "is_silenced" in update_kwargs and update_kwargs["is_silenced"] is False
                    ):
                        reason = (
                            f"静默规则「{unsilenced_prev_rule_name}」已失效，告警再次触发时自动解除静默"
                            if unsilenced_prev_rule_name
                            else "原静默规则已失效，告警再次触发时自动解除静默"
                        )
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.UNSILENCED,
                            comment=reason,
                        )
                    if uninhibited_prev_rule_name or (
                        "is_inhibited" in update_kwargs and update_kwargs["is_inhibited"] is False
                    ):
                        reason = (
                            f"抑制规则「{uninhibited_prev_rule_name}」或源告警已失效，告警再次触发时自动解除抑制"
                            if uninhibited_prev_rule_name
                            else "原抑制条件已失效，告警再次触发时自动解除抑制"
                        )
                        AlertActionLog.objects.create(
                            workspace_id=workspace_id,
                            alert=open_alert,
                            actor_name="system",
                            action_type=AlertActionType.UNINHIBITED,
                            comment=reason,
                        )
                    alert = open_alert
                    event_type = "alert.updated"
                else:
                    alert = Alert.objects.create(
                        workspace_id=workspace_id,
                        integration=integration,
                        fingerprint=fingerprint,
                        title=normalized["title"],
                        description=normalized.get("description", ""),
                        severity=normalized.get("severity", "P2"),
                        host=normalized.get("host", ""),
                        external_url=normalized.get("external_url", ""),
                        status=AlertStatus.FIRING,
                        handling_status=AlertHandlingStatus.UNHANDLED,
                        is_silenced=silence_rule is not None,
                        silenced_by_rule=silence_rule,
                        is_inhibited=inhibit_rule is not None,
                        inhibited_by_rule=inhibit_rule,
                        inhibited_by_alert=inhibit_source_alert,
                        labels_json=labels,
                        trigger_count=1,
                        first_fired_at=now,
                        last_fired_at=now,
                    )
                    sync_alert_labels(alert, labels)
                    if raw_event is not None:
                        alert.raw_events.add(raw_event)
                    if silence_rule:
                        action_type = AlertActionType.SILENCED
                        action_comment = f"命中静默规则「{silence_rule.name}」: {silence_rule.reason}"
                    elif inhibit_rule:
                        action_type = AlertActionType.INHIBITED
                        src_desc = (
                            f"（源告警 #{inhibit_source_alert.id}: {inhibit_source_alert.title[:60]}）"
                            if inhibit_source_alert
                            else ""
                        )
                        action_comment = f"命中抑制规则「{inhibit_rule.name}」{src_desc}"
                    else:
                        action_type = AlertActionType.CREATED
                        source_name = integration.name if integration is not None else "心跳监控"
                        action_comment = f"由接入源「{source_name}」触发创建"
                    AlertActionLog.objects.create(
                        workspace_id=workspace_id,
                        alert=alert,
                        actor_name="system",
                        action_type=action_type,
                        comment=action_comment,
                    )
                    event_type = "alert.created"

            # Commit sub-event ingest idempotency record in the EXACT SAME transaction as Alert upsert
            if raw_event is not None and sub_index is not None:
                RawEventSubItem.objects.update_or_create(
                    raw_event=raw_event,
                    sub_index=sub_index,
                    defaults={
                        "fingerprint": fingerprint[:128],
                        "outcome": RawEventSubItemOutcome.INGESTED,
                        "alert": alert,
                        "ingested_at": now,
                    },
                )

            # Execute inline DB mutations of alert.ingested workflows BEFORE building SSE & outbound snapshots,
            # while deferring external side effects (AI / Outbound / Notification) to post-commit & post-lock.
            if event_type == "alert.created":
                try:
                    from apps.workflows.engine import dispatch_event_workflows
                    from apps.workflows.models import WorkflowExecutionStatus

                    wf_logs = dispatch_event_workflows(
                        workspace_id,
                        "alert.ingested",
                        alert=alert,
                        defer_external=True,
                    )
                    deferred_wf_log_ids = [
                        lg.id for lg in wf_logs if lg.status == WorkflowExecutionStatus.PENDING
                    ]
                except Exception as exc:
                    logger.warning(
                        "Inline alert.ingested workflow evaluation failed for alert #%s: %s",
                        alert.id,
                        exc,
                        exc_info=True,
                    )

            # Re-read final post-workflow Alert state inside transaction before serializing SSE/outbound
            alert = (
                Alert.objects.select_related(
                    "integration",
                    "incident",
                    "handled_by",
                    "silenced_by_rule",
                    "inhibited_by_rule",
                    "inhibited_by_alert",
                )
                .get(pk=alert.pk)
            )
            serialized = AlertSerializer(alert).data
            if event_type in ("alert.created", "alert.resolved"):
                from apps.openplatform.dispatcher import build_alert_event_context, emit_outbound_event

                outbound_ctx = build_alert_event_context(alert)
                # Transactional Outbox (G1): stage PENDING OutboundDelivery rows INSIDE the exact same
                # DB transaction as Alert + RawEventSubItem; emit_outbound_event defers broker wakeup
                # strictly to `transaction.on_commit` (zero network I/O inside transaction).
                if raw_event is not None and sub_index is not None:
                    ev_prefix = f"raw{raw_event.id}_s{sub_index}_{event_type}"
                else:
                    ev_prefix = f"alt{alert.id}_{event_type}_{int(now.timestamp())}"
                emit_outbound_event(
                    workspace_id=workspace_id,
                    event_type=event_type,
                    context=outbound_ctx,
                    resource_type="alert",
                    resource_id=alert.id,
                    event_id_prefix=ev_prefix,
                )

    # All external side effects execute AFTER exiting BOTH DB transaction AND 15s fingerprint_lock
    # (and via transaction.on_commit so an enclosing transaction rollback NEVER emits external calls!)
    def _dispatch_post_commit_effects(
        _wid=workspace_id,
        _et=event_type,
        _payload=serialized,
        _alert_id=alert.id,
        _wf_ids=tuple(deferred_wf_log_ids),
    ):
        if _payload is not None:
            try:
                publish_alert_event(_wid, _et, {"alert": _payload})
            except Exception as exc:
                logger.warning("Post-commit SSE publish failed for alert #%s (%s): %s", _alert_id, _et, exc)
        if _wf_ids:
            try:
                from apps.workflows.tasks import execute_deferred_workflow_task

                for log_id in _wf_ids:
                    execute_deferred_workflow_task.delay(log_id)
            except Exception as exc:
                logger.warning(
                    "Post-commit deferred workflow enqueue failed for alert #%s (logs=%s): %s",
                    _alert_id,
                    _wf_ids,
                    exc,
                )
        if _et == "alert.created":
            try:
                from apps.aiops.engine import maybe_trigger_auto_diagnosis_for_alert

                fresh_alert = Alert.objects.filter(pk=_alert_id).first()
                if fresh_alert is not None:
                    maybe_trigger_auto_diagnosis_for_alert(fresh_alert)
            except Exception as exc:
                logger.warning("Post-commit auto AI diagnosis failed for alert #%s: %s", _alert_id, exc, exc_info=True)

    from apps.common.reliability import schedule_after_commit

    schedule_after_commit(_dispatch_post_commit_effects)

    if event_type == "alert.resolved":
        try:
            from apps.alerts.inhibit import reconcile_inhibited_alerts

            reconcile_inhibited_alerts(
                workspace_id=workspace_id,
                source_alert_id=alert.id,
                reason_hint=f"源告警 #{alert.id} 已自动恢复，自动解除抑制",
            )
        except Exception as exc:
            logger.warning("Failed to reconcile inhibited alerts for resolved alert #%s: %s", alert.id, exc)

    return alert, event_type
