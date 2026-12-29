"""Per-user notification preferences & quiet-hours (DND) evaluation engine."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from django.utils import timezone

from apps.common.timezones import (
    DEFAULT_TIMEZONE,
    is_in_daily_time_window,
    parse_hhmm,
    to_timezone,
    validate_timezone_name,
)

DEFAULT_USER_NOTIFICATION_PREFS: dict[str, Any] = {
    "severity_channels": {
        "P0": [],
        "P1": [],
        "P2": [],
        "P3": [],
        "P4": [],
    },
    "quiet_hours_enabled": False,
    "quiet_start_time": "23:00",
    "quiet_end_time": "08:00",
    "timezone_name": "Asia/Shanghai",
    "quiet_bypass_severities": ["P0"],
    "quiet_skip_when_oncall": True,
}

VALID_SEVERITIES = ("P0", "P1", "P2", "P3", "P4")


def normalize_user_notification_prefs(
    raw: dict[str, Any] | None, *, strict: bool = False
) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    raw_sev_map = src.get("severity_channels") if isinstance(src.get("severity_channels"), dict) else {}
    sev_channels: dict[str, list[str]] = {}
    for sev in VALID_SEVERITIES:
        vals = raw_sev_map.get(sev)
        if isinstance(vals, list):
            sev_channels[sev] = [str(x).strip() for x in dict.fromkeys(vals) if str(x).strip()]
        else:
            sev_channels[sev] = []

    raw_bypass = src.get("quiet_bypass_severities")
    if isinstance(raw_bypass, list):
        bypass = [str(s).strip().upper() for s in dict.fromkeys(raw_bypass) if str(s).strip().upper() in VALID_SEVERITIES]
    else:
        bypass = list(DEFAULT_USER_NOTIFICATION_PREFS["quiet_bypass_severities"])

    q_start = str(src.get("quiet_start_time") or DEFAULT_USER_NOTIFICATION_PREFS["quiet_start_time"]).strip()
    q_end = str(src.get("quiet_end_time") or DEFAULT_USER_NOTIFICATION_PREFS["quiet_end_time"]).strip()
    if not parse_hhmm(q_start):
        if strict:
            raise ValueError(f"无效的免打扰开始时间：{q_start}（格式需为 HH:MM）")
        q_start = "23:00"
    if not parse_hhmm(q_end):
        if strict:
            raise ValueError(f"无效的免打扰结束时间：{q_end}（格式需为 HH:MM）")
        q_end = "08:00"

    raw_tz = str(src.get("timezone_name") or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    if strict:
        tz_name = validate_timezone_name(raw_tz)
    else:
        tz_name = raw_tz

    return {
        "severity_channels": sev_channels,
        "quiet_hours_enabled": bool(src.get("quiet_hours_enabled", False)),
        "quiet_start_time": q_start,
        "quiet_end_time": q_end,
        "timezone_name": tz_name,
        "quiet_bypass_severities": bypass,
        "quiet_skip_when_oncall": bool(src.get("quiet_skip_when_oncall", True)),
    }


def is_in_quiet_hours(prefs: dict[str, Any], now: datetime | None = None) -> bool:
    if not prefs.get("quiet_hours_enabled"):
        return False
    start_hm = parse_hhmm(prefs.get("quiet_start_time", ""))
    end_hm = parse_hhmm(prefs.get("quiet_end_time", ""))
    if not start_hm or not end_hm or start_hm == end_hm:
        return False

    local_now = to_timezone(now or timezone.now(), prefs.get("timezone_name"), strict=False)
    return is_in_daily_time_window(local_now, start_hm, end_hm)


def _is_user_actively_oncall(
    user_id: int, workspace_id: int | None, at_time: datetime | None = None
) -> bool:
    if not workspace_id:
        return False
    try:
        from apps.oncall.engine import resolve_oncall_user
        from apps.oncall.models import OnCallSchedule

        for sched_id in OnCallSchedule.objects.filter(workspace_id=workspace_id).values_list("id", flat=True)[:20]:
            res = resolve_oncall_user(sched_id, at_time=at_time)
            if res and res.get("user_id") == user_id:
                return True
    except Exception:
        return False
    return False


def filter_recipients_by_preferences(
    recipients: list[Any] | None,
    *,
    channel_type: str,
    severity: str,
    workspace_id: int | None = None,
    now: datetime | None = None,
) -> tuple[list[Any], list[dict[str, str]]]:
    """
    Evaluate per-user notification preferences & quiet hours.
    Returns `(allowed_recipients, skipped_reasons)`.
    Group-only dispatches (empty recipients) pass through unaffected.
    """
    if not recipients:
        return [], []

    from .models import UserNotificationProfile

    uids = [u.id for u in recipients if getattr(u, "id", None) is not None]
    profiles = {
        p.user_id: normalize_user_notification_prefs(p.preferences_json)
        for p in UserNotificationProfile.objects.filter(user_id__in=uids)
    }

    sev = (severity or "P2").upper()
    allowed: list[Any] = []
    skipped: list[dict[str, str]] = []

    for u in recipients:
        prefs = profiles.get(getattr(u, "id", None))
        if not prefs:
            allowed.append(u)
            continue

        # 1. Per-severity allowed channel types (empty list = allow all channels)
        allowed_types = prefs["severity_channels"].get(sev) or []
        if allowed_types and channel_type not in allowed_types:
            skipped.append(
                {
                    "user": getattr(u, "username", str(u.id)),
                    "reason": f"个人偏好在 {sev} 级别未启用 {channel_type} 渠道",
                }
            )
            continue

        # 2. Quiet-hours (DND) check
        if is_in_quiet_hours(prefs, now=now):
            if sev in prefs["quiet_bypass_severities"]:
                allowed.append(u)
                continue
            if prefs["quiet_skip_when_oncall"] and _is_user_actively_oncall(
                u.id, workspace_id, at_time=now
            ):
                allowed.append(u)
                continue
            skipped.append(
                {
                    "user": getattr(u, "username", str(u.id)),
                    "reason": f"处于个人免打扰时段 ({prefs['quiet_start_time']}~{prefs['quiet_end_time']})",
                }
            )
            continue

        allowed.append(u)

    return allowed, skipped
