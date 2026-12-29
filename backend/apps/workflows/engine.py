"""Event Workflow execution, deferred lease recovery & operator reconciliation engine."""
from __future__ import annotations

import logging
import time
from typing import Any

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.common.matchers import evaluate_matchers

from .actions import (
    IDEMPOTENT_RETRY_SAFE_ACTIONS,
    INLINE_MUTATION_ACTIONS,
    _execute_single_step,
)
from .graph import (
    WorkflowGraphError,
    analyze_automation_conflicts,
    analyze_workflow_graph,
    build_subject_payload,
    compile_steps_from_graph,
)
from .models import (
    EventWorkflow,
    WorkflowExecutionLog,
    WorkflowExecutionStatus,
)

logger = logging.getLogger(__name__)

__all__ = [
    "WorkflowGraphError",
    "INLINE_MUTATION_ACTIONS",
    "IDEMPOTENT_RETRY_SAFE_ACTIONS",
    "analyze_workflow_graph",
    "compile_steps_from_graph",
    "build_subject_payload",
    "analyze_automation_conflicts",
    "_execute_single_step",
    "execute_workflow",
    "execute_deferred_workflow_log",
    "reconcile_workflow_execution",
    "dispatch_event_workflows",
]


def execute_workflow(
    workflow: EventWorkflow | None,
    *,
    workspace_id: int | None = None,
    trigger_event: str = "",
    match_all: bool | None = None,
    matchers: list | None = None,
    steps: list[dict] | None = None,
    workflow_name: str = "",
    alert=None,
    incident=None,
    sample: dict[str, Any] | None = None,
    is_dry_run: bool = False,
    defer_external: bool = False,
    actor=None,
    request=None,
    dedup_key: str = "",
) -> WorkflowExecutionLog:
    """
    Execute or simulate a single workflow and persist a structured `WorkflowExecutionLog`.
    When `defer_external=True` (used inside alert ingestion transactions/locks):
      - Executes leading local DB mutations (`set_severity`, `set_labels`) synchronously in-transaction
        so downstream snapshots & routing see final mutated fields.
      - Persists any remaining steps (starting at the first external side-effect action) into
        `WorkflowExecutionLog(status=PENDING, pending_steps_json=...)` inside the same transaction;
        callers schedule `execute_deferred_workflow_task.delay(log.id)` AFTER commit & lock release.
    """
    t0 = time.monotonic()
    ws_id = workspace_id or (workflow.workspace_id if workflow else None)
    trig = trigger_event or (workflow.trigger_event if workflow else "incident.created")
    wf_name = workflow_name or (workflow.name if workflow else "草稿工作流演练")
    effective_match_all = (
        bool(match_all) if match_all is not None else (bool(workflow.match_all) if workflow else False)
    )
    effective_matchers = matchers if matchers is not None else (workflow.matchers if workflow else [])
    effective_steps = steps if steps is not None else (
        (workflow.steps_json or compile_steps_from_graph(workflow.nodes_json, workflow.edges_json))
        if workflow
        else []
    )

    subject = build_subject_payload(alert=alert, incident=incident, sample=sample)
    matched = True if effective_match_all else evaluate_matchers(effective_matchers, subject)

    if incident is not None:
        target_type, target_id, target_label = "incident", incident.id, f"{incident.incident_no} {incident.title}"[:200]
    elif alert is not None:
        target_type, target_id, target_label = "alert", alert.id, f"#{alert.id} {alert.title}"[:200]
    else:
        target_type, target_id, target_label = "dry_run", None, str(subject.get("title") or "模拟样本事件")[:200]

    step_results: list[dict[str, Any]] = []
    pending_steps: list[dict[str, Any]] = []
    if not matched:
        final_status = WorkflowExecutionStatus.SKIPPED
    else:
        inline_steps = list(effective_steps)
        if defer_external and not is_dry_run:
            split_idx = next(
                (
                    i
                    for i, st in enumerate(effective_steps)
                    if str(st.get("type") or "").strip() not in INLINE_MUTATION_ACTIONS
                ),
                len(effective_steps),
            )
            inline_steps = list(effective_steps[:split_idx])
            pending_steps = list(effective_steps[split_idx:])

        ok_cnt = 0
        fail_cnt = 0
        halted = False
        for step_idx, step in enumerate(inline_steps):
            st_id = str(step.get("id") or f"step_{step_idx}")
            st_type = str(step.get("type") or "")
            inline_step_key = (
                f"wf:{workflow.id if workflow else 0}:{target_type}:{target_id or 0}:{step_idx}:{st_id}:{st_type}"
            )
            res = _execute_single_step(
                ws_id,
                step,
                trigger_event=trig,
                alert=alert,
                incident=incident,
                sample=sample,
                is_dry_run=is_dry_run,
                actor=actor,
                request=request,
                idempotency_key=inline_step_key,
                workflow_id=workflow.id if workflow else None,
                workflow_name=wf_name,
                broadcast_mutations=False,
            )
            step_results.append(res)
            if res["status"] in ("succeeded", "simulated", "skipped"):
                ok_cnt += 1
            else:
                fail_cnt += 1
                if not step.get("continue_on_error", True):
                    halted = True
                    break
        if halted:
            pending_steps = []

        if pending_steps:
            final_status = WorkflowExecutionStatus.PENDING
        elif fail_cnt == 0:
            final_status = WorkflowExecutionStatus.SUCCEEDED
        elif ok_cnt > 0:
            final_status = WorkflowExecutionStatus.PARTIAL
        else:
            final_status = WorkflowExecutionStatus.FAILED

    duration_ms = int((time.monotonic() - t0) * 1000)
    return WorkflowExecutionLog.objects.create(
        workspace_id=ws_id,
        workflow=workflow,
        workflow_name=wf_name[:128],
        trigger_event=trig[:32],
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        is_dry_run=is_dry_run,
        matched=matched,
        status=final_status,
        step_results_json=step_results,
        pending_steps_json=pending_steps,
        dedup_key=(dedup_key or "")[:128],
        context_meta_json={"sample": sample} if (pending_steps and sample) else {},
        duration_ms=duration_ms,
        triggered_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
    )


