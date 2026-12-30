"""Incident grouping, routing entrypoints, label/number helpers, and unified service facade.

Modularized into:
  - `routing_decision.py`: rule matching, target resolution, grouping/topology correlation & Dry-Run preview
  - `outbound.py`: SSE broadcasts, durable escalation dispatch enqueue, transactional outbox & IM lifecycle notifications
  - `commands.py`: single-owner Incident write commands (Gate 9)
"""
from __future__ import annotations

from datetime import timedelta
import logging
import math
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus
from apps.notifications.models import NotificationChannel
from apps.pipeline.locks import fingerprint_lock

from .models import (
    Incident,
    IncidentLabel,
    IncidentStatus,
    IncidentTimeline,
    TimelineActorType,
    TimelineEventType,
    TopologyCrossTeamPolicy,
)
from .outbound import (  # noqa: F401 - re-exported & patchable by callers/tests
    _broadcast_alert_updated,
    _broadcast_incident,
    _dispatch_cross_team_topology_notification,
    _dispatch_lifecycle_notification,
    _emit_incident_outbound,
    _enqueue_incident_initial_dispatch,
    emit_pending_escalation_event,
)
from .routing_decision import (  # noqa: F401 - re-exported for callers/tests
    _actor_name,
    _is_cross_route_or_cross_team,
    _resolve_initial_target,
    _rule_matches_calendar,
    _serialize_incident_ref,
    compute_group_key,
    match_routing_rule,
    preview_routing_decision,
    resolve_incident_grouping_target,
    resolve_routing_rule_targets,
)

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}


def sync_incidents_alert_counts(
    incident_ids: list[int] | set[int],
    *,
    workspace_id: int | None = None,
) -> int:
    """Recompute `Incident.alert_count` from live `Alert` rows in a single aggregate query."""
    clean_ids = sorted({int(i) for i in (incident_ids or []) if i})
    if not clean_ids:
        return 0
    from django.db.models import Count

    count_qs = Alert.objects.filter(incident_id__in=clean_ids)
    if workspace_id is not None:
        count_qs = count_qs.filter(workspace_id=workspace_id)
    counts_by_inc = {
        row["incident_id"]: int(row["cnt"])
        for row in count_qs.values("incident_id").annotate(cnt=Count("id"))
    }
    now = timezone.now()
    inc_qs = Incident.objects.filter(pk__in=clean_ids)
    if workspace_id is not None:
        inc_qs = inc_qs.filter(workspace_id=workspace_id)
    updated = 0
    for inc_id, old_cnt in inc_qs.values_list("id", "alert_count"):
        real_cnt = counts_by_inc.get(inc_id, 0)
        if int(old_cnt or 0) != real_cnt:
            Incident.objects.filter(pk=inc_id).update(alert_count=real_cnt, updated_at=now)
            updated += 1
    return updated


def sync_incident_labels(incident: Incident, labels: dict[str, str]):
    clean = {
        str(k).strip()[:64]: str(v).strip()[:255]
        for k, v in (labels or {}).items()
        if v is not None and str(k).strip()
    }
    IncidentLabel.objects.filter(incident=incident).delete()
    if clean:
        IncidentLabel.objects.bulk_create(
            [
                IncidentLabel(
                    workspace_id=incident.workspace_id,
                    incident=incident,
                    label_key=k,
                    label_value=v,
                )
                for k, v in clean.items()
            ]
        )


def generate_incident_no(force_random: bool = False) -> str:
    today = timezone.localtime(timezone.now()).strftime("%Y%m%d")
    prefix = f"INC-{today}-"
    if force_random:
        return f"{prefix}{uuid.uuid4().hex[:6].upper()}"
    latest = (
        Incident.objects.filter(incident_no__startswith=prefix)
        .order_by("-incident_no")
        .values_list("incident_no", flat=True)
        .first()
    )
    next_seq = 1
    if latest:
        tail = latest[len(prefix) :]
        if tail.isdigit():
            next_seq = int(tail) + 1
        else:
            next_seq = Incident.objects.filter(incident_no__startswith=prefix).count() + 1
    candidate = f"{prefix}{next_seq:04d}"
    while Incident.objects.filter(incident_no=candidate).exists():
        candidate = f"{prefix}{uuid.uuid4().hex[:6].upper()}"
    return candidate


