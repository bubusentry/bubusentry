"""ServiceCalendar time-window & holiday exception evaluator + My On-Call shift aggregator & ICS exporter."""
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.common.timezones import parse_hhmm_minutes, resolve_timezone

from .engine import _to_tz, generate_schedule_calendar, resolve_oncall_user
from .models import CalendarExceptionType, OnCallSchedule, ServiceCalendar


def _parse_hhmm(raw: str) -> int | None:
    """Parse 'HH:MM' into minutes since midnight (0..1440)."""
    return parse_hhmm_minutes(raw, allow_2400=True)


def _day_config(calendar: ServiceCalendar, target_date: date) -> tuple[bool, list[dict], str]:
    """Return (is_working_day, time_windows, reason_label) for a specific local date."""
    ex = calendar.exceptions.filter(date=target_date).first()
    if ex:
        if ex.exception_type == CalendarExceptionType.OFF:
            return False, [], f"节假日/非工作日：{ex.name or target_date.isoformat()}"
        windows = ex.custom_time_windows if ex.custom_time_windows else (calendar.time_windows or [])
        return True, windows, f"调休/特别工作日：{ex.name or target_date.isoformat()}"

    work_days = {int(d) for d in (calendar.work_days or []) if str(d).isdigit()}
    if target_date.isoweekday() in work_days:
        return True, list(calendar.time_windows or []), f"常规工作日 (周{target_date.isoweekday()})"
    return False, [], f"常规休息日 (周{target_date.isoweekday()})"


def is_within_service_calendar(
    calendar: ServiceCalendar,
    at_time: datetime | None = None,
) -> dict[str, Any]:
    """
    Evaluate whether `at_time` falls within `calendar`'s working hours.
    Handles normal windows (09:00-18:00), multiple daily windows, overnight windows (22:00-08:00),
    and explicit holiday/workday exceptions.
    """
    now = at_time or timezone.now()
    local_dt = _to_tz(now, calendar.timezone_name)
    cur_minutes = local_dt.hour * 60 + local_dt.minute
    today = local_dt.date()

    is_work, windows, day_reason = _day_config(calendar, today)
    if is_work:
        if not windows:
            # Working day with no specific time windows means all-day working
            return {
                "matched": True,
                "local_time": local_dt.isoformat(),
                "timezone": calendar.timezone_name,
                "reason": f"{day_reason}（全天）",
            }
        for w in windows:
            s_min = _parse_hhmm(w.get("start", ""))
            e_min = _parse_hhmm(w.get("end", ""))
            if s_min is None or e_min is None:
                continue
            if (s_min == 0 and e_min in (0, 1440)):
                return {
                    "matched": True,
                    "local_time": local_dt.isoformat(),
                    "timezone": calendar.timezone_name,
                    "reason": f"{day_reason} · 命中全天时段 00:00-24:00",
                }
            if s_min < e_min:
                if s_min <= cur_minutes < e_min:
                    return {
                        "matched": True,
                        "local_time": local_dt.isoformat(),
                        "timezone": calendar.timezone_name,
                        "reason": f"{day_reason} · 命中时段 {w.get('start')}-{w.get('end')}",
                    }
            elif s_min > e_min:
                # Overnight window starting today (e.g., 22:00-08:00 -> [22:00, 24:00))
                if cur_minutes >= s_min:
                    return {
                        "matched": True,
                        "local_time": local_dt.isoformat(),
                        "timezone": calendar.timezone_name,
                        "reason": f"{day_reason} · 命中跨夜时段 {w.get('start')}-{w.get('end')}",
                    }

    # Check if yesterday had an overnight window spilling into today's early morning
    yesterday = today - timedelta(days=1)
    y_work, y_windows, y_reason = _day_config(calendar, yesterday)
    if y_work and y_windows:
        for w in y_windows:
            s_min = _parse_hhmm(w.get("start", ""))
            e_min = _parse_hhmm(w.get("end", ""))
            if s_min is not None and e_min is not None and s_min > e_min:
                if cur_minutes < e_min:
                    return {
                        "matched": True,
                        "local_time": local_dt.isoformat(),
                        "timezone": calendar.timezone_name,
                        "reason": f"延续昨日（{y_reason}）跨夜时段 {w.get('start')}-{w.get('end')}",
                    }

    return {
        "matched": False,
        "local_time": local_dt.isoformat(),
        "timezone": calendar.timezone_name,
        "reason": f"{day_reason}（当前不在工作时段内）",
    }


