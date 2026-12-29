"""
Authoritative Incident Domain Command Service (S18.6-02).

Single execution entry point for ALL Incident write mutations across HTTP views,
Celery tasks, response automation workflows, IM ChatOps / War Room, and MCP Server.
Delegates side-effect hooks through `apps.incidents.service` module attributes so
all existing test patches & routing hooks remain 100% compatible without circular imports.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import logging
import uuid

from django.db import transaction
from django.utils import timezone

from apps.alerts.broadcaster import publish_alert_event
from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertHandlingStatus,
)
from apps.workspace.models import Team

from .models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    TimelineActorType,
    TimelineEventType,
)

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}


class IncidentMergeConflictError(ValueError):
    """Raised when a merge source was already migrated into a different target incident."""


class IncidentCommandError(Exception):
    """Structured domain validation/permission error raised by Incident commands."""

    def __init__(self, payload: dict | str, status_code: int = 400):
        self.payload = {"detail": payload} if isinstance(payload, str) else dict(payload)
        self.status_code = int(status_code)
        super().__init__(str(self.payload.get("detail") or self.payload))


def _svc():
    from . import service

    return service


def _actor_name(actor) -> str:
    if not actor:
        return "system"
    return getattr(actor, "name", "") or actor.username


def ack_incident(incident: Incident, actor, comment: str = "") -> Incident:
    """Acknowledge a triggered Incident (stops future escalation steps & records MTTA)."""
    svc = _svc()
    now = timezone.now()
    actor_label = _actor_name(actor)

    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        if locked.status == IncidentStatus.RESOLVED:
            incident.status = locked.status
            return locked
        # WR-06: Same-user repeated ack is an idempotent no-op (no duplicate ACKED timeline/broadcast)
        if (
            locked.status == IncidentStatus.ACKNOWLEDGED
            and actor is not None
            and locked.assignee_id == getattr(actor, "id", None)
        ):
            incident.status = locked.status
            incident.acknowledged_at = locked.acknowledged_at
            incident.mtta_seconds = locked.mtta_seconds
            incident.assignee = locked.assignee
            return locked
        locked.status = IncidentStatus.ACKNOWLEDGED
        if locked.acknowledged_at is None:
            locked.acknowledged_at = now
            locked.mtta_seconds = max(0, int((now - locked.triggered_at).total_seconds()))
        if actor is not None:
            locked.assignee = actor
        locked.save(
            update_fields=[
                "status",
                "acknowledged_at",
                "mtta_seconds",
                "assignee",
                "updated_at",
            ]
        )
        incident.status = locked.status
        incident.acknowledged_at = locked.acknowledged_at
        incident.mtta_seconds = locked.mtta_seconds
        incident.assignee = locked.assignee
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.ACKED,
            content=comment or f"{actor_label} 已认领接手故障单",
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(locked, "incident.acknowledged", actor=actor, meta={"comment": comment})
        transaction.on_commit(
            lambda iid=locked.id, al=actor_label, cm=comment: svc._dispatch_lifecycle_notification(
                iid, "incident.acknowledged", al, cm
            )
        )
    return locked


def reassign_incident(
    incident: Incident,
    actor,
    assignee=None,
    team: Team | None = None,
    comment: str = "",
) -> Incident:
    svc = _svc()
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        updates = ["updated_at"]
        parts = []
        changed = False
        if assignee is not None and locked.assignee_id != getattr(assignee, "id", None):
            locked.assignee = assignee
            updates.append("assignee")
            parts.append(f"负责人 → {_actor_name(assignee)}")
            changed = True
        if team is not None and locked.team_id != team.id:
            locked.team = team
            updates.append("team")
            parts.append(f"团队 → {team.name}")
            changed = True
        if not changed:
            # S14-03: Idempotent no-op when target owner & team already match current state
            return locked
        # S17-01: Bump escalation_epoch when a still-TRIGGERED incident is manually reassigned so
        # any stale in-flight dispatch / timeout escalation cannot notify old targets or overwrite owner.
        epoch_bumped = False
        if locked.status == IncidentStatus.TRIGGERED:
            locked.escalation_epoch = int(locked.escalation_epoch or 1) + 1
            updates.append("escalation_epoch")
            epoch_bumped = True
        locked.save(update_fields=updates)
        incident.assignee = locked.assignee
        incident.team = locked.team
        incident.escalation_epoch = locked.escalation_epoch
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.REASSIGNED,
            content=comment or f"转派：{'，'.join(parts)}",
            meta={
                "assignee_id": locked.assignee_id,
                "team_id": locked.team_id,
                "escalation_epoch": locked.escalation_epoch,
                "stale_escalation_invalidated": epoch_bumped,
            },
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(
            locked,
            "incident.reassigned",
            actor=actor,
            meta={"assignee_id": locked.assignee_id, "team_id": locked.team_id, "comment": comment},
        )
    return locked


def resolve_incident(
    incident: Incident,
    actor=None,
    comment: str = "",
    sync_close_alerts: bool = True,
) -> Incident:
    """
    Resolve an Incident, calculate MTTR, and by default (`sync_close_alerts=True`)
    synchronously close all linked non-closed Alerts.
    """
    svc = _svc()
    now = timezone.now()
    actor_label = _actor_name(actor)

    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        if locked.status == IncidentStatus.RESOLVED:
            # Terminal-state idempotency guard (WR-06): never duplicate timeline or recompute MTTR
            incident.status = locked.status
            incident.resolved_at = locked.resolved_at
            incident.mttr_seconds = locked.mttr_seconds
            return locked

        locked.status = IncidentStatus.RESOLVED
        locked.resolved_at = now
        if locked.acknowledged_at is None:
            locked.acknowledged_at = now
            locked.mtta_seconds = max(0, int((now - locked.triggered_at).total_seconds()))
        locked.mttr_seconds = max(0, int((now - locked.triggered_at).total_seconds()))
        locked.save(
            update_fields=[
                "status",
                "acknowledged_at",
                "mtta_seconds",
                "resolved_at",
                "mttr_seconds",
                "updated_at",
            ]
        )
        incident.status = locked.status
        incident.acknowledged_at = locked.acknowledged_at
        incident.mtta_seconds = locked.mtta_seconds
        incident.resolved_at = locked.resolved_at
        incident.mttr_seconds = locked.mttr_seconds

        closed_alert_ids: list[int] = []
        if sync_close_alerts:
            open_alerts = list(
                Alert.objects.filter(incident=locked).exclude(
                    handling_status=AlertHandlingStatus.CLOSED
                )
            )
            closed_alert_ids = [a.id for a in open_alerts]
            if closed_alert_ids:
                reason = comment or f"随故障单 {locked.incident_no} 解决同步关闭"
                Alert.objects.filter(id__in=closed_alert_ids).update(
                    handling_status=AlertHandlingStatus.CLOSED,
                    handled_by=actor,
                    handled_at=now,
                    closed_at=now,
                    closed_reason=reason,
                    updated_at=now,
                )
                AlertActionLog.objects.bulk_create(
                    [
                        AlertActionLog(
                            workspace_id=a.workspace_id,
                            alert=a,
                            actor=actor,
                            actor_name=actor_label,
                            action_type=AlertActionType.CLOSE,
                            comment=reason,
                            meta={"incident_id": incident.id, "incident_no": incident.incident_no},
                        )
                        for a in open_alerts
                    ]
                )

        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.RESOLVED,
            content=comment or "已标记解决",
            meta={"sync_close_alerts": sync_close_alerts, "closed_alert_ids": closed_alert_ids},
        )

        transaction.on_commit(lambda i=incident: svc._broadcast_incident(i, "incident.resolved"))
        svc._emit_incident_outbound(
            incident,
            "incident.resolved",
            actor=actor,
            meta={"comment": comment or "已标记解决", "closed_alert_ids": closed_alert_ids},
        )
        transaction.on_commit(
            lambda iid=incident.id, al=actor_label, cm=(comment or "已标记解决"): svc._dispatch_lifecycle_notification(
                iid, "incident.resolved", al, cm
            )
        )
        if closed_alert_ids:
            transaction.on_commit(
                lambda wid=incident.workspace_id, ids=closed_alert_ids: publish_alert_event(
                    wid,
                    "alerts.batch_closed",
                    {"alert_ids": ids, "closed_by": actor_label, "incident_no": incident.incident_no},
                )
            )

    if closed_alert_ids:
        try:
            from apps.alerts.inhibit import reconcile_inhibited_alerts

            reconcile_inhibited_alerts(
                workspace_id=incident.workspace_id,
                source_alert_ids=closed_alert_ids,
                reason_hint=f"随故障单 {incident.incident_no} 解决同步关闭源告警，自动解除抑制",
            )
        except Exception:
            logger.warning(
                "Post-resolve inhibition reconciliation failed for incident %s",
                incident.incident_no,
                exc_info=True,
            )

    return incident


def add_incident_comment(incident: Incident, actor, content: str) -> IncidentTimeline:
    svc = _svc()
    actor_label = _actor_name(actor)
    clean_content = content.strip()
    with transaction.atomic():
        entry = IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.COMMENTED,
            content=clean_content,
        )
        transaction.on_commit(lambda i=incident: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(
            incident,
            "incident.commented",
            actor=actor,
            meta={"comment": clean_content},
            event_id_prefix=f"inc_comment_{entry.id}",
        )
    return entry


def update_incident_details(
    incident: Incident,
    actor,
    *,
    title: str | None = None,
    description: str | None = None,
    severity: str | None = None,
    source_label: str = "manual_edit",
    meta_extra: dict | None = None,
    record_timeline: bool = True,
    broadcast: bool = True,
) -> Incident:
    """Update Incident title / description / severity with full audit trail in IncidentTimeline & SSE broadcast."""
    svc = _svc()
    actor_label = _actor_name(actor) if actor else ("响应自动化" if source_label == "workflow" else "BubuSentry AI")
    changes: list[str] = []
    update_fields: list[str] = []
    meta: dict = {"source": source_label}
    if meta_extra:
        meta.update(meta_extra)

    with transaction.atomic():
        if title is not None:
            clean_title = title.strip()[:255]
            if clean_title and clean_title != incident.title:
                meta["old_title"] = incident.title
                meta["new_title"] = clean_title
                prefix = (
                    "采纳 AI 建议标题"
                    if source_label == "ai_apply_title"
                    else (
                        "AI 研判自动优化故障标题"
                        if source_label == "ai_auto_title"
                        else "修改故障标题"
                    )
                )
                changes.append(f"{prefix}：「{incident.title}」→「{clean_title}」")
                incident.title = clean_title
                update_fields.append("title")

        if description is not None:
            clean_desc = description.strip()
            if clean_desc != (incident.description or ""):
                changes.append("更新了故障描述说明")
                incident.description = clean_desc
                update_fields.append("description")

        if severity is not None:
            clean_sev = severity.strip().upper()
            if clean_sev and clean_sev != incident.severity:
                meta["old_severity"] = incident.severity
                meta["new_severity"] = clean_sev
                changes.append(f"调整故障级别：{incident.severity} → {clean_sev}")
                incident.severity = clean_sev
                update_fields.append("severity")

        if update_fields:
            update_fields.append("updated_at")
            incident.save(update_fields=update_fields)
            if record_timeline and changes:
                IncidentTimeline.objects.create(
                    incident=incident,
                    actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
                    actor=actor,
                    actor_name=actor_label,
                    event_type=TimelineEventType.COMMENTED,
                    content="；".join(changes),
                    meta=meta,
                )
            if broadcast:
                transaction.on_commit(lambda i=incident: svc._broadcast_incident(i, "incident.updated"))

    return incident


def set_incident_labels(
    incident: Incident,
    *,
    labels: dict[str, str],
    broadcast: bool = True,
) -> Incident:
    """Merge labels into Incident.labels_json and sync IncidentLabel inverted index."""
    svc = _svc()
    clean = {str(k).strip(): str(v).strip() for k, v in (labels or {}).items() if str(k).strip()}
    if not clean:
        return incident
    with transaction.atomic():
        merged = dict(incident.labels_json or {})
        merged.update(clean)
        incident.labels_json = merged
        incident.save(update_fields=["labels_json", "updated_at"])
        svc.sync_incident_labels(incident, merged)
        if broadcast:
            transaction.on_commit(lambda i=incident: svc._broadcast_incident(i, "incident.updated"))
    return incident


def snooze_incident(incident: Incident, actor, minutes: int = 120, comment: str = "") -> Incident:
    """Pause escalation & summary notifications for `minutes`."""
    svc = _svc()
    now = timezone.now()
    until = now + timedelta(minutes=max(1, int(minutes)))
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        if locked.status == IncidentStatus.RESOLVED:
            incident.status = locked.status
            incident.resolved_at = locked.resolved_at
            incident.snoozed_until = locked.snoozed_until
            return locked
        locked.snoozed_until = until
        locked.save(update_fields=["snoozed_until", "updated_at"])
        incident.snoozed_until = locked.snoozed_until
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.SNOOZED,
            content=comment or f"{actor_label} 暂停通知 {minutes} 分钟",
            meta={"minutes": minutes, "snoozed_until": until.isoformat()},
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(
            locked,
            "incident.snoozed",
            actor=actor,
            meta={"minutes": minutes, "snoozed_until": until.isoformat(), "comment": comment},
        )
    return locked


def _wake_incident_core(
    incident: Incident,
    actor=None,
    comment: str = "",
    *,
    only_if_expired: bool = False,
    now=None,
) -> tuple[Incident, bool]:
    """Internal locked wake implementation returning `(incident, did_wake)`."""
    svc = _svc()
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident, False
        if locked.status == IncidentStatus.RESOLVED:
            incident.status = locked.status
            incident.resolved_at = locked.resolved_at
            incident.snoozed_until = locked.snoozed_until
            return locked, False
        if locked.snoozed_until is None:
            incident.snoozed_until = None
            return locked, False
        if only_if_expired:
            check_ts = now or timezone.now()
            if locked.snoozed_until > check_ts:
                incident.snoozed_until = locked.snoozed_until
                return locked, False
        locked.snoozed_until = None
        locked.save(update_fields=["snoozed_until", "updated_at"])
        incident.snoozed_until = None
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.WOKEN,
            content=comment or (f"{actor_label} 手动恢复故障通知" if actor else "暂停窗口到期，自动恢复故障通知"),
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(locked, "incident.woken", actor=actor, meta={"comment": comment})
    return locked, True


def wake_incident(incident: Incident, actor=None, comment: str = "") -> Incident:
    """Resume notifications for a snoozed Incident (manual early wake allowed)."""
    locked, _ = _wake_incident_core(incident, actor=actor, comment=comment, only_if_expired=False)
    return locked


def wake_expired_incident(incident: Incident, *, now=None) -> tuple[Incident, bool]:
    """Auto-wake an open incident ONLY if its locked `snoozed_until` is still elapsed."""
    return _wake_incident_core(incident, actor=None, comment="", only_if_expired=True, now=now)


def unack_incident(incident: Incident, actor, comment: str = "") -> Incident:
    """Return an acknowledged Incident back to triggered state (locked authoritative state check)."""
    svc = _svc()
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        if locked.status != IncidentStatus.ACKNOWLEDGED:
            incident.status = locked.status
            incident.resolved_at = locked.resolved_at
            incident.mttr_seconds = locked.mttr_seconds
            return locked
        locked.status = IncidentStatus.TRIGGERED
        locked.save(update_fields=["status", "updated_at"])
        incident.status = locked.status
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.UNACKED,
            content=comment or f"{actor_label} 取消认领，故障单退回待认领状态",
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(locked, "incident.unacked", actor=actor, meta={"comment": comment})
    return locked


def reopen_incident(incident: Incident, actor=None, comment: str = "") -> Incident:
    """Reopen a resolved Incident back to triggered state (locked authoritative state check)."""
    svc = _svc()
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked = Incident.objects.select_for_update().filter(pk=incident.pk).first()
        if locked is None:
            return incident
        if locked.status != IncidentStatus.RESOLVED:
            incident.status = locked.status
            incident.resolved_at = locked.resolved_at
            incident.mttr_seconds = locked.mttr_seconds
            incident.snoozed_until = locked.snoozed_until
            incident.escalation_epoch = locked.escalation_epoch
            return locked
        locked.status = IncidentStatus.TRIGGERED
        locked.resolved_at = None
        locked.mttr_seconds = None
        locked.snoozed_until = None
        locked.current_escalation_level = 0
        locked.escalation_repeat_count = 0
        locked.escalation_epoch = int(locked.escalation_epoch or 1) + 1
        locked.save(
            update_fields=[
                "status",
                "resolved_at",
                "mttr_seconds",
                "snoozed_until",
                "current_escalation_level",
                "escalation_repeat_count",
                "escalation_epoch",
                "updated_at",
            ]
        )
        incident.status = locked.status
        incident.resolved_at = locked.resolved_at
        incident.mttr_seconds = locked.mttr_seconds
        incident.snoozed_until = locked.snoozed_until
        incident.current_escalation_level = locked.current_escalation_level
        incident.escalation_repeat_count = locked.escalation_repeat_count
        incident.escalation_epoch = locked.escalation_epoch
        IncidentTimeline.objects.create(
            incident=locked,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.REOPENED,
            content=comment or f"{actor_label} 重新打开已解决的故障单",
        )
        transaction.on_commit(lambda i=locked: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(locked, "incident.reopened", actor=actor, meta={"comment": comment})
        if locked.escalation_policy_id or locked.routing_rule_id:
            svc._enqueue_incident_initial_dispatch(locked, wait_seconds=0)
    return locked


def create_manual_incident(
    workspace_id: int,
    actor,
    title: str,
    severity: str = "P2",
    description: str = "",
    team: Team | None = None,
    assignee=None,
    labels: dict[str, str] | None = None,
    alert_ids: list[int] | None = None,
) -> Incident:
    """Manually create an Incident directly from the workbench or API, optionally linking existing Alerts."""
    svc = _svc()
    now = timezone.now()
    actor_label = _actor_name(actor)
    clean_labels = dict(labels or {})
    group_key = hashlib.sha256(f"manual:{workspace_id}:{uuid.uuid4().hex}".encode("utf-8")).hexdigest()

    with transaction.atomic():
        linked_alerts = (
            list(Alert.objects.filter(workspace_id=workspace_id, id__in=alert_ids))
            if alert_ids
            else []
        )
        for a in linked_alerts:
            clean_labels.update(a.labels_json or {})

        inc = svc._create_incident_with_unique_no(
            workspace_id=workspace_id,
            group_key=group_key,
            title=title.strip(),
            description=description.strip(),
            severity=severity,
            status=IncidentStatus.TRIGGERED,
            team=team,
            assignee=assignee or actor,
            labels_json=clean_labels,
            alert_count=len(linked_alerts),
            triggered_at=now,
        )
        prev_inc_ids = {a.incident_id for a in linked_alerts if a.incident_id}
        if linked_alerts:
            Alert.objects.filter(id__in=[a.id for a in linked_alerts]).update(incident=inc, updated_at=now)
            if prev_inc_ids:
                svc.sync_incidents_alert_counts(prev_inc_ids, workspace_id=workspace_id)
        svc.sync_incident_labels(inc, clean_labels)
        IncidentTimeline.objects.create(
            incident=inc,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.CREATED,
            content=(
                f"{actor_label} 从告警手动转为故障单（关联 {len(linked_alerts)} 条告警）"
                if linked_alerts
                else f"{actor_label} 手动创建故障单"
            ),
            meta={"alert_ids": [a.id for a in linked_alerts]},
        )
        transaction.on_commit(lambda i=inc: svc._broadcast_incident(i, "incident.created"))
        svc._emit_incident_outbound(inc, "incident.created", actor=actor)
        for a in linked_alerts:
            transaction.on_commit(lambda aid=a.id: svc._broadcast_alert_updated(aid))
    return inc


def _find_active_migrated_into(locked_rows: dict[int, Incident]) -> dict[int, int]:
    """Return `{incident_id: merged_into_id}` for currently-RESOLVED rows actively migrated out.

    Uses a single batched `IncidentTimeline` query (O(1) queries) to distinguish:
    - actively migrated-out sources (`MERGED` with `merged_into_id` after any `REOPENED`),
    - reopened new lifecycles (`REOPENED` newer than `MERGED`),
    - prior merge targets (`MERGED` with only `merged_from`, never migrated out).
    """
    resolved_ids = [
        iid
        for iid, row in locked_rows.items()
        if row is not None and row.status == IncidentStatus.RESOLVED
    ]
    if not resolved_ids:
        return {}
    decided: dict[int, int | None] = {}
    for ev in (
        IncidentTimeline.objects.filter(
            incident_id__in=resolved_ids,
            event_type__in=[TimelineEventType.MERGED, TimelineEventType.REOPENED],
        )
        .order_by("incident_id", "-id")
        .values("incident_id", "event_type", "meta")
    ):
        iid = ev["incident_id"]
        if iid in decided:
            continue
        if ev["event_type"] == TimelineEventType.REOPENED:
            decided[iid] = None
        else:
            meta = ev["meta"]
            if isinstance(meta, dict) and meta.get("merged_into_id") is not None:
                decided[iid] = int(meta["merged_into_id"])
    return {iid: tgt_id for iid, tgt_id in decided.items() if tgt_id is not None}


def merge_incidents(
    target: Incident,
    source_incidents: list[Incident],
    actor,
    comment: str = "",
) -> Incident:
    """Merge one or more source incidents into `target`, migrating all linked alerts & labels."""
    svc = _svc()
    now = timezone.now()
    actor_label = _actor_name(actor)
    merged_nos: list[str] = []

    candidate_src_ids = [
        s.id for s in source_incidents if s.id != target.id and s.workspace_id == target.workspace_id
    ]
    if not candidate_src_ids:
        return target

    all_lock_ids = sorted({target.id, *candidate_src_ids})
    with transaction.atomic():
        locked_rows = {
            row.id: row
            for row in Incident.objects.select_for_update()
            .filter(pk__in=all_lock_ids, workspace_id=target.workspace_id)
            .order_by("id")
        }
        locked_target = locked_rows.get(target.id)
        if locked_target is None:
            return target

        merged_labels = dict(locked_target.labels_json or {})
        best_sev = locked_target.severity

        # Single batched query across target + candidate sources (O(1) queries) to enforce unified
        # migrated-out lifecycle rules for both merge target and sources.
        active_migrated_into = _find_active_migrated_into(locked_rows)
        if locked_target.id in active_migrated_into:
            raise IncidentMergeConflictError(
                f"目标故障单 {locked_target.incident_no} 已合并迁出至其他主故障单，无法继续作为合并目标。"
            )

        ordered_src_ids = sorted(set(candidate_src_ids))
        same_target_src_ids = [
            sid for sid in ordered_src_ids if active_migrated_into.get(sid) == locked_target.id
        ]
        # Defense-in-depth: even if an alert was linked to a migrated-out source outside API
        # commands, never silently skip a same-target retry while alerts remain attached to `src`.
        same_target_with_alerts: set[int] = (
            set(
                Alert.objects.filter(incident_id__in=same_target_src_ids)
                .values_list("incident_id", flat=True)
                .distinct()
            )
            if same_target_src_ids
            else set()
        )

        for src_id in ordered_src_ids:
            src = locked_rows.get(src_id)
            if src is None:
                continue
            migrated_target_id = active_migrated_into.get(src.id)
            is_stray_same_target_retry = (
                migrated_target_id == locked_target.id and src.id in same_target_with_alerts
            )
            if migrated_target_id == locked_target.id and not is_stray_same_target_retry:
                continue
            if migrated_target_id is not None and migrated_target_id != locked_target.id:
                raise IncidentMergeConflictError(
                    f"故障单 {src.incident_no} 已合并迁出至其他主故障单，无法重复合并。"
                )
            if is_stray_same_target_retry:
                stray_alerts = list(Alert.objects.filter(incident=src).only("id", "severity", "labels_json"))
                Alert.objects.filter(incident=src).update(incident=locked_target, updated_at=now)
                for a in stray_alerts:
                    merged_labels.update(a.labels_json or {})
                    if SEVERITY_RANK.get(a.severity, 9) < SEVERITY_RANK.get(best_sev, 9):
                        best_sev = a.severity
            else:
                Alert.objects.filter(incident=src).update(incident=locked_target, updated_at=now)
            merged_labels.update(src.labels_json or {})
            if SEVERITY_RANK.get(src.severity, 9) < SEVERITY_RANK.get(best_sev, 9):
                best_sev = src.severity

            src.status = IncidentStatus.RESOLVED
            src.resolved_at = src.resolved_at or now
            if src.acknowledged_at is None:
                src.acknowledged_at = now
                src.mtta_seconds = max(0, int((now - src.triggered_at).total_seconds()))
            src.mttr_seconds = max(0, int((now - src.triggered_at).total_seconds()))
            src.alert_count = 0
            src.save(
                update_fields=[
                    "status",
                    "acknowledged_at",
                    "mtta_seconds",
                    "resolved_at",
                    "mttr_seconds",
                    "alert_count",
                    "updated_at",
                ]
            )
            IncidentTimeline.objects.create(
                incident=src,
                actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
                actor=actor,
                actor_name=actor_label,
                event_type=TimelineEventType.MERGED,
                content=f"已合并至主故障单 {locked_target.incident_no}" + (f"：{comment}" if comment else ""),
                meta={"merged_into_id": locked_target.id, "merged_into_no": locked_target.incident_no},
            )
            merged_nos.append(src.incident_no)

        if not merged_nos:
            target.severity = locked_target.severity
            target.labels_json = locked_target.labels_json
            target.alert_count = locked_target.alert_count
            return locked_target

        locked_target.severity = best_sev
        locked_target.labels_json = merged_labels
        locked_target.alert_count = Alert.objects.filter(incident=locked_target).count()
        locked_target.save(update_fields=["severity", "labels_json", "alert_count", "updated_at"])
        target.severity = locked_target.severity
        target.labels_json = locked_target.labels_json
        target.alert_count = locked_target.alert_count
        svc.sync_incident_labels(locked_target, merged_labels)

        IncidentTimeline.objects.create(
            incident=locked_target,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.MERGED,
            content=f"合并故障单 {', '.join(merged_nos)}" + (f"：{comment}" if comment else ""),
            meta={"merged_from": merged_nos},
        )

        transaction.on_commit(lambda i=locked_target: svc._broadcast_incident(i, "incident.updated"))
        svc._emit_incident_outbound(
            locked_target,
            "incident.merged",
            actor=actor,
            meta={"merged_from": merged_nos, "comment": comment},
        )
    return locked_target


def attach_alerts_to_incident(incident: Incident, alert_ids: list[int], actor) -> Incident:
    """Manually attach standalone or other alerts into an existing Incident."""
    svc = _svc()
    actor_label = _actor_name(actor)
    with transaction.atomic():
        locked_incident = (
            Incident.objects.select_for_update()
            .filter(pk=incident.id, workspace_id=incident.workspace_id)
            .first()
        )
        if locked_incident is None:
            return incident
        if locked_incident.id in _find_active_migrated_into({locked_incident.id: locked_incident}):
            raise IncidentMergeConflictError(
                f"故障单 {locked_incident.incident_no} 已合并迁出至其他主故障单，无法继续关联新告警。"
            )
        alerts = list(Alert.objects.filter(workspace_id=locked_incident.workspace_id, id__in=alert_ids))
        if not alerts:
            return locked_incident
        merged_labels = dict(locked_incident.labels_json or {})
        best_sev = locked_incident.severity
        attached_ids = []
        prev_inc_ids = {a.incident_id for a in alerts if a.incident_id and a.incident_id != locked_incident.id}
        for a in alerts:
            a.incident = locked_incident
            a.save(update_fields=["incident", "updated_at"])
            merged_labels.update(a.labels_json or {})
            if SEVERITY_RANK.get(a.severity, 9) < SEVERITY_RANK.get(best_sev, 9):
                best_sev = a.severity
            attached_ids.append(a.id)
        if prev_inc_ids:
            svc.sync_incidents_alert_counts(prev_inc_ids, workspace_id=locked_incident.workspace_id)

        locked_incident.severity = best_sev
        locked_incident.labels_json = merged_labels
        locked_incident.alert_count = Alert.objects.filter(incident=locked_incident).count()
        locked_incident.save(update_fields=["severity", "labels_json", "alert_count", "updated_at"])
        incident.severity = locked_incident.severity
        incident.labels_json = locked_incident.labels_json
        incident.alert_count = locked_incident.alert_count
        svc.sync_incident_labels(locked_incident, merged_labels)
        IncidentTimeline.objects.create(
            incident=locked_incident,
            actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
            actor=actor,
            actor_name=actor_label,
            event_type=TimelineEventType.GROUPED,
            content=f"{actor_label} 手动并入 {len(attached_ids)} 条告警 ({', '.join(f'#{i}' for i in attached_ids)})",
            meta={"attached_alert_ids": attached_ids},
        )
        transaction.on_commit(lambda i=locked_incident: svc._broadcast_incident(i, "incident.updated"))
        for aid in attached_ids:
            transaction.on_commit(lambda _aid=aid: svc._broadcast_alert_updated(_aid))
    return locked_incident


def batch_execute_incident_action(
    incidents: list[Incident],
    *,
    actor,
    action: str,
    comment: str = "",
    sync_close_alerts: bool = True,
) -> list[int]:
    """Execute batch ack/resolve through the single authoritative Incident commands."""
    processed_ids: list[int] = []
    for inc in incidents:
        if action == "ack":
            ack_incident(inc, actor=actor, comment=comment)
        elif action == "resolve":
            resolve_incident(
                inc,
                actor=actor,
                comment=comment,
                sync_close_alerts=sync_close_alerts,
            )
        else:
            raise ValueError(f"Unsupported batch incident action: {action}")
        processed_ids.append(inc.id)
    return processed_ids


def edit_incident_timeline(
    incident: Incident,
    timeline_id: int,
    *,
    new_content: str,
    actor,
) -> IncidentTimeline:
    """Edit an IncidentTimeline entry with workspace policy enforcement and immutable edit history."""
    from apps.workspace.policy import resolve_user_alert_capabilities

    entry = incident.timelines.filter(pk=timeline_id).first()
    if not entry:
        raise IncidentCommandError("时间线记录不存在。", status_code=404)

    caps = resolve_user_alert_capabilities(actor, incident.workspace_id)
    is_author_allowed = bool(caps["allow_author_edit_own_comment"] and entry.actor_id == getattr(actor, "id", None))
    if not (caps["can_edit_action_comment"] or is_author_allowed):
        raise IncidentCommandError("当前角色无权修改故障单审计时间线内容。", status_code=403)

    clean_content = str(new_content or "").strip()
    with transaction.atomic():
        locked_entry = IncidentTimeline.objects.select_for_update().filter(pk=entry.pk, incident=incident).first()
        if not locked_entry:
            raise IncidentCommandError("时间线记录不存在。", status_code=404)
        old_content = locked_entry.content or ""
        if clean_content != old_content:
            now = timezone.now()
            actor_name = _actor_name(actor)
            meta = dict(locked_entry.meta or {})
            history = list(meta.get("edit_history") or [])
            history.append(
                {
                    "old_content": old_content,
                    "new_content": clean_content,
                    "edited_by": actor_name,
                    "edited_by_name": actor_name,
                    "edited_by_id": getattr(actor, "id", None),
                    "edited_at": now.isoformat(),
                }
            )
            meta["edit_history"] = history
            meta["edited"] = True
            meta["last_edited_by"] = actor_name
            meta["last_edited_at"] = now.isoformat()
            locked_entry.content = clean_content
            locked_entry.meta = meta
            locked_entry.save(update_fields=["content", "meta"])
    return locked_entry
