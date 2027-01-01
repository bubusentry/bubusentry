"""
Pipeline Initial Dispatch, Incremental Summary & Notification Retry Service (S18.6-03).

Handles initial incident notification dispatch (direct routing rules without escalation
policy or handoff to step 1), throttled grouped-alert summary notifications, and failed
NotificationLog retries with lease-token fencing.
"""
from __future__ import annotations

from datetime import timedelta
import logging
import uuid

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.common.reliability import claim_leased_row, finalize_leased_row, renew_leased_row
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    IncidentTimeline,
    RoutingRule,
    TimelineActorType,
    TimelineEventType,
)
from apps.notifications.dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification as _real_dispatch_channel_notification,
)
from apps.notifications.models import NotificationChannel, NotificationLog, NotificationLogStatus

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


def _incident_is_still_dispatchable(incident_id: int, expected_epoch: int) -> tuple[bool, str]:
    """
    Re-check live incident status, escalation_epoch, and snooze window right before
    each external channel dispatch or next-tier schedule (Round 5 #05).
    """
    row = (
        Incident.objects.filter(pk=incident_id)
        .values("status", "escalation_epoch", "snoozed_until")
        .first()
    )
    if not row:
        return False, "missing"
    if int(row.get("escalation_epoch") or 1) != int(expected_epoch):
        return False, "stale_epoch"
    if row.get("status") != IncidentStatus.TRIGGERED:
        return False, "incident_handled"
    snoozed_until = row.get("snoozed_until")
    if snoozed_until and snoozed_until > timezone.now():
        return False, "snoozed"
    return True, ""