def aggregate_user_shifts(
    workspace_id: int,
    user_id: int,
    start_dt: datetime | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """Aggregate current active on-call status & upcoming shift blocks across all schedules in a workspace."""
    days = max(1, min(90, int(days)))
    now = timezone.now()
    schedules = list(
        OnCallSchedule.objects.select_related("team")
        .filter(workspace_id=workspace_id, is_active=True)
        .order_by("name", "id")
    )

    active_now: list[dict[str, Any]] = []
    shift_blocks: list[dict[str, Any]] = []
    total_primary_days = 0
    total_backup_days = 0

    for sched in schedules:
        cur = resolve_oncall_user(sched.id, at_time=now)
        if cur and cur.get("user_id") == user_id:
            active_now.append(
                {
                    "schedule_id": sched.id,
                    "schedule_name": sched.name,
                    "team_name": sched.team.name if sched.team else "",
                    "source": cur.get("source"),
                    "layer_name": cur.get("layer_name", ""),
                    "override_reason": cur.get("override_reason", ""),
                }
            )

        cal_days = generate_schedule_calendar(sched.id, start_dt=start_dt or now, days=days)
        # Group consecutive days with identical (role, is_override, layer_name)
        current_block: dict[str, Any] | None = None

        def _flush():
            nonlocal current_block
            if current_block is not None:
                shift_blocks.append(current_block)
                current_block = None

        for day_item in cal_days:
            role = None
            layer_name = ""
            is_override = False
            override_reason = ""

            primary = day_item.get("primary_user")
            if primary and primary.get("id") == user_id:
                role = "primary"
                is_override = bool(day_item.get("is_override"))
                override_reason = day_item.get("override_reason") or ""
                layer_name = "临时替班" if is_override else (
                    (day_item.get("layers") or [{}])[0].get("layer_name", "主值班")
                )
                total_primary_days += 1
            else:
                for lyr in (day_item.get("layers") or [])[1:]:
                    if lyr.get("user", {}).get("id") == user_id:
                        role = "backup"
                        layer_name = lyr.get("layer_name", "备班")
                        total_backup_days += 1
                        break

            if not role:
                _flush()
                continue

            if (
                current_block is not None
                and current_block["role"] == role
                and current_block["is_override"] == is_override
                and current_block["layer_name"] == layer_name
            ):
                current_block["end_date"] = day_item["date"]
                current_block["days_count"] += 1
            else:
                _flush()
                current_block = {
                    "schedule_id": sched.id,
                    "schedule_name": sched.name,
                    "team_name": sched.team.name if sched.team else "",
                    "timezone_name": sched.timezone_name,
                    "handoff_hour": day_item.get("handoff_hour", 9),
                    "start_date": day_item["date"],
                    "end_date": day_item["date"],
                    "days_count": 1,
                    "role": role,
                    "layer_name": layer_name,
                    "is_override": is_override,
                    "override_reason": override_reason,
                }
        _flush()

    shift_blocks.sort(key=lambda b: (b["start_date"], 0 if b["role"] == "primary" else 1, b["schedule_name"]))

    return {
        "user_id": user_id,
        "days": days,
        "active_now": active_now,
        "summary": {
            "active_schedule_count": len(active_now),
            "upcoming_shift_count": len(shift_blocks),
            "primary_days": total_primary_days,
            "backup_days": total_backup_days,
        },
        "shifts": shift_blocks,
    }


def _ics_escape(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def build_shifts_ics(
    *,
    shifts: list[dict[str, Any]],
    calendar_title: str = "BubuSentry On-Call Schedule",
) -> str:
    """Build RFC 5545 .ics text from aggregated shift blocks."""
    now_utc = timezone.now().astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//BubuSentry//OnCall Calendar//ZH",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_escape(calendar_title)}",
    ]

    for idx, sh in enumerate(shifts, start=1):
        tz_name = sh.get("timezone_name") or "Asia/Shanghai"
        tz = resolve_timezone(tz_name, strict=False)
        handoff_h = int(sh.get("handoff_hour") or 9)
        s_date = date.fromisoformat(sh["start_date"])
        e_date = date.fromisoformat(sh["end_date"]) + timedelta(days=1)
        dt_start = datetime.combine(s_date, time(min(23, handoff_h), 0), tzinfo=tz).astimezone(ZoneInfo("UTC"))
        dt_end = datetime.combine(e_date, time(min(23, handoff_h), 0), tzinfo=tz).astimezone(ZoneInfo("UTC"))

        role_cn = "临时替班" if sh.get("is_override") else ("主值班" if sh.get("role") == "primary" else "备班")
        summary = f"[BubuSentry {role_cn}] {sh['schedule_name']}"
        desc_parts = [f"排班表: {sh['schedule_name']}", f"层级: {sh.get('layer_name') or role_cn}"]
        if sh.get("team_name"):
            desc_parts.append(f"团队: {sh['team_name']}")
        if sh.get("override_reason"):
            desc_parts.append(f"换班说明: {sh['override_reason']}")

        uid = f"bubusentry-shift-{sh['schedule_id']}-{sh['start_date']}-{idx}@bubusentry"
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now_utc}",
                f"DTSTART:{dt_start.strftime('%Y%m%dT%H%M%SZ')}",
                f"DTEND:{dt_end.strftime('%Y%m%dT%H%M%SZ')}",
                f"SUMMARY:{_ics_escape(summary)}",
                f"DESCRIPTION:{_ics_escape(' | '.join(desc_parts))}",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
