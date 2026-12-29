"""Lightweight shared infrastructure models (cross-process runtime counters)."""
from __future__ import annotations

from django.db import models


class RuntimeCounter(models.Model):
    """Cross-process atomic counter shared between Celery workers and API /metrics."""

    key = models.CharField(max_length=128, unique=True, verbose_name="指标键")
    value = models.BigIntegerField(default=0, verbose_name="累计计数值")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "bubusentry_runtime_counters"
        verbose_name = "跨进程运行指标计数"
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"{self.key}={self.value}"