def _create_incident_with_unique_no(**kwargs) -> Incident:
    """Create an Incident inside an isolated savepoint, retrying strictly on incident_no collisions."""
    for attempt in range(1, 9):
        candidate_no = generate_incident_no(force_random=(attempt > 3))
        try:
            with transaction.atomic():
                return Incident.objects.create(incident_no=candidate_no, **kwargs)
        except IntegrityError as exc:
            err_lower = str(exc).lower()
            is_no_collision = (
                "incident_no" in err_lower
                or "unique" in err_lower
                or Incident.objects.filter(incident_no=candidate_no).exists()
            )
            if not is_no_collision or attempt == 8:
                raise
    raise IntegrityError("无法分配唯一故障单号，请稍后重试。")


def maybe_auto_resolve_incident_for_alert(alert: Alert) -> Incident | None:
    """Shared auto-resolve check when an Alert transitions to RESOLVED (from source OR stale auto-resolve)."""
    if not alert.incident_id:
        return None
    inc = Incident.objects.select_related("routing_rule").filter(pk=alert.incident_id).first()
    if (
        inc
        and inc.status != IncidentStatus.RESOLVED
        and inc.routing_rule
        and inc.routing_rule.auto_resolve_on_alerts_resolved
    ):
        still_firing = Alert.objects.filter(incident=inc, status=AlertStatus.FIRING).exists()
        if not still_firing:
            resolve_incident(
                inc,
                actor=None,
                comment="关联告警已全部自动恢复，系统自动解决故障单",
                sync_close_alerts=False,
            )
    return inc


def route_and_group_alert(alert: Alert) -> tuple[Incident | None, bool]:
    """
    Route an active, unsilenced, uninhibited firing Alert into a new, reopened, or existing open Incident.
    Also handles auto-resolving an Incident when all linked Alerts are resolved (if enabled on rule).
    Returns (incident, created).
    """
    if alert.is_silenced or alert.is_inhibited:
        return None, False

    if alert.status == AlertStatus.RESOLVED:
        inc = maybe_auto_resolve_incident_for_alert(alert)
        return inc, False

    if alert.handling_status == AlertHandlingStatus.CLOSED:
        return None, False

    if alert.is_flapping:
        from apps.workspace.policy import get_workspace_alert_policy

        ws_policy = get_workspace_alert_policy(alert.workspace_id)
        if ws_policy.get("flapping_suppress_notifications", True):
            return None, False

    event_dict = {
        "title": alert.title,
        "description": alert.description,
        "severity": alert.severity,
        "status": alert.status,
        "host": alert.host,
        "fingerprint": alert.fingerprint,
        "labels": alert.labels_json or {},
    }
    rule = match_routing_rule(alert.workspace_id, event_dict)
    if rule is None:
        return None, False

    group_key = compute_group_key(alert.workspace_id, rule, event_dict)
    now = timezone.now()

    with fingerprint_lock(alert.workspace_id, f"grp:{group_key}"):
        for attempt in range(3):
            result = _execute_route_grouping_attempt(
                alert,
                rule,
                event_dict,
                group_key=group_key,
                now=now,
                allow_retry=(attempt < 2),
            )
            if result is not _RETRY_GROUPING:
                return result
    return None, False


_RETRY_GROUPING = object()


