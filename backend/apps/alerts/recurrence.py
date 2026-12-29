"""Timezone-aware recurring silence / maintenance window evaluation & next-N-window preview."""
from __future__ import annotations

import calendar
from datetime import datetime, time as dt_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from croniter import croniter
from django.utils import timezone

from apps.common.timezones import (
    daily_window_duration_minutes as _window_duration_minutes,
    parse_hhmm,
    resolve_timezone,
)


def get_safe_zoneinfo(tz_name: str | None) -> ZoneInfo:
    return resolve_timezone(tz_name, strict=False)


def _clean_days(days: list | None, min_day: int, max_day: int) -> list[int]:
    if not isinstance(days, list):
        return []
    out: list[int] = []
    for d in days:
        try:
            iv = int(d)
        except (TypeError, ValueError):
            continue
        if min_day <= iv <= max_day and iv not in out:
            out.append(iv)
    return sorted(out)


def is_recurring_window_active(
    *,
    mode: str,
    recurrence_days: list | None,
    window_start_time: str,
    window_end_time: str,
    timezone_name: str = "Asia/Shanghai",
    starts_at=None,
    ends_at=None,
    at_time=None,
) -> bool:
    """Evaluate weekly or monthly recurring maintenance/silence windows with overnight wrap support."""
    now = at_time or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, timezone.get_current_timezone())

    # Optional overall effective date bounds
    if starts_at and now < starts_at:
        return False
    if ends_at and now > ends_at:
        return False

    start_hm = parse_hhmm(window_start_time)
    end_hm = parse_hhmm(window_end_time)
    if not start_hm or not end_hm:
        return False

    tz = get_safe_zoneinfo(timezone_name)
    local_now = now.astimezone(tz)
    dur_min = _window_duration_minutes(start_hm, end_hm)
    if dur_min <= 0:
        return False

    # Check both today and yesterday (to cover overnight windows crossing midnight)
    for delta_days in (0, -1):
        cand_date = (local_now + timedelta(days=delta_days)).date()
        if mode == "weekly":
            valid_days = _clean_days(recurrence_days, 1, 7)
            if not valid_days or cand_date.isoweekday() not in valid_days:
                continue
        elif mode == "monthly":
            valid_days = _clean_days(recurrence_days, 1, 31)
            if not valid_days:
                continue
            last_dom = calendar.monthrange(cand_date.year, cand_date.month)[1]
            # If user picked 31 in a 30-day month, treat last day of month as matched
            effective_days = {min(d, last_dom) for d in valid_days}
            if cand_date.day not in effective_days:
                continue
        else:
            return False

        win_start = datetime.combine(cand_date, dt_time(start_hm[0], start_hm[1]), tzinfo=tz)
        win_end = win_start + timedelta(minutes=dur_min)
        if win_start <= local_now < win_end:
            return True

    return False


def preview_silence_windows(
    *,
    mode: str,
    starts_at=None,
    ends_at=None,
    cron_expr: str = "",
    cron_duration_minutes: int = 60,
    recurrence_days: list | None = None,
    window_start_time: str = "",
    window_end_time: str = "",
    timezone_name: str = "Asia/Shanghai",
    count: int = 5,
    from_time=None,
) -> list[dict[str, Any]]:
    """Compute the next `count` effective silence/maintenance windows for live UI preview."""
    count = max(1, min(int(count or 5), 20))
    now = from_time or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, timezone.get_current_timezone())

    tz = get_safe_zoneinfo(timezone_name)
    local_now = now.astimezone(tz)

    if mode == "eternal":
        return [{"start": local_now.isoformat(), "end": None, "timezone": str(tz), "label": "永久生效"}]

    if mode == "once":
        if not starts_at or not ends_at:
            return []
        s = starts_at.astimezone(tz)
        e = ends_at.astimezone(tz)
        return [
            {
                "start": s.isoformat(),
                "end": e.isoformat(),
                "timezone": str(tz),
                "duration_minutes": max(1, int((e - s).total_seconds() // 60)),
            }
        ]

    if mode == "cron":
        if not cron_expr or not croniter.is_valid(cron_expr):
            return []
        dur = max(1, int(cron_duration_minutes or 60))
        results: list[dict[str, Any]] = []
        # Include currently active window if any
        itr_prev = croniter(cron_expr, local_now + timedelta(seconds=1))
        prev_start = itr_prev.get_prev(datetime)
        prev_end = prev_start + timedelta(minutes=dur)
        if prev_start <= local_now < prev_end:
            results.append(
                {
                    "start": prev_start.isoformat(),
                    "end": prev_end.isoformat(),
                    "timezone": str(tz),
                    "duration_minutes": dur,
                    "active_now": True,
                }
            )
        itr_next = croniter(cron_expr, local_now)
        while len(results) < count:
            nxt_start = itr_next.get_next(datetime)
            nxt_end = nxt_start + timedelta(minutes=dur)
            if ends_at and nxt_start > ends_at.astimezone(tz):
                break
            if starts_at and nxt_end < starts_at.astimezone(tz):
                continue
            results.append(
                {
                    "start": nxt_start.isoformat(),
                    "end": nxt_end.isoformat(),
                    "timezone": str(tz),
                    "duration_minutes": dur,
                    "active_now": False,
                }
            )
        return results

    if mode in ("weekly", "monthly"):
        start_hm = parse_hhmm(window_start_time)
        end_hm = parse_hhmm(window_end_time)
        if not start_hm or not end_hm:
            return []
        valid_days = _clean_days(recurrence_days, 1, 7 if mode == "weekly" else 31)
        if not valid_days:
            return []
        dur = _window_duration_minutes(start_hm, end_hm)
        results = []
        base_date = (local_now - timedelta(days=1)).date()
        max_scan_days = 400
        for offset in range(max_scan_days):
            cand_date = base_date + timedelta(days=offset)
            if mode == "weekly":
                if cand_date.isoweekday() not in valid_days:
                    continue
            else:
                last_dom = calendar.monthrange(cand_date.year, cand_date.month)[1]
                effective_days = {min(d, last_dom) for d in valid_days}
                if cand_date.day not in effective_days:
                    continue

            win_start = datetime.combine(cand_date, dt_time(start_hm[0], start_hm[1]), tzinfo=tz)
            win_end = win_start + timedelta(minutes=dur)
            if win_end <= local_now:
                continue
            if starts_at and win_end < starts_at.astimezone(tz):
                continue
            if ends_at and win_start > ends_at.astimezone(tz):
                break
            results.append(
                {
                    "start": win_start.isoformat(),
                    "end": win_end.isoformat(),
                    "timezone": str(tz),
                    "duration_minutes": dur,
                    "active_now": win_start <= local_now < win_end,
                }
            )
            if len(results) >= count:
                break
        return results

    return []
