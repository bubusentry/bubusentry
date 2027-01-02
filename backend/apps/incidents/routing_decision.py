"""Read-only routing rule matching, target resolution, grouping/topology correlation, and Dry-Run preview."""
from __future__ import annotations

from datetime import timedelta
import hashlib
from typing import Any

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.enrichments.matchers import evaluate_matchers
from apps.notifications.models import NotificationChannel
from apps.oncall.calendar_engine import is_within_service_calendar
from apps.oncall.engine import resolve_oncall_user, resolve_step_recipients
from apps.workspace.models import Team
from apps.workspace.org_resolver import (
    resolve_team_effective_users,
    resolve_users_by_dept_ids,
    resolve_users_by_role_ids,
)

from .models import (
    CalendarMatchMode,
    Incident,
    IncidentStatus,
    RoutingRule,
    RoutingTargetType,
    TopologyCrossTeamPolicy,
)

User = get_user_model()


def _actor_name(actor) -> str:
    if not actor:
        return "system"
    return getattr(actor, "name", "") or actor.username


def _rule_matches_calendar(rule: RoutingRule, at_time=None) -> bool:
    if not rule.service_calendar_id or rule.calendar_match_mode == CalendarMatchMode.ALWAYS:
        return True
    cal = rule.service_calendar
    if not cal or not cal.is_active:
        return True
    in_hours = is_within_service_calendar(cal, at_time=at_time)["matched"]
    if rule.calendar_match_mode == CalendarMatchMode.IN_HOURS:
        return in_hours
    if rule.calendar_match_mode == CalendarMatchMode.OFF_HOURS:
        return not in_hours
    return True


def match_routing_rule(
    workspace_id: int,
    event_dict: dict[str, Any],
    at_time=None,
) -> RoutingRule | None:
    """Match first non-default active RoutingRule by priority & optional ServiceCalendar, falling back to default rule."""
    rules = list(
        RoutingRule.objects.select_related(
            "escalation_policy", "target_schedule", "target_team", "service_calendar"
        )
        .filter(workspace_id=workspace_id, is_active=True)
        .order_by("is_default", "priority", "id")
    )
    default_rule = None
    for rule in rules:
        if not _rule_matches_calendar(rule, at_time=at_time):
            continue
        if rule.is_default:
            default_rule = default_rule or rule
            continue
        if evaluate_matchers(rule.matchers, event_dict):
            return rule
    return default_rule


def compute_group_key(workspace_id: int, rule: RoutingRule, event_dict: dict[str, Any]) -> str:
    group_keys = [str(k).strip() for k in (rule.group_by_keys or []) if str(k).strip()]
    labels = event_dict.get("labels") or {}
    if group_keys:
        parts = []
        for k in sorted(group_keys):
            v = labels.get(k) if isinstance(labels, dict) else None
            if v is None:
                v = event_dict.get(k, "")
            parts.append(f"{k}={v}")
        raw = f"{workspace_id}:{rule.id}:{'|'.join(parts)}"
    else:
        fp = event_dict.get("fingerprint") or event_dict.get("title", "")
        raw = f"{workspace_id}:{rule.id}:fp:{fp}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_UNSET = object()


def _clean_channel_ids(raw_ids) -> list[int]:
    return [int(c) for c in (raw_ids or []) if str(c).isdigit()]


def resolve_direct_routing_channel_ids(rule: RoutingRule, *, schedule=_UNSET) -> list[int]:
    """
    Single authoritative channel-ID resolver for direct (non-escalation-policy) RoutingRule dispatch.
    Shared by `resolve_routing_rule_targets`, `dispatch_service`, and `config_health` (S20-H01):
      - Always includes `rule.notify_channel_ids`
      - Inherits `target_schedule.notify_channel_ids` ONLY when bound to an ACTIVE schedule
      - Passing `schedule=None` or a preloaded object avoids lazy FK queries (O(1) batch safety)
    """
    channel_ids = _clean_channel_ids(rule.notify_channel_ids)
    if rule.target_type == RoutingTargetType.SCHEDULE:
        sched = getattr(rule, "target_schedule", None) if schedule is _UNSET else schedule
        if sched is not None and bool(getattr(sched, "is_active", False)) and sched.notify_channel_ids:
            channel_ids.extend(_clean_channel_ids(sched.notify_channel_ids))
    return list(dict.fromkeys(channel_ids))


