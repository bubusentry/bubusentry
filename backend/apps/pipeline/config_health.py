"""
Read-only Workspace Configuration Health Check Engine (S20-02).

Performs 6 deterministic, zero-side-effect static & runtime-state checks in O(1) batched SQL queries:
  1. Routing rules referencing disabled/deleted channels, escalation policies, schedules, or empty targets
  2. Escalation policies with empty steps, disabled schedules, empty targets, or disabled channels
  3. On-call schedules with 7-day coverage gaps, inactive members, or disabled default channels
  4. Active target responders missing required external IM identity bindings (plugin-driven via `identity_provider()`)
  5. Enabled long-connection IM channels whose gateway is offline/stale (plugin-driven via `expects_gateway_connection()`)
  6. Enabled alert integrations with real `RawEventStatus.FAILED` failures in the last 24h (never flags quiet 0-event sources)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import time
from typing import Any

from django.utils import timezone

from apps.incidents.models import RoutingRule, RoutingTargetType
from apps.incidents.routing_decision import (
    resolve_direct_routing_channel_ids,
    resolve_escalation_step_channel_ids,
)
from apps.notifications.models import ChannelGatewayState, GatewayConnectionStatus, NotificationChannel
from apps.notifications.plugins.registry import channel_plugin_registry
from apps.oncall.engine import find_schedule_coverage_gaps
from apps.oncall.models import (
    EscalationPolicy,
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
)
from apps.workspace.models import Workspace

from .config_health_loader import (
    BatchOrgResolver,
    batch_load_bound_identities,
    check_integrations_health,
    clean_int_ids,
    inspect_invalid_channels,
    make_health_issue,
    user_display_name,
)

HEALTH_DOMAINS: tuple[str, ...] = ("routing", "oncall", "notifications", "integrations")
_DOMAIN_ORDER = {d: idx for idx, d in enumerate(HEALTH_DOMAINS)}
_SEVERITY_ORDER = {"critical": 0, "warning": 1}

ONCALL_GAP_WINDOW_DAYS = 7
MAX_PREVIEW_ITEMS = 5


def _check_routing_rules(
    active_rules: list[RoutingRule],
    *,
    org: BatchOrgResolver,
    all_policies_by_id: dict[int, EscalationPolicy],
    all_schedules_by_id: dict[int, OnCallSchedule],
    all_channels_by_id: dict[int, NotificationChannel],
    active_channel_ids: set[int],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for rule in active_rules:
        if rule.target_type == RoutingTargetType.ESCALATION_POLICY:
            pol = all_policies_by_id.get(rule.escalation_policy_id) if rule.escalation_policy_id else None
            if pol is None or not pol.is_active:
                found.append(
                    make_health_issue(
                        check="routing",
                        domain="routing",
                        severity="critical",
                        code="routing_dead_escalation_policy",
                        resource_type="routing_rule",
                        resource_id=rule.id,
                        resource_name=rule.name,
                        route_path="/bubusentry/routing",
                        details={"policy_name": pol.name if pol is not None else ""},
                        message=f"路由规则「{rule.name}」绑定的升级策略已停用或不存在。",
                    )
                )
        elif rule.target_type == RoutingTargetType.SCHEDULE:
            sched = all_schedules_by_id.get(rule.target_schedule_id) if rule.target_schedule_id else None
            if sched is None or not sched.is_active:
                found.append(
                    make_health_issue(
                        check="routing",
                        domain="routing",
                        severity="critical",
                        code="routing_dead_schedule",
                        resource_type="routing_rule",
                        resource_id=rule.id,
                        resource_name=rule.name,
                        route_path="/bubusentry/routing",
                        details={"schedule_name": sched.name if sched is not None else ""},
                        message=f"路由规则「{rule.name}」绑定的值班排班表已停用或不存在。",
                    )
                )
        else:
            if rule.target_type == RoutingTargetType.TEAM:
                uids = org.resolve_team_active_uids(rule.target_team_id)
            elif rule.target_type == RoutingTargetType.DEPT:
                uids = org.resolve_dept_active_uids(rule.target_dept_ids)
            elif rule.target_type == RoutingTargetType.ROLE:
                uids = org.resolve_role_active_uids(rule.target_role_ids)
            else:
                uids = org.resolve_direct_active_uids(rule.target_user_ids)
            if not uids:
                found.append(
                    make_health_issue(
                        check="routing",
                        domain="routing",
                        severity="critical",
                        code="routing_empty_target",
                        resource_type="routing_rule",
                        resource_id=rule.id,
                        resource_name=rule.name,
                        route_path="/bubusentry/routing",
                        details={"target_type": rule.target_type},
                        message=f"路由规则「{rule.name}」未解析到任何有效在职值班人员。",
                    )
                )

        inv_cnt, inv_names = inspect_invalid_channels(rule.notify_channel_ids, all_channels_by_id, active_channel_ids)
        if inv_cnt > 0:
            found.append(
                make_health_issue(
                    check="routing",
                    domain="routing",
                    severity="critical",
                    code="routing_dead_channel",
                    resource_type="routing_rule",
                    resource_id=rule.id,
                    resource_name=rule.name,
                    route_path="/bubusentry/routing",
                    details={"invalid_channel_count": inv_cnt, "invalid_channel_names": inv_names},
                    message=f"路由规则「{rule.name}」引用了 {inv_cnt} 个已停用或不存在的通知渠道。",
                )
            )
        elif rule.target_type != RoutingTargetType.ESCALATION_POLICY:
            sched_obj = all_schedules_by_id.get(rule.target_schedule_id) if rule.target_schedule_id else None
            eff_cids = resolve_direct_routing_channel_ids(rule, schedule=sched_obj)
            if not any(cid in active_channel_ids for cid in eff_cids):
                found.append(
                    make_health_issue(
                        check="routing",
                        domain="routing",
                        severity="warning",
                        code="routing_no_notify_channel",
                        resource_type="routing_rule",
                        resource_id=rule.id,
                        resource_name=rule.name,
                        route_path="/bubusentry/routing",
                        details={"target_type": rule.target_type},
                        message=f"路由规则「{rule.name}」未绑定任何启用的通知渠道，命中告警仅创建故障单、不发外部通知。",
                    )
                )

        if rule.auto_warroom_enabled:
            wr_ch = all_channels_by_id.get(rule.auto_warroom_channel_id) if rule.auto_warroom_channel_id else None
            if wr_ch is None or not wr_ch.is_active:
                found.append(
                    make_health_issue(
                        check="routing",
                        domain="routing",
                        severity="warning",
                        code="routing_dead_warroom_channel",
                        resource_type="routing_rule",
                        resource_id=rule.id,
                        resource_name=rule.name,
                        route_path="/bubusentry/routing",
                        details={"channel_name": wr_ch.name if wr_ch is not None else ""},
                        message=f"路由规则「{rule.name}」已开启自动作战室，但所选 IM 渠道已停用或缺失。",
                    )
                )
    return found


def _check_escalation_and_oncall(
    *,
    active_policies: list[EscalationPolicy],
    steps_by_policy: dict[int, list[EscalationStep]],
    active_rules: list[RoutingRule],
    active_schedules: list[OnCallSchedule],
    all_schedules_by_id: dict[int, OnCallSchedule],
    schedule_gaps_by_id: dict[int, dict[str, Any]],
    resolve_step_uids,
    org: BatchOrgResolver,
    all_channels_by_id: dict[int, NotificationChannel],
    active_channel_ids: set[int],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    rules_by_policy: dict[int, list[RoutingRule]] = defaultdict(list)
    for r in active_rules:
        if r.target_type == RoutingTargetType.ESCALATION_POLICY and r.escalation_policy_id:
            rules_by_policy[r.escalation_policy_id].append(r)

    for pol in active_policies:
        pol_steps = steps_by_policy.get(pol.id, [])
        if not pol_steps:
            found.append(
                make_health_issue(
                    check="escalation",
                    domain="oncall",
                    severity="critical",
                    code="escalation_no_steps",
                    resource_type="escalation_policy",
                    resource_id=pol.id,
                    resource_name=pol.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "policies"},
                    message=f"升级策略「{pol.name}」未配置任何升级阶梯。",
                )
            )
            continue

        dead_sched_orders: list[int] = []
        empty_target_orders: list[int] = []
        dead_ch_orders: list[int] = []
        no_ch_orders: list[int] = []
        dead_ch_total = 0
        bound_rules = rules_by_policy.get(pol.id, [])

        for step in pol_steps:
            sched = all_schedules_by_id.get(step.schedule_id) if step.schedule_id else None
            if step.target_type == EscalationTargetType.SCHEDULE:
                if sched is None or not sched.is_active:
                    dead_sched_orders.append(step.step_order)
                else:
                    gap_info = schedule_gaps_by_id.get(sched.id)
                    if gap_info and gap_info.get("fully_uncovered"):
                        empty_target_orders.append(step.step_order)
            elif not resolve_step_uids(step):
                empty_target_orders.append(step.step_order)

            inv_cnt, _ = inspect_invalid_channels(step.notify_channel_ids, all_channels_by_id, active_channel_ids)
            if inv_cnt > 0:
                dead_ch_orders.append(step.step_order)
                dead_ch_total += inv_cnt
            else:
                if step.step_order == 1 and bound_rules:
                    # L1 inherits active routing_rule.notify_channel_ids; warn if ANY bound rule yields 0 active channels
                    has_zero = any(
                        not any(
                            cid in active_channel_ids
                            for cid in resolve_escalation_step_channel_ids(step, routing_rule=br, schedule=sched)
                        )
                        for br in bound_rules
                    )
                else:
                    eff_step_cids = resolve_escalation_step_channel_ids(step, routing_rule=None, schedule=sched)
                    has_zero = not any(cid in active_channel_ids for cid in eff_step_cids)
                if has_zero:
                    no_ch_orders.append(step.step_order)

        if dead_sched_orders:
            found.append(
                make_health_issue(
                    check="escalation",
                    domain="oncall",
                    severity="critical",
                    code="escalation_step_dead_schedule",
                    resource_type="escalation_policy",
                    resource_id=pol.id,
                    resource_name=pol.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "policies"},
                    details={"step_orders": dead_sched_orders},
                    message=f"升级策略「{pol.name}」阶梯 {dead_sched_orders} 指向了已停用或不存在的排班表。",
                )
            )
        if empty_target_orders:
            found.append(
                make_health_issue(
                    check="escalation",
                    domain="oncall",
                    severity="critical",
                    code="escalation_step_empty_target",
                    resource_type="escalation_policy",
                    resource_id=pol.id,
                    resource_name=pol.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "policies"},
                    details={"step_orders": empty_target_orders},
                    message=f"升级策略「{pol.name}」阶梯 {empty_target_orders} 当前无有效在职接收人。",
                )
            )
        if dead_ch_orders:
            found.append(
                make_health_issue(
                    check="escalation",
                    domain="oncall",
                    severity="critical",
                    code="escalation_step_dead_channel",
                    resource_type="escalation_policy",
                    resource_id=pol.id,
                    resource_name=pol.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "policies"},
                    details={"step_orders": dead_ch_orders, "invalid_channel_count": dead_ch_total},
                    message=f"升级策略「{pol.name}」阶梯 {dead_ch_orders} 引用了已停用或不存在的通知渠道。",
                )
            )
        if no_ch_orders:
            found.append(
                make_health_issue(
                    check="escalation",
                    domain="oncall",
                    severity="warning",
                    code="escalation_step_no_channel",
                    resource_type="escalation_policy",
                    resource_id=pol.id,
                    resource_name=pol.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "policies"},
                    details={"step_orders": no_ch_orders},
                    message=f"升级策略「{pol.name}」阶梯 {no_ch_orders} 未绑定任何启用的通知渠道，该阶梯仅更新故障单、不发外部通知。",
                )
            )

    for sched in active_schedules:
        gap_info = schedule_gaps_by_id.get(sched.id) or {}
        if gap_info.get("has_gaps"):
            reasons = gap_info.get("gap_reasons") or []
            reason_summary = reasons[0] if len(reasons) == 1 else "mixed"
            gap_dates = gap_info.get("gap_dates") or []
            found.append(
                make_health_issue(
                    check="oncall",
                    domain="oncall",
                    severity="critical",
                    code="oncall_coverage_gap",
                    resource_type="oncall_schedule",
                    resource_id=sched.id,
                    resource_name=sched.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "schedules"},
                    details={
                        "window_days": ONCALL_GAP_WINDOW_DAYS,
                        "gap_days_count": len(gap_dates),
                        "gap_hours": gap_info.get("total_gap_hours", 0.0),
                        "gap_dates": gap_dates[:MAX_PREVIEW_ITEMS],
                        "reason": reason_summary,
                    },
                    message=f"排班表「{sched.name}」未来 {ONCALL_GAP_WINDOW_DAYS} 天存在 {gap_info.get('total_gap_hours', 0)} 小时值班空窗。",
                )
            )

        inactive_uids = gap_info.get("inactive_user_ids") or []
        if inactive_uids:
            names = [user_display_name(org.users_by_id.get(uid)) for uid in inactive_uids[:MAX_PREVIEW_ITEMS]]
            found.append(
                make_health_issue(
                    check="oncall",
                    domain="oncall",
                    severity="warning",
                    code="oncall_inactive_member",
                    resource_type="oncall_schedule",
                    resource_id=sched.id,
                    resource_name=sched.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "schedules"},
                    details={"inactive_count": len(inactive_uids), "inactive_users": names},
                    message=f"排班表「{sched.name}」包含 {len(inactive_uids)} 名已停用账号成员。",
                )
            )

        inv_cnt, inv_names = inspect_invalid_channels(sched.notify_channel_ids, all_channels_by_id, active_channel_ids)
        if inv_cnt > 0:
            found.append(
                make_health_issue(
                    check="oncall",
                    domain="oncall",
                    severity="warning",
                    code="oncall_dead_channel",
                    resource_type="oncall_schedule",
                    resource_id=sched.id,
                    resource_name=sched.name,
                    route_path="/bubusentry/oncall",
                    route_query={"tab": "schedules"},
                    details={"invalid_channel_count": inv_cnt, "invalid_channel_names": inv_names},
                    message=f"排班表「{sched.name}」默认通知渠道中存在 {inv_cnt} 个已停用或不存在的渠道。",
                )
            )
    return found


def _check_identities_and_gateways(
    *,
    all_channels_by_id: dict[int, NotificationChannel],
    active_channel_ids: set[int],
    active_schedules: list[OnCallSchedule],
    all_schedules_by_id: dict[int, OnCallSchedule],
    schedule_active_uids: dict[int, set[int]],
    active_policies: list[EscalationPolicy],
    steps_by_policy: dict[int, list[EscalationStep]],
    resolve_step_uids,
    active_rules: list[RoutingRule],
    org: BatchOrgResolver,
    now: datetime,
    current_user_id: int | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    found: list[dict[str, Any]] = []
    channel_provider_meta: dict[int, tuple[str, str]] = {}
    gw_expected_channels: list[NotificationChannel] = []

    for cid in sorted(active_channel_ids):
        ch = all_channels_by_id[cid]
        plugin = channel_plugin_registry.get_or_none(ch.channel_type)
        if plugin is None:
            continue
        prov = plugin.identity_provider().strip().lower()
        if prov:
            channel_provider_meta[cid] = (prov, plugin.manifest.effective_identity_label() or prov)
        if plugin.manifest.mode == "long_connection" and plugin.expects_gateway_connection(ch.get_decrypted_config()):
            gw_expected_channels.append(ch)

    channel_target_uids: dict[int, set[int]] = defaultdict(set)

    def _link(cids: list[int], uids: set[int]) -> None:
        if not uids:
            return
        for cid in cids:
            if cid in channel_provider_meta:
                channel_target_uids[cid].update(uids)

    for sched in active_schedules:
        _link(clean_int_ids(sched.notify_channel_ids), schedule_active_uids.get(sched.id, set()))

    policy_all_uids: dict[int, set[int]] = defaultdict(set)
    policy_l1_uids: dict[int, set[int]] = defaultdict(set)
    for pol in active_policies:
        for step in steps_by_policy.get(pol.id, ()):
            step_uids = resolve_step_uids(step)
            if not step_uids:
                continue
            policy_all_uids[pol.id].update(step_uids)
            if step.step_order == 1:
                policy_l1_uids[pol.id].update(step_uids)
            sched = all_schedules_by_id.get(step.schedule_id) if step.schedule_id else None
            step_cids = resolve_escalation_step_channel_ids(step, routing_rule=None, schedule=sched)
            _link(step_cids, step_uids)

    for rule in active_rules:
        if rule.target_type == RoutingTargetType.ESCALATION_POLICY:
            pol_id = rule.escalation_policy_id or 0
            # Mirror escalation_service.py: rule.notify_channel_ids ONLY applies to L1 (step_order == 1)
            _link(clean_int_ids(rule.notify_channel_ids), policy_l1_uids.get(pol_id, set()))
            if rule.auto_warroom_enabled and rule.auto_warroom_channel_id:
                _link([rule.auto_warroom_channel_id], policy_all_uids.get(pol_id, set()))
            continue

        sched = all_schedules_by_id.get(rule.target_schedule_id) if rule.target_schedule_id else None
        rule_cids = resolve_direct_routing_channel_ids(rule, schedule=sched)
        if rule.auto_warroom_enabled and rule.auto_warroom_channel_id:
            rule_cids.append(rule.auto_warroom_channel_id)
        if rule.target_type == RoutingTargetType.SCHEDULE:
            uids = schedule_active_uids.get(rule.target_schedule_id or 0, set())
        elif rule.target_type == RoutingTargetType.TEAM:
            uids = org.resolve_team_active_uids(rule.target_team_id)
        elif rule.target_type == RoutingTargetType.DEPT:
            uids = org.resolve_dept_active_uids(rule.target_dept_ids)
        elif rule.target_type == RoutingTargetType.ROLE:
            uids = org.resolve_role_active_uids(rule.target_role_ids)
        else:
            uids = org.resolve_direct_active_uids(rule.target_user_ids)
        _link(rule_cids, uids)

    if channel_target_uids:
        all_target_uids: set[int] = set()
        needed_providers: set[str] = set()
        for cid, uids in channel_target_uids.items():
            all_target_uids.update(uids)
            needed_providers.add(channel_provider_meta[cid][0])

        bound_pairs = batch_load_bound_identities(all_target_uids, needed_providers)
        for cid in sorted(channel_target_uids.keys()):
            prov, prov_label = channel_provider_meta[cid]
            target_uids = sorted(channel_target_uids[cid])
            missing_uids = [uid for uid in target_uids if (uid, prov) not in bound_pairs]
            if missing_uids:
                ch = all_channels_by_id[cid]
                names = [user_display_name(org.users_by_id.get(uid)) for uid in missing_uids[:MAX_PREVIEW_ITEMS]]
                found.append(
                    make_health_issue(
                        check="identity",
                        domain="notifications",
                        severity="warning",
                        code="identity_binding_missing",
                        resource_type="notification_channel",
                        resource_id=ch.id,
                        resource_name=ch.name,
                        route_path="/bubusentry/notifications",
                        route_query={"tab": "prefs"},
                        details={
                            "provider": prov,
                            "provider_label": prov_label,
                            "missing_count": len(missing_uids),
                            "total_target_users": len(target_uids),
                            "missing_users": names,
                            "includes_current_user": bool(current_user_id and current_user_id in missing_uids),
                        },
                        message=f"渠道「{ch.name}」关联的 {len(target_uids)} 名目标成员中，有 {len(missing_uids)} 人未绑定 {prov} 外部身份。",
                    )
                )

    if gw_expected_channels:
        gw_states = {
            st.channel_id: st
            for st in ChannelGatewayState.objects.filter(channel_id__in=[ch.id for ch in gw_expected_channels])
        }
        for ch in gw_expected_channels:
            st = gw_states.get(ch.id)
            if st is None or not st.is_online(at_time=now):
                if st is None:
                    eff_status = GatewayConnectionStatus.OFFLINE
                    raw_status = GatewayConnectionStatus.OFFLINE
                    stale_secs = None
                elif st.status == GatewayConnectionStatus.CONNECTED:
                    eff_status = "heartbeat_timeout"
                    raw_status = st.status
                    stale_secs = (
                        max(0, int((now - st.last_heartbeat_at).total_seconds())) if st.last_heartbeat_at else None
                    )
                else:
                    eff_status = st.status
                    raw_status = st.status
                    stale_secs = None
                found.append(
                    make_health_issue(
                        check="gateway",
                        domain="notifications",
                        severity="critical",
                        code="gateway_offline",
                        resource_type="notification_channel",
                        resource_id=ch.id,
                        resource_name=ch.name,
                        route_path="/bubusentry/notifications",
                        route_query={"tab": "channels"},
                        details={
                            "channel_type": ch.channel_type,
                            "gateway_status": eff_status,
                            "raw_gateway_status": raw_status,
                            "stale_seconds": stale_secs,
                            "last_heartbeat_at": (
                                st.last_heartbeat_at.isoformat() if (st is not None and st.last_heartbeat_at) else None
                            ),
                        },
                        message=f"长连接渠道「{ch.name}」网关当前状态为 {eff_status}，卡片回调与推送可能不可用。",
                    )
                )

    return found, len(channel_target_uids), len(gw_expected_channels)


def evaluate_workspace_config_health(
    workspace: Workspace,
    *,
    domain: str | None = None,
    at_time: datetime | None = None,
    current_user_id: int | None = None,
) -> dict[str, Any]:
    """Evaluate workspace configuration health across 6 deterministic checks (or a single domain) in O(1) SQL."""
    started = time.monotonic()
    ws_id = workspace.id
    now = at_time or timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, timezone.get_current_timezone())

    target_domains = {domain} if domain else set(HEALTH_DOMAINS)
    run_routing = "routing" in target_domains
    run_oncall = "oncall" in target_domains
    run_notifications = "notifications" in target_domains
    run_integrations = "integrations" in target_domains

    need_pipeline_graph = run_routing or run_oncall or run_notifications
    need_schedules_detail = run_oncall or run_notifications
    need_policies_detail = run_oncall or run_notifications
    need_rules = run_routing or run_oncall or run_notifications

    issues: list[dict[str, Any]] = []
    checks_meta: dict[str, dict[str, int]] = {
        k: {"checked": 0, "critical": 0, "warning": 0}
        for k in ("routing", "escalation", "oncall", "identity", "gateway", "integration")
    }

    if need_pipeline_graph:
        all_channels_by_id = {ch.id: ch for ch in NotificationChannel.objects.filter(workspace_id=ws_id).order_by("id")}
        active_channel_ids = {cid for cid, ch in all_channels_by_id.items() if ch.is_active}
        all_schedules_by_id = {s.id: s for s in OnCallSchedule.objects.filter(workspace_id=ws_id).order_by("id")}
        active_schedules = [s for s in all_schedules_by_id.values() if s.is_active]
        all_policies_by_id = {p.id: p for p in EscalationPolicy.objects.filter(workspace_id=ws_id).order_by("id")}
        active_policies = [p for p in all_policies_by_id.values() if p.is_active]

        layers_by_sched: dict[int, list[OnCallLayer]] = defaultdict(list)
        overrides_by_sched: dict[int, list[OnCallOverride]] = defaultdict(list)
        window_end = now + timedelta(days=ONCALL_GAP_WINDOW_DAYS)
        if need_schedules_detail and active_schedules:
            sched_ids = [s.id for s in active_schedules]
            for layer in OnCallLayer.objects.filter(schedule_id__in=sched_ids).order_by("priority", "id"):
                layers_by_sched[layer.schedule_id].append(layer)
            for ov in OnCallOverride.objects.filter(
                schedule_id__in=sched_ids, ends_at__gt=now, starts_at__lt=window_end
            ).order_by("-created_at"):
                overrides_by_sched[ov.schedule_id].append(ov)

        steps_by_policy: dict[int, list[EscalationStep]] = defaultdict(list)
        if need_policies_detail and active_policies:
            for step in EscalationStep.objects.filter(policy_id__in=[p.id for p in active_policies]).order_by(
                "step_order", "id"
            ):
                steps_by_policy[step.policy_id].append(step)

        active_rules = (
            list(RoutingRule.objects.filter(workspace_id=ws_id, is_active=True).order_by("is_default", "priority", "id"))
            if need_rules
            else []
        )

        team_ids: set[int] = set()
        dept_ids: set[int] = set()
        role_ids: set[int] = set()
        direct_uids: set[int] = set()
        for rule in active_rules:
            if rule.target_type == RoutingTargetType.TEAM and rule.target_team_id:
                team_ids.add(rule.target_team_id)
            elif rule.target_type == RoutingTargetType.DEPT:
                dept_ids.update(clean_int_ids(rule.target_dept_ids))
            elif rule.target_type == RoutingTargetType.ROLE:
                role_ids.update(clean_int_ids(rule.target_role_ids))
            elif rule.target_type == RoutingTargetType.USERS:
                direct_uids.update(clean_int_ids(rule.target_user_ids))
        for steps in steps_by_policy.values():
            for step in steps:
                if step.target_type == EscalationTargetType.TEAM and step.target_team_id:
                    team_ids.add(step.target_team_id)
                elif step.target_type == EscalationTargetType.DEPT:
                    dept_ids.update(clean_int_ids(step.target_dept_ids))
                elif step.target_type == EscalationTargetType.ROLE:
                    role_ids.update(clean_int_ids(step.target_role_ids))
                elif step.target_type == EscalationTargetType.USERS:
                    direct_uids.update(clean_int_ids(step.target_user_ids))
        if need_schedules_detail:
            for sched in active_schedules:
                for layer in layers_by_sched.get(sched.id, ()):
                    if layer.start_time < window_end and (not layer.end_time or layer.end_time > now):
                        direct_uids.update(clean_int_ids(layer.user_ids))
                for ov in overrides_by_sched.get(sched.id, ()):
                    if ov.user_id:
                        direct_uids.add(ov.user_id)

        org = BatchOrgResolver(
            workspace_id=ws_id,
            team_ids=team_ids,
            dept_ids=dept_ids,
            role_ids=role_ids,
            direct_user_ids=direct_uids,
        )

        schedule_gaps_by_id: dict[int, dict[str, Any]] = {}
        schedule_active_uids: dict[int, set[int]] = {}
        if need_schedules_detail:
            for sched in active_schedules:
                s_layers = layers_by_sched.get(sched.id, [])
                s_overrides = overrides_by_sched.get(sched.id, [])
                schedule_gaps_by_id[sched.id] = find_schedule_coverage_gaps(
                    sched,
                    start_dt=now,
                    days=ONCALL_GAP_WINDOW_DAYS,
                    layers=s_layers,
                    overrides=s_overrides,
                    users_by_id=org.users_by_id,
                )
                a_uids: set[int] = set()
                for layer in s_layers:
                    if layer.start_time < window_end and (not layer.end_time or layer.end_time > now):
                        a_uids.update(org.resolve_direct_active_uids(layer.user_ids))
                for ov in s_overrides:
                    u = org.users_by_id.get(ov.user_id)
                    if u is not None and getattr(u, "is_active", False):
                        a_uids.add(ov.user_id)
                schedule_active_uids[sched.id] = a_uids

        def _resolve_step_uids(step: EscalationStep) -> set[int]:
            if step.target_type == EscalationTargetType.SCHEDULE:
                return set(schedule_active_uids.get(step.schedule_id or 0, ()))
            if step.target_type == EscalationTargetType.TEAM:
                return org.resolve_team_active_uids(step.target_team_id)
            if step.target_type == EscalationTargetType.DEPT:
                return org.resolve_dept_active_uids(step.target_dept_ids)
            if step.target_type == EscalationTargetType.ROLE:
                return org.resolve_role_active_uids(step.target_role_ids)
            if step.target_type == EscalationTargetType.USERS:
                return org.resolve_direct_active_uids(step.target_user_ids)
            return set()

        if run_routing:
            checks_meta["routing"]["checked"] = len(active_rules)
            issues.extend(
                _check_routing_rules(
                    active_rules,
                    org=org,
                    all_policies_by_id=all_policies_by_id,
                    all_schedules_by_id=all_schedules_by_id,
                    all_channels_by_id=all_channels_by_id,
                    active_channel_ids=active_channel_ids,
                )
            )
        if run_oncall:
            checks_meta["escalation"]["checked"] = len(active_policies)
            checks_meta["oncall"]["checked"] = len(active_schedules)
            issues.extend(
                _check_escalation_and_oncall(
                    active_policies=active_policies,
                    steps_by_policy=steps_by_policy,
                    active_rules=active_rules,
                    active_schedules=active_schedules,
                    all_schedules_by_id=all_schedules_by_id,
                    schedule_gaps_by_id=schedule_gaps_by_id,
                    resolve_step_uids=_resolve_step_uids,
                    org=org,
                    all_channels_by_id=all_channels_by_id,
                    active_channel_ids=active_channel_ids,
                )
            )
        if run_notifications:
            notif_issues, ident_checked, gw_checked = _check_identities_and_gateways(
                all_channels_by_id=all_channels_by_id,
                active_channel_ids=active_channel_ids,
                active_schedules=active_schedules,
                all_schedules_by_id=all_schedules_by_id,
                schedule_active_uids=schedule_active_uids,
                active_policies=active_policies,
                steps_by_policy=steps_by_policy,
                resolve_step_uids=_resolve_step_uids,
                active_rules=active_rules,
                org=org,
                now=now,
                current_user_id=current_user_id,
            )
            checks_meta["identity"]["checked"] = ident_checked
            checks_meta["gateway"]["checked"] = gw_checked
            issues.extend(notif_issues)

    if run_integrations:
        int_issues, int_checked = check_integrations_health(ws_id, now)
        checks_meta["integration"]["checked"] = int_checked
        issues.extend(int_issues)

    issues.sort(
        key=lambda it: (
            _SEVERITY_ORDER.get(it["severity"], 9),
            _DOMAIN_ORDER.get(it["domain"], 9),
            it["code"],
            int(it["resource_id"]),
        )
    )

    by_domain = {d: {"critical": 0, "warning": 0, "total": 0} for d in HEALTH_DOMAINS}
    total_critical = 0
    total_warning = 0
    for it in issues:
        sev, dom, chk = it["severity"], it["domain"], it["check"]
        if sev == "critical":
            total_critical += 1
            by_domain[dom]["critical"] += 1
            checks_meta[chk]["critical"] += 1
        else:
            total_warning += 1
            by_domain[dom]["warning"] += 1
            checks_meta[chk]["warning"] += 1
        by_domain[dom]["total"] += 1

    return {
        "workspace_id": ws_id,
        "filtered_domain": domain,
        "checked_at": now.isoformat(),
        "duration_ms": int(round((time.monotonic() - started) * 1000)),
        "healthy": len(issues) == 0,
        "summary": {
            "critical": total_critical,
            "warning": total_warning,
            "total": len(issues),
            "by_domain": by_domain,
        },
        "checks": checks_meta,
        "issues": issues,
    }
