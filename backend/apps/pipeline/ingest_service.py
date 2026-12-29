"""
Pipeline Ingestion & RawEvent Lease Recovery Service (S18.6-03).

Handles recoverable, idempotent asynchronous alert ingestion, mapping,
drop/silence/inhibit evaluation, per-sub-item ledger persistence, and stalled
RawEvent lease recovery. Resolves monkeypatchable dependencies through
`apps.pipeline.tasks` for full test-suite compatibility.
"""
from __future__ import annotations

from datetime import timedelta
import logging
import os
import socket
import time
import uuid

from django.db import OperationalError, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.alerts.models import (
    Alert,
    DropRule,
    InhibitRule,
    RawEvent,
    RawEventStatus,
    RawEventSubItem,
    RawEventSubItemOutcome,
    SilenceRule,
)
from apps.pipeline.locks import LockAcquisitionError, sqlite_write_lock

logger = logging.getLogger(__name__)


def _tasks_mod():
    from . import tasks as _tasks

    return _tasks


def _is_sqlite_lock_error(exc: Exception) -> bool:
    return isinstance(exc, OperationalError) and "locked" in str(exc).lower()


def _run_with_sqlite_lock_retry(fn, max_attempts: int = 5):
    """Retry transient SQLite 'database is locked' errors across multi-process contention."""
    for attempt in range(1, max_attempts + 1):
        try:
            with sqlite_write_lock():
                return fn()
        except OperationalError as exc:
            if not _is_sqlite_lock_error(exc) or attempt == max_attempts:
                raise
            time.sleep(0.05 * (2 ** (attempt - 1)))


def _worker_holder_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"[:128]


