"""Celery tasks for scheduled enterprise directory synchronization."""
from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import IdentityProvider, IdentitySyncTriggerMode
from .sync_engine import run_directory_sync

logger = logging.getLogger(__name__)
Users = get_user_model()


@shared_task(name="apps.identity.tasks.sync_single_identity_provider")
def sync_single_identity_provider(provider_id: int, triggered_by_id: int | None = None) -> dict:
    provider = IdentityProvider.objects.filter(pk=provider_id, is_active=True).first()
    if not provider:
        return {"skipped": True, "reason": "provider_not_found_or_inactive"}
    actor = Users.objects.filter(pk=triggered_by_id).first() if triggered_by_id else None
    run = run_directory_sync(provider, dry_run=False, triggered_by=actor)
    return {"run_id": run.id, "status": run.status, "stats": run.stats_json}


@shared_task(name="apps.identity.tasks.sync_scheduled_identity_providers")
def sync_scheduled_identity_providers() -> dict:
    """Periodic beat task: trigger sync for active providers whose sync interval has elapsed."""
    now = timezone.now()
    providers = IdentityProvider.objects.filter(is_active=True, sync_enabled=True)
    executed = 0
    for provider in providers:
        interval = max(5, int(provider.sync_interval_minutes or 60))
        if provider.last_sync_at and (now - provider.last_sync_at) < timedelta(minutes=interval):
            continue
        try:
            run_directory_sync(
                provider,
                dry_run=False,
                trigger_mode=IdentitySyncTriggerMode.SCHEDULED,
            )
            executed += 1
        except Exception:
            logger.exception("Scheduled directory sync failed for provider %s", provider.id)
    return {"checked": providers.count(), "executed": executed}
