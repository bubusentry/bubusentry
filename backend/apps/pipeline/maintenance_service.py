"""
Pipeline Periodic Maintenance, Lifecycle Sync & Historical Retention Service (S18.6-03).

Handles stale-alert auto-resolution, snoozed-incident wakeups, silence/inhibit/flapping/heartbeat
periodic reconcilers, and workspace-scoped opt-in historical data cleanup.
"""
from __future__ import annotations

from datetime import timedelta
import logging

from django.db import transaction
from django.utils import timezone

from apps.alerts.broadcaster import publish_alert_event
from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertHandlingStatus,
    AlertStatus,
    RawEvent,
)
from apps.alerts.serializers import AlertSerializer
from apps.incidents.models import Incident, IncidentStatus
from apps.integrations.models import Integration
from apps.notifications.models import NotificationLog
from apps.pipeline.locks import sqlite_write_lock

from .ingest_service import _run_with_sqlite_lock_retry

logger = logging.getLogger(__name__)


def auto_resolve_stale_alerts_impl() -> dict:
    """Auto-resolve firing alerts for integrations configured with `auto_resolve_minutes > 0`."""
    now = timezone.now()
    resolved_total = 0
    resolved_ids_by_ws: dict[int, list[int]] = {}

    integrations = Integration.objects.filter(is_active=True, auto_resolve_minutes__gt=0)
    for integration in integrations:
        cutoff = now - timedelta(minutes=integration.auto_resolve_minutes)
        stale_alerts = list(
            Alert.objects.select_related(
                "integration", "handled_by", "silenced_by_rule", "inhibited_by_rule", "inhibited_by_alert"
            )
            .filter(
                integration=integration,
                status=AlertStatus.FIRING,
                last_fired_at__lte=cutoff,
            )[:200]
        )
        from apps.incidents.service import maybe_auto_resolve_incident_for_alert

        for alert in stale_alerts:
            with transaction.atomic():
                updated = Alert.objects.filter(
                    pk=alert.pk,
                    status=AlertStatus.FIRING,
                    last_fired_at__lte=cutoff,
                ).update(status=AlertStatus.RESOLVED, resolved_at=now, updated_at=now)
                if not updated:
                    continue
                alert.status = AlertStatus.RESOLVED
                alert.resolved_at = now
                AlertActionLog.objects.create(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    actor_name="system",
                    action_type=AlertActionType.AUTO_RESOLVED,
                    comment=f"超过 {integration.auto_resolve_minutes} 分钟无新告警，自动标记恢复",
                )
                serialized = AlertSerializer(alert).data
                transaction.on_commit(
                    lambda wid=alert.workspace_id, p=serialized: publish_alert_event(
                        wid, "alert.resolved", {"alert": p}
                    )
                )
                resolved_total += 1
                resolved_ids_by_ws.setdefault(alert.workspace_id, []).append(alert.id)
            try:
                _run_with_sqlite_lock_retry(lambda _a=alert: maybe_auto_resolve_incident_for_alert(_a))
            except Exception as exc:
                logger.warning("Failed to check incident auto-resolve for alert #%s: %s", alert.id, exc)

    if resolved_ids_by_ws:
        from apps.alerts.inhibit import reconcile_inhibited_alerts

        for ws_id, ids in resolved_ids_by_ws.items():
            try:
                _run_with_sqlite_lock_retry(
                    lambda _wid=ws_id, _ids=ids: reconcile_inhibited_alerts(
                        workspace_id=_wid,
                        source_alert_ids=_ids,
                        reason_hint="关联源告警超过无续报时长自动恢复，自动解除抑制",
                    )
                )
            except Exception as exc:
                logger.warning("Failed to reconcile inhibited alerts for ws #%s: %s", ws_id, exc)

    return {"auto_resolved": resolved_total}


