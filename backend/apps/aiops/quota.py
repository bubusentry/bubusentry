"""Unified Automatic AI Diagnosis Quota, Cooldown & Concurrency Admission Gate.

Extracted from `apps.aiops.engine` so workspace-wide automatic triage quota,
per-target cooldown, and distributed/thread admission locking live in one focused module.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from django.core.cache import cache
from django.db import OperationalError, transaction
from django.utils import timezone

from apps.alerts.models import Alert
from apps.incidents.models import Incident

from .models import (
    AiDiagnosisRun,
    AiRunStatus,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    WorkspaceAiSettings,
)

logger = logging.getLogger(__name__)

AUTO_TRIGGER_MODES = (AiTriggerMode.AUTO_POLICY, AiTriggerMode.AUTOMATION)

_AUTO_ADMIT_LOCKS_GUARD = threading.Lock()
_AUTO_ADMIT_THREAD_LOCKS: dict[int, threading.Lock] = {}


def _check_auto_quota_and_cooldown_locked(
    workspace_id: int,
    cfg: WorkspaceAiSettings,
    *,
    alert_id: int | None = None,
    incident_id: int | None = None,
    now=None,
) -> tuple[bool, str, str]:
    """
    Evaluate workspace-wide daily quota and per-target cooldown across ALL automatic
    trigger entries (`auto_policy` + `automation`), excluding `SKIPPED` audit rows.
    Must be invoked inside a locked transaction on `WorkspaceAiSettings`.
    Returns `(allowed, reason_code, human_message)`.
    """
    now = now or timezone.now()
    quota_limit = 100 if cfg.auto_daily_quota is None else max(0, int(cfg.auto_daily_quota))
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    daily_count = (
        AiDiagnosisRun.objects.filter(
            workspace_id=workspace_id,
            trigger_mode__in=AUTO_TRIGGER_MODES,
            created_at__gte=today_start,
        )
        .exclude(status=AiRunStatus.SKIPPED)
        .count()
    )
    if daily_count >= quota_limit:
        return (
            False,
            "quota_exceeded",
            f"空间每日自动研判配额已用尽 ({daily_count}/{quota_limit})",
        )

    cooldown_mins = max(1, int(cfg.auto_cooldown_minutes or 30))
    cooldown_since = now - timedelta(minutes=cooldown_mins)
    qs = (
        AiDiagnosisRun.objects.filter(
            workspace_id=workspace_id,
            trigger_mode__in=AUTO_TRIGGER_MODES,
            created_at__gte=cooldown_since,
        )
        .exclude(status=AiRunStatus.SKIPPED)
    )
    if incident_id:
        prior = qs.filter(incident_id=incident_id).order_by("-id").first()
        if prior is not None:
            return (
                False,
                "cooldown_active",
                f"同一故障单在 {cooldown_mins} 分钟冷却期内已有自动研判记录 (Run #{prior.id} · {prior.get_trigger_mode_display()})",
            )
    if alert_id:
        prior = qs.filter(alert_id=alert_id).order_by("-id").first()
        if prior is not None:
            return (
                False,
                "cooldown_active",
                f"同一告警在 {cooldown_mins} 分钟冷却期内已有自动研判记录 (Run #{prior.id} · {prior.get_trigger_mode_display()})",
            )
    return True, "", ""


def _check_auto_quota_and_cooldown(
    workspace_id: int,
    cfg: WorkspaceAiSettings,
    *,
    alert_id: int | None = None,
    incident_id: int | None = None,
) -> bool:
    allowed, _, _ = _check_auto_quota_and_cooldown_locked(
        workspace_id, cfg, alert_id=alert_id, incident_id=incident_id
    )
    return allowed


@contextmanager
def _auto_triage_admission_lock(workspace_id: int, *, wait_seconds: float = 3.0):
    """
    Serialize per-workspace auto-triage admission across BOTH in-process worker threads
    and cross-process workers before opening DB transactions (eliminating SQLite DEFERRED
    read->write lock upgrade deadlocks while reinforcing PostgreSQL/MySQL SELECT FOR UPDATE).
    """
    with _AUTO_ADMIT_LOCKS_GUARD:
        t_lock = _AUTO_ADMIT_THREAD_LOCKS.setdefault(int(workspace_id), threading.Lock())

    t_lock.acquire()
    cache_key = f"ah:aiops:auto_admit:{workspace_id}"
    token = uuid.uuid4().hex
    acquired_cache = False
    try:
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            try:
                if cache.add(cache_key, token, timeout=10):
                    acquired_cache = True
                    break
            except Exception:
                break
            time.sleep(0.02)
        yield
    finally:
        if acquired_cache:
            try:
                if cache.get(cache_key) == token:
                    cache.delete(cache_key)
            except Exception:
                logger.debug("Failed to release AI auto-diagnosis cache lock key=%s", cache_key, exc_info=True)
        t_lock.release()


def request_auto_diagnosis(
    *,
    workspace_id: int,
    target_type: str,
    alert: Alert | None = None,
    incident: Incident | None = None,
    scenario: str | None = None,
    provider_id: int | None = None,
    trigger_mode: str = AiTriggerMode.AUTO_POLICY,
    trigger_source: str = "",
    trigger_rule_id: int | None = None,
    trigger_rule_name: str = "",
    actor=None,
    async_mode: bool = True,
    agent_mode: bool | None = None,
    record_skipped: bool = True,
) -> tuple[AiDiagnosisRun | None, dict[str, Any]]:
    """
    Single domain-service entry for ALL automatic AI diagnosis triggers (`auto_policy` & `automation`).
    Atomically serializes per-workspace quota reservation and per-target cooldown checks via row lock
    on `WorkspaceAiSettings`, preventing concurrent double-admission while keeping manual triggers unaffected.
    Returns `(run_or_skipped_run, meta_dict)`.
    """
    from . import engine as aiops_engine

    resolved_mode = (
        trigger_mode
        if trigger_mode in AUTO_TRIGGER_MODES
        else AiTriggerMode.AUTOMATION
    )
    resolved_source = (trigger_source or str(resolved_mode))[:64]
    resolved_scenario = scenario or (
        AiScenario.ALERT_TRIAGE if target_type == AiTargetType.ALERT else AiScenario.INCIDENT_TRIAGE
    )
    linked_incident = incident
    if linked_incident is None and alert is not None and alert.incident_id:
        linked_incident = alert.incident
    alert_id = alert.id if alert is not None else None
    incident_id = linked_incident.id if linked_incident is not None else None

    now = timezone.now()
    admitted_run: AiDiagnosisRun | None = None
    meta: dict[str, Any] = {
        "allowed": False,
        "reason": "",
        "message": "",
        "trigger_mode": str(resolved_mode),
        "trigger_source": resolved_source,
    }

    with _auto_triage_admission_lock(workspace_id):
        for attempt in range(4):
            try:
                # Ensure settings row exists before taking SELECT FOR UPDATE lock
                WorkspaceAiSettings.objects.get_or_create(workspace_id=workspace_id)

                with transaction.atomic():
                    cfg = WorkspaceAiSettings.objects.select_for_update().get(workspace_id=workspace_id)
                    chain = aiops_engine.resolve_provider_chain(
                        workspace_id, resolved_scenario, explicit_provider_id=provider_id
                    )
                    if not chain:
                        msg = "当前协作空间尚未配置启用的 AI 模型或 Agent 提供方，已跳过自动研判。"
                        meta.update({"allowed": False, "reason": "no_provider", "message": msg})
                        if record_skipped:
                            admitted_run = AiDiagnosisRun.objects.create(
                                workspace_id=workspace_id,
                                target_type=target_type,
                                alert=alert,
                                incident=linked_incident,
                                scenario=resolved_scenario,
                                trigger_mode=resolved_mode,
                                trigger_source=resolved_source,
                                trigger_rule_id=trigger_rule_id,
                                trigger_rule_name=(trigger_rule_name or "")[:128],
                                status=AiRunStatus.SKIPPED,
                                skip_reason=msg[:255],
                                created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                                completed_at=now,
                            )
                        return admitted_run, meta

                    primary = chain[0]
                    allowed, reason_code, reason_msg = _check_auto_quota_and_cooldown_locked(
                        workspace_id,
                        cfg,
                        alert_id=alert_id,
                        incident_id=incident_id,
                        now=now,
                    )
                    if not allowed:
                        meta.update({"allowed": False, "reason": reason_code, "message": reason_msg})
                        if record_skipped:
                            admitted_run = AiDiagnosisRun.objects.create(
                                workspace_id=workspace_id,
                                target_type=target_type,
                                alert=alert,
                                incident=linked_incident,
                                scenario=resolved_scenario,
                                trigger_mode=resolved_mode,
                                trigger_source=resolved_source,
                                trigger_rule_id=trigger_rule_id,
                                trigger_rule_name=(trigger_rule_name or "")[:128],
                                status=AiRunStatus.SKIPPED,
                                provider=primary,
                                provider_name=primary.name,
                                plugin_type=primary.plugin_type,
                                skip_reason=reason_msg[:255],
                                created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                                completed_at=now,
                            )
                        return admitted_run, meta

                    effective_agent_mode = bool(cfg.agent_mode_enabled) if agent_mode is None else bool(agent_mode)
                    admitted_run = AiDiagnosisRun.objects.create(
                        workspace_id=workspace_id,
                        target_type=target_type,
                        alert=alert,
                        incident=linked_incident,
                        scenario=resolved_scenario,
                        trigger_mode=resolved_mode,
                        trigger_source=resolved_source,
                        trigger_rule_id=trigger_rule_id,
                        trigger_rule_name=(trigger_rule_name or "")[:128],
                        status=AiRunStatus.PENDING,
                        provider=primary,
                        provider_name=primary.name,
                        plugin_type=primary.plugin_type,
                        agent_mode=effective_agent_mode,
                        created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
                    )
                    meta.update(
                        {
                            "allowed": True,
                            "reason": "",
                            "message": "已放行并占用自动研判配额",
                            "run_id": admitted_run.id,
                        }
                    )
                break
            except OperationalError as exc:
                if "locked" in str(exc).lower() and attempt < 3:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise

    if async_mode:
        from apps.common.reliability import schedule_after_commit
        from .tasks import run_ai_diagnosis_task

        schedule_after_commit(run_ai_diagnosis_task.delay, admitted_run.id, provider_id)
        return admitted_run, meta

    executed = aiops_engine.execute_diagnosis_run(admitted_run, explicit_provider_id=provider_id)
    return executed, meta
