"""
Pipeline Multi-Level Escalation & Durable Recovery Service (S18.6-03).

Handles durable, lease-fenced escalation step execution (`execute_escalation_step_impl`),
next-tier slot scheduling, and periodic Beat recovery of due/stalled escalations.
"""
from __future__ import annotations

from datetime import timedelta
import logging
import uuid

from django.db import IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.common.reliability import claim_leased_row, finalize_leased_row, renew_leased_row
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    IncidentTimeline,
    TimelineActorType,
    TimelineEventType,
)
from apps.notifications.dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification as _real_dispatch_channel_notification,
)
from apps.notifications.models import NotificationChannel, NotificationLogStatus
from apps.oncall.engine import resolve_step_recipients

from .dispatch_service import _incident_is_still_dispatchable
from .escalation_sync import (
    classify_channel_results,
    compute_execution_status,
    deduct_initial_pending_alerts_in_tx,
    record_dispatch_log_outcome,
    schedule_remaining_group_summary_if_needed,
)
from .ingest_service import _run_with_sqlite_lock_retry

logger = logging.getLogger(__name__)


def _tasks_mod():
    from . import tasks as _tasks

    return _tasks


def _compute_next_escalation_slot(policy, step_order: int, repeat_round: int) -> tuple[int, int, int] | None:
    """Return `(next_step_order, next_repeat_round, delay_seconds)` or None."""
    next_step = (
        policy.steps.filter(step_order__gt=step_order)
        .order_by("step_order")
        .first()
    )
    if next_step is not None:
        return next_step.step_order, repeat_round, max(0, int(next_step.delay_minutes) * 60)
    if repeat_round < int(policy.repeat_times or 0):
        first_step = policy.steps.order_by("step_order").first()
        if first_step is not None:
            interval_min = max(1, int(getattr(policy, "repeat_interval_minutes", 15) or 15))
            return first_step.step_order, repeat_round + 1, interval_min * 60
    return None


def _schedule_next_escalation_if_needed(
    incident: Incident,
    exec_row: IncidentEscalationExecution,
    *,
    delay_sec: int,
) -> bool:
    """Schedule next escalation tier once and record `next_enqueued_at` if still TRIGGERED."""
    tasks_mod = _tasks_mod()
    if exec_row.next_step_order is None or exec_row.next_repeat_round is None:
        return False
    if exec_row.next_enqueued_at is not None:
        return False
    still_ok, _ = _incident_is_still_dispatchable(incident.id, int(exec_row.escalation_epoch))
    if not still_ok:
        return False

    nxt_order = int(exec_row.next_step_order)
    nxt_round = int(exec_row.next_repeat_round)
    if not getattr(tasks_mod.settings, "CELERY_TASK_ALWAYS_EAGER", False) or delay_sec == 0:
        try:
            tasks_mod.execute_escalation_step.apply_async(
                args=[incident.id, nxt_order, nxt_round, exec_row.escalation_epoch],
                countdown=delay_sec,
            )
            IncidentEscalationExecution.objects.filter(pk=exec_row.pk, next_enqueued_at__isnull=True).update(
                next_enqueued_at=timezone.now()
            )
            return True
        except Exception as exc:
            logger.warning(
                "Failed to enqueue next escalation tier L%s(r%s) for incident #%s (will be recovered by scanner): %s",
                nxt_order,
                nxt_round,
                incident.id,
                exc,
            )
    return False


