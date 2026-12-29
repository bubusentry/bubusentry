"""Celery tasks for post-commit deferred workflow execution & stalled workflow recovery."""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .engine import execute_deferred_workflow_log
from .models import WorkflowExecutionLog, WorkflowExecutionStatus

logger = logging.getLogger(__name__)


@shared_task(name="apps.workflows.tasks.execute_deferred_workflow")
def execute_deferred_workflow_task(log_id: int) -> dict:
    """Execute external side-effect steps of a persisted WorkflowExecutionLog outside DB tx/locks."""
    log = execute_deferred_workflow_log(log_id)
    if not log:
        return {"log_id": log_id, "status": "missing"}
    return {"log_id": log.id, "status": log.status}


@shared_task(name="apps.workflows.tasks.recover_pending_workflows")
def recover_pending_workflows(
    stale_seconds: int = 60,
    max_attempts: int = 3,
    limit: int = 100,
) -> dict:
    """
    Recover deferred workflow executions (R5 #06, R6 #02/#03/#06):
      - Locks & re-reads each candidate inside `transaction.atomic()` (`select_for_update`) so an
        active worker that just completed step A and renewed its lease is NEVER overwritten (#02).
      - Routes expired-lease non-idempotent `in_flight_step_json` to `needs_review` and bumps
        `review_version` BEFORE checking attempt limits (#06).
      - Uses per-step/decision `step_attempt_count` for `max_attempts` exhaustion so operator-approved
        resumes whose broker enqueue failed (`step_attempt_count=0`) are NEVER falsely exhausted (#03).
    """
    now = timezone.now()
    cutoff = now - timedelta(seconds=max(10, int(stale_seconds)))
    candidate_ids = list(
        WorkflowExecutionLog.objects.filter(is_dry_run=False)
        .filter(
            Q(status=WorkflowExecutionStatus.PENDING, created_at__lte=cutoff)
            | Q(status=WorkflowExecutionStatus.PENDING, attempt_count__gt=0)
            | Q(status=WorkflowExecutionStatus.RUNNING, lease_expires_at__lte=now)
            | Q(status=WorkflowExecutionStatus.RUNNING, lease_expires_at__isnull=True, created_at__lte=cutoff)
        )
        .order_by("created_at", "id")
        .values_list("id", flat=True)[:limit]
    )
    enqueued = 0
    exhausted = 0
    needs_review = 0

    for log_id in candidate_ids:
        action_to_take = "skip"
        with transaction.atomic():
            locked = WorkflowExecutionLog.objects.select_for_update().filter(pk=log_id).first()
            if not locked or locked.is_dry_run:
                continue

            if locked.status == WorkflowExecutionStatus.RUNNING:
                # Re-verify lease is STILL expired inside lock (#02: never clobber active renewed worker!)
                if locked.lease_expires_at is not None and locked.lease_expires_at > now:
                    continue
                if locked.lease_expires_at is None and locked.created_at > cutoff:
                    continue

                in_flight = locked.in_flight_step_json if isinstance(locked.in_flight_step_json, dict) else None
                if in_flight is not None and not bool(in_flight.get("idempotent_safe", False)):
                    st = in_flight.get("step") if isinstance(in_flight.get("step"), dict) else in_flight
                    results = list(locked.step_results_json or [])
                    if not (results and results[-1].get("status") == "uncertain"):
                        results.append(
                            {
                                "id": str(st.get("id") or ""),
                                "type": str(st.get("type") or ""),
                                "name": str(st.get("name") or st.get("type") or ""),
                                "status": "uncertain",
                                "idempotency_key": str(in_flight.get("idempotency_key") or ""),
                                "summary": "外呼步骤已发起但在结果落盘前中断，为避免重复发送已暂停并等待人工核对",
                                "error": "interrupted_in_flight",
                                "duration_ms": 0,
                            }
                        )
                    WorkflowExecutionLog.objects.filter(
                        pk=locked.id,
                        status=WorkflowExecutionStatus.RUNNING,
                        lease_token=locked.lease_token,
                    ).update(
                        status=WorkflowExecutionStatus.NEEDS_REVIEW,
                        review_version=F("review_version") + 1,
                        step_results_json=results,
                        lease_expires_at=None,
                        lease_token="",
                    )
                    needs_review += 1
                    continue

                # If pending_steps_json is already empty (worker finished final step before crashing), finalize cleanly (R7 #01)
                if not (locked.pending_steps_json or []):
                    ok_cnt = sum(
                        1
                        for r in (locked.step_results_json or [])
                        if r.get("status") in ("succeeded", "simulated", "skipped")
                    )
                    fail_cnt = sum(
                        1
                        for r in (locked.step_results_json or [])
                        if r.get("status") not in ("succeeded", "simulated", "skipped")
                    )
                    term_status = (
                        WorkflowExecutionStatus.SUCCEEDED
                        if fail_cnt == 0
                        else (WorkflowExecutionStatus.PARTIAL if ok_cnt > 0 else WorkflowExecutionStatus.FAILED)
                    )
                    WorkflowExecutionLog.objects.filter(
                        pk=locked.id,
                        status=WorkflowExecutionStatus.RUNNING,
                        lease_token=locked.lease_token,
                    ).update(
                        status=term_status,
                        lease_expires_at=None,
                        lease_token="",
                    )
                    continue

                # Exhaustion checks strictly the CURRENT step's attempt budget (`step_attempt_count`),
                # NEVER falling back to lifetime `attempt_count` (R7 #01).
                if int(locked.step_attempt_count or 0) >= max_attempts:
                    ok_cnt = sum(
                        1
                        for r in (locked.step_results_json or [])
                        if r.get("status") in ("succeeded", "simulated", "skipped")
                    )
                    term_status = WorkflowExecutionStatus.PARTIAL if ok_cnt > 0 else WorkflowExecutionStatus.FAILED
                    WorkflowExecutionLog.objects.filter(
                        pk=locked.id,
                        status=WorkflowExecutionStatus.RUNNING,
                        lease_token=locked.lease_token,
                    ).update(
                        status=term_status,
                        lease_expires_at=None,
                        lease_token="",
                    )
                    exhausted += 1
                    continue
                action_to_take = "enqueue"
            elif locked.status == WorkflowExecutionStatus.PENDING:
                if locked.created_at > cutoff and int(locked.attempt_count or 0) == 0:
                    continue
                # A PENDING row awaiting initial or post-review enqueue (`step_attempt_count < max_attempts`)
                # MUST be re-enqueued instead of being discarded as exhausted (#03).
                if int(locked.step_attempt_count or 0) >= max_attempts:
                    ok_cnt = sum(
                        1
                        for r in (locked.step_results_json or [])
                        if r.get("status") in ("succeeded", "simulated", "skipped")
                    )
                    term_status = WorkflowExecutionStatus.PARTIAL if ok_cnt > 0 else WorkflowExecutionStatus.FAILED
                    WorkflowExecutionLog.objects.filter(
                        pk=locked.id,
                        status=WorkflowExecutionStatus.PENDING,
                    ).update(
                        status=term_status,
                        lease_expires_at=None,
                        lease_token="",
                    )
                    exhausted += 1
                    continue
                action_to_take = "enqueue"

        if action_to_take == "enqueue":
            try:
                execute_deferred_workflow_task.delay(log_id)
                enqueued += 1
            except Exception as exc:
                logger.warning("Failed to re-enqueue deferred WorkflowExecutionLog #%s: %s", log_id, exc)
    return {
        "scanned": len(candidate_ids),
        "enqueued": enqueued,
        "exhausted": exhausted,
        "needs_review": needs_review,
    }