def process_raw_event_impl(task_self, raw_event_id: int) -> dict:
    """
    Recoverable, idempotent asynchronous alert pipeline (R02 + R03):
      1. Atomic lease claim: only claims PENDING/FAILED or expired-lease PROCESSING events,
         preventing two workers from processing the same RawEvent simultaneously.
      2. Adapter unpack + mapping + enrichment + tag rules + silence/inhibit/drop matching.
      3. Per-sub-event `RawEventSubItem` ledger committed atomically in the SAME transaction as
         Alert upsert (or DropRule increment), followed by a separate retryable routing phase.
      4. Explicit terminal FAILED state (with error_msg & cleared lease) when lock retries exhaust.
    """
    tasks_mod = _tasks_mod()
    settings = tasks_mod.settings

    try:
        raw_event = RawEvent.objects.select_related("integration", "workspace").get(pk=raw_event_id)
    except RawEvent.DoesNotExist:
        logger.warning("RawEvent %s not found; skipping.", raw_event_id)
        return {"raw_event_id": raw_event_id, "status": "missing"}

    now = timezone.now()
    lease_ttl_seconds = max(30, int(getattr(settings, "BUBUSENTRY_RAWEVENT_LEASE_SECONDS", 120)))
    holder = _worker_holder_id()

    def _claim_raw_event():
        return (
            RawEvent.objects.filter(pk=raw_event_id)
            .filter(
                Q(process_status__in=[RawEventStatus.PENDING, RawEventStatus.FAILED])
                | Q(process_status=RawEventStatus.PROCESSING, lease_expires_at__lte=now)
                | Q(process_status=RawEventStatus.PROCESSING, lease_expires_at__isnull=True)
            )
            .update(
                process_status=RawEventStatus.PROCESSING,
                claimed_by=holder,
                claimed_at=now,
                lease_expires_at=now + timedelta(seconds=lease_ttl_seconds),
                last_attempt_at=now,
                attempt_count=F("attempt_count") + 1,
            )
        )

    claimed = _run_with_sqlite_lock_retry(_claim_raw_event)
    if not claimed:
        latest_status = RawEvent.objects.filter(pk=raw_event_id).values_list("process_status", flat=True).first()
        if latest_status == RawEventStatus.DONE:
            logger.info("RawEvent %s already DONE; skipping duplicate delivery.", raw_event_id)
            return {
                "raw_event_id": raw_event.id,
                "status": RawEventStatus.DONE,
                "skipped_duplicate": True,
                "event_count": raw_event.event_count,
                "dropped_count": 0,
                "alert_ids": [],
                "incident_ids": [],
            }
        logger.info("RawEvent %s already claimed by another active worker; skipping.", raw_event_id)
        return {
            "raw_event_id": raw_event.id,
            "status": latest_status or RawEventStatus.PROCESSING,
            "skipped_already_claimed": True,
            "event_count": raw_event.event_count,
            "dropped_count": 0,
            "alert_ids": [],
            "incident_ids": [],
        }

    # Load existing normalized sub-item progress in ONE query (O(N), zero quadratic JSON rewrites)
    sub_items_by_idx: dict[int, RawEventSubItem] = {
        s.sub_index: s
        for s in RawEventSubItem.objects.select_related("alert").filter(raw_event_id=raw_event_id)
    }
    legacy_done_indices: set[int] = set(
        int(i) for i in (raw_event.processed_sub_indices or []) if str(i).isdigit()
    )

    def _completed_sub_indices() -> list[int]:
        done_set = set(legacy_done_indices)
        done_set.update(
            RawEventSubItem.objects.filter(
                raw_event_id=raw_event_id,
                outcome__in=[RawEventSubItemOutcome.DROPPED, RawEventSubItemOutcome.ROUTED],
            ).values_list("sub_index", flat=True)
        )
        return sorted(done_set)

    def _renew_lease() -> bool:
        return bool(
            RawEvent.objects.filter(
                pk=raw_event_id,
                claimed_by=holder,
                process_status=RawEventStatus.PROCESSING,
            ).update(lease_expires_at=timezone.now() + timedelta(seconds=lease_ttl_seconds))
        )

    try:
        result = tasks_mod.run_mapping_pipeline(
            integration=raw_event.integration,
            payload=raw_event.payload,
            headers=raw_event.headers,
            include_enrichment=True,
        )
        normalized_list = []
        alert_ids = []
        incident_ids = []
        dropped_count = 0

        for idx, item in enumerate(result["events"]):
            # Fencing & lease renewal before each sub-event (#06): abort immediately if ownership lost
            if not _run_with_sqlite_lock_retry(_renew_lease):
                logger.warning(
                    "RawEvent %s lease lost by holder %s before sub-item %s; aborting without state overwrite.",
                    raw_event_id,
                    holder,
                    idx,
                )
                return {
                    "raw_event_id": raw_event.id,
                    "status": "lease_lost",
                    "event_count": len(normalized_list),
                    "dropped_count": dropped_count,
                    "alert_ids": alert_ids,
                    "incident_ids": incident_ids,
                }

            norm = item["normalized"]
            normalized_list.append(norm)
            sub_item = sub_items_by_idx.get(idx)
            if idx in legacy_done_indices or (
                sub_item is not None
                and sub_item.outcome in (RawEventSubItemOutcome.DROPPED, RawEventSubItemOutcome.ROUTED)
            ):
                continue

            drop_match = item.get("drop_match")
            if drop_match and (sub_item is None or sub_item.ingested_at is None):
                dropped_count += 1
                rule_id = drop_match["rule_id"]
                fp_str = str(norm.get("fingerprint") or "")[:128]

                def _commit_drop(rid=rule_id, _idx=idx, _fp=fp_str) -> bool:
                    with transaction.atomic():
                        still_owner = (
                            RawEvent.objects.select_for_update()
                            .filter(
                                pk=raw_event_id,
                                claimed_by=holder,
                                process_status=RawEventStatus.PROCESSING,
                            )
                            .exists()
                        )
                        if not still_owner:
                            return False
                        existing = RawEventSubItem.objects.filter(
                            raw_event_id=raw_event_id,
                            sub_index=_idx,
                            outcome=RawEventSubItemOutcome.DROPPED,
                        ).exists()
                        if existing:
                            return True
                        ts = timezone.now()
                        DropRule.objects.filter(pk=rid).update(
                            dropped_count=F("dropped_count") + 1,
                            last_dropped_at=ts,
                        )
                        RawEventSubItem.objects.update_or_create(
                            raw_event=raw_event,
                            sub_index=_idx,
                            defaults={
                                "fingerprint": _fp,
                                "outcome": RawEventSubItemOutcome.DROPPED,
                                "ingested_at": ts,
                                "routed_at": ts,
                            },
                        )
                        return True

                if not _run_with_sqlite_lock_retry(_commit_drop):
                    logger.warning(
                        "RawEvent %s lease lost by holder %s before committing dropped sub-item %s; aborting.",
                        raw_event_id,
                        holder,
                        idx,
                    )
                    return {
                        "raw_event_id": raw_event.id,
                        "status": "lease_lost",
                        "event_count": len(normalized_list),
                        "dropped_count": dropped_count,
                        "alert_ids": alert_ids,
                        "incident_ids": incident_ids,
                    }
                continue

            # Phase 1 (Ingest): Reuse already-ingested alert if routing crashed on a prior attempt (zero double-count!)
            if sub_item is not None and sub_item.ingested_at is not None and sub_item.alert is not None:
                alert = sub_item.alert
            else:
                silence_match = item.get("silence_match")
                silence_rule = (
                    SilenceRule.objects.filter(pk=silence_match["rule_id"]).first()
                    if silence_match
                    else None
                )
                inhibit_match = item.get("inhibit_match")
                inhibit_rule = (
                    InhibitRule.objects.filter(pk=inhibit_match["rule_id"]).first()
                    if inhibit_match
                    else None
                )
                inhibit_source_alert = (
                    Alert.objects.filter(pk=inhibit_match["source_alert_id"]).first()
                    if inhibit_match and inhibit_match.get("source_alert_id")
                    else None
                )
                alert, _ = _run_with_sqlite_lock_retry(
                    lambda _norm=norm, _sr=silence_rule, _ir=inhibit_rule, _isa=inhibit_source_alert, _idx=idx: tasks_mod.upsert_alert_from_event(
                        integration=raw_event.integration,
                        raw_event=raw_event,
                        normalized=_norm,
                        silence_rule=_sr,
                        inhibit_rule=_ir,
                        inhibit_source_alert=_isa,
                        sub_index=_idx,
                    )
                )
            alert_ids.append(alert.id)

            # Phase 2 (Routing): Independently retryable without re-running Alert upsert
            incident, _ = _run_with_sqlite_lock_retry(lambda _alert=alert: tasks_mod.route_and_group_alert(_alert))
            if incident is not None:
                incident_ids.append(incident.id)

            inc_id = incident.id if incident is not None else None

            def _mark_sub_routed(
                _idx=idx,
                _aid=alert.id,
                _iid=inc_id,
                _fp=str(norm.get("fingerprint") or "")[:128],
            ) -> bool:
                with transaction.atomic():
                    still_owner = (
                        RawEvent.objects.select_for_update()
                        .filter(
                            pk=raw_event_id,
                            claimed_by=holder,
                            process_status=RawEventStatus.PROCESSING,
                        )
                        .exists()
                    )
                    if not still_owner:
                        return False
                    ts = timezone.now()
                    RawEventSubItem.objects.update_or_create(
                        raw_event=raw_event,
                        sub_index=_idx,
                        defaults={
                            "fingerprint": _fp,
                            "outcome": RawEventSubItemOutcome.ROUTED,
                            "alert_id": _aid,
                            "incident_id": _iid,
                            "ingested_at": sub_items_by_idx[_idx].ingested_at
                            if (_idx in sub_items_by_idx and sub_items_by_idx[_idx].ingested_at)
                            else ts,
                            "routed_at": ts,
                        },
                    )
                    return True

            if not _run_with_sqlite_lock_retry(_mark_sub_routed):
                logger.warning(
                    "RawEvent %s lease lost by holder %s before updating routed sub-item %s; aborting.",
                    raw_event_id,
                    holder,
                    idx,
                )
                return {
                    "raw_event_id": raw_event.id,
                    "status": "lease_lost",
                    "event_count": len(normalized_list),
                    "dropped_count": dropped_count,
                    "alert_ids": alert_ids,
                    "incident_ids": incident_ids,
                }

        def _mark_done() -> bool:
            return bool(
                RawEvent.objects.filter(
                    pk=raw_event_id,
                    claimed_by=holder,
                    process_status=RawEventStatus.PROCESSING,
                ).update(
                    normalized_events=normalized_list,
                    event_count=len(normalized_list),
                    processed_sub_indices=_completed_sub_indices(),
                    process_status=RawEventStatus.DONE,
                    lease_expires_at=None,
                    error_msg="",
                    processed_at=timezone.now(),
                )
            )

        marked_done = _run_with_sqlite_lock_retry(_mark_done)
        if not marked_done:
            logger.warning(
                "RawEvent %s lease lost by holder %s before marking DONE; leaving newer owner's state intact.",
                raw_event_id,
                holder,
            )
            return {
                "raw_event_id": raw_event.id,
                "status": "lease_lost",
                "event_count": len(normalized_list),
                "dropped_count": dropped_count,
                "alert_ids": alert_ids,
                "incident_ids": incident_ids,
            }
        return {
            "raw_event_id": raw_event.id,
            "status": RawEventStatus.DONE,
            "event_count": len(normalized_list),
            "dropped_count": dropped_count,
            "alert_ids": alert_ids,
            "incident_ids": incident_ids,
        }
    except LockAcquisitionError as exc:
        logger.warning("RawEvent %s lock contention: %s", raw_event_id, exc)
        if not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False) and task_self.request.retries < task_self.max_retries:
            try:
                _run_with_sqlite_lock_retry(
                    lambda: RawEvent.objects.filter(
                        pk=raw_event_id,
                        claimed_by=holder,
                        process_status=RawEventStatus.PROCESSING,
                    ).update(
                        process_status=RawEventStatus.PENDING,
                        lease_expires_at=None,
                        error_msg=f"lock_retry({task_self.request.retries + 1}/{task_self.max_retries}): {exc}"[:2000],
                        last_attempt_at=timezone.now(),
                    )
                )
            except Exception as reset_exc:
                logger.warning("Failed to reset RawEvent %s to PENDING before lock retry: %s", raw_event_id, reset_exc)
            raise task_self.retry(exc=exc, countdown=2)
        marked_exhausted = False
        try:

            def _mark_lock_exhausted() -> bool:
                ts = timezone.now()
                return bool(
                    RawEvent.objects.filter(
                        pk=raw_event_id,
                        claimed_by=holder,
                        process_status=RawEventStatus.PROCESSING,
                    ).update(
                        process_status=RawEventStatus.FAILED,
                        lease_expires_at=None,
                        processed_sub_indices=_completed_sub_indices(),
                        error_msg=f"lock_retry_exhausted: {exc}"[:2000],
                        processed_at=ts,
                        last_attempt_at=ts,
                    )
                )

            marked_exhausted = _run_with_sqlite_lock_retry(_mark_lock_exhausted)
        except Exception:
            logger.exception("Failed to persist lock_retry_exhausted FAILED status for RawEvent %s", raw_event_id)
        return {
            "raw_event_id": raw_event.id,
            "status": "lock_retry_exhausted" if marked_exhausted else "lease_lost",
            "error": str(exc),
        }
    except Exception as exc:
        logger.exception("Failed to process RawEvent %s: %s", raw_event_id, exc)
        marked_failed = False
        try:

            def _mark_failed() -> bool:
                ts = timezone.now()
                return bool(
                    RawEvent.objects.filter(
                        pk=raw_event_id,
                        claimed_by=holder,
                        process_status=RawEventStatus.PROCESSING,
                    ).update(
                        process_status=RawEventStatus.FAILED,
                        lease_expires_at=None,
                        processed_sub_indices=_completed_sub_indices(),
                        error_msg=str(exc)[:2000],
                        processed_at=ts,
                        last_attempt_at=ts,
                    )
                )

            marked_failed = _run_with_sqlite_lock_retry(_mark_failed)
        except Exception:
            logger.exception("Failed to persist FAILED status for RawEvent %s", raw_event_id)
        return {
            "raw_event_id": raw_event.id,
            "status": RawEventStatus.FAILED if marked_failed else "lease_lost",
            "error": str(exc),
        }