def dispatch_incident_initial_impl(incident_id: int, epoch: int | None = None) -> dict:
    """
    Triggered after `group_wait_seconds` (or recovered from durable PENDING ledger #02) for a newly
    created or reopened Incident:
      - Discards stale tasks whose `epoch` does not match `incident.escalation_epoch`
      - If EscalationPolicy is bound: verifies `policy.is_active` (halts cleanly if disabled)
        and executes Step 1 with the active epoch
      - Otherwise atomically claims the durable `(incident, epoch, round=0, step=0)` ledger and
        dispatches directly to RoutingRule's `notify_channel_ids` with per-channel outcome tracking
    """
    tasks_mod = _tasks_mod()
    incident = (
        Incident.objects.select_related("routing_rule", "escalation_policy", "assignee", "team")
        .filter(pk=incident_id)
        .first()
    )
    now = timezone.now()
    if not incident or incident.status != IncidentStatus.TRIGGERED:
        IncidentEscalationExecution.objects.filter(
            incident_id=incident_id,
            status=EscalationExecutionStatus.PENDING,
        ).update(status=EscalationExecutionStatus.SKIPPED, completed_at=now, last_error="incident_not_triggered")
        return {"incident_id": incident_id, "status": "skipped"}
    cur_epoch = int(incident.escalation_epoch or 1)
    if epoch is not None and cur_epoch != int(epoch):
        IncidentEscalationExecution.objects.filter(
            incident_id=incident_id,
            escalation_epoch=int(epoch),
            status=EscalationExecutionStatus.PENDING,
        ).update(status=EscalationExecutionStatus.SKIPPED, completed_at=now, last_error="stale_epoch")
        return {"incident_id": incident_id, "status": "stale_epoch"}
    if incident.snoozed_until and incident.snoozed_until > now:
        return {"incident_id": incident_id, "status": "snoozed"}

    if incident.escalation_policy_id:
        policy = incident.escalation_policy
        if not policy or not policy.is_active:
            IncidentEscalationExecution.objects.filter(
                incident_id=incident.id,
                escalation_epoch=cur_epoch,
                repeat_round=0,
                status=EscalationExecutionStatus.PENDING,
            ).update(status=EscalationExecutionStatus.SKIPPED, completed_at=now, last_error="policy_inactive")
            IncidentTimeline.objects.create(
                incident=incident,
                actor_type=TimelineActorType.SYSTEM,
                actor_name="system",
                event_type=TimelineEventType.NOTIFIED,
                content=f"绑定的升级策略「{policy.name if policy else incident.escalation_policy_id}」已停用，已跳过派单通知（请启用策略或调整路由规则）",
                meta={"status": "policy_inactive"},
            )
            return {"incident_id": incident.id, "status": "policy_inactive", "sent_count": 0}
        first_step = policy.steps.order_by("step_order").first()
        if first_step:
            return tasks_mod.execute_escalation_step(
                incident.id,
                first_step.step_order,
                repeat_round=0,
                epoch=cur_epoch,
            )
        IncidentEscalationExecution.objects.filter(
            incident_id=incident.id,
            escalation_epoch=cur_epoch,
            repeat_round=0,
            status=EscalationExecutionStatus.PENDING,
        ).update(status=EscalationExecutionStatus.SKIPPED, completed_at=now, last_error="no_steps")
        return {"incident_id": incident.id, "status": "no_steps", "sent_count": 0}

    # No escalation policy: atomically claim durable step_order=0 ledger with unique lease_token (#03, #04)
    lease_until = now + timedelta(seconds=60)
    claim_token = uuid.uuid4().hex
    epoch_exists = [Exists(Incident.objects.filter(pk=OuterRef("incident_id"), escalation_epoch=cur_epoch))]
    claim_state = {"exec_row": None, "status": "claimed", "lease_token": claim_token}

    def _atomic_claim_direct():
        try:
            with transaction.atomic():
                obj = IncidentEscalationExecution.objects.create(
                    workspace_id=incident.workspace_id,
                    incident=incident,
                    escalation_epoch=cur_epoch,
                    repeat_round=0,
                    step_order=0,
                    is_initial_dispatch=True,
                    status=EscalationExecutionStatus.RUNNING,
                    due_at=now,
                    lease_token=claim_token,
                    lease_expires_at=lease_until,
                    attempt_count=1,
                )
                claim_state["exec_row"] = obj
                claim_state["status"] = "claimed"
                claim_state["lease_token"] = claim_token
                return
        except IntegrityError:
            logger.debug("Direct initial dispatch row already exists for incident #%s epoch=%s", incident.id, cur_epoch)

        existing = IncidentEscalationExecution.objects.filter(
            incident_id=incident.id,
            escalation_epoch=cur_epoch,
            repeat_round=0,
            step_order=0,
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
            now=now,
        )
        existing.refresh_from_db()
        claim_state["exec_row"] = existing
        claim_state["lease_token"] = claim_res.lease_token
        claim_state["status"] = "claimed" if claim_res.claimed else "in_progress"

    _run_with_sqlite_lock_retry(_atomic_claim_direct)
    exec_row: IncidentEscalationExecution | None = claim_state["exec_row"]
    active_lease_token = claim_state["lease_token"]
    if claim_state["status"] in ("already_executed", "in_progress", "awaiting_verification") or exec_row is None:
        return {"incident_id": incident.id, "status": claim_state["status"], "sent_count": 0}

    from apps.incidents.service import resolve_routing_rule_targets

    if incident.routing_rule:
        _, _, recipients, channel_ids = resolve_routing_rule_targets(incident.routing_rule)
    else:
        recipients = [incident.assignee] if incident.assignee else []
        channel_ids = []
    if not recipients and incident.assignee:
        recipients = [incident.assignee]

    channels = list(
        NotificationChannel.objects.filter(
            workspace_id=incident.workspace_id, id__in=set(channel_ids), is_active=True
        )
    )
    pending_before_initial = int(incident.pending_group_alerts or 0)
    context = build_incident_notification_context(incident, event_type="incident.triggered")
    channel_results: dict[str, dict] = dict(exec_row.channel_results_json or {})
    last_error = ""

    def _checkpoint_direct_progress() -> bool:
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
            "step_order": 0,
            "repeat_round": 0,
            "is_initial_dispatch": True,
        }
    for ch in channels:
        ch_key = str(ch.id)
        if channel_results.get(ch_key, {}).get("status") in ("success", "unknown"):
            continue
        still_ok, stop_reason = _incident_is_still_dispatchable(incident.id, cur_epoch)
        if not still_ok:
            stopped_reason = stop_reason
            logger.info(
                "Direct initial dispatch stopping before ch=%s for incident #%s: %s",
                ch.id,
                incident.id,
                stop_reason,
            )
            break
        if not _run_with_sqlite_lock_retry(_checkpoint_direct_progress):
            logger.warning("Direct initial dispatch lost lease for incident #%s; aborting.", incident.id)
            return {"incident_id": incident.id, "status": "lease_lost", "sent_count": 0}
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
            err_txt = str(exc)[:300]
            last_error = err_txt
            logger.exception("Initial dispatch error (incident=%s, ch=%s): %s", incident.id, ch.id, exc)
            channel_results[ch_key] = {
                "status": "failed",
                "log_id": None,
                "error": err_txt,
                "attempted_at": timezone.now().isoformat(),
            }
        if not _run_with_sqlite_lock_retry(_checkpoint_direct_progress):
            logger.warning("Direct initial dispatch lost lease after ch=%s for incident #%s; aborting.", ch.id, incident.id)
            return {"incident_id": incident.id, "status": "lease_lost", "sent_count": 0}

    total_success, total_failed, total_unknown = classify_channel_results(channel_results)
    finish_ts = timezone.now()

    if stopped_reason:
        if stopped_reason == "snoozed":
            stop_status = EscalationExecutionStatus.PARTIAL if total_success > 0 else EscalationExecutionStatus.PENDING
            stop_error_txt = f"snoozed: {last_error}" if last_error else "snoozed"
        else:
            stop_status = EscalationExecutionStatus.SUCCEEDED if total_success > 0 else EscalationExecutionStatus.SKIPPED
            stop_error_txt = last_error or stopped_reason

        def _persist_direct_stopped() -> bool:
            with transaction.atomic():
                stop_kwargs: dict = {
                    "status": stop_status,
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
                    rem_pending, interval_sec, is_snoozed = deduct_initial_pending_alerts_in_tx(
                        incident.id,
                        expected_epoch=cur_epoch,
                        pending_before_initial=pending_before_initial,
                        extra_updates={
                            "last_notified_at": finish_ts,
                            "current_escalation_level": max(1, incident.current_escalation_level),
                            "updated_at": finish_ts,
                        },
                    )
                    schedule_remaining_group_summary_if_needed(
                        incident.id,
                        interval_sec=interval_sec,
                        remaining_pending=rem_pending,
                        is_snoozed=is_snoozed,
                    )
                return True

        if not _run_with_sqlite_lock_retry(_persist_direct_stopped):
            return {"incident_id": incident.id, "status": "lease_lost", "sent_count": 0, "failed_count": 0}
        return {
            "incident_id": incident.id,
            "status": stopped_reason,
            "sent_count": total_success,
            "failed_count": total_failed,
        }

    final_status = compute_execution_status(channel_results, has_channels=bool(channels))

    def _persist_direct() -> bool:
        with transaction.atomic():
            extra_updates: dict = {
                "channel_results_json": channel_results,
                "sent_count": total_success,
                "failed_count": total_failed,
                "last_error": last_error[:1000],
                "updated_at": finish_ts,
            }
            if final_status in (EscalationExecutionStatus.SUCCEEDED, EscalationExecutionStatus.PARTIAL):
                extra_updates["completed_at"] = finish_ts
            updated = finalize_leased_row(
                IncidentEscalationExecution,
                exec_row.pk,
                active_lease_token,
                running_status=EscalationExecutionStatus.RUNNING,
                target_status=final_status,
                exists_checks=epoch_exists,
                extra_updates=extra_updates,
            )
            if not updated:
                return False
            if total_success > 0:
                rem_pending, interval_sec, is_snoozed = deduct_initial_pending_alerts_in_tx(
                    incident.id,
                    expected_epoch=cur_epoch,
                    pending_before_initial=pending_before_initial,
                    extra_updates={
                        "last_notified_at": finish_ts,
                        "current_escalation_level": max(1, incident.current_escalation_level),
                        "updated_at": finish_ts,
                    },
                )
                schedule_remaining_group_summary_if_needed(
                    incident.id,
                    interval_sec=interval_sec,
                    remaining_pending=rem_pending,
                    is_snoozed=is_snoozed,
                )
            return True

    if not _run_with_sqlite_lock_retry(_persist_direct):
        logger.warning("Direct initial dispatch lost lease before finalization for incident #%s.", incident.id)
        return {"incident_id": incident.id, "status": "lease_lost", "sent_count": 0, "failed_count": 0}

    if total_success > 0:
        extra_parts: list[str] = []
        if total_unknown > 0:
            extra_parts.append(f"结果未知 {total_unknown} 个渠道")
        if total_failed > 0:
            extra_parts.append(f"失败 {total_failed} 个渠道")
        extra_suffix = f"（{'，'.join(extra_parts)}）" if extra_parts else ""
        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.NOTIFIED,
            content=f"已通过 {total_success} 个通知渠道发送首波派单通知{extra_suffix}",
            meta={
                "sent_count": total_success,
                "failed_count": total_failed,
                "unknown_count": total_unknown,
                "exec_status": final_status,
            },
        )
    elif total_unknown > 0 and total_failed == 0:
        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.NOTIFIED,
            content=f"首波派单通知投递结果未知（未知 {total_unknown} 个渠道，请前往通知日志人工核对）",
            meta={
                "sent_count": 0,
                "failed_count": 0,
                "unknown_count": total_unknown,
                "exec_status": final_status,
            },
        )
    elif total_failed > 0:
        IncidentTimeline.objects.create(
            incident=incident,
            actor_type=TimelineActorType.SYSTEM,
            actor_name="system",
            event_type=TimelineEventType.NOTIFIED,
            content=f"首波派单通知发送失败（成功 0 / 失败 {total_failed}，原因：{last_error[:160]}）",
            meta={
                "sent_count": 0,
                "failed_count": total_failed,
                "unknown_count": total_unknown,
                "exec_status": final_status,
            },
        )
    return {
        "incident_id": incident.id,
        "status": final_status,
        "sent_count": total_success,
        "failed_count": total_failed,
    }


