"""
Celery Task Facade for Alert Ingestion, Routing, Escalation & Maintenance (S18.6-03).

Thin task-registration shell delegating domain logic to focused modules:
  - `apps.pipeline.ingest_service`: RawEvent ingestion, mapping & lease recovery
  - `apps.pipeline.dispatch_service`: Initial incident dispatch, group summary & log retry
  - `apps.pipeline.escalation_service`: Multi-tier escalation & durable Beat recovery
  - `apps.pipeline.maintenance_service`: Auto-resolve, silence/inhibit/heartbeat sync & retention cleanup

Public task names (`apps.pipeline.tasks.*`) and patchable collaborator bindings remain intact.
"""
from __future__ import annotations

from celery import shared_task
from django.conf import settings  # noqa: F401 - patchable by tests

from apps.incidents.service import route_and_group_alert  # noqa: F401 - patchable by tests
from apps.integrations.services import run_mapping_pipeline  # noqa: F401 - patchable by tests
from apps.notifications.dispatcher import dispatch_channel_notification  # noqa: F401 - patchable by tests
from apps.pipeline.dedup import upsert_alert_from_event  # noqa: F401 - patchable by tests

from .dispatch_service import (
    _incident_is_still_dispatchable,  # noqa: F401
    dispatch_incident_group_summary_impl,
    dispatch_incident_initial_impl,
    retry_notification_log_impl,
)
from .escalation_service import (
    _compute_next_escalation_slot,  # noqa: F401
    _schedule_next_escalation_if_needed,  # noqa: F401
    execute_escalation_step_impl,
    recover_due_escalations_impl,
)
from .ingest_service import (
    _is_sqlite_lock_error,  # noqa: F401
    _run_with_sqlite_lock_retry,  # noqa: F401
    _worker_holder_id,  # noqa: F401
    process_raw_event_impl,
    recover_stalled_raw_events_impl,
)
from .maintenance_service import (
    _batched_delete,  # noqa: F401
    _cleanup_single_workspace,  # noqa: F401
    _parse_positive_retention_days,  # noqa: F401
    _record_workspace_cleanup_audit,  # noqa: F401
    auto_resolve_stale_alerts_impl,
    check_missed_heartbeats_impl,
    cleanup_historical_data_impl,
    clear_expired_flapping_impl,
    preview_historical_cleanup,  # noqa: F401
    sync_expired_inhibits_impl,
    sync_expired_silences_impl,
    wake_expired_snoozed_incidents_impl,
)


@shared_task(
    name="apps.pipeline.tasks.process_raw_event",
    bind=True,
    max_retries=3,
    default_retry_delay=10,
    acks_late=True,
)
def process_raw_event(self, raw_event_id: int) -> dict:
    return process_raw_event_impl(self, raw_event_id)


@shared_task(name="apps.pipeline.tasks.recover_stalled_raw_events")
def recover_stalled_raw_events(
    pending_stale_seconds: int = 60,
    max_recovery_attempts: int = 5,
    limit: int = 100,
) -> dict:
    return recover_stalled_raw_events_impl(
        pending_stale_seconds=pending_stale_seconds,
        max_recovery_attempts=max_recovery_attempts,
        limit=limit,
    )


@shared_task(name="apps.pipeline.tasks.dispatch_incident_initial")
def dispatch_incident_initial(incident_id: int, epoch: int | None = None) -> dict:
    return dispatch_incident_initial_impl(incident_id, epoch=epoch)


@shared_task(
    name="apps.pipeline.tasks.execute_escalation_step",
    bind=True,
    max_retries=2,
    default_retry_delay=15,
)
def execute_escalation_step(
    self,
    incident_id: int,
    step_order: int,
    repeat_round: int = 0,
    epoch: int | None = None,
) -> dict:
    return execute_escalation_step_impl(
        self,
        incident_id,
        step_order,
        repeat_round=repeat_round,
        epoch=epoch,
    )