def recover_stalled_raw_events_impl(
    pending_stale_seconds: int = 60,
    max_recovery_attempts: int = 5,
    limit: int = 100,
) -> dict:
    """
    Periodic recovery scanner (R03 + #06):
      - Re-enqueues PENDING RawEvents whose initial broker `delay()` failed or lagged past `pending_stale_seconds`.
      - Re-enqueues PROCESSING RawEvents whose worker crashed and `lease_expires_at` has elapsed.
      - Marks events exceeding `max_recovery_attempts` as terminal FAILED with conditional fencing
        so an active worker's renewed lease or completed DONE status is NEVER overwritten.
    """
    tasks_mod = _tasks_mod()
    now = timezone.now()
    pending_cutoff = now - timedelta(seconds=max(5, int(pending_stale_seconds)))
    stalled_qs = (
        RawEvent.objects.filter(
            Q(process_status=RawEventStatus.PENDING, received_at__lte=pending_cutoff)
            | Q(process_status=RawEventStatus.PROCESSING, lease_expires_at__lte=now)
            | Q(process_status=RawEventStatus.PROCESSING, lease_expires_at__isnull=True, received_at__lte=pending_cutoff)
        )
        .order_by("received_at", "id")[:limit]
    )

    requeued = 0
    exhausted = 0
    for ev in stalled_qs:
        if int(ev.attempt_count or 0) >= max_recovery_attempts:

            def _mark_exhausted_fenced(_ev=ev):
                qs = RawEvent.objects.filter(
                    pk=_ev.id,
                    process_status=_ev.process_status,
                    claimed_by=_ev.claimed_by,
                )
                if _ev.process_status == RawEventStatus.PROCESSING:
                    qs = qs.filter(Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True))
                return qs.update(
                    process_status=RawEventStatus.FAILED,
                    lease_expires_at=None,
                    error_msg=f"max_recovery_attempts_exceeded ({max_recovery_attempts})",
                    processed_at=now,
                    last_attempt_at=now,
                )

            if _run_with_sqlite_lock_retry(_mark_exhausted_fenced):
                exhausted += 1
            continue
        try:
            tasks_mod.process_raw_event.delay(ev.id)
            requeued += 1
        except Exception as exc:
            logger.warning("Recovery enqueue failed for RawEvent #%s: %s", ev.id, exc)

    return {"requeued": requeued, "exhausted": exhausted}
