"""Celery async tasks for AI Ops diagnosis execution."""
from __future__ import annotations

import logging

from celery import shared_task

from .engine import execute_diagnosis_run
from .models import AiDiagnosisRun

logger = logging.getLogger(__name__)


@shared_task(name="apps.aiops.tasks.run_ai_diagnosis_task", ignore_result=True)
def run_ai_diagnosis_task(run_id: int, explicit_provider_id: int | None = None) -> None:
    run = AiDiagnosisRun.objects.select_related("alert", "alert__integration", "incident", "provider").filter(
        pk=run_id
    ).first()
    if not run:
        logger.warning("AiDiagnosisRun #%s not found for async execution", run_id)
        return
    execute_diagnosis_run(run, explicit_provider_id=explicit_provider_id)