def execute_escalation_step_impl(
    task_self,
    incident_id: int,
    step_order: int,
    repeat_round: int = 0,
    epoch: int | None = None,
) -> dict:
    """
    Durable, atomic, recoverable multi-level escalation execution (R06):
      - Atomically claims `(incident, epoch, repeat_round, step_order)` via `IncidentEscalationExecution`.
      - Persists `next_step_order` / `next_repeat_round` / `next_due_at` BEFORE sending so L2+ can
        NEVER be lost even if a notification throws an exception or the worker crashes.
      - Persists per-channel `success / failed` outcomes; counts ONLY truly succeeded notifications in
        `sent_count`; does NOT prematurely advance `current_escalation_level` or `last_notified_at`
        when every channel fails (so retries re-attempt only failed channels).
    """
    tasks_mod = _tasks_mod()
    settings = tasks_mod.settings

    incident = (
        Incident.objects.select_related("routing_rule", "escalation_policy", "assignee", "team")
        .filter(pk=incident_id)
        .first()
    )
    if not incident:
        return {"incident_id": incident_id, "status": "missing"}
    if incident.status != IncidentStatus.TRIGGERED:
        return {"incident_id": incident_id, "status": "already_handled"}
    cur_epoch = int(incident.escalation_epoch or 1)
    if epoch is not None and cur_epoch != int(epoch):
        return {"incident_id": incident_id, "status": "stale_epoch"}
    if incident.snoozed_until and incident.snoozed_until > timezone.now():
        return {"incident_id": incident_id, "status": "snoozed"}
    if not incident.escalation_policy:
        return {"incident_id": incident_id, "status": "no_policy"}

    policy = incident.escalation_policy
    if not policy.is_active:
        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.ESCALATED,
            content=f"升级策略「{policy.name}」已停用，已终止 L{step_order} 派单升级",
            meta={"step_order": step_order, "repeat_round": repeat_round, "status": "policy_inactive"},
        )
        return {"incident_id": incident.id, "status": "policy_inactive", "sent_count": 0}
    step = policy.steps.select_related("schedule", "target_team").filter(step_order=step_order).first()
    if not step:
        return {"incident_id": incident_id, "status": "step_not_found"}

    now = timezone.now()
    lease_until = now + timedelta(seconds=60)
    claim_token = uuid.uuid4().hex
    next_slot = _compute_next_escalation_slot(policy, step_order, repeat_round)
    next_step_order = next_slot[0] if next_slot else None
    next_repeat_round = next_slot[1] if next_slot else None
    next_delay_sec = next_slot[2] if next_slot else 0
    next_due_at = (now + timedelta(seconds=next_delay_sec)) if next_slot else None

    epoch_exists = [Exists(Incident.objects.filter(pk=OuterRef("incident_id"), escalation_epoch=cur_epoch))]
    claim_state = {"exec_row": None, "status": "claimed", "lease_token": claim_token}

    def _atomic_claim_step():
        try:
            with transaction.atomic():
                obj = IncidentEscalationExecution.objects.create(
                    workspace_id=incident.workspace_id,
                    incident=incident,
                    escalation_epoch=cur_epoch,
                    repeat_round=repeat_round,
                    step_order=step_order,
                    status=EscalationExecutionStatus.RUNNING,
                    next_step_order=next_step_order,
                    next_repeat_round=next_repeat_round,
                    next_due_at=next_due_at,
                    lease_token=claim_token,
                    lease_expires_at=lease_until,
                    attempt_count=1,
                )
                claim_state["exec_row"] = obj
                claim_state["status"] = "claimed"
                claim_state["lease_token"] = claim_token
                return
        except IntegrityError:
            logger.debug(
                "Escalation execution row already exists for incident #%s L%s(r%s) epoch=%s",
                incident.id,
                step_order,
                repeat_round,
                cur_epoch,
            )

        existing = IncidentEscalationExecution.objects.filter(
            incident_id=incident.id,
            escalation_epoch=cur_epoch,
            repeat_round=repeat_round,
            step_order=step_order,
        ).first()
        if existing is None:
            claim_state["status"] = "missing"
            return
        if existing.status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.SKIPPED):
            claim_state["exec_row"] = existing
            claim_state["status"] = "already_executed"
            return
        if existing.status == EscalationExecutionStatus.UNKNOWN:
            claim_state["exec_row"] = existing
            claim_state["status"] = "awaiting_verification"
            return

        claim_res = claim_leased_row(
            IncidentEscalationExecution,
            existing.pk,
            running_status=EscalationExecutionStatus.RUNNING,
            claimable_q=(
                Q(
                    status__in=[
                        EscalationExecutionStatus.PENDING,
                        EscalationExecutionStatus.FAILED,
                        EscalationExecutionStatus.PARTIAL,
                    ]
                )
                | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__lte=now)
                | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__isnull=True)
            ),
            lease_seconds=60,
            exists_checks=epoch_exists,
            extra_updates={
                "next_step_order": existing.next_step_order if existing.next_step_order is not None else next_step_order,
                "next_repeat_round": existing.next_repeat_round
                if existing.next_repeat_round is not None
                else next_repeat_round,
                "next_due_at": existing.next_due_at or next_due_at,
            },
            now=now,
        )
        existing.refresh_from_db()
        claim_state["exec_row"] = existing
        claim_state["lease_token"] = claim_res.lease_token
        claim_state["status"] = "claimed" if claim_res.claimed else "in_progress"

    _run_with_sqlite_lock_retry(_atomic_claim_step)

    exec_row: IncidentEscalationExecution | None = claim_state["exec_row"]
    active_lease_token = claim_state["lease_token"]
    if claim_state["status"] == "already_executed":
        if exec_row is not None:
            if exec_row.escalated_event_pending and exec_row.escalated_event_emitted_at is None:
                try:
                    from apps.incidents.service import emit_pending_escalation_event

                    emit_pending_escalation_event(exec_row.pk)
                except Exception:
                    logger.exception("Retry emitting pending incident.escalated failed for exec #%s", exec_row.pk)
            if next_slot is not None:
                rem_delay = max(0, int(((exec_row.next_due_at or now) - timezone.now()).total_seconds()))
                _schedule_next_escalation_if_needed(incident, exec_row, delay_sec=rem_delay)
        return {"incident_id": incident.id, "status": "already_executed"}
    if claim_state["status"] in ("in_progress", "awaiting_verification") or exec_row is None:
        return {"incident_id": incident.id, "status": claim_state["status"]}

    recipients = resolve_step_recipients(step)
    assignee_changed = False
    if recipients and incident.assignee_id != recipients[0].id:
        Incident.objects.filter(pk=incident.id, escalation_epoch=cur_epoch).update(
            assignee=recipients[0], updated_at=timezone.now()
        )
        incident.assignee = recipients[0]
        assignee_changed = True

    channel_ids = list(step.notify_channel_ids or [])
    if step.schedule and step.schedule.notify_channel_ids:
        channel_ids.extend(step.schedule.notify_channel_ids)
    if (
        step_order == 1
        and incident.routing_rule
        and incident.routing_rule.is_active
        and incident.routing_rule.notify_channel_ids
    ):
        channel_ids.extend(incident.routing_rule.notify_channel_ids)
    channels = list(
        NotificationChannel.objects.filter(
            workspace_id=incident.workspace_id, id__in=set(channel_ids), is_active=True
        )
    )

    is_initial_dispatch = repeat_round == 0 and step_order == 1
    pending_before_initial = int(incident.pending_group_alerts or 0) if is_initial_dispatch else 0
    ev_type = "incident.triggered" if is_initial_dispatch else "incident.escalated"
    context = build_incident_notification_context(incident, event_type=ev_type)

    channel_results: dict[str, dict] = dict(exec_row.channel_results_json or {})
    last_error = ""
    had_exception = False

    def _checkpoint_step_progress() -> bool:
        s_cnt, f_cnt, _ = classify_channel_results(channel_results)
        ts = timezone.now()
        return renew_leased_row(
            IncidentEscalationExecution,
            exec_row.pk,
            active_lease_token,
            running_status=EscalationExecutionStatus.RUNNING,
            lease_seconds=60,
            exists_checks=epoch_exists,
            extra_updates={
                "channel_results_json": channel_results,
                "sent_count": s_cnt,
                "failed_count": f_cnt,
                "last_error": last_error[:1000],
                "updated_at": ts,
            },
            now=ts,
        )

    stopped_reason = ""
    extra_dispatch_kwargs: dict = {}
    if tasks_mod.dispatch_channel_notification is _real_dispatch_channel_notification:
        extra_dispatch_kwargs["_escalation_ref"] = {
            "execution_id": exec_row.pk,
            "escalation_epoch": cur_epoch,
            "step_order": step_order,
            "repeat_round": repeat_round,
            "is_initial_dispatch": is_initial_dispatch,
        }
    for ch in channels:
        ch_key = str(ch.id)
        if channel_results.get(ch_key, {}).get("status") in ("success", "unknown"):
            continue
        still_ok, stop_reason = _incident_is_still_dispatchable(incident.id, cur_epoch)
        if not still_ok:
            stopped_reason = stop_reason
            logger.info(
                "Escalation step L%s stopping before ch=%s for incident #%s: %s",
                step_order,
                ch.id,
                incident.id,
                stop_reason,
            )
            break
        if not _run_with_sqlite_lock_retry(_checkpoint_step_progress):
            logger.warning("Escalation step L%s lost lease for incident #%s; aborting.", step_order, incident.id)
            return {
                "incident_id": incident.id,
                "step_order": step_order,
                "repeat_round": repeat_round,
                "status": "lease_lost",
                "sent_count": 0,
                "failed_count": 0,
                "had_exception": had_exception,
                "next_enqueued": False,
            }
        try:
            log = tasks_mod.dispatch_channel_notification(
                ch,
                context=context,
                recipients=recipients,
                incident=incident,
                schedule_retry=False,
                **extra_dispatch_kwargs,
            )
            err_txt = record_dispatch_log_outcome(channel_results, ch_key, log)
            if err_txt:
                last_error = err_txt
        except Exception as exc:
            had_exception = True
            err_txt = str(exc)[:300]
            last_error = err_txt
            logger.exception(
                "Escalation dispatch error (incident=%s, L%s, ch=%s): %s",
                incident.id,
                step_order,
                ch.id,
                exc,
            )
            channel_results[ch_key] = {
                "status": "failed",
                "log_id": None,
                "error": err_txt,
                "attempted_at": timezone.now().isoformat(),
            }
        if not _run_with_sqlite_lock_retry(_checkpoint_step_progress):
            logger.warning(
                "Escalation step L%s lost lease after ch=%s for incident #%s; aborting.",
                step_order,
                ch.id,
                incident.id,
            )
            return {
                "incident_id": incident.id,
                "step_order": step_order,
                "repeat_round": repeat_round,
                "status": "lease_lost",
                "sent_count": 0,
                "failed_count": 0,
                "had_exception": had_exception,
                "next_enqueued": False,
            }

    total_success, total_failed, total_unknown = classify_channel_results(channel_results)
    finish_ts = timezone.now()

    if stopped_reason:
        if stopped_reason == "snoozed":
            stop_exec_status = EscalationExecutionStatus.PARTIAL if total_success > 0 else EscalationExecutionStatus.PENDING
            stop_error_txt = f"snoozed: {last_error}" if last_error else "snoozed"
        else:
            stop_exec_status = EscalationExecutionStatus.SUCCEEDED if total_success > 0 else EscalationExecutionStatus.SKIPPED
            stop_error_txt = last_error or stopped_reason

        def _persist_step_stopped() -> bool:
            with transaction.atomic():
                stop_kwargs: dict = {
                    "status": stop_exec_status,
                    "channel_results_json": channel_results,
                    "sent_count": total_success,
                    "failed_count": total_failed,
                    "last_error": stop_error_txt[:1000],
                    "lease_expires_at": None,
                    "lease_token": "",
                    "updated_at": finish_ts,
                }
                if stopped_reason == "snoozed":
                    stop_kwargs["enqueued_at"] = None
                    stop_kwargs["attempt_count"] = max(0, int(exec_row.attempt_count or 1) - 1)
                else:
                    stop_kwargs["completed_at"] = finish_ts
                updated = IncidentEscalationExecution.objects.filter(
                    pk=exec_row.pk,
                    status=EscalationExecutionStatus.RUNNING,
                    lease_token=active_lease_token,
                ).update(**stop_kwargs)
                if not updated:
                    return False
                if total_success > 0 and stopped_reason != "stale_epoch":
                    if is_initial_dispatch:
                        rem_pending, interval_sec, is_snoozed = deduct_initial_pending_alerts_in_tx(
                            incident.id,
                            expected_epoch=cur_epoch,
                            pending_before_initial=pending_before_initial,
                            extra_updates={"last_notified_at": finish_ts, "updated_at": finish_ts},
                        )
                        schedule_remaining_group_summary_if_needed(
                            incident.id,
                            interval_sec=interval_sec,
                            remaining_pending=rem_pending,
                            is_snoozed=is_snoozed,
                        )
                    else:
                        Incident.objects.filter(pk=incident.id, escalation_epoch=cur_epoch).update(
                            last_notified_at=finish_ts,
                            updated_at=finish_ts,
                        )
                return True

        if not _run_with_sqlite_lock_retry(_persist_step_stopped):
            return {
                "incident_id": incident.id,
                "step_order": step_order,
                "repeat_round": repeat_round,
                "status": "lease_lost",
                "sent_count": 0,
                "failed_count": 0,
                "had_exception": had_exception,
                "next_enqueued": False,
            }
        return {
            "incident_id": incident.id,
            "step_order": step_order,
            "repeat_round": repeat_round,
            "status": stopped_reason,
            "sent_count": total_success,
            "failed_count": total_failed,
            "had_exception": had_exception,
            "next_enqueued": False,
        }

    final_exec_status = compute_execution_status(channel_results, has_channels=bool(channels))
    mark_event_pending = (
        not is_initial_dispatch
        and (
            final_exec_status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.PARTIAL)
            or (final_exec_status == EscalationExecutionStatus.UNKNOWN and total_success > 0)
        )
        and exec_row.escalated_event_emitted_at is None
    )

    def _persist_exec_and_incident() -> bool:
        with transaction.atomic():
            extra_updates: dict = {
                "channel_results_json": channel_results,
                "sent_count": total_success,
                "failed_count": total_failed,
                "last_error": last_error[:1000],
                "updated_at": finish_ts,
            }
            if final_exec_status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.PARTIAL) or (
                final_exec_status == EscalationExecutionStatus.UNKNOWN and total_success > 0
            ):
                extra_updates["completed_at"] = finish_ts
            if mark_event_pending:
                extra_updates["escalated_event_pending"] = True
            updated = finalize_leased_row(
                IncidentEscalationExecution,
                exec_row.pk,
                active_lease_token,
                running_status=EscalationExecutionStatus.RUNNING,
                target_status=final_exec_status,
                exists_checks=epoch_exists,
                extra_updates=extra_updates,
            )
            if not updated:
                return False

            if final_exec_status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.PARTIAL) or (
                final_exec_status == EscalationExecutionStatus.UNKNOWN and total_success > 0
            ):
                inc_update_kwargs: dict = {}
                if (incident.escalation_repeat_count, incident.current_escalation_level) < (repeat_round, step_order):
                    inc_update_kwargs["current_escalation_level"] = step_order
                    inc_update_kwargs["escalation_repeat_count"] = repeat_round
                if total_success > 0:
                    inc_update_kwargs["last_notified_at"] = finish_ts
                if inc_update_kwargs:
                    inc_update_kwargs["updated_at"] = finish_ts
                    if is_initial_dispatch and total_success > 0:
                        rem_pending, interval_sec, is_snoozed = deduct_initial_pending_alerts_in_tx(
                            incident.id,
                            expected_epoch=cur_epoch,
                            pending_before_initial=pending_before_initial,
                            extra_updates=inc_update_kwargs,
                        )
                        schedule_remaining_group_summary_if_needed(
                            incident.id,
                            interval_sec=interval_sec,
                            remaining_pending=rem_pending,
                            is_snoozed=is_snoozed,
                        )
                    else:
                        Incident.objects.filter(pk=incident.id, escalation_epoch=cur_epoch).update(**inc_update_kwargs)
            return True

    if not _run_with_sqlite_lock_retry(_persist_exec_and_incident):
        logger.warning(
            "Escalation step L%s lost lease before finalization for incident #%s; skipping timeline/events.",
            step_order,
            incident.id,
        )
        return {
            "incident_id": incident.id,
            "step_order": step_order,
            "repeat_round": repeat_round,
            "status": "lease_lost",
            "sent_count": 0,
            "failed_count": 0,
            "had_exception": had_exception,
            "next_enqueued": False,
        }

    recipient_names = ", ".join(getattr(u, "name", "") or u.username for u in recipients) or "未解析到值班人"
    round_prefix = f"第 {repeat_round + 1} 轮循环 · " if repeat_round > 0 else ""
    if final_exec_status == EscalationExecutionStatus.FAILED:
        timeline_msg = (
            f"{round_prefix}L{step_order} {'派单' if is_initial_dispatch else '超时升级'}"
            f"通知发送失败（成功 0 / 失败 {total_failed}，原因：{last_error[:160]}）"
        )
    elif final_exec_status == EscalationExecutionStatus.UNKNOWN and total_success == 0:
        timeline_msg = (
            f"{round_prefix}L{step_order} {'派单' if is_initial_dispatch else '超时升级'}"
            f"通知投递结果未知（未知 {total_unknown} 个渠道，请前往通知日志人工核对）"
        )
    else:
        extra_parts: list[str] = []
        if total_unknown > 0:
            extra_parts.append(f"结果未知 {total_unknown} 个渠道")
        if total_failed > 0:
            extra_parts.append(f"失败 {total_failed} 个渠道")
        extra_suffix = f"，{'，'.join(extra_parts)}" if extra_parts else ""
        timeline_msg = (
            f"{round_prefix}L{step_order} {'派单' if is_initial_dispatch else '超时升级'}"
            f"通知已发送给 {recipient_names}（成功 {total_success} 个渠道{extra_suffix}）"
        )
    IncidentTimeline.objects.create(
        incident=incident,
        actor_type=TimelineActorType.SYSTEM,
        actor_name="system",
        event_type=TimelineEventType.NOTIFIED if is_initial_dispatch else TimelineEventType.ESCALATED,
        content=timeline_msg,
        meta={
            "step_order": step_order,
            "repeat_round": repeat_round,
            "sent_count": total_success,
            "failed_count": total_failed,
            "exec_status": final_exec_status,
        },
    )

    if mark_event_pending:
        try:
            from apps.incidents.service import emit_pending_escalation_event
            emit_pending_escalation_event(exec_row.pk)
        except Exception:
            logger.exception("Failed to emit pending incident.escalated for exec #%s", exec_row.pk)
    if not is_initial_dispatch and recipients:
        from apps.incidents.warroom_linkage import enqueue_warroom_member_sync
        enqueue_warroom_member_sync(incident.id, extra_user_ids=[u.id for u in recipients], reason="escalate")
    if not is_initial_dispatch and (assignee_changed or recipients):
        # QA19-03: Refresh existing interactive IM cards when escalation updates assignee/level
        from apps.notifications.card_sync import enqueue_incident_card_sync

        enqueue_incident_card_sync(incident.id, incident.workspace_id)

    next_enqueued = False
    if next_slot is not None:
        exec_row.refresh_from_db()
        next_enqueued = _schedule_next_escalation_if_needed(incident, exec_row, delay_sec=next_delay_sec)

    if (
        final_exec_status in (EscalationExecutionStatus.FAILED, EscalationExecutionStatus.PARTIAL)
        and total_failed > 0
        and not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False)
        and getattr(task_self.request, "id", None)
        and task_self.request.retries < task_self.max_retries
    ):
        raise task_self.retry(countdown=15)

    return {
        "incident_id": incident.id,
        "step_order": step_order,
        "repeat_round": repeat_round,
        "status": final_exec_status,
        "sent_count": total_success,
        "failed_count": total_failed,
        "had_exception": had_exception,
        "next_enqueued": next_enqueued,
    }