def wake_expired_snoozed_incidents_impl() -> dict:
    """Wake up open incidents whose `snoozed_until` window has elapsed (re-checked under lock)."""
    from apps.incidents.commands import wake_expired_incident

    now = timezone.now()
    expired = list(
        Incident.objects.filter(
            snoozed_until__isnull=False,
            snoozed_until__lte=now,
        ).exclude(status=IncidentStatus.RESOLVED)[:200]
    )
    woken_count = 0
    for inc in expired:
        _, woke = _run_with_sqlite_lock_retry(lambda _i=inc: wake_expired_incident(_i))
        if woke:
            woken_count += 1
    return {"woken_count": woken_count}


def sync_expired_silences_impl() -> dict:
    """Unsilence active alerts whose SilenceRule window has expired or been deactivated."""
    from apps.alerts.silence import reconcile_expired_silences

    return _run_with_sqlite_lock_retry(reconcile_expired_silences)


def sync_expired_inhibits_impl() -> dict:
    """Release active inhibited alerts whose source alert resolved/closed or exceeded source_max_age_minutes."""
    from apps.alerts.inhibit import reconcile_inhibited_alerts

    return _run_with_sqlite_lock_retry(reconcile_inhibited_alerts)


def check_missed_heartbeats_impl() -> dict:
    """Periodic Dead Man's Switch check: synthesize firing alerts for overdue HeartbeatMonitors."""
    from apps.alerts.heartbeat_service import evaluate_missed_heartbeats

    return _run_with_sqlite_lock_retry(evaluate_missed_heartbeats)


def clear_expired_flapping_impl() -> dict:
    """Periodic flapping cooldown cleanup: clear is_flapping on stable alerts."""
    from apps.alerts.flapping import clear_expired_flapping_alerts

    cleared = _run_with_sqlite_lock_retry(clear_expired_flapping_alerts)
    return {"cleared": cleared}


def _batched_delete(queryset, batch_size: int = 500) -> int:
    """Lock-free batched deletion by primary key slice (compatible with MySQL InnoDB, PostgreSQL & SQLite)."""
    deleted_total = 0
    model = queryset.model
    while True:
        pks = list(queryset.order_by("pk").values_list("pk", flat=True)[:batch_size])
        if not pks:
            break
        with sqlite_write_lock():
            model.objects.filter(pk__in=pks).delete()
        deleted_total += len(pks)
    return deleted_total


