"""
Shared Escalation Execution Ledger Classification & Notification Retry/Verify Synchronization.

Single source of truth for:
  1. Classifying per-channel delivery results (`success` / `failed` / `unknown`) without
     promoting ambiguous `unknown` receipts into blind auto-retries (AGENTS.md Rule 6).
  2. Synchronizing `IncidentEscalationExecution` (and `Incident.last_notified_at`, escalation
     level, pending escalation events, and post-initial group summary) when a linked
     `NotificationLog` is retried (manual API, Celery async retry, verify+retry) or manually
     verified (`delivered` / `failed`).

State invariants enforced on every sync:
  - Exact execution binding: resolves target execution by frozen `_retry_meta.escalation_ref.execution_id`
    or exact `channel_results_json[ch_id].log_id` match; NEVER fuzzy-matches across epochs/steps.
  - Lock hygiene: external HTTP I/O completes BEFORE acquiring row locks; uses `select_for_update().first()`.
  - Epoch, terminal & lease fencing: refuses to mutate `SKIPPED` executions, stale epochs, or
    executions currently held by an unexpired `RUNNING` lease.
  - Monotonic anti-downgrade: an older log cannot overwrite a newer successful attempt for the same channel.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.common.reliability import claim_leased_row, finalize_leased_row, schedule_after_commit
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
)
from apps.notifications.models import NotificationLog, NotificationLogStatus

from .ingest_service import _run_with_sqlite_lock_retry

logger = logging.getLogger(__name__)


def classify_channel_results(channel_results: dict[str, Any] | None) -> tuple[int, int, int]:
    """Return `(total_success, total_failed, total_unknown)` from `channel_results_json`."""
    if not isinstance(channel_results, dict):
        return 0, 0, 0
    total_success = 0
    total_failed = 0
    total_unknown = 0
    for entry in channel_results.values():
        if not isinstance(entry, dict):
            continue
        st = entry.get("status")
        if st == "success":
            total_success += 1
        elif st == "failed":
            total_failed += 1
        elif st == "unknown":
            total_unknown += 1
    return total_success, total_failed, total_unknown


def compute_execution_status(
    channel_results: dict[str, Any] | None,
    *,
    has_channels: bool = True,
) -> str:
    """
    Compute canonical `EscalationExecutionStatus` from per-channel outcomes:
      - No configured channels -> SUCCEEDED
      - All channels succeeded (0 failed, 0 unknown) -> SUCCEEDED
      - Zero explicit failures and >=1 unknown channel -> UNKNOWN (awaiting manual verification; excluded from Beat SQL scan)
      - Mix of success and explicit failure -> PARTIAL
      - Otherwise (0 success, >=1 explicit failure) -> FAILED
    """
    total_success, total_failed, total_unknown = classify_channel_results(channel_results)
    if not has_channels:
        return EscalationExecutionStatus.SUCCEEDED
    if total_failed == 0 and total_unknown == 0 and total_success > 0:
        return EscalationExecutionStatus.SUCCEEDED
    if total_failed == 0 and total_unknown > 0:
        return EscalationExecutionStatus.UNKNOWN
    if total_success > 0 and total_failed > 0:
        return EscalationExecutionStatus.PARTIAL
    return EscalationExecutionStatus.FAILED


@dataclass(frozen=True)
class RetryLeaseHandle:
    """Active `IncidentEscalationExecution` lease acquired before external retry HTTP I/O."""

    execution_id: int
    escalation_epoch: int
    lease_token: str
    previous_status: str


def acquire_execution_retry_lease(log: NotificationLog, *, lease_seconds: int = 60) -> RetryLeaseHandle | None:
    """
    Atomically claim the owning `IncidentEscalationExecution` row BEFORE executing external
    retry HTTP I/O so Beat recovery and concurrent operator clicks cannot double-send.
    Raises `ValueError` when an unexpired lease is already held by another worker/operator.
    """
    if not isinstance(log, NotificationLog) or not log.incident_id or not log.channel_id:
        return None
    ch_key = str(log.channel_id)
    lineage_ids = _collect_lineage_log_ids(log, None)
    exec_id = _extract_execution_id(log, None)
    if exec_id is None:
        exec_id = _find_exact_execution_id_by_log_lineage(
            log.workspace_id,
            log.incident_id,
            ch_key,
            lineage_ids,
        )
    if exec_id is None:
        return None

    now = timezone.now()
    state: dict[str, Any] = {"handle": None, "conflict": False}

    def _claim_in_tx() -> None:
        with transaction.atomic():
            exec_row = (
                IncidentEscalationExecution.objects.select_for_update()
                .filter(
                    pk=exec_id,
                    workspace_id=log.workspace_id,
                    incident_id=log.incident_id,
                )
                .first()
            )
            if exec_row is None:
                return
            if exec_row.status in (
                EscalationExecutionStatus.SUCCEEDED,
                EscalationExecutionStatus.SKIPPED,
            ):
                return

            inc_epoch = (
                Incident.objects.filter(pk=log.incident_id, workspace_id=log.workspace_id)
                .values_list("escalation_epoch", flat=True)
                .first()
            )
            if inc_epoch is None or int(inc_epoch or 1) != int(exec_row.escalation_epoch or 1):
                return

            if exec_row.status == EscalationExecutionStatus.RUNNING:
                if exec_row.lease_expires_at is not None and exec_row.lease_expires_at > now:
                    state["conflict"] = True
                    return
                restore_status = (
                    compute_execution_status(
                        exec_row.channel_results_json,
                        has_channels=bool(exec_row.channel_results_json),
                    )
                    if exec_row.channel_results_json
                    else EscalationExecutionStatus.FAILED
                )
            else:
                restore_status = exec_row.status

            epoch_exists = [
                Exists(
                    Incident.objects.filter(
                        pk=OuterRef("incident_id"),
                        escalation_epoch=exec_row.escalation_epoch,
                    )
                )
            ]
            claim_res = claim_leased_row(
                IncidentEscalationExecution,
                exec_row.pk,
                running_status=EscalationExecutionStatus.RUNNING,
                claimable_q=(
                    Q(
                        status__in=[
                            EscalationExecutionStatus.PENDING,
                            EscalationExecutionStatus.FAILED,
                            EscalationExecutionStatus.PARTIAL,
                            EscalationExecutionStatus.UNKNOWN,
                        ]
                    )
                    | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__lte=now)
                    | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__isnull=True)
                ),
                lease_seconds=lease_seconds,
                attempt_field=None,
                exists_checks=epoch_exists,
                extra_updates={"updated_at": now},
                now=now,
            )
            if not claim_res.claimed:
                state["conflict"] = True
                return
            state["handle"] = RetryLeaseHandle(
                execution_id=exec_row.pk,
                escalation_epoch=int(exec_row.escalation_epoch or 1),
                lease_token=claim_res.lease_token,
                previous_status=restore_status,
            )

    _run_with_sqlite_lock_retry(_claim_in_tx)
    if state["conflict"]:
        raise ValueError("该故障升级步骤正在派发或重试中，请稍后再试，避免重复发送。")
    return state["handle"]


def release_execution_retry_lease_on_error(lease_handle: RetryLeaseHandle | None) -> bool:
    """Safely release a retry lease back to its previous non-RUNNING status on exception."""
    if lease_handle is None or not lease_handle.lease_token:
        return False
    now = timezone.now()
    released = {"ok": False}

    def _release() -> None:
        with transaction.atomic():
            released["ok"] = finalize_leased_row(
                IncidentEscalationExecution,
                lease_handle.execution_id,
                lease_handle.lease_token,
                running_status=EscalationExecutionStatus.RUNNING,
                target_status=lease_handle.previous_status,
                extra_updates={"updated_at": now},
            )

    _run_with_sqlite_lock_retry(_release)
    return bool(released["ok"])


def record_dispatch_log_outcome(channel_results: dict[str, dict], ch_key: str, log) -> str:
    """
    Record a `dispatch_channel_notification` result (or test mock) into `channel_results[ch_key]`.
    Returns error text (empty string on success/accepted/skipped).
    """
    raw_log_id = getattr(log, "id", None)
    safe_log_id = raw_log_id if isinstance(raw_log_id, int) and not isinstance(raw_log_id, bool) else None
    log_status = getattr(log, "status", None)
    now_iso = timezone.now().isoformat()
    if (
        log is None
        or not isinstance(log_status, str)
        or log_status
        in (
            NotificationLogStatus.SUCCESS,
            NotificationLogStatus.ACCEPTED,
            NotificationLogStatus.SKIPPED,
        )
    ):
        channel_results[ch_key] = {
            "status": "success",
            "delivery_status": log_status if isinstance(log_status, str) else "success",
            "log_id": safe_log_id,
            "attempted_at": now_iso,
        }
        return ""
    if log_status == NotificationLogStatus.UNKNOWN:
        err_txt = str(getattr(log, "response_body", "") or "delivery_outcome_unknown")[:300]
        channel_results[ch_key] = {
            "status": "unknown",
            "delivery_status": "unknown",
            "log_id": safe_log_id,
            "error": err_txt,
            "attempted_at": now_iso,
        }
        return err_txt
    err_txt = str(getattr(log, "response_body", "") or f"status={log_status}")[:300]
    channel_results[ch_key] = {
        "status": "failed",
        "delivery_status": str(log_status or "failed"),
        "log_id": safe_log_id,
        "error": err_txt,
        "attempted_at": now_iso,
    }
    return err_txt


def map_notification_log_to_channel_entry(log: NotificationLog, *, now=None) -> dict[str, Any]:
    """Convert a `NotificationLog` instance into the canonical `channel_results_json` entry."""
    ts = (now or timezone.now()).isoformat()
    log_status = getattr(log, "status", None)
    safe_log_id = log.id if isinstance(getattr(log, "id", None), int) and not isinstance(log.id, bool) else None
    if log_status in (
        NotificationLogStatus.SUCCESS,
        NotificationLogStatus.ACCEPTED,
        NotificationLogStatus.SKIPPED,
    ):
        return {
            "status": "success",
            "delivery_status": log_status,
            "log_id": safe_log_id,
            "attempted_at": ts,
        }
    if log_status == NotificationLogStatus.UNKNOWN:
        err_txt = str(getattr(log, "response_body", "") or "delivery_outcome_unknown")[:300]
        return {
            "status": "unknown",
            "delivery_status": "unknown",
            "log_id": safe_log_id,
            "error": err_txt,
            "attempted_at": ts,
        }
    err_txt = str(getattr(log, "response_body", "") or f"status={log_status}")[:300]
    return {
        "status": "failed",
        "delivery_status": str(log_status or "failed"),
        "log_id": safe_log_id,
        "error": err_txt,
        "attempted_at": ts,
    }


def schedule_remaining_group_summary_if_needed(
    incident_id: int,
    *,
    interval_sec: int,
    remaining_pending: int,
    is_snoozed: bool = False,
) -> None:
    """
    After an initial dispatch commits `last_notified_at`, schedule ONE throttled group summary
    if additional alerts arrived while initial dispatch was in flight.
    """
    if remaining_pending <= 0 or interval_sec <= 0 or is_snoozed:
        return
    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        # Eager mode executes countdown tasks immediately; never fire an interval summary at t=0.
        return

    from .tasks import dispatch_incident_group_summary

    schedule_after_commit(
        dispatch_incident_group_summary.apply_async,
        args=[incident_id],
        countdown=max(1, int(interval_sec)),
    )


def deduct_initial_pending_alerts_in_tx(
    incident_id: int,
    *,
    expected_epoch: int,
    pending_before_initial: int,
    extra_updates: dict[str, Any],
) -> tuple[int, int, bool]:
    """
    Atomically apply `extra_updates` to `Incident` (matching `expected_epoch`) and subtract
    `pending_before_initial` (floored at 0) so alerts already covered by the initial dispatch
    do not trigger a redundant incremental summary while preserving alerts that arrived in flight.

    Returns `(remaining_pending, interval_sec, is_snoozed)`.
    """
    updates = dict(extra_updates)
    if pending_before_initial > 0:
        updates["pending_group_alerts"] = Greatest(0, F("pending_group_alerts") - int(pending_before_initial))
    updated = Incident.objects.filter(pk=incident_id, escalation_epoch=expected_epoch).update(**updates)
    if not updated:
        return 0, 0, True

    row = (
        Incident.objects.filter(pk=incident_id)
        .values("pending_group_alerts", "snoozed_until", "routing_rule__group_interval_seconds")
        .first()
    )
    if not row:
        return 0, 0, True
    now = timezone.now()
    snoozed_until = row.get("snoozed_until")
    is_snoozed = bool(snoozed_until and snoozed_until > now)
    return (
        int(row.get("pending_group_alerts") or 0),
        int(row.get("routing_rule__group_interval_seconds") or 0),
        is_snoozed,
    )


def _extract_retry_meta(log: NotificationLog | None) -> dict[str, Any]:
    if log is None or not isinstance(getattr(log, "payload", None), dict):
        return {}
    rm = log.payload.get("_retry_meta")
    return rm if isinstance(rm, dict) else {}


def _extract_execution_id(target_log: NotificationLog, source_log: NotificationLog | None) -> int | None:
    for candidate in (target_log, source_log):
        rm = _extract_retry_meta(candidate)
        ref = rm.get("escalation_ref")
        if isinstance(ref, dict):
            raw_id = ref.get("execution_id")
            if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
                return raw_id
    return None


def _collect_lineage_log_ids(target_log: NotificationLog, source_log: NotificationLog | None) -> set[int]:
    ids: set[int] = set()
    for candidate in (target_log, source_log):
        if candidate is None:
            continue
        cid = getattr(candidate, "id", None)
        if isinstance(cid, int) and not isinstance(cid, bool):
            ids.add(cid)
        rm = _extract_retry_meta(candidate)
        oid = rm.get("origin_log_id")
        if isinstance(oid, int) and not isinstance(oid, bool):
            ids.add(oid)
    return ids


def _find_exact_execution_id_by_log_lineage(
    workspace_id: int,
    incident_id: int,
    ch_key: str,
    lineage_ids: set[int],
) -> int | None:
    if not lineage_ids:
        return None
    candidates = (
        IncidentEscalationExecution.objects.filter(
            workspace_id=workspace_id,
            incident_id=incident_id,
        )
        .order_by("-escalation_epoch", "-id")
        .only("id", "channel_results_json")
    )
    for row in candidates:
        results = row.channel_results_json if isinstance(row.channel_results_json, dict) else {}
        entry = results.get(ch_key)
        if isinstance(entry, dict) and entry.get("log_id") in lineage_ids:
            return row.id
    return None


def sync_escalation_execution_from_notification_log(
    target_log: NotificationLog,
    *,
    source_log: NotificationLog | None = None,
    lease_handle: RetryLeaseHandle | None = None,
) -> IncidentEscalationExecution | None:
    """
    Synchronize a retried or manually verified `NotificationLog` back to its owning
    `IncidentEscalationExecution` inside a short atomic transaction.
    When `lease_handle` is supplied, strictly fences writeback on `(status=RUNNING, lease_token)`
    and atomically releases the lease.
    """
    if not isinstance(target_log, NotificationLog):
        return None
    if not target_log.incident_id or not target_log.channel_id:
        return None

    ch_key = str(target_log.channel_id)
    lineage_ids = _collect_lineage_log_ids(target_log, source_log)
    exec_id = lease_handle.execution_id if lease_handle is not None else _extract_execution_id(target_log, source_log)
    if exec_id is None:
        exec_id = _find_exact_execution_id_by_log_lineage(
            target_log.workspace_id,
            target_log.incident_id,
            ch_key,
            lineage_ids,
        )
    if exec_id is None:
        return None

    now = timezone.now()
    new_entry = map_notification_log_to_channel_entry(target_log, now=now)
    sync_result: dict[str, Any] = {"exec_row": None}

    def _apply_sync() -> None:
        with transaction.atomic():
            exec_row = (
                IncidentEscalationExecution.objects.select_for_update()
                .filter(
                    pk=exec_id,
                    workspace_id=target_log.workspace_id,
                    incident_id=target_log.incident_id,
                )
                .first()
            )
            if exec_row is None:
                return

            if lease_handle is not None:
                # Strict lease fencing: if lease expired and another worker took over, abort writeback.
                if (
                    exec_row.status != EscalationExecutionStatus.RUNNING
                    or exec_row.lease_token != lease_handle.lease_token
                ):
                    return
            else:
                # Terminal SKIPPED rows or active unexpired leases must never be mutated out-of-band.
                if exec_row.status == EscalationExecutionStatus.SKIPPED:
                    return
                if (
                    exec_row.status == EscalationExecutionStatus.RUNNING
                    and exec_row.lease_expires_at is not None
                    and exec_row.lease_expires_at > now
                ):
                    return

            inc_row = (
                Incident.objects.select_for_update()
                .filter(pk=target_log.incident_id, workspace_id=target_log.workspace_id)
                .first()
            )
            if inc_row is None:
                if lease_handle is not None:
                    exec_row.status = lease_handle.previous_status
                    exec_row.lease_token = ""
                    exec_row.lease_expires_at = None
                    exec_row.updated_at = now
                    exec_row.save(update_fields=["status", "lease_token", "lease_expires_at", "updated_at"])
                return

            # Epoch fence: stale-epoch logs cannot mutate newer incident lifecycle state.
            if int(inc_row.escalation_epoch or 1) != int(exec_row.escalation_epoch or 1):
                if lease_handle is not None:
                    exec_row.status = lease_handle.previous_status
                    exec_row.lease_token = ""
                    exec_row.lease_expires_at = None
                    exec_row.updated_at = now
                    exec_row.save(update_fields=["status", "lease_token", "lease_expires_at", "updated_at"])
                return

            channel_results: dict[str, Any] = dict(exec_row.channel_results_json or {})
            existing_entry = channel_results.get(ch_key)
            if isinstance(existing_entry, dict):
                existing_log_id = existing_entry.get("log_id")
                # Anti-downgrade guard: do not let an older log overwrite a newer successful attempt.
                if (
                    existing_entry.get("status") == "success"
                    and isinstance(existing_log_id, int)
                    and not isinstance(existing_log_id, bool)
                    and existing_log_id not in lineage_ids
                    and (target_log.id is None or target_log.id < existing_log_id)
                ):
                    if lease_handle is not None:
                        exec_row.status = lease_handle.previous_status
                        exec_row.lease_token = ""
                        exec_row.lease_expires_at = None
                        exec_row.updated_at = now
                        exec_row.save(update_fields=["status", "lease_token", "lease_expires_at", "updated_at"])
                    return

            channel_results[ch_key] = new_entry
            total_success, total_failed, total_unknown = classify_channel_results(channel_results)
            new_exec_status = compute_execution_status(channel_results, has_channels=bool(channel_results))

            update_fields = [
                "channel_results_json",
                "sent_count",
                "failed_count",
                "status",
                "last_error",
                "updated_at",
            ]
            exec_row.channel_results_json = channel_results
            exec_row.sent_count = total_success
            exec_row.failed_count = total_failed
            exec_row.status = new_exec_status
            if new_exec_status == EscalationExecutionStatus.SUCCEEDED:
                exec_row.last_error = ""
                if exec_row.completed_at is None:
                    exec_row.completed_at = now
                    update_fields.append("completed_at")
            else:
                first_err = next(
                    (
                        str(v.get("error") or "")
                        for v in channel_results.values()
                        if isinstance(v, dict) and v.get("status") in ("failed", "unknown") and v.get("error")
                    ),
                    "",
                )
                exec_row.last_error = first_err[:1000]
                if new_exec_status == EscalationExecutionStatus.PARTIAL and exec_row.completed_at is None:
                    exec_row.completed_at = now
                    update_fields.append("completed_at")

            if exec_row.lease_token or exec_row.lease_expires_at is not None:
                exec_row.lease_token = ""
                exec_row.lease_expires_at = None
                update_fields.extend(["lease_token", "lease_expires_at"])

            should_emit_escalated = (
                not exec_row.is_initial_dispatch
                and (
                    new_exec_status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.PARTIAL)
                    or (new_exec_status == EscalationExecutionStatus.UNKNOWN and total_success > 0)
                )
                and exec_row.escalated_event_emitted_at is None
                and not exec_row.escalated_event_pending
            )
            if should_emit_escalated:
                exec_row.escalated_event_pending = True
                update_fields.append("escalated_event_pending")

            exec_row.updated_at = now
            exec_row.save(update_fields=update_fields)

            if new_entry.get("status") == "success" and total_success > 0:
                inc_update_fields: list[str] = []
                had_last_notified = inc_row.last_notified_at is not None
                if inc_row.last_notified_at is None or now > inc_row.last_notified_at:
                    inc_row.last_notified_at = now
                    inc_update_fields.append("last_notified_at")
                if exec_row.step_order == 0:
                    if int(inc_row.current_escalation_level or 0) < 1:
                        inc_row.current_escalation_level = 1
                        inc_update_fields.append("current_escalation_level")
                else:
                    if (int(inc_row.escalation_repeat_count or 0), int(inc_row.current_escalation_level or 0)) < (
                        int(exec_row.repeat_round or 0),
                        int(exec_row.step_order or 0),
                    ):
                        inc_row.current_escalation_level = exec_row.step_order
                        inc_row.escalation_repeat_count = exec_row.repeat_round
                        inc_update_fields.extend(["current_escalation_level", "escalation_repeat_count"])
                if inc_update_fields:
                    inc_row.updated_at = now
                    inc_update_fields.append("updated_at")
                    inc_row.save(update_fields=inc_update_fields)

                # If this recovery completed the very first notification for the incident and
                # grouped alerts accumulated while initial dispatch was failing, schedule ONE summary.
                if (
                    exec_row.is_initial_dispatch
                    and not had_last_notified
                    and inc_row.status != IncidentStatus.RESOLVED
                    and int(inc_row.pending_group_alerts or 0) > 0
                ):
                    interval_sec = int(
                        (inc_row.routing_rule.group_interval_seconds if inc_row.routing_rule_id else 0) or 0
                    )
                    is_snoozed = bool(inc_row.snoozed_until and inc_row.snoozed_until > now)
                    schedule_remaining_group_summary_if_needed(
                        inc_row.id,
                        interval_sec=interval_sec,
                        remaining_pending=int(inc_row.pending_group_alerts or 0),
                        is_snoozed=is_snoozed,
                    )

            if should_emit_escalated:
                from apps.incidents.service import emit_pending_escalation_event

                schedule_after_commit(emit_pending_escalation_event, exec_row.pk)

            sync_result["exec_row"] = exec_row

    _run_with_sqlite_lock_retry(_apply_sync)
    return sync_result["exec_row"]
