"""Shared IANA timezone validation, conversion, HH:MM parsing, and daily time-window helpers (AGENTS.md Rule 1 & 9)."""
from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

DEFAULT_TIMEZONE = "Asia/Shanghai"


def is_valid_timezone(tz_name: str | None) -> bool:
    """Return True iff `tz_name` is a non-empty valid IANA timezone identifier."""
    name = str(tz_name or "").strip()
    if not name:
        return False
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return False


def validate_timezone_name(value: str) -> str:
    """Validate an IANA timezone string for DRF serializers / forms; raises ValueError on invalid input."""
    name = str(value or "").strip()
    if not name:
        raise ValueError("时区不能为空，请填写有效的 IANA 时区名称（例如 Asia/Shanghai 或 UTC）。")
    if not is_valid_timezone(name):
        raise ValueError(f"无效的 IANA 时区：{name}（示例：Asia/Shanghai、UTC、America/New_York）")
    return name


def resolve_timezone(
    tz_name: str | None,
    *,
    strict: bool = True,
    fallback: str = DEFAULT_TIMEZONE,
) -> ZoneInfo:
    """
    Resolve an IANA timezone name to a `ZoneInfo`.
    When `strict=True` (default for schedulers), unparseable timezones raise `ValueError`
    instead of silently falling back to another timezone.
    """
    name = str(tz_name or "").strip()
    if not name:
        if strict:
            raise ValueError("未配置时区名称，拒绝静默回退默认时区。")
        return ZoneInfo(fallback)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        if strict:
            raise ValueError(f"无法解析配置的时区：{name}") from exc
        return ZoneInfo(fallback)


def to_timezone(
    dt: datetime,
    tz_name: str | None,
    *,
    strict: bool = False,
    fallback: str = DEFAULT_TIMEZONE,
) -> datetime:
    """Convert `dt` (naive or aware) into the resolved `ZoneInfo` (default fallback `Asia/Shanghai`, never OS TZ)."""
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt.astimezone(resolve_timezone(tz_name, strict=strict, fallback=fallback))


def parse_hhmm(raw: str, *, allow_2400: bool = False) -> tuple[int, int] | None:
    """Parse 'HH:MM' into `(hour, minute)` (or `(24, 0)` when `allow_2400=True`)."""
    if not isinstance(raw, str):
        text = str(raw or "").strip()
    else:
        text = raw.strip()
    if ":" not in text:
        return None
    parts = text.split(":", 1)
    if not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    h, m = int(parts[0]), int(parts[1])
    if allow_2400 and h == 24 and m == 0:
        return 24, 0
    if 0 <= h <= 23 and 0 <= m <= 59:
        return h, m
    return None


def parse_hhmm_minutes(raw: str, *, allow_2400: bool = False) -> int | None:
    """Parse 'HH:MM' into minutes since midnight (`0..1439`, or `1440` when `allow_2400=True`)."""
    hm = parse_hhmm(raw, allow_2400=allow_2400)
    if hm is None:
        return None
    return hm[0] * 60 + hm[1]


def daily_window_duration_minutes(start_hm: tuple[int, int], end_hm: tuple[int, int]) -> int:
    """Return positive duration in minutes between `start_hm` and `end_hm` (with overnight wrap)."""
    start_min = start_hm[0] * 60 + start_hm[1]
    end_min = end_hm[0] * 60 + end_hm[1]
    if end_min > start_min:
        return end_min - start_min
    return (24 * 60 - start_min) + end_min


def is_in_daily_time_window(
    local_now: datetime,
    start_hm: tuple[int, int],
    end_hm: tuple[int, int],
) -> bool:
    """Check whether `local_now` falls within daily `[start_hm, end_hm)` supporting overnight wrap."""
    if start_hm == end_hm:
        return False
    dur = daily_window_duration_minutes(start_hm, end_hm)
    tz = local_now.tzinfo
    for delta_days in (0, -1):
        cand_date = (local_now + timedelta(days=delta_days)).date()
        w_start = datetime.combine(cand_date, dt_time(start_hm[0], start_hm[1]), tzinfo=tz)
        w_end = w_start + timedelta(minutes=dur)
        if w_start <= local_now < w_end:
            return True
    return False