def resolve_escalation_step_channel_ids(step, *, routing_rule: RoutingRule | None = None, schedule=_UNSET) -> list[int]:
    """
    Single authoritative channel-ID resolver for an EscalationStep (L1..Ln).
    Shared by `escalation_service`, `resolve_routing_rule_targets`, and `config_health` (S20-H01):
      - Always includes `step.notify_channel_ids`
      - Inherits `step.schedule.notify_channel_ids` ONLY when bound to an ACTIVE schedule
      - Inherits active `routing_rule.notify_channel_ids` ONLY on `step_order == 1` (never L2+)
      - Passing `schedule=None` or a preloaded object avoids lazy FK queries (O(1) batch safety)
    """
    channel_ids = _clean_channel_ids(step.notify_channel_ids)
    sched = getattr(step, "schedule", None) if schedule is _UNSET else schedule
    if sched is not None and bool(getattr(sched, "is_active", False)) and sched.notify_channel_ids:
        channel_ids.extend(_clean_channel_ids(sched.notify_channel_ids))
    if (
        int(getattr(step, "step_order", 0) or 0) == 1
        and routing_rule is not None
        and routing_rule.is_active
        and routing_rule.notify_channel_ids
    ):
        channel_ids.extend(_clean_channel_ids(routing_rule.notify_channel_ids))
    return list(dict.fromkeys(channel_ids))


def resolve_routing_rule_targets(rule: RoutingRule) -> tuple[Any, Team | None, list, list[int]]:
    """
    Resolve (primary_assignee, team, all_recipients, effective_channel_ids) for a RoutingRule.
    Supports: escalation_policy / schedule / team / dept / role / users,
    and automatically inherits default IM channels from linked OnCallSchedule.
    """
    team = rule.target_team
    recipients: list = []
    channel_ids: list[int] = resolve_direct_routing_channel_ids(rule)

    if rule.target_type == RoutingTargetType.ESCALATION_POLICY and rule.escalation_policy:
        policy = rule.escalation_policy
        if not policy.is_active:
            return None, policy.team or team, [], []
        team = team or policy.team
        first_step = policy.steps.select_related("schedule", "target_team").order_by("step_order").first()
        if first_step:
            recipients = resolve_step_recipients(first_step)
            channel_ids = resolve_escalation_step_channel_ids(first_step, routing_rule=rule)
    elif rule.target_type == RoutingTargetType.SCHEDULE and rule.target_schedule:
        sched = rule.target_schedule
        team = team or sched.team
        resolved = resolve_oncall_user(sched.id)
        if resolved and resolved.get("user_id"):
            u = User.objects.filter(pk=resolved["user_id"], is_active=True).first()
            if u:
                recipients = [u]
    elif rule.target_type == RoutingTargetType.TEAM and rule.target_team:
        recipients = resolve_team_effective_users(rule.target_team)
    elif rule.target_type == RoutingTargetType.DEPT:
        recipients = resolve_users_by_dept_ids(rule.target_dept_ids or [])
    elif rule.target_type == RoutingTargetType.ROLE:
        recipients = resolve_users_by_role_ids(rule.target_role_ids or [])
    elif rule.target_type == RoutingTargetType.USERS:
        uids = [int(u) for u in (rule.target_user_ids or []) if str(u).isdigit()]
        if uids:
            recipients = list(User.objects.filter(id__in=uids, is_active=True))

    primary = recipients[0] if recipients else None
    dedup_channels = list(dict.fromkeys(channel_ids))
    return primary, team, recipients, dedup_channels


def _resolve_initial_target(rule: RoutingRule) -> tuple[Any, Team | None, list]:
    """Return (primary_assignee, team, all_initial_recipients) for a RoutingRule."""
    primary, team, recipients, _ = resolve_routing_rule_targets(rule)
    return primary, team, recipients