def _execute_route_grouping_attempt(
    alert: Alert,
    rule,
    event_dict: dict,
    *,
    group_key: str,
    now,
    allow_retry: bool,
):
    from .commands import _find_active_migrated_into

    with transaction.atomic():
        grouping = resolve_incident_grouping_target(
            alert.workspace_id,
            rule,
            event_dict,
            group_key=group_key,
            exclude_alert_id=alert.id,
            now=now,
        )
        decision = grouping["decision"]
        open_inc = grouping["target_incident"] if decision in ("merge_by_group_key", "merge_by_topology") else None
        topo_match = grouping["topo_match"] if decision in ("merge_by_topology", "create_new_linked") else None
        linked_inc = grouping.get("linked_incident") if decision == "create_new_linked" else None
        notify_both_teams = bool(grouping.get("notify_both_teams"))

        if open_inc is not None:
            locked_open = (
                Incident.objects.select_for_update()
                .filter(pk=open_inc.id, workspace_id=alert.workspace_id)
                .first()
            )
            if (
                locked_open is None
                or locked_open.status == IncidentStatus.RESOLVED
                or locked_open.id in _find_active_migrated_into({locked_open.id: locked_open})
            ):
                if allow_retry:
                    return _RETRY_GROUPING
                open_inc = None
            else:
                open_inc = locked_open

        if open_inc is not None:
            prev_incident_id = alert.incident_id
            is_new_link = prev_incident_id != open_inc.id
            if is_new_link:
                alert.incident = open_inc
                alert.save(update_fields=["incident", "updated_at"])
                if prev_incident_id and prev_incident_id != open_inc.id:
                    sync_incidents_alert_counts([prev_incident_id], workspace_id=alert.workspace_id)

            merged_labels = dict(open_inc.labels_json or {})
            merged_labels.update(alert.labels_json or {})

            new_sev = open_inc.severity
            if SEVERITY_RANK.get(alert.severity, 9) < SEVERITY_RANK.get(open_inc.severity, 9):
                new_sev = alert.severity

            open_inc.alert_count = Alert.objects.filter(incident=open_inc).count()
            open_inc.severity = new_sev
            open_inc.labels_json = merged_labels
            if is_new_link:
                open_inc.pending_group_alerts = (open_inc.pending_group_alerts or 0) + 1
            open_inc.save(
                update_fields=[
                    "alert_count",
                    "severity",
                    "labels_json",
                    "pending_group_alerts",
                    "updated_at",
                ]
            )
            sync_incident_labels(open_inc, merged_labels)

            if is_new_link:
                if topo_match is not None:
                    tl_content = (
                        f"拓扑关联归并告警 #{alert.id}: [{alert.severity}] {alert.title} "
                        f"（依赖路径: {topo_match['path']}）"
                        + (
                            f"；按跨团队策略已触发规则「{rule.name}」协同通知"
                            if notify_both_teams
                            else ""
                        )
                    )
                    tl_meta = {
                        "alert_id": alert.id,
                        "topology_correlated": True,
                        "topology_path": topo_match["path"],
                        "topology_hops": topo_match["hops"],
                        "topology_cross_team_policy": grouping.get("topology_cross_team_policy"),
                        "cross_team_detected": bool(grouping.get("cross_team_detected")),
                        "incoming_rule_id": rule.id,
                        "incoming_rule_name": rule.name,
                        "notify_both_teams": notify_both_teams,
                    }
                else:
                    tl_content = f"聚合归并告警 #{alert.id}: [{alert.severity}] {alert.title}"
                    tl_meta = {"alert_id": alert.id}
                IncidentTimeline.objects.create(
                    incident=open_inc,
                    actor_type=TimelineActorType.SYSTEM,
                    actor_name="system",
                    event_type=TimelineEventType.GROUPED,
                    content=tl_content,
                    meta=tl_meta,
                )
                if notify_both_teams and topo_match is not None:
                    from apps.common.reliability import schedule_after_commit

                    schedule_after_commit(
                        _dispatch_cross_team_topology_notification,
                        open_inc.id,
                        rule.id,
                        alert.id,
                        topo_match["path"],
                    )
                interval_sec = int(rule.group_interval_seconds or 0)
                if interval_sec > 0 and (
                    not open_inc.snoozed_until or open_inc.snoozed_until <= now
                ):
                    from apps.incidents.models import (
                        EscalationExecutionStatus,
                        IncidentEscalationExecution,
                    )
                    from apps.pipeline.tasks import dispatch_incident_group_summary

                    last_ts = open_inc.last_group_notified_at or open_inc.last_notified_at
                    should_enqueue_summary = True
                    countdown = 0
                    if last_ts is None:
                        has_uncompleted_initial = IncidentEscalationExecution.objects.filter(
                            incident_id=open_inc.id,
                            escalation_epoch=int(open_inc.escalation_epoch or 1),
                            is_initial_dispatch=True,
                            status__in=[
                                EscalationExecutionStatus.PENDING,
                                EscalationExecutionStatus.RUNNING,
                                EscalationExecutionStatus.FAILED,
                                EscalationExecutionStatus.PARTIAL,
                                EscalationExecutionStatus.UNKNOWN,
                            ],
                        ).exists()
                        if has_uncompleted_initial:
                            should_enqueue_summary = False
                        else:
                            countdown = interval_sec
                    else:
                        elapsed = (now - last_ts).total_seconds()
                        if elapsed >= interval_sec:
                            countdown = 0
                        else:
                            countdown = max(1, int(math.ceil(interval_sec - elapsed)))
                    if should_enqueue_summary and (
                        not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False) or countdown == 0
                    ):
                        from apps.common.reliability import schedule_after_commit

                        schedule_after_commit(
                            dispatch_incident_group_summary.apply_async,
                            args=[open_inc.id],
                            countdown=countdown,
                        )
            transaction.on_commit(lambda i=open_inc: _broadcast_incident(i, "incident.updated"))
            if is_new_link:
                transaction.on_commit(lambda aid=alert.id: _broadcast_alert_updated(aid))
            return open_inc, False

        # Check reopen window for recently resolved Incident with the same group_key
        reopen_mins = int(rule.reopen_window_minutes or 0)
        if reopen_mins > 0:
            cutoff = now - timedelta(minutes=reopen_mins)
            recent_resolved = (
                grouping["target_incident"]
                if decision == "reopen_recent" and grouping.get("target_incident") is not None
                else (
                    Incident.objects.select_related("routing_rule", "escalation_policy", "team", "assignee")
                    .filter(
                        workspace_id=alert.workspace_id,
                        group_key=group_key,
                        status=IncidentStatus.RESOLVED,
                        resolved_at__gte=cutoff,
                    )
                    .order_by("-resolved_at")
                    .first()
                )
            )
            if recent_resolved is not None:
                locked_recent = (
                    Incident.objects.select_for_update()
                    .filter(pk=recent_resolved.id, workspace_id=alert.workspace_id)
                    .first()
                )
                if (
                    locked_recent is None
                    or locked_recent.status != IncidentStatus.RESOLVED
                    or locked_recent.resolved_at is None
                    or locked_recent.resolved_at < cutoff
                ):
                    if allow_retry:
                        return _RETRY_GROUPING
                    recent_resolved = None
                else:
                    recent_resolved = locked_recent
            if recent_resolved is not None:
                prev_incident_id = alert.incident_id
                alert.incident = recent_resolved
                alert.save(update_fields=["incident", "updated_at"])
                if prev_incident_id and prev_incident_id != recent_resolved.id:
                    sync_incidents_alert_counts([prev_incident_id], workspace_id=alert.workspace_id)
                merged_labels = dict(recent_resolved.labels_json or {})
                merged_labels.update(alert.labels_json or {})
                new_sev = recent_resolved.severity
                if SEVERITY_RANK.get(alert.severity, 9) < SEVERITY_RANK.get(recent_resolved.severity, 9):
                    new_sev = alert.severity
                recent_resolved.status = IncidentStatus.TRIGGERED
                recent_resolved.resolved_at = None
                recent_resolved.mttr_seconds = None
                recent_resolved.snoozed_until = None
                recent_resolved.current_escalation_level = 0
                recent_resolved.escalation_repeat_count = 0
                recent_resolved.escalation_epoch = int(recent_resolved.escalation_epoch or 1) + 1
                recent_resolved.severity = new_sev
                recent_resolved.labels_json = merged_labels
                recent_resolved.alert_count = Alert.objects.filter(incident=recent_resolved).count()
                recent_resolved.save(
                    update_fields=[
                        "status",
                        "resolved_at",
                        "mttr_seconds",
                        "snoozed_until",
                        "current_escalation_level",
                        "escalation_repeat_count",
                        "escalation_epoch",
                        "severity",
                        "labels_json",
                        "alert_count",
                        "updated_at",
                    ]
                )
                sync_incident_labels(recent_resolved, merged_labels)
                IncidentTimeline.objects.create(
                    incident=recent_resolved,
                    actor_type=TimelineActorType.SYSTEM,
                    actor_name="system",
                    event_type=TimelineEventType.REOPENED,
                    content=f"在 {reopen_mins} 分钟重开窗口内同组告警再次触发，自动重开故障单 (#{alert.id})",
                    meta={"alert_id": alert.id, "reopen_window_minutes": reopen_mins},
                )
                transaction.on_commit(
                    lambda i=recent_resolved: _broadcast_incident(i, "incident.updated")
                )
                transaction.on_commit(lambda aid=alert.id: _broadcast_alert_updated(aid))
                # QA19-03: Align automatic reopen post-commit linkage with manual reopen_incident
                from apps.incidents.warroom_linkage import enqueue_incident_reopened_warroom_linkage
                from apps.notifications.card_sync import enqueue_incident_card_sync

                enqueue_incident_reopened_warroom_linkage(recent_resolved.id)
                enqueue_incident_card_sync(recent_resolved.id, recent_resolved.workspace_id)
                _enqueue_incident_initial_dispatch(recent_resolved, wait_seconds=0)
                return recent_resolved, False

        if linked_inc is not None and topo_match is not None:
            locked_linked = (
                Incident.objects.select_for_update()
                .filter(pk=linked_inc.id, workspace_id=alert.workspace_id)
                .first()
            )
            if (
                locked_linked is None
                or locked_linked.status == IncidentStatus.RESOLVED
                or locked_linked.id in _find_active_migrated_into({locked_linked.id: locked_linked})
            ):
                if allow_retry:
                    return _RETRY_GROUPING
                linked_inc = None
            else:
                linked_inc = locked_linked

        # Create new Incident
        primary_assignee, team, _ = _resolve_initial_target(rule)
        inc = _create_incident_with_unique_no(
            workspace_id=alert.workspace_id,
            group_key=group_key,
            routing_rule=rule,
            title=alert.title,
            description=alert.description,
            severity=alert.severity,
            status=IncidentStatus.TRIGGERED,
            team=team,
            assignee=primary_assignee,
            escalation_policy=rule.escalation_policy,
            current_escalation_level=0,
            escalation_repeat_count=0,
            escalation_epoch=1,
            labels_json=dict(alert.labels_json or {}),
            alert_count=1,
            triggered_at=now,
        )
        alert.incident = inc
        alert.save(update_fields=["incident", "updated_at"])
        sync_incident_labels(inc, inc.labels_json)
        IncidentTimeline.objects.create(
            incident=inc,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.CREATED,
            content=(
                f"命中路由规则「{rule.name}」创建故障单，分派给 "
                f"{_actor_name(primary_assignee) if primary_assignee else '待认领'}"
            ),
            meta={"routing_rule_id": rule.id, "alert_id": alert.id},
        )
        if linked_inc is not None and topo_match is not None:
            IncidentTimeline.objects.create(
                incident=inc,
                actor_type=TimelineActorType.SYSTEM,
                actor_name="system",
                event_type=TimelineEventType.GROUPED,
                content=(
                    f"拓扑关联到跨团队故障 {linked_inc.incident_no}（{linked_inc.title}，"
                    f"依赖路径: {topo_match['path']}）；按策略「仅关联不合并」独立建单并保留各自负责人"
                ),
                meta={
                    "alert_id": alert.id,
                    "topology_correlated": True,
                    "topology_linked_only": True,
                    "topology_cross_team_policy": TopologyCrossTeamPolicy.LINK_ONLY,
                    "linked_incident_id": linked_inc.id,
                    "linked_incident_no": linked_inc.incident_no,
                    "topology_path": topo_match["path"],
                    "topology_hops": topo_match["hops"],
                },
            )
            IncidentTimeline.objects.create(
                incident=linked_inc,
                actor_type=TimelineActorType.SYSTEM,
                actor_name="system",
                event_type=TimelineEventType.GROUPED,
                content=(
                    f"检测到拓扑关联的新建跨团队故障 {inc.incident_no}（{inc.title}，"
                    f"负责人: {_actor_name(primary_assignee) if primary_assignee else '待认领'}，"
                    f"依赖路径: {topo_match['path']}）；已双向互链"
                ),
                meta={
                    "alert_id": alert.id,
                    "topology_correlated": True,
                    "topology_linked_only": True,
                    "topology_cross_team_policy": TopologyCrossTeamPolicy.LINK_ONLY,
                    "linked_incident_id": inc.id,
                    "linked_incident_no": inc.incident_no,
                    "topology_path": topo_match["path"],
                    "topology_hops": topo_match["hops"],
                },
            )
            transaction.on_commit(lambda li=linked_inc: _broadcast_incident(li, "incident.updated"))

        wait_sec = int(rule.group_wait_seconds or 0)
        transaction.on_commit(lambda i=inc: _broadcast_incident(i, "incident.created"))
        _emit_incident_outbound(inc, "incident.created")
        transaction.on_commit(lambda aid=alert.id: _broadcast_alert_updated(aid))
        _enqueue_incident_initial_dispatch(inc, wait_seconds=wait_sec)

        if rule.auto_warroom_enabled:
            allowed_sevs = [str(s).upper() for s in (rule.auto_warroom_severities or []) if str(s).strip()]
            if not allowed_sevs or inc.severity in allowed_sevs:
                ch_id = rule.auto_warroom_channel_id

                def _launch_auto_warroom(inc_id: int = inc.id, channel_id: int | None = ch_id):
                    try:
                        from .warroom import create_incident_warroom

                        fresh_inc = Incident.objects.filter(pk=inc_id).first()
                        if not fresh_inc or fresh_inc.status == IncidentStatus.RESOLVED:
                            return
                        if channel_id:
                            from apps.notifications.plugins import channel_plugin_registry

                            ch = NotificationChannel.objects.filter(
                                pk=channel_id, workspace_id=fresh_inc.workspace_id, is_active=True
                            ).first()
                            if ch is None:
                                logger.warning(
                                    "Auto-warroom skipped for incident #%s: channel #%s missing or inactive",
                                    inc_id,
                                    channel_id,
                                )
                                return
                            plugin = channel_plugin_registry.get_or_none(ch.channel_type)
                            if plugin is None or not plugin.has_capability("warroom"):
                                logger.warning(
                                    "Auto-warroom skipped for incident #%s: channel #%s (%s) lacks warroom capability",
                                    inc_id,
                                    channel_id,
                                    ch.channel_type,
                                )
                                return
                        else:
                            ch = None
                        create_incident_warroom(fresh_inc, channel=ch)
                    except Exception:
                        logger.exception("Auto-warroom launch failed for incident #%s", inc_id)

                transaction.on_commit(_launch_auto_warroom)
        return inc, True


from .commands import (  # noqa: E402, F401
    ack_incident,
    add_incident_comment,
    attach_alerts_to_incident,
    batch_execute_incident_action,
    create_manual_incident,
    merge_incidents,
    reassign_incident,
    reopen_incident,
    resolve_incident,
    set_incident_labels,
    snooze_incident,
    unack_incident,
    update_incident_details,
    wake_incident,
)
