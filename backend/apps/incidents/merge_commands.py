"""
Incident manual creation, merge, and alert-attachment commands (S19-01 extracted from commands.py).

All public symbols are re-exported from `apps.incidents.commands` for 100% caller compatibility.
"""
from __future__ import annotations

import hashlib
import uuid

from django.db import transaction
from django.utils import timezone

from apps.alerts.models import Alert
from apps.workspace.models import Team

from .models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    TimelineActorType,
    TimelineEventType,
)

SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}


class IncidentMergeConflictError(ValueError):
    """Raised when a merge source was already migrated into a different target incident."""


def _svc():
    from . import service

    return service


def _actor_name(actor) -> str:
    if not actor:
        return "system"
    return getattr(actor, "name", "") or actor.username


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
    merged_src_ids: list[int] = []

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
            merged_src_ids.append(src.id)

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
        from apps.notifications.card_sync import enqueue_incident_card_sync
        from .warroom_linkage import enqueue_incident_resolved_warroom_linkage

        enqueue_incident_card_sync(locked_target.id, locked_target.workspace_id)
        for src_id in merged_src_ids:
            enqueue_incident_card_sync(src_id, locked_target.workspace_id)
            enqueue_incident_resolved_warroom_linkage(src_id)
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
        from apps.notifications.card_sync import enqueue_incident_card_sync

        enqueue_incident_card_sync(locked_incident.id, locked_incident.workspace_id)
        for prev_id in prev_inc_ids:
            enqueue_incident_card_sync(prev_id, locked_incident.workspace_id)
        for aid in attached_ids:
            transaction.on_commit(lambda _aid=aid: svc._broadcast_alert_updated(_aid))
    return locked_incident
