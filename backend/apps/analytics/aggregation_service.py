"""Scheduled governance report claiming, lease recovery, and two-phase dispatch domain service (#09)."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Callable

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.common.reliability import claim_leased_row, finalize_leased_row
from apps.common.timezones import resolve_timezone

from .models import (
    GovernanceReportRun,
    GovernanceReportSubscription,
    GovernanceScheduledExecution,
    ReportPeriod,
)

logger = logging.getLogger(__name__)


def _send_governance_report(*args, **kwargs):
    """Delegate through `apps.analytics.tasks.send_governance_report` so existing test patches work seamlessly."""
    from . import tasks as analytics_tasks

    return analytics_tasks.send_governance_report(*args, **kwargs)


def compute_report_period_key(sub: GovernanceReportSubscription, local_now: datetime, tz_name: str) -> str:
    """Build deterministic per-(period, timezone) cycle key so dual workers & tz changes never collide."""
    if sub.period == ReportPeriod.MONTHLY:
        return f"M:{local_now.year}-{local_now.month:02d}@{tz_name}"[:64]
    iso_year, iso_week, _ = local_now.isocalendar()
    return f"W:{iso_year}-W{iso_week:02d}@{tz_name}"[:64]


def _reclaim_existing_scheduled_execution(
    existing: GovernanceScheduledExecution,
    sub: GovernanceReportSubscription,
    *,
    now_utc: datetime,
    lease_seconds: int = 120,
) -> tuple[GovernanceScheduledExecution, GovernanceReportRun, str] | None:
    """Atomically reclaim a due `failed` or expired-lease `running` execution row with a unique lease_token (R6 #11)."""
    lease_ttl = max(30, int(lease_seconds or 120))
    days = 30 if sub.period == ReportPeriod.MONTHLY else 7
    with transaction.atomic():
        claim = claim_leased_row(
            GovernanceScheduledExecution,
            existing.pk,
            running_status="running",
            claimable_q=(
                Q(status="failed", next_retry_at__isnull=True)
                | Q(status="failed", next_retry_at__lte=now_utc)
                | Q(status="running", lease_expires_at__lte=now_utc)
                | Q(status="running", lease_expires_at__isnull=True)
            ),
            lease_seconds=lease_ttl,
            extra_updates={"next_retry_at": None, "last_error": ""},
            now=now_utc,
        )
        if not claim.claimed:
            return None
        claim_token = claim.lease_token
        locked = GovernanceScheduledExecution.objects.select_for_update().get(pk=existing.pk)
        run_obj = locked.report_run
        if run_obj is None:
            run_obj = GovernanceReportRun.objects.create(
                workspace_id=sub.workspace_id,
                subscription=sub,
                subscription_name=sub.name[:128],
                period=sub.period,
                days=days,
                trigger_mode="scheduled",
                period_key=locked.period_key,
                channel_name=sub.channel.name if sub.channel else "",
                status="running",
            )
            GovernanceScheduledExecution.objects.filter(pk=locked.pk, lease_token=claim_token).update(
                report_run=run_obj
            )
            locked.report_run = run_obj
        else:
            GovernanceReportRun.objects.filter(pk=run_obj.pk).update(status="running", error_msg="")
            run_obj.refresh_from_db()
        return locked, run_obj, claim_token


def _claim_new_scheduled_report_run(
    sub: GovernanceReportSubscription,
    period_key: str,
    *,
    now_utc: datetime | None = None,
    lease_seconds: int = 120,
) -> tuple[GovernanceScheduledExecution, GovernanceReportRun, str] | None:
    """
    Create a brand-new `GovernanceScheduledExecution(subscription, period_key)` with a unique lease_token (#08/#11):
      - Unconditional UNIQUE constraint enforces single creation on MySQL, PostgreSQL, and SQLite.
      - NEVER reclaims existing rows here: existing failed/expired executions are exclusively owned
        by `recover_overdue_governance_executions` so a single Beat scan NEVER attempts the same cycle twice.
    """
    now = now_utc or timezone.now()
    lease_until = now + timedelta(seconds=max(30, int(lease_seconds or 120)))
    days = 30 if sub.period == ReportPeriod.MONTHLY else 7
    claim_token = uuid.uuid4().hex

    try:
        with transaction.atomic():
            run_obj = GovernanceReportRun.objects.create(
                workspace_id=sub.workspace_id,
                subscription=sub,
                subscription_name=sub.name[:128],
                period=sub.period,
                days=days,
                trigger_mode="scheduled",
                period_key=period_key,
                channel_name=sub.channel.name if sub.channel else "",
                status="running",
            )
            exec_row = GovernanceScheduledExecution.objects.create(
                workspace_id=sub.workspace_id,
                subscription=sub,
                period_key=period_key,
                status="running",
                report_run=run_obj,
                scheduled_for=now,
                lease_expires_at=lease_until,
                lease_token=claim_token,
                attempt_count=1,
            )
            return exec_row, run_obj, claim_token
    except IntegrityError:
        return None


def _execute_claimed_governance_report(
    sub: GovernanceReportSubscription,
    exec_row: GovernanceScheduledExecution,
    claimed_run: GovernanceReportRun,
    claim_token: str,
    *,
    now_utc: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    retry_cooldown_seconds: int = 300,
) -> str:
    """
    Execute `send_governance_report(persist=False)` outside DB locks, then verify lease ownership
    (`pk, status='running', lease_token=claim_token`) inside ONE atomic transaction BEFORE updating
    `GovernanceScheduledExecution`, `GovernanceReportRun`, and `GovernanceReportSubscription` (R6 #11).
    Computes `next_retry_at` from the ACTUAL failure completion time (R7 #04).
    Returns `'succeeded' | 'failed' | 'lease_lost'`.
    """
    now_fn = clock or ((lambda: now_utc) if now_utc is not None else timezone.now)
    result_status = "failed"
    result_error = ""
    result_summary = None
    result_markdown = None
    result_channel_name = None

    try:
        live_sub = (
            GovernanceReportSubscription.objects.select_related("workspace", "channel")
            .filter(pk=sub.pk, is_active=True)
            .first()
        )
        if live_sub is None:
            with transaction.atomic():
                finalize_leased_row(
                    GovernanceScheduledExecution,
                    exec_row.pk,
                    claim_token,
                    running_status="running",
                    target_status="expired",
                    extra_updates={
                        "next_retry_at": None,
                        "last_error": "订阅已停用或删除，已跳过本次推送",
                    },
                )
            return "lease_lost"

        run = _send_governance_report(
            live_sub,
            trigger_mode="scheduled",
            period_key=exec_row.period_key,
            existing_run=claimed_run,
            persist=False,
        )
        result_status = str(getattr(run, "status", "") or "failed")
        result_error = str(getattr(run, "error_msg", "") or "")[:500]
        result_summary = getattr(run, "summary_json", None)
        result_markdown = getattr(run, "markdown_body", None)
        result_channel_name = getattr(run, "channel_name", None)
    except Exception as exc:
        logger.exception(
            "Unexpected error sending governance report (sub=%s, period=%s): %s",
            sub.id,
            exec_row.period_key,
            exc,
        )
        result_status = "failed"
        result_error = str(exc)[:500]

    is_ok = result_status == "succeeded"
    finish_ts = now_fn()
    next_retry = finish_ts + timedelta(seconds=max(0, int(retry_cooldown_seconds)))
    with transaction.atomic():
        locked = (
            GovernanceScheduledExecution.objects.select_for_update()
            .filter(pk=exec_row.pk, status="running", lease_token=claim_token)
            .first()
        )
        if not locked:
            logger.warning(
                "Governance report execution lost lease before persistence (sub=%s, period=%s); skipping stale write.",
                sub.id,
                exec_row.period_key,
            )
            return "lease_lost"

        finalize_leased_row(
            GovernanceScheduledExecution,
            locked.pk,
            claim_token,
            running_status="running",
            target_status=result_status,
            extra_updates={
                "report_run_id": claimed_run.pk,
                "next_retry_at": None if is_ok else next_retry,
                "last_error": result_error[:1000],
                "completed_at": finish_ts if is_ok else None,
            },
        )
        run_updates: dict = {"status": result_status, "error_msg": result_error}
        if result_channel_name is not None:
            run_updates["channel_name"] = str(result_channel_name)[:128]
        if isinstance(result_summary, dict):
            run_updates["summary_json"] = result_summary
        if isinstance(result_markdown, str):
            run_updates["markdown_body"] = result_markdown
        GovernanceReportRun.objects.filter(pk=claimed_run.pk).update(**run_updates)

        sub_updates: dict = {
            "last_status": result_status,
            "last_error": result_error,
            "last_attempted_at": finish_ts,
            "updated_at": finish_ts,
        }
        if is_ok:
            sub_updates["last_succeeded_at"] = finish_ts
            sub_updates["last_sent_at"] = finish_ts
        GovernanceReportSubscription.objects.filter(pk=sub.pk).update(**sub_updates)

    return "succeeded" if is_ok else "failed"


def recover_overdue_governance_executions(
    now_utc: datetime | None = None,
    lease_seconds: int = 120,
    retry_cooldown_seconds: int = 300,
    limit: int = 100,
    clock: Callable[[], datetime] | None = None,
) -> dict:
    """
    Independently recover due `failed` or expired-lease `running` scheduled executions:
      - Uses live wall-clock (`clock` or `timezone.now`) at EACH reclaim instead of batch start time (R7 #04).
      - Re-checks live `is_active` subscription before each reclaim (R7 #10).
      - Strictly resolves timezone without silently falling back to Asia/Shanghai (R7 #11).
    """
    now_fn = clock or ((lambda: now_utc) if now_utc is not None else timezone.now)
    scan_now = now_fn()
    recovered = 0
    failed = 0
    expired = 0
    handled_keys: set[tuple[int, str]] = set()

    candidate_ids = list(
        GovernanceScheduledExecution.objects.filter(subscription__is_active=True)
        .filter(
            Q(status="failed", next_retry_at__isnull=True)
            | Q(status="failed", next_retry_at__lte=scan_now)
            | Q(status="running", lease_expires_at__lte=scan_now)
            | Q(status="running", lease_expires_at__isnull=True)
        )
        .order_by("started_at", "id")
        .values_list("id", flat=True)[:limit]
    )
    for ex_id in candidate_ids:
        now = now_fn()
        ex = (
            GovernanceScheduledExecution.objects.select_related(
                "subscription", "subscription__workspace", "subscription__channel", "report_run"
            )
            .filter(pk=ex_id)
            .first()
        )
        if not ex or not ex.subscription.is_active:
            continue
        sub = ex.subscription
        handled_keys.add((sub.id, ex.period_key))
        grace_hours = max(0, int(getattr(sub, "retry_grace_hours", 24) or 0))
        anchor_ts = ex.scheduled_for or ex.started_at or now
        if grace_hours == 0:
            try:
                tz = resolve_timezone(sub.timezone_name, strict=True)
            except ValueError as tz_exc:
                err_msg = str(tz_exc)
                GovernanceReportSubscription.objects.filter(pk=sub.pk).update(
                    last_status="failed", last_error=err_msg
                )
                logger.warning("Invalid timezone on governance subscription #%s: %s", sub.id, err_msg)
                failed += 1
                continue
            past_grace = now.astimezone(tz).hour != int(sub.schedule_hour) or (now - anchor_ts) >= timedelta(hours=1)
        else:
            past_grace = now > (anchor_ts + timedelta(hours=grace_hours))

        if past_grace:
            err_msg = f"超出补发宽限窗口（{grace_hours} 小时），已终止周期 {ex.period_key} 自动补发"
            with transaction.atomic():
                updated = (
                    GovernanceScheduledExecution.objects.filter(pk=ex.pk)
                    .filter(
                        Q(status="failed")
                        | Q(status="running", lease_expires_at__lte=now)
                        | Q(status="running", lease_expires_at__isnull=True)
                    )
                    .update(
                        status="expired",
                        lease_expires_at=None,
                        lease_token="",
                        next_retry_at=None,
                        last_error=err_msg,
                    )
                )
                if updated:
                    if ex.report_run_id:
                        GovernanceReportRun.objects.filter(pk=ex.report_run_id).update(
                            status="expired", error_msg=err_msg
                        )
                    GovernanceReportSubscription.objects.filter(pk=sub.pk).update(
                        last_status="expired", last_error=err_msg
                    )
                    logger.warning(
                        "Governance report cycle expired (sub=%s, period=%s): %s",
                        sub.id,
                        ex.period_key,
                        err_msg,
                    )
                    expired += 1
            continue

        claim_now = now_fn()
        claimed = _reclaim_existing_scheduled_execution(ex, sub, now_utc=claim_now, lease_seconds=lease_seconds)
        if claimed is None:
            continue
        exec_row, claimed_run, claim_token = claimed
        outcome = _execute_claimed_governance_report(
            sub,
            exec_row,
            claimed_run,
            claim_token,
            now_utc=now_utc,
            clock=clock,
            retry_cooldown_seconds=retry_cooldown_seconds,
        )
        if outcome == "succeeded":
            recovered += 1
        elif outcome == "failed":
            failed += 1

    return {"recovered": recovered, "failed": failed, "expired": expired, "handled_keys": handled_keys}


def run_due_governance_reports(
    now_override: datetime | None = None,
    lease_seconds: int = 120,
    retry_cooldown_seconds: int = 300,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, int]:
    """
    Two-phase governance scheduler (#08 + #09):
      1. Recover due `failed` / expired-lease `running` executions across hour boundaries within `retry_grace_hours`
         (marking overdue ones `expired`).
      2. Create & deliver ONLY brand-new `(subscription, period_key)` cycles for current local `(day, hour)`,
         guaranteeing at most ONE execution attempt per cycle within a single Beat scan.
    """
    now_fn = clock or ((lambda: now_override) if now_override is not None else timezone.now)
    schedule_now = now_override if now_override is not None else now_fn()
    rec_stats = recover_overdue_governance_executions(
        now_utc=now_override,
        lease_seconds=lease_seconds,
        retry_cooldown_seconds=retry_cooldown_seconds,
        clock=clock,
    )
    handled_keys: set[tuple[int, str]] = rec_stats["handled_keys"]
    sent = rec_stats["recovered"]
    failed = rec_stats["failed"]
    skipped = 0

    sub_ids = list(
        GovernanceReportSubscription.objects.filter(is_active=True)
        .order_by("id")
        .values_list("id", flat=True)
    )
    for sub_id in sub_ids:
        sub = (
            GovernanceReportSubscription.objects.select_related("workspace", "channel")
            .filter(pk=sub_id, is_active=True)
            .first()
        )
        if not sub:
            continue

        tz_name = (sub.timezone_name or "").strip()
        try:
            tz = resolve_timezone(tz_name, strict=True)
        except ValueError as tz_exc:
            err_msg = str(tz_exc)
            GovernanceReportSubscription.objects.filter(pk=sub.pk).update(
                last_status="failed", last_error=err_msg
            )
            logger.warning(
                "Skipping governance subscription #%s due to invalid timezone %r: %s",
                sub.id,
                tz_name,
                err_msg,
            )
            failed += 1
            continue

        local_now = schedule_now.astimezone(tz)
        if local_now.hour != int(sub.schedule_hour):
            continue
        if sub.period == ReportPeriod.WEEKLY:
            if local_now.isoweekday() != int(sub.schedule_day):
                continue
        else:
            if local_now.day != int(sub.schedule_day):
                continue

        period_key = compute_report_period_key(sub, local_now, tz_name)
        if (sub.id, period_key) in handled_keys:
            continue

        claim_now = now_fn()
        claimed = _claim_new_scheduled_report_run(
            sub,
            period_key,
            now_utc=claim_now,
            lease_seconds=lease_seconds,
        )
        if claimed is None:
            skipped += 1
            continue

        exec_row, claimed_run, claim_token = claimed
        outcome = _execute_claimed_governance_report(
            sub,
            exec_row,
            claimed_run,
            claim_token,
            now_utc=now_override,
            clock=clock,
            retry_cooldown_seconds=retry_cooldown_seconds,
        )
        if outcome == "succeeded":
            sent += 1
        elif outcome == "failed":
            failed += 1

    return {
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "recovered": rec_stats["recovered"],
        "expired": rec_stats["expired"],
    }