def _parse_positive_retention_days(value) -> int | None:
    """Strictly parse retention days: accept only exact integer in [1, 3650]; reject bool, float, ambiguous strings."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 3650 else None
    return None


def preview_historical_cleanup(
    workspace_id: int,
    *,
    raw_event_days: int | None = None,
    notification_log_days: int | None = None,
    closed_alert_days: int | None = None,
) -> dict:
    """Zero-mutation dry-run preview of candidate historical rows & cutoff timestamps for a workspace."""
    now = timezone.now()
    r_days = _parse_positive_retention_days(raw_event_days)
    l_days = _parse_positive_retention_days(notification_log_days)
    a_days = _parse_positive_retention_days(closed_alert_days)

    raw_cutoff = (now - timedelta(days=r_days)) if r_days is not None else None
    log_cutoff = (now - timedelta(days=l_days)) if l_days is not None else None
    alert_cutoff = (now - timedelta(days=a_days)) if a_days is not None else None

    raw_count = (
        RawEvent.objects.filter(workspace_id=workspace_id, received_at__lt=raw_cutoff).count()
        if raw_cutoff is not None
        else 0
    )
    log_count = (
        NotificationLog.objects.filter(workspace_id=workspace_id, created_at__lt=log_cutoff).count()
        if log_cutoff is not None
        else 0
    )
    alert_count = (
        Alert.objects.filter(
            workspace_id=workspace_id,
            handling_status=AlertHandlingStatus.CLOSED,
            closed_at__lt=alert_cutoff,
        ).count()
        if alert_cutoff is not None
        else 0
    )
    return {
        "workspace_id": int(workspace_id),
        "dry_run": True,
        "raw_event_days": r_days,
        "notification_log_days": l_days,
        "closed_alert_days": a_days,
        "cutoffs": {
            "raw_events_before": raw_cutoff.isoformat() if raw_cutoff else None,
            "notification_logs_before": log_cutoff.isoformat() if log_cutoff else None,
            "closed_alerts_before": alert_cutoff.isoformat() if alert_cutoff else None,
        },
        "raw_events_candidates": raw_count,
        "notification_logs_candidates": log_count,
        "closed_alerts_candidates": alert_count,
        "raw_events_deleted": 0,
        "notification_logs_deleted": 0,
        "closed_alerts_deleted": 0,
    }


def _record_workspace_cleanup_audit(
    workspace_id: int,
    *,
    mode: str,
    actor_name: str,
    raw_deleted: int,
    log_deleted: int,
    alert_deleted: int,
    raw_event_days: int | None,
    notification_log_days: int | None,
    closed_alert_days: int | None,
) -> None:
    try:
        from apps.workspace.models import Workspace
        from apps.workspace.policy import normalize_alert_policy

        ws = Workspace.objects.filter(pk=workspace_id).first()
        if not ws:
            return
        settings_obj = dict(ws.settings) if isinstance(ws.settings, dict) else {}
        policy = normalize_alert_policy(settings_obj.get("alert_policy"))
        ret = dict(policy.get("retention") or {})
        ret["last_cleanup"] = {
            "mode": mode,
            "actor": actor_name,
            "executed_at": timezone.now().isoformat(),
            "raw_event_days": raw_event_days,
            "notification_log_days": notification_log_days,
            "closed_alert_days": closed_alert_days,
            "raw_events_deleted": raw_deleted,
            "notification_logs_deleted": log_deleted,
            "closed_alerts_deleted": alert_deleted,
        }
        policy["retention"] = ret
        settings_obj["alert_policy"] = policy
        ws.settings = settings_obj
        ws.save(update_fields=["settings", "updated_at"])
    except Exception as exc:
        logger.warning("Failed to persist cleanup audit for workspace %s: %s", workspace_id, exc)


def _cleanup_single_workspace(
    workspace_id: int,
    *,
    raw_event_days: int | None,
    notification_log_days: int | None,
    closed_alert_days: int | None,
    batch_size: int = 500,
) -> tuple[int, int, int]:
    now = timezone.now()
    raw_deleted = 0
    log_deleted = 0
    alert_deleted = 0

    if raw_event_days is not None:
        raw_qs = RawEvent.objects.filter(
            workspace_id=workspace_id,
            received_at__lt=now - timedelta(days=raw_event_days),
        )
        raw_deleted = _batched_delete(raw_qs, batch_size=batch_size)

    if notification_log_days is not None:
        log_qs = NotificationLog.objects.filter(
            workspace_id=workspace_id,
            created_at__lt=now - timedelta(days=notification_log_days),
        )
        log_deleted = _batched_delete(log_qs, batch_size=batch_size)

    if closed_alert_days is not None:
        from apps.incidents.service import sync_incidents_alert_counts

        alert_qs = Alert.objects.filter(
            workspace_id=workspace_id,
            handling_status=AlertHandlingStatus.CLOSED,
            closed_at__lt=now - timedelta(days=closed_alert_days),
        )
        affected_incident_ids: set[int] = set()
        while True:
            batch = list(alert_qs.order_by("pk").values_list("pk", "incident_id")[:batch_size])
            if not batch:
                break
            pks = [pk for pk, _ in batch]
            for _, inc_id in batch:
                if inc_id:
                    affected_incident_ids.add(int(inc_id))
            with sqlite_write_lock():
                Alert.objects.filter(pk__in=pks).delete()
            alert_deleted += len(pks)
        if affected_incident_ids:
            with sqlite_write_lock():
                sync_incidents_alert_counts(affected_incident_ids, workspace_id=workspace_id)

    return raw_deleted, log_deleted, alert_deleted


def cleanup_historical_data_impl(
    raw_event_days: int | None = None,
    notification_log_days: int | None = None,
    closed_alert_days: int | None = None,
    batch_size: int = 500,
    workspace_id: int | None = None,
) -> dict:
    """
    Opt-in, workspace-scoped lock-free batched cleanup of historical records.
    """
    from apps.workspace.models import Workspace

    if workspace_id is not None:
        r_days = _parse_positive_retention_days(raw_event_days)
        l_days = _parse_positive_retention_days(notification_log_days)
        a_days = _parse_positive_retention_days(closed_alert_days)
        if r_days is None and l_days is None and a_days is None:
            logger.info("Historical cleanup skipped (workspace_id=%s): no valid positive retention days", workspace_id)
            return {
                "workspace_id": workspace_id,
                "skipped": True,
                "reason": "no_valid_retention_days",
                "raw_events_deleted": 0,
                "notification_logs_deleted": 0,
                "closed_alerts_deleted": 0,
            }
        raw_deleted, log_deleted, alert_deleted = _cleanup_single_workspace(
            int(workspace_id),
            raw_event_days=r_days,
            notification_log_days=l_days,
            closed_alert_days=a_days,
            batch_size=batch_size,
        )
        _record_workspace_cleanup_audit(
            int(workspace_id),
            mode="manual",
            actor_name="manual",
            raw_deleted=raw_deleted,
            log_deleted=log_deleted,
            alert_deleted=alert_deleted,
            raw_event_days=r_days,
            notification_log_days=l_days,
            closed_alert_days=a_days,
        )
        logger.info(
            "Historical cleanup finished (workspace_id=%s): raw_events=%s, notification_logs=%s, closed_alerts=%s",
            workspace_id,
            raw_deleted,
            log_deleted,
            alert_deleted,
        )
        return {
            "workspace_id": int(workspace_id),
            "skipped": False,
            "raw_events_deleted": raw_deleted,
            "notification_logs_deleted": log_deleted,
            "closed_alerts_deleted": alert_deleted,
        }

    from apps.workspace.policy import get_workspace_alert_policy

    total_raw = 0
    total_log = 0
    total_alert = 0
    workspaces_processed = 0
    for ws in Workspace.objects.all().only("id", "settings"):
        policy = get_workspace_alert_policy(ws)
        ret = policy.get("retention") if isinstance(policy.get("retention"), dict) else None
        if not ret or ret.get("enabled") is not True:
            continue
        r_days = _parse_positive_retention_days(ret.get("raw_event_days"))
        l_days = _parse_positive_retention_days(ret.get("notification_log_days"))
        a_days = _parse_positive_retention_days(ret.get("closed_alert_days"))
        if r_days is None and l_days is None and a_days is None:
            continue
        rd, ld, ad = _cleanup_single_workspace(
            ws.id,
            raw_event_days=r_days,
            notification_log_days=l_days,
            closed_alert_days=a_days,
            batch_size=batch_size,
        )
        _record_workspace_cleanup_audit(
            ws.id,
            mode="scheduled",
            actor_name="celery-beat",
            raw_deleted=rd,
            log_deleted=ld,
            alert_deleted=ad,
            raw_event_days=r_days,
            notification_log_days=l_days,
            closed_alert_days=a_days,
        )
        total_raw += rd
        total_log += ld
        total_alert += ad
        workspaces_processed += 1

    if workspaces_processed == 0:
        logger.info("Scheduled historical cleanup skipped: no workspace has retention policy enabled")
        return {
            "workspace_id": None,
            "skipped": True,
            "reason": "no_workspace_retention_policy_enabled",
            "workspaces_processed": 0,
            "raw_events_deleted": 0,
            "notification_logs_deleted": 0,
            "closed_alerts_deleted": 0,
        }

    logger.info(
        "Scheduled historical cleanup finished (workspaces=%s): raw_events=%s, notification_logs=%s, closed_alerts=%s",
        workspaces_processed,
        total_raw,
        total_log,
        total_alert,
    )
    return {
        "workspace_id": None,
        "skipped": False,
        "workspaces_processed": workspaces_processed,
        "raw_events_deleted": total_raw,
        "notification_logs_deleted": total_log,
        "closed_alerts_deleted": total_alert,
    }
