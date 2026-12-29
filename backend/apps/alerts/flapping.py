"""Configurable per-workspace Alert Flapping Detection engine (Zero Hardcoded Rules)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.workspace.policy import get_workspace_alert_policy

logger = logging.getLogger(__name__)


def evaluate_flapping_on_transition(
    *,
    workspace_id: int,
    prev_status: str,
    incoming_status: str,
    existing_transitions: list | None,
    currently_flapping: bool,
    flapping_since: datetime | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Evaluate whether an Alert's status transition (`firing <-> resolved`) triggers or clears flapping.
    Returns:
      {
        "is_flapping": bool,
        "flapping_since": datetime | None,
        "transitions": list[str],
        "just_detected": bool,
        "just_cleared": bool,
        "transition_count": int,
        "policy": dict,
      }
    """
    now = now or timezone.now()
    policy = get_workspace_alert_policy(workspace_id)
    window_minutes = max(1, int(policy.get("flapping_window_minutes") or 15))
    threshold = max(2, int(policy.get("flapping_threshold") or 4))
    cooldown_minutes = max(1, int(policy.get("flapping_cooldown_minutes") or 30))
    enabled = bool(policy.get("flapping_enabled", False))

    cutoff = now - timedelta(minutes=window_minutes)
    kept: list[str] = []
    last_ts: datetime | None = None
    for raw in existing_transitions or []:
        dt = parse_datetime(str(raw)) if raw else None
        if dt is None:
            continue
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        if dt >= cutoff:
            kept.append(dt.isoformat())
            if last_ts is None or dt > last_ts:
                last_ts = dt

    flipped = bool(prev_status and incoming_status and prev_status != incoming_status)
    if flipped:
        kept.append(now.isoformat())
        last_ts = now
        if len(kept) > 50:
            kept = kept[-50:]

    if not enabled:
        return {
            "is_flapping": False,
            "flapping_since": None,
            "transitions": kept,
            "just_detected": False,
            "just_cleared": bool(currently_flapping),
            "transition_count": len(kept),
            "policy": policy,
        }

    if len(kept) >= threshold:
        return {
            "is_flapping": True,
            "flapping_since": flapping_since or now,
            "transitions": kept,
            "just_detected": not currently_flapping,
            "just_cleared": False,
            "transition_count": len(kept),
            "policy": policy,
        }

    # If already flapping, stay flapping until quiet for `cooldown_minutes`
    if currently_flapping:
        cooldown_cutoff = now - timedelta(minutes=cooldown_minutes)
        ref_ts = last_ts or flapping_since
        if ref_ts and ref_ts > cooldown_cutoff:
            return {
                "is_flapping": True,
                "flapping_since": flapping_since or now,
                "transitions": kept,
                "just_detected": False,
                "just_cleared": False,
                "transition_count": len(kept),
                "policy": policy,
            }
        return {
            "is_flapping": False,
            "flapping_since": None,
            "transitions": kept,
            "just_detected": False,
            "just_cleared": True,
            "transition_count": len(kept),
            "policy": policy,
        }

    return {
        "is_flapping": False,
        "flapping_since": None,
        "transitions": kept,
        "just_detected": False,
        "just_cleared": False,
        "transition_count": len(kept),
        "policy": policy,
    }


def clear_expired_flapping_alerts() -> int:
    """Periodic Celery Beat task helper: clear flapping flags on alerts stable beyond workspace cooldown."""
    from apps.alerts.broadcaster import publish_alert_event
    from apps.alerts.models import Alert, AlertActionLog, AlertActionType
    from apps.alerts.serializers import AlertSerializer

    now = timezone.now()
    flapping_alerts = list(
        Alert.objects.select_related(
            "integration", "incident", "handled_by", "silenced_by_rule", "inhibited_by_rule"
        ).filter(is_flapping=True)[:500]
    )
    if not flapping_alerts:
        return 0

    policy_cache: dict[int, dict[str, Any]] = {}
    cleared = 0
    for alert in flapping_alerts:
        if alert.workspace_id not in policy_cache:
            policy_cache[alert.workspace_id] = get_workspace_alert_policy(alert.workspace_id)
        policy = policy_cache[alert.workspace_id]
        cooldown_mins = max(1, int(policy.get("flapping_cooldown_minutes") or 30))
        enabled = bool(policy.get("flapping_enabled", False))

        last_ts = alert.flapping_since or alert.updated_at
        for raw in alert.state_transitions_json or []:
            dt = parse_datetime(str(raw)) if raw else None
            if dt:
                if timezone.is_naive(dt):
                    dt = timezone.make_aware(dt, timezone.get_current_timezone())
                if last_ts is None or dt > last_ts:
                    last_ts = dt

        if not enabled or (last_ts and (now - last_ts) >= timedelta(minutes=cooldown_mins)):
            alert.is_flapping = False
            alert.flapping_since = None
            alert.save(update_fields=["is_flapping", "flapping_since", "updated_at"])
            AlertActionLog.objects.create(
                workspace_id=alert.workspace_id,
                alert=alert,
                actor_name="system",
                action_type=AlertActionType.FLAPPING_CLEARED,
                comment=f"告警状态已稳定超过 {cooldown_mins} 分钟，自动解除抖动保护",
            )
            try:
                publish_alert_event(
                    alert.workspace_id,
                    "alert.updated",
                    {"alert": AlertSerializer(alert).data},
                )
            except Exception:
                logger.debug("Failed to publish flapping-cleared SSE event for alert=%s", alert.id, exc_info=True)
            cleared += 1
    return cleared