def _is_cross_route_or_cross_team(
    rule: RoutingRule,
    target_inc: Incident,
    rule_primary=None,
    rule_team: Team | None = None,
) -> tuple[bool, str]:
    """Detect whether a topology-matched open incident belongs to a different route, team, or owner."""
    reasons: list[str] = []
    if target_inc.routing_rule_id and target_inc.routing_rule_id != rule.id:
        old_rule_name = target_inc.routing_rule.name if target_inc.routing_rule else f"#{target_inc.routing_rule_id}"
        reasons.append(f"跨路由规则（原故障命中「{old_rule_name}」，当前命中「{rule.name}」）")
    if rule_team and target_inc.team_id and target_inc.team_id != rule_team.id:
        old_team = target_inc.team.name if target_inc.team else f"#{target_inc.team_id}"
        reasons.append(f"跨团队（原故障属「{old_team}」，当前属「{rule_team.name}」）")
    if rule_primary and target_inc.assignee_id and target_inc.assignee_id != rule_primary.id:
        old_owner = _actor_name(target_inc.assignee)
        new_owner = _actor_name(rule_primary)
        reasons.append(f"负责人不同（原故障为「{old_owner}」，当前初选为「{new_owner}」）")
    return bool(reasons), "；".join(reasons)


def resolve_incident_grouping_target(
    workspace_id: int,
    rule: RoutingRule,
    event_dict: dict[str, Any],
    *,
    group_key: str,
    exclude_alert_id: int | None = None,
    rule_primary=None,
    rule_team: Team | None = None,
    now=None,
) -> dict[str, Any]:
    """
    Shared read-only grouping & topology correlation decision logic used by BOTH
    `preview_routing_decision` and live `route_and_group_alert` (S14-04 / S15-02).
    """
    now = now or timezone.now()
    policy = (
        getattr(rule, "topology_cross_team_policy", TopologyCrossTeamPolicy.MERGE_KEEP_OWNER)
        or TopologyCrossTeamPolicy.MERGE_KEEP_OWNER
    )
    open_inc = (
        Incident.objects.select_related("routing_rule", "escalation_policy", "team", "assignee")
        .filter(workspace_id=workspace_id, group_key=group_key)
        .exclude(status=IncidentStatus.RESOLVED)
        .order_by("-triggered_at")
        .first()
    )
    topo_diag: dict[str, Any] = {
        "enabled": bool(rule.topology_correlate_enabled),
        "checked": False,
        "matched": False,
        "max_hops": int(rule.topology_max_hops or 2),
        "window_minutes": int(rule.topology_window_minutes or 15),
        "graph_id": rule.topology_graph_id,
        "graph_name": "",
        "cross_team_policy": policy,
        "cross_team_detected": False,
        "cross_team_reason": "",
        "edge_count": 0,
        "matched_event_nodes": [],
        "path": "",
        "hops": None,
        "source_node": "",
        "matched_node": "",
        "candidates": [],
        "reason": "该路由规则未开启拓扑关联聚合" if not rule.topology_correlate_enabled else "",
    }
    if open_inc is not None:
        if rule.topology_correlate_enabled:
            topo_diag["reason"] = f"已直接命中同分组键活跃故障 {open_inc.incident_no}，无需再做拓扑关联"
        return {
            "decision": "merge_by_group_key",
            "target_incident": open_inc,
            "linked_incident": None,
            "topo_match": None,
            "topo_diag": topo_diag,
            "cross_team_detected": False,
            "cross_team_reason": "",
            "topology_cross_team_policy": policy,
            "notify_both_teams": False,
            "merge_reason": f"同分组键（{', '.join(rule.group_by_keys or ['fingerprint'])}）已存在活跃故障 {open_inc.incident_no}，将归并至该故障单。",
        }

    if rule.topology_correlate_enabled:
        from .topology import find_topology_correlated_incident_for_event

        topo_match, diag = find_topology_correlated_incident_for_event(
            workspace_id,
            event_dict,
            exclude_alert_id=exclude_alert_id,
            max_hops=rule.topology_max_hops,
            window_minutes=rule.topology_window_minutes,
            graph_id=rule.topology_graph_id,
            now=now,
        )
        topo_diag.update(diag)
        if topo_match is not None:
            inc = topo_match["incident"]
            if rule_primary is None and rule_team is None:
                rule_primary, rule_team, _ = _resolve_initial_target(rule)
            cross_detected, cross_reason = _is_cross_route_or_cross_team(
                rule, inc, rule_primary=rule_primary, rule_team=rule_team
            )
            topo_diag["cross_team_detected"] = cross_detected
            topo_diag["cross_team_reason"] = cross_reason

            if cross_detected and policy == TopologyCrossTeamPolicy.LINK_ONLY:
                return {
                    "decision": "create_new_linked",
                    "target_incident": None,
                    "linked_incident": inc,
                    "topo_match": topo_match,
                    "topo_diag": topo_diag,
                    "cross_team_detected": True,
                    "cross_team_reason": cross_reason,
                    "topology_cross_team_policy": policy,
                    "notify_both_teams": False,
                    "merge_reason": (
                        f"命中依赖拓扑关联（{topo_match['hops']} 跳：{topo_match['path']}），"
                        f"但检测到{cross_reason}；按策略「仅关联不合并」将独立建单并与 {inc.incident_no} 双向互链。"
                    ),
                }

            notify_both = bool(cross_detected and policy == TopologyCrossTeamPolicy.MERGE_NOTIFY_BOTH)
            if notify_both:
                merge_reason = (
                    f"命中依赖拓扑关联（{topo_match['hops']} 跳：{topo_match['path']}），"
                    f"检测到{cross_reason}；按策略「并入原故障并同时通知本规则对象」，"
                    f"将并入 {inc.incident_no} 并向当前规则目标发送协同通知。"
                )
            else:
                merge_reason = (
                    f"命中依赖拓扑关联（{topo_match['hops']} 跳：{topo_match['path']}），"
                    f"将并入已有故障 {inc.incident_no}"
                    + ("（保留原负责人，不重复触发当前规则派单）。" if cross_detected else "。")
                )
            return {
                "decision": "merge_by_topology",
                "target_incident": inc,
                "linked_incident": inc,
                "topo_match": topo_match,
                "topo_diag": topo_diag,
                "cross_team_detected": cross_detected,
                "cross_team_reason": cross_reason,
                "topology_cross_team_policy": policy,
                "notify_both_teams": notify_both,
                "merge_reason": merge_reason,
            }

    reopen_mins = int(rule.reopen_window_minutes or 0)
    if reopen_mins > 0:
        cutoff = now - timedelta(minutes=reopen_mins)
        recent_resolved = (
            Incident.objects.select_related("routing_rule", "escalation_policy", "team", "assignee")
            .filter(
                workspace_id=workspace_id,
                group_key=group_key,
                status=IncidentStatus.RESOLVED,
                resolved_at__gte=cutoff,
            )
            .order_by("-resolved_at")
            .first()
        )
        if recent_resolved is not None:
            return {
                "decision": "reopen_recent",
                "target_incident": recent_resolved,
                "linked_incident": None,
                "topo_match": None,
                "topo_diag": topo_diag,
                "cross_team_detected": False,
                "cross_team_reason": "",
                "topology_cross_team_policy": policy,
                "notify_both_teams": False,
                "merge_reason": f"同分组键故障 {recent_resolved.incident_no} 在 {reopen_mins} 分钟重开窗口内，将自动重开该故障单。",
            }

    return {
        "decision": "create_new",
        "target_incident": None,
        "linked_incident": None,
        "topo_match": None,
        "topo_diag": topo_diag,
        "cross_team_detected": False,
        "cross_team_reason": "",
        "topology_cross_team_policy": policy,
        "notify_both_teams": False,
        "merge_reason": "未命中同组或拓扑可达活跃故障单，将按规则初选目标新建故障单。",
    }


