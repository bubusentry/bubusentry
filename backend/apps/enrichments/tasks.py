"""Celery scheduled tasks for external CMDB incremental asset sync."""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from .cmdb_sync_engine import execute_cmdb_sync
from .models import CmdbSyncSource

logger = logging.getLogger(__name__)


@shared_task(name="apps.enrichments.tasks.sync_scheduled_cmdb_sources")
def sync_scheduled_cmdb_sources() -> dict:
    now = timezone.now()
    ran = 0
    failed = 0
    for source in CmdbSyncSource.objects.filter(is_active=True, sync_enabled=True).order_by("priority", "id"):
        interval = max(5, int(source.sync_interval_minutes or 60))
        if source.last_sync_at and (now - source.last_sync_at) < timedelta(minutes=interval):
            continue
        try:
            run = execute_cmdb_sync(source, dry_run=False, trigger_mode="scheduled")
            ran += 1
            if run.status != "succeeded":
                failed += 1
        except Exception as exc:
            failed += 1
            logger.warning("Scheduled CMDB sync error for source#%s: %s", source.id, exc)
    return {"ran": ran, "failed": failed}