@shared_task(name="apps.pipeline.tasks.recover_due_escalations")
def recover_due_escalations(
    max_retry_attempts: int = 3,
    limit: int = 100,
    enqueue_stale_seconds: int = 60,
) -> dict:
    return recover_due_escalations_impl(
        max_retry_attempts=max_retry_attempts,
        limit=limit,
        enqueue_stale_seconds=enqueue_stale_seconds,
    )


@shared_task(name="apps.pipeline.tasks.retry_notification_log")
def retry_notification_log(log_id: int) -> dict:
    return retry_notification_log_impl(log_id)


@shared_task(name="apps.pipeline.tasks.auto_resolve_stale_alerts")
def auto_resolve_stale_alerts() -> dict:
    return auto_resolve_stale_alerts_impl()


@shared_task(name="apps.pipeline.tasks.dispatch_incident_group_summary")
def dispatch_incident_group_summary(incident_id: int) -> dict:
    return dispatch_incident_group_summary_impl(incident_id)


@shared_task(name="apps.pipeline.tasks.wake_expired_snoozed_incidents")
def wake_expired_snoozed_incidents() -> dict:
    return wake_expired_snoozed_incidents_impl()


@shared_task(name="apps.pipeline.tasks.sync_expired_silences")
def sync_expired_silences() -> dict:
    return sync_expired_silences_impl()


@shared_task(name="apps.pipeline.tasks.sync_expired_inhibits")
def sync_expired_inhibits() -> dict:
    return sync_expired_inhibits_impl()


@shared_task(name="apps.pipeline.tasks.check_missed_heartbeats")
def check_missed_heartbeats() -> dict:
    return check_missed_heartbeats_impl()


@shared_task(name="apps.pipeline.tasks.clear_expired_flapping")
def clear_expired_flapping() -> dict:
    return clear_expired_flapping_impl()


@shared_task(name="apps.pipeline.tasks.cleanup_historical_data")
def cleanup_historical_data(
    raw_event_days: int | None = None,
    notification_log_days: int | None = None,
    closed_alert_days: int | None = None,
    batch_size: int = 500,
    workspace_id: int | None = None,
) -> dict:
    return cleanup_historical_data_impl(
        raw_event_days=raw_event_days,
        notification_log_days=notification_log_days,
        closed_alert_days=closed_alert_days,
        batch_size=batch_size,
        workspace_id=workspace_id,
    )


@shared_task(name="apps.pipeline.tasks.sync_incident_cards")
def sync_incident_cards(incident_id: int, workspace_id: int | None = None, card_version: int | None = None) -> dict:
    from apps.notifications.card_sync import sync_incident_cards_impl

    return sync_incident_cards_impl(incident_id, workspace_id=workspace_id, target_version=card_version)


@shared_task(name="apps.pipeline.tasks.sync_warroom_members")
def sync_warroom_members_task(incident_id: int, extra_user_ids: list[int] | None = None, reason: str = "reassign") -> dict:
    from apps.incidents.warroom_linkage import sync_warroom_members_for_incident

    return sync_warroom_members_for_incident(incident_id, extra_user_ids=extra_user_ids, reason=reason)


@shared_task(name="apps.pipeline.tasks.handle_incident_resolved_warroom")
def handle_incident_resolved_warroom_task(incident_id: int) -> dict:
    from apps.incidents.warroom_linkage import handle_incident_resolved_warroom_linkage

    return handle_incident_resolved_warroom_linkage(incident_id)


@shared_task(name="apps.pipeline.tasks.handle_incident_reopened_warroom")
def handle_incident_reopened_warroom_task(incident_id: int) -> dict:
    from apps.incidents.warroom_linkage import handle_incident_reopened_warroom_linkage

    return handle_incident_reopened_warroom_linkage(incident_id)


@shared_task(name="apps.pipeline.tasks.archive_due_warrooms")
def archive_due_warrooms(limit: int = 100) -> dict:
    from apps.incidents.warroom_linkage import archive_due_warrooms_impl

    return archive_due_warrooms_impl(limit=limit)