def _serialize_incident_ref(inc: Incident | None) -> dict[str, Any] | None:
    if inc is None:
        return None
    return {
        "id": inc.id,
        "incident_no": inc.incident_no,
        "title": inc.title,
        "status": inc.status,
        "severity": inc.severity,
        "team": inc.team.name if inc.team else "",
        "assignee": (
            (getattr(inc.assignee, "name", "") or inc.assignee.username)
            if inc.assignee
            else ""
        ),
        "routing_rule_id": inc.routing_rule_id,
        "routing_rule_name": inc.routing_rule.name if inc.routing_rule else "",
    }


def preview_routing_decision(
    workspace_id: int,
    normalized_event: dict[str, Any],
    *,
    exclude_alert_id: int | None = None,
    at_time=None,
) -> dict[str, Any] | None:
    """Pure read-only routing/grouping/topology/oncall prediction sharing exact live decision logic (S14-04 / S15-02)."""
    rule = match_routing_rule(workspace_id, normalized_event, at_time=at_time)
    if not rule:
        return None

    group_key = compute_group_key(workspace_id, rule, normalized_event)
    primary, team, recipients, channel_ids = resolve_routing_rule_targets(rule)

    channel_names = list(
        NotificationChannel.objects.filter(
            workspace_id=workspace_id, id__in=set(channel_ids), is_active=True
        ).values_list("name", flat=True)
    )

    policy_inactive = bool(
        rule.target_type == RoutingTargetType.ESCALATION_POLICY
        and rule.escalation_policy
        and not rule.escalation_policy.is_active
    )

    rule_team_name = team.name if team else ""
    rule_assignee_name = (getattr(primary, "name", "") or primary.username) if primary else ""
    rule_recipients = [getattr(u, "name", "") or u.username for u in recipients]

    grouping = resolve_incident_grouping_target(
        workspace_id,
        rule,
        normalized_event,
        group_key=group_key,
        exclude_alert_id=exclude_alert_id,
        rule_primary=primary,
        rule_team=team,
        now=at_time,
    )
    decision = grouping["decision"]
    target_inc: Incident | None = grouping["target_incident"]
    linked_inc: Incident | None = grouping.get("linked_incident")
    topo_diag = grouping["topo_diag"]
    cross_team_detected = bool(grouping.get("cross_team_detected"))
    cross_team_reason = grouping.get("cross_team_reason") or ""
    notify_both_teams = bool(grouping.get("notify_both_teams"))
    cross_policy = grouping.get("topology_cross_team_policy") or TopologyCrossTeamPolicy.MERGE_KEEP_OWNER
    cross_policy_label = TopologyCrossTeamPolicy(cross_policy).label

    target_incident_payload = _serialize_incident_ref(target_inc)
    linked_incident_payload = _serialize_incident_ref(linked_inc)
    if target_inc is not None:
        effective_team = target_incident_payload["team"]
        effective_assignee = target_incident_payload["assignee"]
    else:
        effective_team = rule_team_name
        effective_assignee = rule_assignee_name

    owner_changed_by_merge = bool(
        target_inc is not None
        and (effective_assignee != rule_assignee_name or effective_team != rule_team_name)
    )
    merge_warning = ""
    if owner_changed_by_merge and target_inc is not None:
        if notify_both_teams:
            merge_warning = (
                f"规则「{rule.name}」初选归属为「{rule_assignee_name or rule_team_name or '待认领'}」，"
                f"将并入已有故障 {target_inc.incident_no}（主负责人「{effective_assignee or effective_team or '待认领'}」），"
                f"并按策略同时向本规则目标发送跨团队协同通知。"
            )
        else:
            merge_warning = (
                f"规则「{rule.name}」初选归属为「{rule_assignee_name or rule_team_name or '待认领'}」，"
                f"但实际将并入已有故障 {target_inc.incident_no}，最终归属负责人为「{effective_assignee or effective_team or '待认领'}」。"
            )

    # S15-02: Structured notification impact prediction
    notify_targets: list[str] = []
    notify_channels_eff: list[str] = []
    cross_extra_targets: list[str] = []
    cross_extra_channels: list[str] = []
    skipped_reason = ""
    will_notify = False

    if decision in ("create_new", "create_new_linked"):
        if policy_inactive:
            skipped_reason = f"升级策略「{rule.escalation_policy.name}」已停用，派单通知将被跳过"
        elif not channel_names:
            skipped_reason = "当前规则及其绑定的值班/升级策略未配置启用的通知渠道"
        else:
            will_notify = True
            notify_targets = list(rule_recipients)
            notify_channels_eff = list(channel_names)
        notif_summary = (
            (
                f"将新建独立故障单并通知 {', '.join(notify_targets) or '频道全员'}（渠道：{'、'.join(notify_channels_eff)}）"
                + (f"，同时与 {linked_inc.incident_no} 双向互链" if linked_inc else "")
            )
            if will_notify
            else f"将新建故障单但不会发出通知（{skipped_reason}）"
        )
    elif decision == "reopen_recent":
        if policy_inactive:
            skipped_reason = f"升级策略「{rule.escalation_policy.name}」已停用，重开后通知将被跳过"
        elif not channel_names:
            skipped_reason = "未配置启用的通知渠道"
        else:
            will_notify = True
            notify_targets = [effective_assignee] if effective_assignee else list(rule_recipients)
            notify_channels_eff = list(channel_names)
        notif_summary = (
            f"将重开故障单 {target_inc.incident_no} 并重新触发首轮派单通知"
            if will_notify and target_inc
            else f"将重开故障单但不会发出通知（{skipped_reason}）"
        )
    else:
        interval_sec = int(rule.group_interval_seconds or 0)
        will_summary_notify = interval_sec > 0
        if notify_both_teams:
            if policy_inactive:
                skipped_reason = f"升级策略「{rule.escalation_policy.name}」已停用，跨团队协同通知将被跳过"
            elif not channel_names:
                skipped_reason = "当前规则未配置启用的通知渠道，无法发送跨团队协同通知"
            else:
                will_notify = True
                cross_extra_targets = list(rule_recipients)
                cross_extra_channels = list(channel_names)
                notify_targets = list(rule_recipients)
                notify_channels_eff = list(channel_names)
            notif_summary = (
                f"并入 {target_inc.incident_no}，且将额外向本规则对象 {', '.join(cross_extra_targets) or '频道全员'}"
                f"（{'、'.join(cross_extra_channels)}）发送跨团队拓扑协同通知"
                if will_notify and target_inc
                else f"并入 {target_inc.incident_no if target_inc else ''}，跨团队协同通知跳过（{skipped_reason}）"
            )
        else:
            if cross_team_detected:
                skipped_reason = (
                    f"按策略「{cross_policy_label}」并入已有故障，当前规则初选对象"
                    f"（{', '.join(rule_recipients) or rule_assignee_name or rule_team_name or '未指定'}）不会收到独立派单通知"
                )
            elif not will_summary_notify:
                skipped_reason = "并入已有故障且规则未开启增量汇总通知（group_interval_seconds=0）"
            else:
                will_notify = True
                notify_targets = [effective_assignee] if effective_assignee else []
                skipped_reason = "仅按增量节流周期向原故障渠道发送聚合增量摘要，不重复触发首轮派单"
            notif_summary = (
                f"并入 {target_inc.incident_no}（负责人：{effective_assignee or '待认领'}）；{skipped_reason}"
                if target_inc
                else skipped_reason
            )

    notification_impact = {
        "will_notify": will_notify,
        "notify_targets": notify_targets,
        "notify_channels": notify_channels_eff,
        "cross_team_extra_targets": cross_extra_targets,
        "cross_team_extra_channels": cross_extra_channels,
        "skipped_reason": skipped_reason,
        "summary": notif_summary,
    }

    warnings = [
        w
        for w in (
            (
                f"绑定的升级策略「{rule.escalation_policy.name}」已停用，派单通知将被跳过。"
                if policy_inactive
                else ""
            ),
            merge_warning,
        )
        if w
    ]

    return {
        "rule_id": rule.id,
        "rule_name": rule.name,
        "is_default": rule.is_default,
        "service_calendar": rule.service_calendar.name if rule.service_calendar else "",
        "calendar_match_mode": rule.calendar_match_mode,
        "group_by_keys": rule.group_by_keys or [],
        "group_key": group_key,
        "group_wait_seconds": rule.group_wait_seconds,
        "target_type": rule.target_type,
        "escalation_policy": rule.escalation_policy.name if rule.escalation_policy else "",
        "escalation_policy_active": (
            bool(rule.escalation_policy.is_active) if rule.escalation_policy else None
        ),
        "warning": " ".join(warnings),
        "target_schedule": rule.target_schedule.name if rule.target_schedule else "",
        "team": rule_team_name,
        "primary_assignee": rule_assignee_name,
        "recipients": rule_recipients,
        "notify_channels": channel_names,
        # S14-04: Explicit separation between rule-initial selection and predicted effective ownership
        "rule_selected": {
            "target_type": rule.target_type,
            "escalation_policy": rule.escalation_policy.name if rule.escalation_policy else "",
            "team": rule_team_name,
            "primary_assignee": rule_assignee_name,
            "recipients": rule_recipients,
            "notify_channels": channel_names,
        },
        "predicted_action": decision,
        "merge_reason": grouping["merge_reason"],
        "target_incident": target_incident_payload,
        "linked_incident": linked_incident_payload,
        "topology_correlation": topo_diag,
        "topology_candidates": topo_diag.get("candidates", []),
        "topology_cross_team_policy": cross_policy,
        "topology_cross_team_policy_label": cross_policy_label,
        "cross_team_detected": cross_team_detected,
        "cross_team_reason": cross_team_reason,
        "notification_impact": notification_impact,
        "effective_team": effective_team,
        "effective_assignee": effective_assignee,
        "owner_changed_by_merge": owner_changed_by_merge,
        "merge_warning": merge_warning,
    }