def recover_due_escalations_impl(
    max_retry_attempts: int = 3,
    limit: int = 100,
    enqueue_stale_seconds: int = 60,
) -> dict:
    """
    Recover due initial dispatches, due next-tier escalations, and failed/interrupted steps from DB
    (#02 + #05):
      - All filtering (active epoch, TRIGGERED status, active policy, unsnoozed, ~Exists next step)
        is pushed down into SQL BEFORE slicing `[:limit]` so historical/stale rows NEVER starve valid rows.
    """
    tasks_mod = _tasks_mod()
    now = timezone.now()
    enqueue_stale_cutoff = now - timedelta(seconds=max(5, int(enqueue_stale_seconds)))
    initial_enqueued = 0
    next_enqueued = 0
    retried = 0

    IncidentEscalationExecution.objects.filter(status=EscalationExecutionStatus.PENDING).filter(
        ~Q(incident__status=IncidentStatus.TRIGGERED)
        | ~Q(escalation_epoch=F("incident__escalation_epoch"))
    ).update(status=EscalationExecutionStatus.SKIPPED, completed_at=now, last_error="stale_or_handled")

    pending_rows = list(
        IncidentEscalationExecution.objects.select_related("incident", "incident__escalation_policy")
        .filter(
            status=EscalationExecutionStatus.PENDING,
            due_at__lte=now,
            incident__status=IncidentStatus.TRIGGERED,
            escalation_epoch=F("incident__escalation_epoch"),
        )
        .filter(Q(incident__snoozed_until__isnull=True) | Q(incident__snoozed_until__lte=now))
        .filter(
            Q(step_order=0)
            | Q(incident__escalation_policy__isnull=False, incident__escalation_policy__is_active=True)
        )
        .filter(Q(enqueued_at__isnull=True) | Q(enqueued_at__lte=enqueue_stale_cutoff))
        .order_by("due_at", "id")[:limit]
    )
    for row in pending_rows:
        inc = row.incident
        try:
            if row.step_order == 0:
                tasks_mod.dispatch_incident_initial.apply_async(
                    args=[inc.id, int(row.escalation_epoch)],
                    countdown=0,
                )
            else:
                tasks_mod.execute_escalation_step.apply_async(
                    args=[inc.id, int(row.step_order), int(row.repeat_round), int(row.escalation_epoch)],
                    countdown=0,
                )
            IncidentEscalationExecution.objects.filter(pk=row.pk).update(enqueued_at=now)
            initial_enqueued += 1
        except Exception as exc:
            logger.warning("Failed to recover pending initial dispatch for incident #%s: %s", inc.id, exc)

    next_step_exists = IncidentEscalationExecution.objects.filter(
        incident_id=OuterRef("incident_id"),
        escalation_epoch=OuterRef("escalation_epoch"),
        repeat_round=OuterRef("next_repeat_round"),
        step_order=OuterRef("next_step_order"),
    )
    due_rows = list(
        IncidentEscalationExecution.objects.select_related("incident", "incident__escalation_policy")
        .filter(
            next_step_order__isnull=False,
            next_repeat_round__isnull=False,
            next_due_at__lte=now,
            incident__status=IncidentStatus.TRIGGERED,
            escalation_epoch=F("incident__escalation_epoch"),
            incident__escalation_policy__isnull=False,
            incident__escalation_policy__is_active=True,
        )
        .filter(Q(incident__snoozed_until__isnull=True) | Q(incident__snoozed_until__lte=now))
        .filter(Q(next_enqueued_at__isnull=True) | Q(next_enqueued_at__lte=enqueue_stale_cutoff))
        .filter(~Exists(next_step_exists))
        .order_by("next_due_at", "id")[:limit]
    )
    for row in due_rows:
        inc = row.incident
        try:
            tasks_mod.execute_escalation_step.apply_async(
                args=[inc.id, int(row.next_step_order), int(row.next_repeat_round), int(row.escalation_epoch)],
                countdown=0,
            )
            IncidentEscalationExecution.objects.filter(pk=row.pk).update(next_enqueued_at=now)
            next_enqueued += 1
        except Exception as exc:
            logger.warning("Failed to recover due escalation for incident #%s: %s", inc.id, exc)

    stalled_rows = list(
        IncidentEscalationExecution.objects.select_related("incident", "incident__escalation_policy")
        .filter(
            incident__status=IncidentStatus.TRIGGERED,
            escalation_epoch=F("incident__escalation_epoch"),
            attempt_count__lt=max_retry_attempts,
        )
        .filter(Q(incident__snoozed_until__isnull=True) | Q(incident__snoozed_until__lte=now))
        .filter(
            Q(step_order=0)
            | Q(incident__escalation_policy__isnull=False, incident__escalation_policy__is_active=True)
        )
        .filter(
            Q(status__in=[EscalationExecutionStatus.FAILED, EscalationExecutionStatus.PARTIAL])
            | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__lte=now)
            | Q(status=EscalationExecutionStatus.RUNNING, lease_expires_at__isnull=True)
        )
        .order_by("updated_at", "id")[:limit]
    )
    for row in stalled_rows:
        inc = row.incident
        try:
            if row.step_order == 0:
                tasks_mod.dispatch_incident_initial.apply_async(
                    args=[inc.id, int(row.escalation_epoch)],
                    countdown=0,
                )
            else:
                tasks_mod.execute_escalation_step.apply_async(
                    args=[inc.id, int(row.step_order), int(row.repeat_round), int(row.escalation_epoch)],
                    countdown=0,
                )
            retried += 1
        except Exception as exc:
            logger.warning("Failed to retry stalled escalation step for incident #%s: %s", inc.id, exc)

    events_emitted = 0
    pending_event_ids = list(
        IncidentEscalationExecution.objects.filter(
            escalated_event_pending=True,
            escalated_event_emitted_at__isnull=True,
            status__in=[
                EscalationExecutionStatus.SUCCEEDED,
                EscalationExecutionStatus.PARTIAL,
                EscalationExecutionStatus.UNKNOWN,
            ],
        )
        .order_by("updated_at", "id")
        .values_list("id", flat=True)[:limit]
    )
    if pending_event_ids:
        from apps.incidents.service import emit_pending_escalation_event

        for exec_id in pending_event_ids:
            try:
                if emit_pending_escalation_event(exec_id):
                    events_emitted += 1
            except Exception as exc:
                logger.warning("Failed to recover pending incident.escalated event for exec #%s: %s", exec_id, exc)

    return {
        "initial_enqueued": initial_enqueued,
        "next_enqueued": next_enqueued,
        "retried": retried,
        "events_emitted": events_emitted,
    }
