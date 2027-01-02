"""Pure on-call rotation calculation, override resolution, 30-day calendar & escalation target resolver."""
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.common.timezones import to_timezone

from apps.workspace.org_resolver import (
    resolve_team_effective_users,
    resolve_users_by_dept_ids,
    resolve_users_by_role_ids,
)

from .models import (
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    RotationType,
)

User = get_user_model()


def _to_tz(dt: datetime, tz_name: str) -> datetime:
    return to_timezone(dt, tz_name, strict=False)


def _user_brief(user) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "id": user.id,
        "username": user.username,
        "name": getattr(user, "name", "") or user.username,
        "email": getattr(user, "email", "") or "",
        "mobile": getattr(user, "mobile", "") or "",
    }


def _resolve_layer_user_id(layer: OnCallLayer, at_time: datetime, tz_name: str) -> int | None:
    user_ids = [int(uid) for uid in (layer.user_ids or []) if str(uid).isdigit()]
    if not user_ids:
        return None

    local_now = _to_tz(at_time, tz_name)
    local_start = _to_tz(layer.start_time, tz_name)
    if local_now < local_start:
        return None
    if layer.end_time:
        local_end = _to_tz(layer.end_time, tz_name)
        if local_now >= local_end:
            return None

    # Align anchor to layer start date's handoff hour
    anchor = local_start.replace(hour=min(23, layer.handoff_hour), minute=0, second=0, microsecond=0)
    if local_now < anchor:
        # Before first handoff hour on start date -> index 0
        return user_ids[0]

    elapsed_seconds = (local_now - anchor).total_seconds()
    interval = max(1, int(layer.rotation_interval or 1))
    unit_seconds = 86400 * 7 if layer.rotation_type == RotationType.WEEKLY else 86400
    shift_index = int(elapsed_seconds // (unit_seconds * interval))
    return user_ids[shift_index % len(user_ids)]


def resolve_oncall_user(
    schedule_id: int,
    at_time: datetime | None = None,
    *,
    schedule_obj: OnCallSchedule | None = None,
    active_overrides: list[OnCallOverride] | None = None,
    users_by_id: dict[int, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Pure resolver for the primary on-call responder of `schedule_id` at `at_time`.
    1. Temporary OnCallOverride takes highest priority.
    2. Otherwise evaluates OnCallLayers ordered by priority and picks the first active match.

    Optional preloaded `schedule_obj`, `active_overrides`, and `users_by_id` allow list views
    to resolve many schedules in O(1) SQL queries without N+1 fan-out.
    """
    if schedule_obj is not None:
        schedule = schedule_obj if schedule_obj.is_active else None
    else:
        schedule = OnCallSchedule.objects.filter(pk=schedule_id, is_active=True).first()
    if not schedule:
        return None

    now = at_time or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, timezone.get_current_timezone())

    if active_overrides is not None:
        matched_overrides = [
            ov for ov in active_overrides if ov.starts_at <= now < ov.ends_at
        ]
        matched_overrides.sort(key=lambda ov: ov.created_at, reverse=True)
        override = matched_overrides[0] if matched_overrides else None
    else:
        override = (
            OnCallOverride.objects.select_related("user")
            .filter(schedule=schedule, starts_at__lte=now, ends_at__gt=now)
            .order_by("-created_at")
            .first()
        )
    if override:
        ov_user = (
            users_by_id.get(override.user_id)
            if users_by_id is not None and override.user_id in users_by_id
            else override.user
        )
        if ov_user:
            return {
                "user_id": override.user_id,
                "user": _user_brief(ov_user),
                "source": "override",
                "layer_name": "临时换班",
                "override_id": override.id,
                "override_reason": override.reason,
            }

    if schedule_obj is not None:
        layers = sorted(schedule.layers.all(), key=lambda l: (l.priority, l.id))
    else:
        layers = list(schedule.layers.all().order_by("priority", "id"))
    for layer in layers:
        uid = _resolve_layer_user_id(layer, now, schedule.timezone_name)
        if uid is not None:
            user = users_by_id.get(uid) if users_by_id is not None else User.objects.filter(pk=uid).first()
            if user:
                return {
                    "user_id": user.id,
                    "user": _user_brief(user),
                    "source": "layer",
                    "layer_id": layer.id,
                    "layer_name": layer.name,
                }
    return None


def generate_schedule_calendar(
    schedule_id: int,
    start_dt: datetime | None = None,
    days: int = 42,
) -> list[dict[str, Any]]:
    """Generate a day-by-day on-call calendar (up to 366 days) showing primary, backups & overrides."""
    schedule = OnCallSchedule.objects.filter(pk=schedule_id).first()
    if not schedule:
        return []

    days = max(1, min(366, int(days)))
    base_dt = _to_tz(start_dt or timezone.now(), schedule.timezone_name)
    layers = list(schedule.layers.all().order_by("priority", "id"))
    overrides = list(
        schedule.overrides.select_related("user")
        .filter(
            ends_at__gte=base_dt - timedelta(days=1),
            starts_at__lte=base_dt + timedelta(days=days + 1),
        )
        .order_by("-created_at")
    )

    all_uids: set[int] = set()
    for layer in layers:
        for uid in layer.user_ids or []:
            if str(uid).isdigit():
                all_uids.add(int(uid))
    for ov in overrides:
        all_uids.add(ov.user_id)
    user_map = {u.id: _user_brief(u) for u in User.objects.filter(id__in=all_uids)}

    handoff_h = layers[0].handoff_hour if layers else 9
    calendar: list[dict[str, Any]] = []
    for offset in range(days):
        day_anchor = base_dt + timedelta(days=offset)
        day_dt = day_anchor.replace(
            hour=min(23, handoff_h), minute=1, second=0, microsecond=0
        )
        day_start = day_anchor.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)

        matched_ov = next((ov for ov in overrides if ov.starts_at <= day_dt < ov.ends_at), None)
        if matched_ov is None:
            matched_ov = next(
                (ov for ov in overrides if ov.starts_at < day_end and ov.ends_at > day_start),
                None,
            )

        layer_assignments = []
        for layer in layers:
            uid = _resolve_layer_user_id(layer, day_dt, schedule.timezone_name)
            if uid is not None and uid in user_map:
                layer_assignments.append(
                    {
                        "layer_id": layer.id,
                        "layer_name": layer.name,
                        "priority": layer.priority,
                        "user": user_map[uid],
                    }
                )

        if matched_ov and matched_ov.user_id in user_map:
            primary = user_map[matched_ov.user_id]
            is_override = True
            override_id = matched_ov.id
            override_reason = matched_ov.reason
            override_starts_at = matched_ov.starts_at.isoformat()
            override_ends_at = matched_ov.ends_at.isoformat()
        elif layer_assignments:
            primary = layer_assignments[0]["user"]
            is_override = False
            override_id = None
            override_reason = ""
            override_starts_at = None
            override_ends_at = None
        else:
            primary = None
            is_override = False
            override_id = None
            override_reason = ""
            override_starts_at = None
            override_ends_at = None

        calendar.append(
            {
                "date": day_dt.strftime("%Y-%m-%d"),
                "weekday": day_dt.strftime("%a"),
                "handoff_hour": handoff_h,
                "primary_user": primary,
                "is_override": is_override,
                "override_id": override_id,
                "override_reason": override_reason,
                "override_starts_at": override_starts_at,
                "override_ends_at": override_ends_at,
                "layers": layer_assignments,
            }
        )

    return calendar


def _collect_local_dates_for_interval(start_utc: datetime, end_utc: datetime, tz_name: str) -> list[str]:
    """Return sorted local YYYY-MM-DD strings touched by half-open interval `[start_utc, end_utc)`."""
    if end_utc <= start_utc:
        return []
    local_start = _to_tz(start_utc, tz_name)
    local_end_inclusive = _to_tz(end_utc - timedelta(microseconds=1), tz_name)
    cur = local_start.date()
    end_date = local_end_inclusive.date()
    dates: list[str] = []
    while cur <= end_date:
        dates.append(cur.isoformat())
        cur += timedelta(days=1)
    return dates


def find_schedule_coverage_gaps(
    schedule: OnCallSchedule,
    *,
    start_dt: datetime | None = None,
    days: int = 7,
    layers: list[OnCallLayer] | None = None,
    overrides: list[OnCallOverride] | None = None,
    users_by_id: dict[int, Any] | None = None,
) -> dict[str, Any]:
    """
    Pure sweep-line coverage gap & inactive-member analyzer for an `OnCallSchedule` over `[start_dt, start_dt + days)`.
    Shared by S20-02 Configuration Health Check (7-day check) and S21-01 On-Call Calendar Gap Highlighting (14-day).

    Optional preloaded `layers`, `overrides`, and `users_by_id` guarantee O(1) SQL queries in batch checks.
    """
    days = max(1, min(90, int(days)))
    window_start = start_dt or timezone.now()
    if timezone.is_naive(window_start):
        window_start = timezone.make_aware(window_start, timezone.get_current_timezone())
    window_start_utc = window_start.astimezone(dt_timezone.utc)
    window_end_utc = window_start_utc + timedelta(days=days)
    tz_name = schedule.timezone_name or "Asia/Shanghai"

    if layers is None:
        eff_layers = list(schedule.layers.all().order_by("priority", "id"))
    else:
        eff_layers = sorted(layers, key=lambda l: (l.priority, l.id))

    if overrides is None:
        eff_overrides = list(
            schedule.overrides.filter(ends_at__gt=window_start_utc, starts_at__lt=window_end_utc).order_by(
                "-created_at"
            )
        )
    else:
        eff_overrides = sorted(
            [ov for ov in overrides if ov.ends_at > window_start_utc and ov.starts_at < window_end_utc],
            key=lambda ov: ov.created_at,
            reverse=True,
        )

    overlapping_layers: list[OnCallLayer] = []
    referenced_uids: set[int] = set()
    for layer in eff_layers:
        if layer.start_time >= window_end_utc:
            continue
        if layer.end_time and layer.end_time <= window_start_utc:
            continue
        overlapping_layers.append(layer)
        for raw_uid in layer.user_ids or []:
            if str(raw_uid).isdigit():
                referenced_uids.add(int(raw_uid))

    for ov in eff_overrides:
        if ov.user_id:
            referenced_uids.add(int(ov.user_id))

    if users_by_id is None:
        loaded_users = {
            u.id: u
            for u in User.objects.filter(id__in=referenced_uids).only("id", "username", "name", "is_active")
        }
    else:
        loaded_users = users_by_id

    inactive_uids = sorted(
        uid for uid in referenced_uids if uid in loaded_users and not getattr(loaded_users[uid], "is_active", False)
    )
    missing_uids = sorted(uid for uid in referenced_uids if uid not in loaded_users)

    # Normalize ALL transition boundaries to UTC so DST transitions never skew elapsed seconds
    boundaries: set[datetime] = {window_start_utc, window_end_utc}
    for ov in eff_overrides:
        ov_s = ov.starts_at.astimezone(dt_timezone.utc)
        ov_e = ov.ends_at.astimezone(dt_timezone.utc)
        if window_start_utc < ov_s < window_end_utc:
            boundaries.add(ov_s)
        if window_start_utc < ov_e < window_end_utc:
            boundaries.add(ov_e)

    for layer in overlapping_layers:
        l_start_utc = layer.start_time.astimezone(dt_timezone.utc)
        l_end_utc = layer.end_time.astimezone(dt_timezone.utc) if layer.end_time else None
        eff_s_utc = max(window_start_utc, l_start_utc)
        eff_e_utc = min(window_end_utc, l_end_utc) if l_end_utc else window_end_utc
        if window_start_utc < eff_s_utc < window_end_utc:
            boundaries.add(eff_s_utc)
        if window_start_utc < eff_e_utc < window_end_utc:
            boundaries.add(eff_e_utc)

        local_start = _to_tz(l_start_utc, tz_name)
        anchor = local_start.replace(hour=min(23, int(layer.handoff_hour or 0)), minute=0, second=0, microsecond=0)
        interval = max(1, int(layer.rotation_interval or 1))
        unit_seconds = 86400 * 7 if layer.rotation_type == RotationType.WEEKLY else 86400
        step_seconds = unit_seconds * interval

        eff_s_local = _to_tz(eff_s_utc, tz_name)
        eff_e_local = _to_tz(eff_e_utc, tz_name)
        if eff_s_local >= anchor:
            first_k = max(0, int((eff_s_local - anchor).total_seconds() // step_seconds))
        else:
            first_k = 0

        k = first_k
        while True:
            cand_local = anchor + timedelta(seconds=k * step_seconds)
            cand_utc = cand_local.astimezone(dt_timezone.utc)
            if cand_utc >= eff_e_utc:
                # Guard one extra step past spring-forward DST offset shift before breaking
                if cand_local >= eff_e_local + timedelta(hours=2):
                    break
            elif cand_utc > eff_s_utc:
                boundaries.add(cand_utc)
            k += 1

    sorted_pts = sorted(boundaries)
    raw_gaps: list[tuple[datetime, datetime, str]] = []
    covered_seconds = 0.0

    for idx in range(len(sorted_pts) - 1):
        seg_start = sorted_pts[idx]
        seg_end = sorted_pts[idx + 1]
        seg_secs = (seg_end - seg_start).total_seconds()
        if seg_secs <= 0:
            continue
        mid = seg_start + (seg_end - seg_start) / 2

        # Mirror resolve_oncall_user(): skip deleted user IDs and fall through to lower-priority layers
        resolved_user = None
        saw_missing_user = False

        matched_ov = next((ov for ov in eff_overrides if ov.starts_at <= mid < ov.ends_at), None)
        if matched_ov is not None:
            ov_user = loaded_users.get(matched_ov.user_id)
            if ov_user is not None:
                resolved_user = ov_user
            else:
                saw_missing_user = True

        if resolved_user is None:
            for layer in overlapping_layers:
                uid = _resolve_layer_user_id(layer, mid, tz_name)
                if uid is None:
                    continue
                cand_user = loaded_users.get(uid)
                if cand_user is not None:
                    resolved_user = cand_user
                    break
                saw_missing_user = True

        if resolved_user is None:
            raw_gaps.append((seg_start, seg_end, "missing_user" if saw_missing_user else "no_shift"))
        elif not getattr(resolved_user, "is_active", False):
            raw_gaps.append((seg_start, seg_end, "inactive_user"))
        else:
            covered_seconds += seg_secs

    # Merge contiguous gap segments with identical reason
    merged_gaps: list[dict[str, Any]] = []
    gap_date_set: set[str] = set()
    total_gap_seconds = 0.0
    gap_reasons: set[str] = set()

    for g_start, g_end, reason in raw_gaps:
        total_gap_seconds += (g_end - g_start).total_seconds()
        gap_reasons.add(reason)
        gap_date_set.update(_collect_local_dates_for_interval(g_start, g_end, tz_name))
        if merged_gaps and merged_gaps[-1]["_end"] == g_start and merged_gaps[-1]["reason"] == reason:
            merged_gaps[-1]["_end"] = g_end
        else:
            merged_gaps.append({"_start": g_start, "_end": g_end, "reason": reason})

    gap_intervals = [
        {
            "starts_at": item["_start"].isoformat(),
            "ends_at": item["_end"].isoformat(),
            "duration_minutes": max(1, int(round((item["_end"] - item["_start"]).total_seconds() / 60))),
            "reason": item["reason"],
        }
        for item in merged_gaps
    ]
    total_window_seconds = max(1.0, (window_end_utc - window_start_utc).total_seconds())
    covered_ratio = min(1.0, max(0.0, covered_seconds / total_window_seconds))
    return {
        "schedule_id": schedule.id,
        "window_start": window_start_utc.isoformat(),
        "window_end": window_end_utc.isoformat(),
        "days": days,
        "has_gaps": bool(gap_intervals),
        "fully_uncovered": covered_seconds <= 0.0,
        "covered_ratio": round(covered_ratio, 4),
        "total_gap_hours": round(total_gap_seconds / 3600.0, 1),
        "gap_reasons": sorted(gap_reasons),
        "gap_intervals": gap_intervals,
        "gap_dates": sorted(gap_date_set),
        "inactive_user_ids": inactive_uids,
        "missing_user_ids": missing_uids,
    }


def resolve_step_recipients(step: EscalationStep, at_time: datetime | None = None) -> list:
    """Resolve concrete Django User instances for an EscalationStep (schedule / team / dept / role / users)."""
    if step.target_type == EscalationTargetType.SCHEDULE and step.schedule_id:
        resolved = resolve_oncall_user(step.schedule_id, at_time=at_time)
        if resolved and resolved.get("user_id"):
            user = User.objects.filter(pk=resolved["user_id"], is_active=True).first()
            return [user] if user else []
        return []

    if step.target_type == EscalationTargetType.TEAM and step.target_team_id:
        return resolve_team_effective_users(step.target_team)

    if step.target_type == EscalationTargetType.DEPT:
        return resolve_users_by_dept_ids(step.target_dept_ids or [])

    if step.target_type == EscalationTargetType.ROLE:
        return resolve_users_by_role_ids(step.target_role_ids or [])

    if step.target_type == EscalationTargetType.USERS:
        uids = [int(u) for u in (step.target_user_ids or []) if str(u).isdigit()]
        if not uids:
            return []
        return list(User.objects.filter(id__in=uids, is_active=True))

    return []


def simulate_escalation_policy_at_time(
    policy,
    *,
    at_time: datetime | None = None,
    severity: str = "P1",
    calendar=None,
    calendar_match_mode: str = "always",
    extra_channel_ids: list[int] | None = None,
) -> dict[str, Any]:
    """
    Pure read-only fixed-time reachability simulator (S17-01):
    Evaluates ServiceCalendar + OnCallSchedule layers/overrides + per-user quiet-hours/preferences
    + EscalationSteps at exact timestamps (`t0 + cumulative_wait`), explaining every recipient,
    skip reason, and effective delivery channel with ZERO side effects.
    """
    from apps.notifications.models import NotificationChannel
    from apps.notifications.preferences import filter_recipients_by_preferences
    from apps.oncall.calendar_engine import is_within_service_calendar

    eff_at = at_time or timezone.now()
    if timezone.is_naive(eff_at):
        eff_at = timezone.make_aware(eff_at, timezone.get_current_timezone())

    sev = (severity or "P1").upper()
    warnings: list[str] = []
    if not policy.is_active:
        warnings.append(f"升级策略「{policy.name}」当前处于停用状态，真实派单将被跳过。")

    calendar_check: dict[str, Any] | None = None
    if calendar is not None:
        cal_res = is_within_service_calendar(calendar, at_time=eff_at)
        in_hours = bool(cal_res.get("matched"))
        mode = str(calendar_match_mode or "always")
        if mode == "in_hours":
            matched = in_hours
        elif mode == "off_hours":
            matched = not in_hours
        else:
            matched = True
        calendar_check = {
            "calendar_id": calendar.id,
            "calendar_name": calendar.name,
            "match_mode": mode,
            "in_hours": in_hours,
            "matched": matched,
            "reason": cal_res.get("reason", ""),
            "local_time": cal_res.get("local_time", ""),
        }
        if not matched:
            warnings.append(
                f"在指定时间点未命中服务日历「{calendar.name}」的生效条件（{mode}）：{cal_res.get('reason', '')}"
            )

    steps = list(policy.steps.select_related("schedule", "target_team").order_by("step_order", "id"))
    if not steps:
        warnings.append("该升级策略尚未配置任何升级阶梯。")

    # Preload active workspace notification channels once
    all_ws_channels = {
        c.id: c
        for c in NotificationChannel.objects.filter(workspace_id=policy.workspace_id, is_active=True)
    }
    base_extra_cids = [int(c) for c in (extra_channel_ids or []) if str(c).isdigit()]

    simulated_steps: list[dict[str, Any]] = []
    unique_delivered_uids: set[int] = set()
    reachable_steps = 0
    cumulative_wait = 0

    for idx, step in enumerate(steps):
        step_delay = max(0, int(step.delay_minutes or 0))
        cumulative_wait += step_delay
        step_at = eff_at + timedelta(minutes=cumulative_wait)
        resolution_source = step.target_type
        target_label = step.get_target_type_display()
        source_detail = ""

        if step.target_type == EscalationTargetType.SCHEDULE and step.schedule_id:
            target_label = step.schedule.name if step.schedule else f"排班表 #{step.schedule_id}"
            resolved = resolve_oncall_user(step.schedule_id, at_time=step_at)
            if resolved and resolved.get("user_id"):
                u = User.objects.filter(pk=resolved["user_id"], is_active=True).first()
                recipients = [u] if u else []
                resolution_source = resolved.get("source", "layer")
                if resolution_source == "override":
                    source_detail = f"临时换班（{resolved.get('override_reason') or '无备注'}）"
                else:
                    source_detail = f"排班层「{resolved.get('layer_name') or ''}」"
            else:
                recipients = []
                resolution_source = "unassigned"
                source_detail = "该时间点排班表无当班人员"
        else:
            recipients = resolve_step_recipients(step, at_time=step_at)
            if step.target_type == EscalationTargetType.TEAM and step.target_team:
                target_label = step.target_team.name
                source_detail = f"值班团队（有效成员 {len(recipients)} 人）"
            elif step.target_type == EscalationTargetType.DEPT:
                source_detail = f"RBAC 部门展开（{len(recipients)} 人）"
            elif step.target_type == EscalationTargetType.ROLE:
                source_detail = f"RBAC 角色展开（{len(recipients)} 人）"
            elif step.target_type == EscalationTargetType.USERS:
                source_detail = f"指定人员（{len(recipients)} 人）"

        # Resolve effective channels for this step (reusing authoritative live-dispatch resolver)
        from apps.incidents.routing_decision import resolve_escalation_step_channel_ids

        step_cids = resolve_escalation_step_channel_ids(step)
        for cid in base_extra_cids:
            step_cids.append(cid)
        dedup_cids = list(dict.fromkeys(step_cids))

        active_channels = [all_ws_channels[cid] for cid in dedup_cids if cid in all_ws_channels]
        channel_deliveries: list[dict[str, Any]] = []
        step_will_notify = False

        for ch in active_channels:
            if recipients:
                allowed, skipped = filter_recipients_by_preferences(
                    recipients,
                    channel_type=ch.channel_type,
                    severity=sev,
                    workspace_id=policy.workspace_id,
                    now=step_at,
                )
                will_deliver = bool(allowed) and bool(policy.is_active)
                skip_reason = ""
                if not policy.is_active:
                    skip_reason = "升级策略已停用"
                elif not allowed and skipped:
                    skip_reason = "；".join(f"{s['user']}({s['reason']})" for s in skipped)
                for u in allowed:
                    if policy.is_active:
                        unique_delivered_uids.add(u.id)
                delivered_briefs = [_user_brief(u) for u in allowed]
            else:
                # Group webhook / channel with no explicit recipient list still notifies the group
                will_deliver = bool(policy.is_active)
                delivered_briefs = []
                skipped = []
                skip_reason = "升级策略已停用" if not policy.is_active else ""

            if will_deliver:
                step_will_notify = True
            channel_deliveries.append(
                {
                    "channel_id": ch.id,
                    "channel_name": ch.name,
                    "channel_type": ch.channel_type,
                    "will_deliver": will_deliver,
                    "delivered_users": delivered_briefs,
                    "skipped_users": skipped,
                    "skip_reason": skip_reason,
                }
            )

        if step_will_notify:
            reachable_steps += 1

        if not active_channels:
            step_summary = "未绑定任何启用的通知渠道，本级阶梯不会发出外部通知。"
        elif not policy.is_active:
            step_summary = "升级策略已停用，本级阶梯跳过发送。"
        elif step_will_notify:
            ch_names = "、".join(c["channel_name"] for c in channel_deliveries if c["will_deliver"])
            step_summary = f"预计通过 {ch_names} 触达（{source_detail}）。"
        else:
            step_summary = "所有候选收件人均被个人偏好或免打扰时段拦截，本级阶梯将跳过发送。"

        simulated_steps.append(
            {
                "step_order": step.step_order,
                "wait_minutes": step_delay,
                "offset_minutes": cumulative_wait,
                "simulated_at": step_at.isoformat(),
                "target_type": step.target_type,
                "target_label": target_label,
                "resolution_source": resolution_source,
                "source_detail": source_detail,
                "resolved_users": [_user_brief(u) for u in recipients],
                "channel_deliveries": channel_deliveries,
                "will_notify_any": step_will_notify,
                "step_summary": step_summary,
            }
        )

    repeat_times = int(policy.repeat_times or 0)
    return {
        "dry_run": True,
        "policy_id": policy.id,
        "policy_name": policy.name,
        "policy_active": bool(policy.is_active),
        "repeat_enabled": repeat_times > 0,
        "repeat_limit": repeat_times,
        "at_time": eff_at.isoformat(),
        "severity": sev,
        "calendar_check": calendar_check,
        "total_steps": len(simulated_steps),
        "reachable_steps": reachable_steps,
        "total_unique_recipients": len(unique_delivered_uids),
        "warnings": warnings,
        "steps": simulated_steps,
    }
