"""Thin Celery Beat task facade for scheduled weekly/monthly governance report delivery.

Business logic lives in `aggregation_service.py` so scheduling/lease/recovery can be tested
independently of Celery while preserving full backward-compatible imports and patch targets.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from celery import shared_task

from .aggregation_service import (  # noqa: F401 - re-exported for callers/tests
    _claim_new_scheduled_report_run,
    _execute_claimed_governance_report,
    _reclaim_existing_scheduled_execution,
    compute_report_period_key,
    recover_overdue_governance_executions,
    run_due_governance_reports,
)
from .sla import send_governance_report  # noqa: F401 - patchable by tests


@shared_task(name="apps.analytics.tasks.dispatch_due_governance_reports")
def dispatch_due_governance_reports(
    now_override: datetime | None = None,
    lease_seconds: int = 120,
    retry_cooldown_seconds: int = 300,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, int]:
    """Celery Beat entrypoint delegating to `run_due_governance_reports`."""
    return run_due_governance_reports(
        now_override=now_override,
        lease_seconds=lease_seconds,
        retry_cooldown_seconds=retry_cooldown_seconds,
        clock=clock,
    )