def resolve_incident_group_summary_targets(incident: Incident) -> tuple[list, list[int]]:
    """
    Canonical shared target resolver for throttled grouped-alert summary notifications (S20-R05).
    Used identically by `dispatch_incident_group_summary_impl` and `pipeline.simulator`.
    """
    channel_ids: list[int] = [
        int(cid)
        for cid in (
            (incident.routing_rule.notify_channel_ids or [])
            if (incident.routing_rule and incident.routing_rule.is_active)
            else []
        )
        if str(cid).isdigit()
    ]
    if incident.escalation_policy and incident.escalation_policy.is_active:
        first_step = incident.escalation_policy.steps.order_by("step_order").first()
        if first_step and first_step.notify_channel_ids:
            channel_ids.extend(int(cid) for cid in first_step.notify_channel_ids if str(cid).isdigit())
    recipients = [incident.assignee] if incident.assignee else []
    return recipients, list(dict.fromkeys(channel_ids))


def dispatch_incident_group_summary_impl(incident_id: int) -> dict:
    """
    Send a throttled incremental summary notification when new alerts are grouped into
    an open Incident (`routing_rule.group_interval_seconds`).

    Enforces two concurrency/ordering invariants:
      1. Never preempts an uncompleted initial dispatch (`waiting_initial_dispatch`).
      2. Atomically claims `pending_group_alerts` & `last_group_notified_at` under a short
         row lock BEFORE executing external channel I/O so concurrent workers cannot emit
         duplicate summaries for the same throttle window.
    """
    tasks_mod = _tasks_mod()
    now = timezone.now()
    claim: dict = {"status": "", "pending_count": 0}

    def _atomic_claim_summary():
        with transaction.atomic():
            inc_locked = Incident.objects.select_for_update().filter(pk=incident_id).first()
            if not inc_locked or inc_locked.status == IncidentStatus.RESOLVED:
                claim["status"] = "skipped"
                return
            if not inc_locked.pending_group_alerts:
                claim["status"] = "no_pending_alerts"
                return
            if inc_locked.snoozed_until and inc_locked.snoozed_until > now:
                claim["status"] = "snoozed"
                return

            interval_sec = 0
            if inc_locked.routing_rule_id:
                interval_sec = int(
                    RoutingRule.objects.filter(pk=inc_locked.routing_rule_id)
                    .values_list("group_interval_seconds", flat=True)
                    .first()
                    or 0
                )

            if inc_locked.last_notified_at is None:
                has_uncompleted_initial = IncidentEscalationExecution.objects.filter(
                    incident_id=inc_locked.id,
                    escalation_epoch=int(inc_locked.escalation_epoch or 1),
                    is_initial_dispatch=True,
                    status__in=[
                        EscalationExecutionStatus.PENDING,
                        EscalationExecutionStatus.RUNNING,
                        EscalationExecutionStatus.FAILED,
                        EscalationExecutionStatus.PARTIAL,
                        EscalationExecutionStatus.UNKNOWN,
                    ],
                ).exists()
                if interval_sec > 0 or has_uncompleted_initial:
                    claim["status"] = "waiting_initial_dispatch"
                    return

            last_ts = inc_locked.last_group_notified_at or inc_locked.last_notified_at
            if interval_sec > 0 and last_ts is not None and (now - last_ts).total_seconds() < interval_sec:
                claim["status"] = "throttled"
                return

            claim["pending_count"] = int(inc_locked.pending_group_alerts or 0)
            inc_locked.pending_group_alerts = 0
            inc_locked.last_group_notified_at = now
            inc_locked.updated_at = now
            inc_locked.save(update_fields=["pending_group_alerts", "last_group_notified_at", "updated_at"])
            claim["status"] = "claimed"

    _run_with_sqlite_lock_retry(_atomic_claim_summary)
    if claim["status"] != "claimed":
        return {"incident_id": incident_id, "status": claim["status"]}

    incident = (
        Incident.objects.select_related("routing_rule", "escalation_policy", "assignee", "team")
        .filter(pk=incident_id)
        .first()
    )
    if not incident:
        return {"incident_id": incident_id, "status": "skipped"}

    recipients, channel_ids = resolve_incident_group_summary_targets(incident)
    channels = list(
        NotificationChannel.objects.filter(
            workspace_id=incident.workspace_id, id__in=set(channel_ids), is_active=True
        )
    )
    pending_count = claim["pending_count"]
    context = build_incident_notification_context(incident, event_type="incident.grouped_summary")
    context["pending_group_alerts"] = pending_count

    sent_count = 0
    failed_count = 0
    unknown_count = 0
    skipped_count = 0
    for ch in channels:
        try:
            log = tasks_mod.dispatch_channel_notification(
                ch, context=context, recipients=recipients, incident=incident
            )
            log_status = getattr(log, "status", None)
            if log is None or not isinstance(log_status, str):
                sent_count += 1
            elif log_status in (
                NotificationLogStatus.SUCCESS,
                NotificationLogStatus.ACCEPTED,
                "sent",
            ):
                sent_count += 1
            elif log_status == NotificationLogStatus.UNKNOWN:
                unknown_count += 1
            elif log_status == NotificationLogStatus.SKIPPED:
                skipped_count += 1
            else:
                failed_count += 1
        except Exception as exc:
            failed_count += 1
            logger.exception(
                "Group summary dispatch error (incident=%s, ch=%s): %s",
                incident.id,
                ch.id,
                exc,
            )

    if channels:
        if sent_count > 0:
            extra_parts: list[str] = []
            if unknown_count > 0:
                extra_parts.append(f"结果未知 {unknown_count} 个")
            if failed_count > 0:
                extra_parts.append(f"失败 {failed_count} 个")
            if skipped_count > 0:
                extra_parts.append(f"跳过 {skipped_count} 个")
            extra_suffix = f"（{'，'.join(extra_parts)}）" if extra_parts else ""
            tl_content = (
                f"已发送归并增量摘要通知（新增 {pending_count} 条关联告警，触达 {sent_count} 个渠道）{extra_suffix}"
            )
        elif unknown_count > 0:
            fail_part = f"、失败 {failed_count} 个" if failed_count > 0 else ""
            tl_content = (
                f"归并增量摘要通知投递结果未知（新增 {pending_count} 条关联告警，"
                f"未知 {unknown_count} 个{fail_part}渠道，请前往通知日志人工核对）"
            )
        elif failed_count > 0:
            tl_content = (
                f"归并增量摘要通知发送失败（新增 {pending_count} 条关联告警，失败 {failed_count} 个渠道）"
            )
        else:
            tl_content = (
                f"归并增量摘要通知已按个人通知偏好跳过（新增 {pending_count} 条关联告警，跳过 {skipped_count} 个渠道）"
            )

        def _record_summary_timeline():
            IncidentTimeline.objects.create(
                incident=incident,
                actor_type=TimelineActorType.SYSTEM,
                actor_name="system",
                event_type=TimelineEventType.NOTIFIED,
                content=tl_content,
                meta={
                    "pending_group_alerts": pending_count,
                    "sent_count": sent_count,
                    "failed_count": failed_count,
                    "unknown_count": unknown_count,
                    "skipped_count": skipped_count,
                },
            )

        _run_with_sqlite_lock_retry(_record_summary_timeline)
    return {
        "incident_id": incident.id,
        "pending_group_alerts": pending_count,
        "sent_count": sent_count,
        "failed_count": failed_count,
        "unknown_count": unknown_count,
        "skipped_count": skipped_count,
    }


def retry_notification_log_impl(log_id: int) -> dict:
    """Retry a failed NotificationLog entry with exponential backoff (preserving exact target, endpoint & content)."""
    from apps.notifications.dispatcher import execute_retry_notification_log

    tasks_mod = _tasks_mod()
    log = (
        NotificationLog.objects.select_related("channel", "incident", "incident__assignee")
        .filter(pk=log_id)
        .first()
    )
    if (
        not log
        or log.status != NotificationLogStatus.FAILED
        or not log.channel
        or not log.channel.is_active
    ):
        return {"log_id": log_id, "status": "skipped", "reason": f"status={getattr(log, 'status', 'missing')}"}

    try:
        new_log = execute_retry_notification_log(
            log,
            schedule_retry=True,
            dispatch_fn=tasks_mod.dispatch_channel_notification,
        )
    except ValueError as exc:
        logger.warning("Skipping unrecoverable NotificationLog #%s retry: %s", log_id, exc)
        return {"log_id": log_id, "status": "skipped", "reason": str(exc)}
    return {"old_log_id": log_id, "new_log_id": new_log.id, "status": new_log.status}