def execute_deferred_workflow_log(log_id: int, lease_seconds: int = 60) -> WorkflowExecutionLog | None:
    """
    Atomically claim and execute deferred external workflow steps AFTER DB commit & lock release (#06 + #07).
    """
    t0 = time.monotonic()
    now = timezone.now()
    lease_ttl = max(15, int(lease_seconds or 60))

    from apps.common.reliability import claim_leased_row, finalize_leased_row, renew_leased_row

    claim = claim_leased_row(
        WorkflowExecutionLog,
        log_id,
        running_status=WorkflowExecutionStatus.RUNNING,
        claimable_q=(
            Q(status=WorkflowExecutionStatus.PENDING)
            | Q(status=WorkflowExecutionStatus.RUNNING, lease_expires_at__lte=now)
            | Q(status=WorkflowExecutionStatus.RUNNING, lease_expires_at__isnull=True)
        ),
        lease_seconds=lease_ttl,
        extra_updates={"step_attempt_count": F("step_attempt_count") + 1},
        now=now,
    )
    claim_token = claim.lease_token
    log = WorkflowExecutionLog.objects.select_related("triggered_by").filter(pk=log_id).first()
    if not log or not claim.claimed:
        return log

    step_results = list(log.step_results_json or [])
    remaining_steps = list(log.pending_steps_json or [])

    prior_in_flight = log.in_flight_step_json if isinstance(log.in_flight_step_json, dict) else None
    if prior_in_flight and not bool(prior_in_flight.get("idempotent_safe", False)):
        st = prior_in_flight.get("step") if isinstance(prior_in_flight.get("step"), dict) else prior_in_flight
        uncertain_entry = {
            "id": str(st.get("id") or ""),
            "type": str(st.get("type") or ""),
            "name": str(st.get("name") or st.get("type") or ""),
            "status": "uncertain",
            "idempotency_key": str(prior_in_flight.get("idempotency_key") or ""),
            "summary": "外呼步骤已发起但在结果落盘前中断，为避免重复发送已暂停并等待人工核对",
            "error": "interrupted_in_flight",
            "duration_ms": 0,
        }
        if not (step_results and step_results[-1].get("status") == "uncertain"):
            step_results.append(uncertain_entry)
        finalize_leased_row(
            WorkflowExecutionLog,
            log.id,
            claim_token,
            running_status=WorkflowExecutionStatus.RUNNING,
            target_status=WorkflowExecutionStatus.NEEDS_REVIEW,
            extra_updates={
                "review_version": F("review_version") + 1,
                "step_results_json": step_results,
            },
        )
        log.refresh_from_db()
        return log

    alert = None
    incident = None
    if log.target_type == "alert" and log.target_id:
        from apps.alerts.models import Alert

        alert = Alert.objects.filter(pk=log.target_id, workspace_id=log.workspace_id).first()
    elif log.target_type == "incident" and log.target_id:
        from apps.incidents.models import Incident

        incident = Incident.objects.filter(pk=log.target_id, workspace_id=log.workspace_id).first()

    sample = (log.context_meta_json or {}).get("sample") if isinstance(log.context_meta_json, dict) else None

    while remaining_steps:
        step = remaining_steps[0]
        step_idx = len(step_results)
        action_type = str(step.get("type") or "").strip()
        if (
            prior_in_flight
            and prior_in_flight.get("idempotency_key")
            and str((prior_in_flight.get("step") or {}).get("type") or "") == action_type
        ):
            idem_key = str(prior_in_flight["idempotency_key"])
            prior_in_flight = None
        else:
            idem_key = str(step.get("idempotency_key") or f"wf:{log.id}:s{step_idx}")

        in_flight_payload = {
            "step_index": step_idx,
            "idempotency_key": idem_key,
            "id": str(step.get("id") or ""),
            "type": action_type,
            "name": str(step.get("name") or action_type),
            "step": step,
            "idempotent_safe": action_type in IDEMPOTENT_RETRY_SAFE_ACTIONS,
            "started_at": timezone.now().isoformat(),
        }
        marked_in_flight = renew_leased_row(
            WorkflowExecutionLog,
            log.id,
            claim_token,
            running_status=WorkflowExecutionStatus.RUNNING,
            lease_seconds=lease_ttl,
            extra_updates={"in_flight_step_json": in_flight_payload},
        )
        if not marked_in_flight:
            log.refresh_from_db()
            return log

        res = _execute_single_step(
            log.workspace_id,
            step,
            trigger_event=log.trigger_event,
            alert=alert,
            incident=incident,
            sample=sample,
            is_dry_run=False,
            actor=log.triggered_by,
            idempotency_key=idem_key,
            workflow_id=log.workflow_id,
            workflow_name=log.workflow_name,
            broadcast_mutations=True,
        )
        step_results.append(res)
        halted = res["status"] not in ("succeeded", "simulated", "skipped") and not step.get("continue_on_error", True)
        remaining_steps = [] if halted else remaining_steps[1:]
        progressed = renew_leased_row(
            WorkflowExecutionLog,
            log.id,
            claim_token,
            running_status=WorkflowExecutionStatus.RUNNING,
            lease_seconds=lease_ttl,
            extra_updates={
                "in_flight_step_json": None,
                "step_results_json": step_results,
                "pending_steps_json": remaining_steps,
                "step_attempt_count": 0,
            },
        )
        if not progressed:
            log.refresh_from_db()
            return log
        if halted:
            break

    ok_cnt = sum(1 for r in step_results if r.get("status") in ("succeeded", "simulated", "skipped"))
    fail_cnt = sum(1 for r in step_results if r.get("status") not in ("succeeded", "simulated", "skipped"))
    if fail_cnt == 0:
        final_status = WorkflowExecutionStatus.SUCCEEDED
    elif ok_cnt > 0:
        final_status = WorkflowExecutionStatus.PARTIAL
    else:
        final_status = WorkflowExecutionStatus.FAILED

    total_ms = int(log.duration_ms or 0) + int((time.monotonic() - t0) * 1000)
    finalize_leased_row(
        WorkflowExecutionLog,
        log.id,
        claim_token,
        running_status=WorkflowExecutionStatus.RUNNING,
        target_status=final_status,
        extra_updates={
            "in_flight_step_json": None,
            "step_results_json": step_results,
            "pending_steps_json": [],
            "step_attempt_count": 0,
            "duration_ms": total_ms,
        },
    )
    log.refresh_from_db()
    return log


