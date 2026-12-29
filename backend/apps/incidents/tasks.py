"""Celery tasks for incident post-mortem action item scheduled escalation reminders."""
from __future__ import annotations

from celery import shared_task

from .postmortem_service import scan_and_remind_action_items


@shared_task(name="apps.incidents.tasks.scan_postmortem_action_reminders")
def scan_postmortem_action_reminders(workspace_id: int | None = None) -> dict:
    return scan_and_remind_action_items(workspace_id=workspace_id)
