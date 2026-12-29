"""S15-03: Side-effect-free historical alert replay & baseline-vs-proposed what-if diff."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from django.utils import timezone

from apps.alerts.models import Alert, AlertActionLog, AlertActionType
from apps.enrichments.matchers import evaluate_matchers
from apps.notifications.models import NotificationChannel
from apps.oncall.models import EscalationPolicy, OnCallSchedule, ServiceCalendar
from apps.workspace.models import Team

from .models import RoutingRule, RoutingTargetType, TopologyCrossTeamPolicy, TopologyGraph
from .service import _rule_matches_calendar, compute_group_key, resolve_routing_rule_targets
from .topology import NodeId, _bfs_reachable, _load_workspace_graph, extract_event_nodes


@dataclass
class _VirtualIncident:
    vid: int
    group_key: str
    rule_id: int
    rule_name: str
    team_id: int | None
    team_name: str
    owner_id: int | None
    owner_name: str
    triggered_at: Any
    nodes: set[NodeId] = field(default_factory=set)
    alert_ids: list[int] = field(default_factory=list)


def _actor_label(user) -> str:
    if not user:
        return ""
    return getattr(user, "name", "") or getattr(user, "username", "")


def _build_draft_rule_obj(workspace_id: int, draft: dict[str, Any]) -> SimpleNamespace:
    """Build an in-memory RoutingRule-compatible object without writing anything to DB."""
    ep_id = draft.get("escalation_policy")
    sched_id = draft.get("target_schedule")
    team_id = draft.get("target_team")
    cal_id = draft.get("service_calendar")
    graph_id = draft.get("topology_graph")

    ep = (
        EscalationPolicy.objects.select_related("team")
        .filter(workspace_id=workspace_id, pk=ep_id)
        .first()
        if ep_id
        else None
    )
    sched = (
        OnCallSchedule.objects.select_related("team")
        .filter(workspace_id=workspace_id, pk=sched_id)
        .first()
        if sched_id
        else None
    )
    team = Team.objects.filter(workspace_id=workspace_id, pk=team_id).first() if team_id else None
    cal = (
        ServiceCalendar.objects.filter(workspace_id=workspace_id, pk=cal_id).first()
        if cal_id
        else None
    )
    graph = (
        TopologyGraph.objects.filter(workspace_id=workspace_id, pk=graph_id).first()
        if graph_id
        else None
    )

    raw_id = draft.get("id")
    rule_id = int(raw_id) if raw_id is not None and str(raw_id).isdigit() else -1
    policy = str(draft.get("topology_cross_team_policy") or TopologyCrossTeamPolicy.MERGE_KEEP_OWNER)
    if policy not in TopologyCrossTeamPolicy.values:
        policy = TopologyCrossTeamPolicy.MERGE_KEEP_OWNER

    return SimpleNamespace(
        id=rule_id,
        workspace_id=workspace_id,
        name=str(draft.get("name") or "草稿规则"),
        priority=int(draft.get("priority", 100)),
        is_default=bool(draft.get("is_default", False)),
        is_active=bool(draft.get("is_active", True)),
        matchers=list(draft.get("matchers") or []),
        group_by_keys=list(draft.get("group_by_keys") or []),
        group_wait_seconds=int(draft.get("group_wait_seconds", 30) or 0),
        group_interval_seconds=int(draft.get("group_interval_seconds", 300) or 0),
        topology_correlate_enabled=bool(draft.get("topology_correlate_enabled", False)),
        topology_max_hops=max(1, min(int(draft.get("topology_max_hops", 2) or 2), 3)),
        topology_window_minutes=max(1, int(draft.get("topology_window_minutes", 15) or 15)),
        topology_graph_id=graph.id if graph else None,
        topology_graph=graph,
        topology_cross_team_policy=policy,
        target_type=str(draft.get("target_type") or RoutingTargetType.ESCALATION_POLICY),
        escalation_policy_id=ep.id if ep else None,
        escalation_policy=ep,
        target_schedule_id=sched.id if sched else None,
        target_schedule=sched,
        target_team_id=team.id if team else None,
        target_team=team,
        target_dept_ids=list(draft.get("target_dept_ids") or []),
        target_role_ids=list(draft.get("target_role_ids") or []),
        target_user_ids=list(draft.get("target_user_ids") or []),
        notify_channel_ids=list(draft.get("notify_channel_ids") or []),
        service_calendar_id=cal.id if cal else None,
        service_calendar=cal,
        calendar_match_mode=str(draft.get("calendar_match_mode") or "always"),
        reopen_window_minutes=int(draft.get("reopen_window_minutes", 15) or 0),
    )


def _match_from_rule_list(rules: list[Any], event_dict: dict[str, Any], at_time=None) -> Any | None:
    default_rule = None
    for rule in rules:
        if not rule.is_active:
            continue
        if not _rule_matches_calendar(rule, at_time=at_time):
            continue
        if rule.is_default:
            default_rule = default_rule or rule
            continue
        if evaluate_matchers(rule.matchers, event_dict):
            return rule
    return default_rule


def _simulate_ruleset(
    workspace_id: int,
    rules: list[Any],
    samples: list[dict[str, Any]],
    *,
    active_channel_ids: set[int],
    graph_cache: dict[int | None, tuple],
) -> tuple[dict[str, int], dict[int, dict[str, Any]]]:
    """
    Pure in-memory chronological simulation over historical alert samples.
    Returns `(aggregate_metrics, per_alert_result_map)`.
    """
    sorted_rules = sorted(
        [r for r in rules if r.is_active],
        key=lambda r: (bool(r.is_default), int(r.priority), int(r.id)),
    )

    # Pre-resolve targets & effective active channels per rule (zero N+1 inside sample loop)
    rule_target_cache: dict[int, dict[str, Any]] = {}
    for r in sorted_rules:
        primary, team, recipients, cids = resolve_routing_rule_targets(r)
        policy_inactive = bool(
            r.target_type == RoutingTargetType.ESCALATION_POLICY
            and r.escalation_policy
            and not r.escalation_policy.is_active
        )
        eff_channels = [cid for cid in cids if cid in active_channel_ids] if not policy_inactive else []
        rule_target_cache[r.id] = {
            "primary_id": getattr(primary, "id", None),
            "primary_name": _actor_label(primary),
            "team_id": team.id if team else None,
            "team_name": team.name if team else "",
            "recipient_count": len(recipients),
            "active_channel_count": len(eff_channels),
            "policy_inactive": policy_inactive,
        }

    open_incidents: list[_VirtualIncident] = []
    open_by_group: dict[str, _VirtualIncident] = {}
    next_vid = 1

    metrics = {
        "total_samples": len(samples),
        "routed_count": 0,
        "unrouted_count": 0,
        "incident_count": 0,
        "merged_count": 0,
        "topology_merged_count": 0,
        "topology_linked_count": 0,
        "cross_team_merge_count": 0,
        "estimated_notifications": 0,
        "cross_team_extra_notifications": 0,
    }
    per_alert: dict[int, dict[str, Any]] = {}

    for sample in samples:
        aid = sample["alert_id"]
        ev = sample["event_dict"]
        ts = sample["at_time"]

        rule = _match_from_rule_list(sorted_rules, ev, at_time=ts)
        if rule is None:
            metrics["unrouted_count"] += 1
            per_alert[aid] = {
                "matched": False,
                "rule_name": "",
                "action": "unrouted",
                "owner": "",
                "team": "",
                "cross_team": False,
                "notify_count": 0,
                "reason": "未命中启用中的路由规则",
            }
            continue

        metrics["routed_count"] += 1
        tinfo = rule_target_cache[rule.id]
        gkey = compute_group_key(workspace_id, rule, ev)
        can_notify = (not tinfo["policy_inactive"]) and (tinfo["active_channel_count"] > 0)

        # Extract event topology nodes once (using full workspace graph known_keys)
        full_graph = graph_cache.get(None)
        if full_graph is None:
            full_graph = _load_workspace_graph(workspace_id, graph_id=None)
            graph_cache[None] = full_graph
        _, _, _, all_known_keys, _ = full_graph
        ev_all_nodes = extract_event_nodes(ev, known_keys=all_known_keys)

        # 1) Exact group_key merge
        existing = open_by_group.get(gkey)
        if existing is not None:
            existing.alert_ids.append(aid)
            existing.nodes.update(ev_all_nodes)
            metrics["merged_count"] += 1
            per_alert[aid] = {
                "matched": True,
                "rule_name": rule.name,
                "action": "merge_by_group_key",
                "owner": existing.owner_name,
                "team": existing.team_name,
                "cross_team": False,
                "notify_count": 0,
                "reason": f"同分组键并入虚拟故障 #{existing.vid}",
            }
            continue

        # 2) Topology correlation
        topo_best: tuple[int, _VirtualIncident, str] | None = None
        if rule.topology_correlate_enabled:
            gid = rule.topology_graph_id
            g_tuple = graph_cache.get(gid)
            if g_tuple is None:
                g_tuple = _load_workspace_graph(workspace_id, graph_id=gid)
                graph_cache[gid] = g_tuple
            edges, downstream_adj, upstream_adj, known_keys, _ = g_tuple
            if edges:
                graph_nodes = set(downstream_adj) | set(upstream_adj)
                start_nodes = extract_event_nodes(ev, known_keys=known_keys) & graph_nodes
                if start_nodes:
                    reachable = _bfs_reachable(
                        start_nodes,
                        downstream_adj,
                        upstream_adj,
                        max_hops=rule.topology_max_hops,
                    )
                    cutoff = ts - timedelta(minutes=max(1, int(rule.topology_window_minutes or 15)))
                    for cand in reversed(open_incidents):
                        if cand.triggered_at < cutoff:
                            continue
                        for cn in cand.nodes:
                            if cn in reachable:
                                path_tokens = reachable[cn]
                                hops = len(path_tokens) // 2
                                if topo_best is None or hops < topo_best[0]:
                                    topo_best = (hops, cand, " ".join(path_tokens))

        if topo_best is not None:
            hops, target_vinc, path_str = topo_best
            is_cross = bool(
                (target_vinc.rule_id != rule.id)
                or (tinfo["team_id"] and target_vinc.team_id and tinfo["team_id"] != target_vinc.team_id)
                or (tinfo["primary_id"] and target_vinc.owner_id and tinfo["primary_id"] != target_vinc.owner_id)
            )
            policy = (
                getattr(rule, "topology_cross_team_policy", TopologyCrossTeamPolicy.MERGE_KEEP_OWNER)
                or TopologyCrossTeamPolicy.MERGE_KEEP_OWNER
            )

            if is_cross and policy == TopologyCrossTeamPolicy.LINK_ONLY:
                vinc = _VirtualIncident(
                    vid=next_vid,
                    group_key=gkey,
                    rule_id=rule.id,
                    rule_name=rule.name,
                    team_id=tinfo["team_id"],
                    team_name=tinfo["team_name"],
                    owner_id=tinfo["primary_id"],
                    owner_name=tinfo["primary_name"],
                    triggered_at=ts,
                    nodes=set(ev_all_nodes),
                    alert_ids=[aid],
                )
                next_vid += 1
                open_incidents.append(vinc)
                open_by_group[gkey] = vinc
                metrics["incident_count"] += 1
                metrics["topology_linked_count"] += 1
                n_cnt = 1 if can_notify else 0
                metrics["estimated_notifications"] += n_cnt
                per_alert[aid] = {
                    "matched": True,
                    "rule_name": rule.name,
                    "action": "create_new_linked",
                    "owner": vinc.owner_name,
                    "team": vinc.team_name,
                    "cross_team": True,
                    "notify_count": n_cnt,
                    "reason": f"跨团队拓扑策略「仅关联不合并」：独立建单 #{vinc.vid} 并与 #{target_vinc.vid} 互链（{path_str}）",
                }
                continue

            # Merge into target_vinc
            target_vinc.alert_ids.append(aid)
            target_vinc.nodes.update(ev_all_nodes)
            metrics["merged_count"] += 1
            metrics["topology_merged_count"] += 1
            if is_cross:
                metrics["cross_team_merge_count"] += 1
            extra_notify = 0
            if is_cross and policy == TopologyCrossTeamPolicy.MERGE_NOTIFY_BOTH and can_notify:
                extra_notify = 1
                metrics["estimated_notifications"] += 1
                metrics["cross_team_extra_notifications"] += 1
            per_alert[aid] = {
                "matched": True,
                "rule_name": rule.name,
                "action": "merge_by_topology",
                "owner": target_vinc.owner_name,
                "team": target_vinc.team_name,
                "cross_team": is_cross,
                "notify_count": extra_notify,
                "reason": (
                    f"拓扑关联并入 #{target_vinc.vid}（{hops}跳：{path_str}）"
                    + ("，并向当前规则对象发送协同通知" if extra_notify else "")
                ),
            }
            continue

        # 3) Create new virtual incident
        vinc = _VirtualIncident(
            vid=next_vid,
            group_key=gkey,
            rule_id=rule.id,
            rule_name=rule.name,
            team_id=tinfo["team_id"],
            team_name=tinfo["team_name"],
            owner_id=tinfo["primary_id"],
            owner_name=tinfo["primary_name"],
            triggered_at=ts,
            nodes=set(ev_all_nodes),
            alert_ids=[aid],
        )
        next_vid += 1
        open_incidents.append(vinc)
        open_by_group[gkey] = vinc
        metrics["incident_count"] += 1
        n_cnt = 1 if can_notify else 0
        metrics["estimated_notifications"] += n_cnt
        per_alert[aid] = {
            "matched": True,
            "rule_name": rule.name,
            "action": "create_new",
            "owner": vinc.owner_name,
            "team": vinc.team_name,
            "cross_team": False,
            "notify_count": n_cnt,
            "reason": f"新建虚拟故障 #{vinc.vid}",
        }

    return metrics, per_alert


def replay_routing_rules_on_history(
    workspace_id: int,
    *,
    window_hours: int = 24,
    limit: int = 200,
    alert_ids: list[int] | None = None,
    draft_rule: dict[str, Any] | None = None,
    disabled_rule_ids: list[int] | None = None,
) -> dict[str, Any]:
    """
    Replay recent Workspace alerts against baseline vs proposed routing rules with ZERO DB writes
    and ZERO external side effects (S15-03).
    """
    eff_hours = max(1, min(int(window_hours or 24), 720))
    eff_limit = max(1, min(int(limit or 200), 500))
    now = timezone.now()

    qs = Alert.objects.filter(workspace_id=workspace_id)
    if alert_ids:
        clean_ids = [int(i) for i in alert_ids if str(i).isdigit()]
        qs = qs.filter(id__in=clean_ids)
    else:
        qs = qs.filter(first_fired_at__gte=now - timedelta(hours=eff_hours))

    alerts = list(
        qs.order_by("first_fired_at", "id")[:eff_limit]
    )
    aids = [a.id for a in alerts]

    # Batch-load action log types to classify historical recovery / special samples cleanly (no N+1)
    log_types_by_alert: dict[int, set[str]] = {}
    if aids:
        for aid, atype in AlertActionLog.objects.filter(alert_id__in=aids).values_list("alert_id", "action_type"):
            log_types_by_alert.setdefault(aid, set()).add(atype)

    samples: list[dict[str, Any]] = []
    coverage = {
        "silence_expired": 0,
        "inhibit_recovered": 0,
        "flapping": 0,
        "unrouted_baseline": 0,
    }
    for a in alerts:
        atypes = log_types_by_alert.get(a.id, set())
        tags: list[str] = []
        if (not a.is_silenced) and (
            AlertActionType.SILENCED in atypes
            or AlertActionType.UNSILENCED in atypes
            or a.silenced_by_rule_id is not None
        ):
            tags.append("silence_expired")
            coverage["silence_expired"] += 1
        if (not a.is_inhibited) and (
            AlertActionType.INHIBITED in atypes or a.inhibited_by_rule_id is not None
        ):
            tags.append("inhibit_recovered")
            coverage["inhibit_recovered"] += 1
        if a.is_flapping or bool(getattr(a, "state_transitions_json", None)):
            tags.append("flapping")
            coverage["flapping"] += 1
        if a.incident_id is None:
            tags.append("historically_unrouted")

        samples.append(
            {
                "alert_id": a.id,
                "title": a.title,
                "severity": a.severity,
                "host": a.host,
                "at_time": a.first_fired_at or a.created_at or now,
                "sample_tags": tags,
                "event_dict": {
                    "title": a.title,
                    "description": a.description,
                    "severity": a.severity,
                    "status": a.status,
                    "host": a.host,
                    "fingerprint": a.fingerprint,
                    "labels": a.labels_json or {},
                },
            }
        )

    baseline_rules = list(
        RoutingRule.objects.select_related(
            "escalation_policy",
            "escalation_policy__team",
            "target_team",
            "target_schedule",
            "target_schedule__team",
            "service_calendar",
            "topology_graph",
        )
        .filter(workspace_id=workspace_id, is_active=True)
        .order_by("is_default", "priority", "id")
    )

    disabled_set = {int(i) for i in (disabled_rule_ids or []) if str(i).isdigit()}
    proposed_rules: list[Any] = [r for r in baseline_rules if r.id not in disabled_set]
    if isinstance(draft_rule, dict) and draft_rule:
        draft_obj = _build_draft_rule_obj(workspace_id, draft_rule)
        if draft_obj.id > 0:
            proposed_rules = [r for r in proposed_rules if r.id != draft_obj.id]
        if draft_obj.is_active:
            proposed_rules.append(draft_obj)

    active_channel_ids = set(
        NotificationChannel.objects.filter(workspace_id=workspace_id, is_active=True).values_list(
            "id", flat=True
        )
    )
    graph_cache: dict[int | None, tuple] = {}

    baseline_metrics, baseline_map = _simulate_ruleset(
        workspace_id,
        baseline_rules,
        samples,
        active_channel_ids=active_channel_ids,
        graph_cache=graph_cache,
    )
    proposed_metrics, proposed_map = _simulate_ruleset(
        workspace_id,
        proposed_rules,
        samples,
        active_channel_ids=active_channel_ids,
        graph_cache=graph_cache,
    )

    coverage["unrouted_baseline"] = baseline_metrics["unrouted_count"]

    changed_samples: list[dict[str, Any]] = []
    for sample in samples:
        aid = sample["alert_id"]
        b = baseline_map[aid]
        p = proposed_map[aid]
        if (
            b["matched"] != p["matched"]
            or b["rule_name"] != p["rule_name"]
            or b["action"] != p["action"]
            or b["owner"] != p["owner"]
            or b["team"] != p["team"]
            or b["cross_team"] != p["cross_team"]
            or b["notify_count"] != p["notify_count"]
        ):
            changed_samples.append(
                {
                    "alert_id": aid,
                    "title": sample["title"],
                    "severity": sample["severity"],
                    "host": sample["host"],
                    "first_fired_at": sample["at_time"].isoformat() if sample["at_time"] else None,
                    "sample_tags": sample["sample_tags"],
                    "baseline": b,
                    "proposed": p,
                }
            )

    return {
        "dry_run": True,
        "persisted": False,
        "window_hours": eff_hours,
        "sample_count": len(samples),
        "coverage": coverage,
        "baseline": baseline_metrics,
        "proposed": proposed_metrics,
        "diff_summary": {
            "incident_delta": proposed_metrics["incident_count"] - baseline_metrics["incident_count"],
            "merged_delta": proposed_metrics["merged_count"] - baseline_metrics["merged_count"],
            "cross_team_merge_delta": (
                proposed_metrics["cross_team_merge_count"] - baseline_metrics["cross_team_merge_count"]
            ),
            "unrouted_delta": proposed_metrics["unrouted_count"] - baseline_metrics["unrouted_count"],
            "notification_delta": (
                proposed_metrics["estimated_notifications"] - baseline_metrics["estimated_notifications"]
            ),
            "changed_samples_count": len(changed_samples),
        },
        "changed_samples": changed_samples[:100],
    }
