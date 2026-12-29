"""Cross-process atomic runtime counter store shared between Celery workers and API /metrics."""
from __future__ import annotations

import logging

from django.db import IntegrityError
from django.db.models import F

logger = logging.getLogger(__name__)


def incr_runtime_counter(key: str, delta: int = 1) -> int:
    """Atomically increment a shared DB counter across processes; fails open on DB error."""
    if not key or delta == 0:
        return 0
    try:
        from .models import RuntimeCounter

        updated = RuntimeCounter.objects.filter(key=key).update(value=F("value") + int(delta))
        if not updated:
            try:
                RuntimeCounter.objects.create(key=key, value=int(delta))
            except IntegrityError:
                RuntimeCounter.objects.filter(key=key).update(value=F("value") + int(delta))
        row = RuntimeCounter.objects.filter(key=key).values_list("value", flat=True).first()
        return int(row or 0)
    except Exception as exc:
        logger.debug("RuntimeCounter increment skipped for %s: %s", key, exc)
        return 0


def get_runtime_counter(key: str) -> int:
    """Read the current value of a shared cross-process counter."""
    try:
        from .models import RuntimeCounter

        val = RuntimeCounter.objects.filter(key=key).values_list("value", flat=True).first()
        return int(val or 0)
    except Exception:
        return 0


def get_runtime_counters(keys: list[str] | None = None) -> dict[str, int]:
    """Batch-read shared cross-process counters."""
    try:
        from .models import RuntimeCounter

        qs = RuntimeCounter.objects.all()
        if keys is not None:
            qs = qs.filter(key__in=keys)
        return {k: int(v or 0) for k, v in qs.values_list("key", "value")}
    except Exception:
        return {}


def reset_runtime_counter(key: str) -> None:
    """Reset a counter to 0 (primarily for isolated tests)."""
    try:
        from .models import RuntimeCounter

        RuntimeCounter.objects.filter(key=key).update(value=0)
    except Exception:
        logger.debug("Failed to reset persisted runtime counter key=%s", key, exc_info=True)