def reconcile_workflow_execution(
    log_id: int,
    resolution: str,
    *,
    actor=None,
    note: str = "",
    expected_step_key: str = "",
    expected_review_version: int | None = None,
) -> tuple[WorkflowExecutionLog | None, str, dict[str, Any]]:
    """
    Concurrency-safe operator reconciliation for `needs_review` workflow executions (R5 #03, R6 #02/#03/#06).
    """
    actor_label = (getattr(actor, "name", "") or getattr(actor, "username", "")) if actor else "operator"
    should_enqueue = False
    meta: dict[str, Any] = {}

    with transaction.atomic():
        log = WorkflowExecutionLog.objects.select_for_update().filter(pk=log_id).first()
        if not log:
            return None, "missing", {"detail": "执行日志不存在。"}
        if log.status != WorkflowExecutionStatus.NEEDS_REVIEW:
            return (
                log,
                "conflict",
                {"detail": f"该执行记录已被其他操作人处置（当前状态：{log.status}），请刷新查看最新状态。"},
            )

        current_review_ver = int(log.review_version or 0)
        if expected_review_version is not None and int(expected_review_version) != current_review_ver:
            return (
                log,
                "conflict",
                {
                    "detail": f"该待核对轮次已过期（当前核对版本 v{current_review_ver}），请刷新后重新核对。",
                    "current_review_version": current_review_ver,
                },
            )

        in_flight = log.in_flight_step_json if isinstance(log.in_flight_step_json, dict) else None
        if not in_flight:
            return (
                log,
                "conflict",
                {"detail": "当前记录缺少有效在途步骤快照，为防止误跳过后续步骤已拒绝提交，请刷新核查。"},
            )
        current_key = str(in_flight.get("idempotency_key") or "")
        if expected_step_key and current_key != expected_step_key:
            return (
                log,
                "conflict",
                {"detail": "待核对步骤已发生变更，请刷新页面后重试。"},
            )

        step_results = list(log.step_results_json or [])
        remaining_steps = list(log.pending_steps_json or [])
        in_flight_step = in_flight.get("step") if isinstance(in_flight.get("step"), dict) else in_flight
        in_flight_id = str(in_flight_step.get("id") or "")
        in_flight_type = str(in_flight_step.get("type") or "")
        if not remaining_steps:
            return (
                log,
                "conflict",
                {"detail": "待执行队列已为空，在途步骤与队列状态不一致，请刷新核查。"},
            )
        head_step = remaining_steps[0] if isinstance(remaining_steps[0], dict) else {}
        head_id = str(head_step.get("id") or "")
        head_type = str(head_step.get("type") or "")
        if (in_flight_id and head_id and in_flight_id != head_id) or (
            in_flight_type and head_type and in_flight_type != head_type
        ):
            return (
                log,
                "conflict",
                {"detail": "待执行队首步骤与待核对在途步骤不匹配，为防止跳过后续步骤已拒绝提交。"},
            )

        ctx_meta = dict(log.context_meta_json or {}) if isinstance(log.context_meta_json, dict) else {}
        audit_list = list(ctx_meta.get("reconciliations") or [])
        audit_list.append(
            {
                "action": resolution,
                "actor": actor_label,
                "note": note[:300],
                "step_key": current_key,
                "review_version": current_review_ver,
                "decided_at": timezone.now().isoformat(),
            }
        )
        ctx_meta["reconciliations"] = audit_list

        if resolution in ("confirm_succeeded", "skip_step"):
            new_st = "succeeded" if resolution == "confirm_succeeded" else "skipped"
            summary_txt = (
                f"人工核对（{actor_label}）确认已执行"
                if resolution == "confirm_succeeded"
                else f"人工核对（{actor_label}）跳过该步骤"
            )
            if note:
                summary_txt = f"{summary_txt}：{note[:160]}"
            if step_results and step_results[-1].get("status") == "uncertain":
                step_results[-1] = {**step_results[-1], "status": new_st, "summary": summary_txt, "error": ""}
            remaining_steps = remaining_steps[1:]

            if remaining_steps:
                updated = WorkflowExecutionLog.objects.filter(
                    pk=log.id,
                    status=WorkflowExecutionStatus.NEEDS_REVIEW,
                    review_version=current_review_ver,
                ).update(
                    status=WorkflowExecutionStatus.PENDING,
                    in_flight_step_json=None,
                    step_results_json=step_results,
                    pending_steps_json=remaining_steps,
                    context_meta_json=ctx_meta,
                    step_attempt_count=0,
                    lease_expires_at=None,
                    lease_token="",
                )
                if not updated:
                    log.refresh_from_db()
                    return log, "conflict", {"detail": "并发核对冲突，请刷新状态。"}
                should_enqueue = True
            else:
                ok_cnt = sum(1 for r in step_results if r.get("status") in ("succeeded", "simulated", "skipped"))
                fail_cnt = sum(1 for r in step_results if r.get("status") not in ("succeeded", "simulated", "skipped"))
                final_st = (
                    WorkflowExecutionStatus.SUCCEEDED
                    if fail_cnt == 0
                    else (WorkflowExecutionStatus.PARTIAL if ok_cnt > 0 else WorkflowExecutionStatus.FAILED)
                )
                updated = WorkflowExecutionLog.objects.filter(
                    pk=log.id,
                    status=WorkflowExecutionStatus.NEEDS_REVIEW,
                    review_version=current_review_ver,
                ).update(
                    status=final_st,
                    in_flight_step_json=None,
                    step_results_json=step_results,
                    pending_steps_json=[],
                    context_meta_json=ctx_meta,
                    step_attempt_count=0,
                    lease_expires_at=None,
                    lease_token="",
                )
                if not updated:
                    log.refresh_from_db()
                    return log, "conflict", {"detail": "并发核对冲突，请刷新状态。"}
        elif resolution == "retry_step":
            if step_results and step_results[-1].get("status") == "uncertain":
                step_results.pop()
            updated = WorkflowExecutionLog.objects.filter(
                pk=log.id,
                status=WorkflowExecutionStatus.NEEDS_REVIEW,
                review_version=current_review_ver,
            ).update(
                status=WorkflowExecutionStatus.PENDING,
                in_flight_step_json=None,
                step_results_json=step_results,
                context_meta_json=ctx_meta,
                step_attempt_count=0,
                lease_expires_at=None,
                lease_token="",
            )
            if not updated:
                log.refresh_from_db()
                return log, "conflict", {"detail": "并发核对冲突，请刷新状态。"}
            should_enqueue = True
        else:
            return log, "conflict", {"detail": f"不支持的核对动作：{resolution}"}

    if should_enqueue:
        try:
            from .tasks import execute_deferred_workflow_task

            execute_deferred_workflow_task.delay(log_id)
            meta["enqueued"] = True
            meta["enqueue_error"] = ""
        except Exception as exc:
            logger.warning(
                "Failed to enqueue resumed WorkflowExecutionLog #%s (recoverable by Beat): %s",
                log_id,
                exc,
            )
            meta["enqueued"] = False
            meta["enqueue_error"] = str(exc)[:200]

    refreshed = WorkflowExecutionLog.objects.select_related("workflow", "triggered_by").filter(pk=log_id).first()
    return refreshed, "ok", meta


def dispatch_event_workflows(
    workspace_id: int,
    trigger_event: str,
    *,
    alert=None,
    incident=None,
    actor=None,
    defer_external: bool = False,
    dedup_key: str = "",
    raise_on_error: bool = False,
) -> list[WorkflowExecutionLog]:
    """Run all active workflows matching `(workspace_id, trigger_event)`. Propagates errors when `raise_on_error=True` (#02)."""
    logs: list[WorkflowExecutionLog] = []
    try:
        workflows = list(
            EventWorkflow.objects.filter(
                workspace_id=workspace_id,
                trigger_event=trigger_event,
                is_active=True,
            ).order_by("priority", "id")
        )
        if not workflows:
            return logs
        subject = build_subject_payload(alert=alert, incident=incident)
        for wf in workflows:
            if not (wf.match_all or evaluate_matchers(wf.matchers, subject)):
                continue
            if dedup_key and WorkflowExecutionLog.objects.filter(
                workspace_id=workspace_id,
                workflow=wf,
                dedup_key=dedup_key[:128],
            ).exists():
                continue
            log = execute_workflow(
                wf,
                workspace_id=workspace_id,
                alert=alert,
                incident=incident,
                is_dry_run=False,
                defer_external=defer_external,
                actor=actor,
                dedup_key=dedup_key,
            )
            logs.append(log)
    except Exception:
        logger.exception("dispatch_event_workflows error (ws=%s, event=%s)", workspace_id, trigger_event)
        if raise_on_error:
            raise
    return logs
