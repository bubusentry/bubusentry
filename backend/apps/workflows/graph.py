"""Read-only workflow graph validation, topological compilation, payload normalization & conflict analysis."""
from __future__ import annotations

import heapq
from collections import defaultdict, deque
from typing import Any

from apps.common.matchers import (
    alert_to_matcher_event,
    incident_to_matcher_event,
)

from .models import VALID_WORKFLOW_ACTION_TYPES


class WorkflowGraphError(ValueError):
    """Raised when a Vue Flow workflow graph contains cycles or invalid topology."""


def analyze_workflow_graph(
    nodes_json: list[dict] | None,
    edges_json: list[dict] | None,
) -> dict[str, Any]:
    """
    Validate and topologically compile a Vue Flow graph:
      1. Compute reachable subgraph strictly from trigger node(s) — disconnected actions are never executed.
      2. Detect cycles in the reachable subgraph (raises WorkflowGraphError).
      3. Sort reachable nodes via Kahn's topological sort so merge/join nodes wait for all predecessors.
    """
    nodes = [n for n in (nodes_json or []) if isinstance(n, dict) and n.get("id")]
    edges = [e for e in (edges_json or []) if isinstance(e, dict) and e.get("source") and e.get("target")]
    if not nodes:
        return {"steps": [], "orphan_action_ids": []}

    by_id = {str(n["id"]): n for n in nodes}

    def _node_kind(nid: str) -> str:
        node = by_id[nid]
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        return str(data.get("kind") or node.get("type") or "").strip().lower()

    def _pos_key(nid: str):
        pos = by_id[nid].get("position") or {}
        return (float(pos.get("x") or 0), float(pos.get("y") or 0), nid)

    full_adj: dict[str, list[str]] = defaultdict(list)
    full_indeg: dict[str, int] = {nid: 0 for nid in by_id}
    seen_edges: set[tuple[str, str]] = set()
    for e in edges:
        src, dst = str(e["source"]), str(e["target"])
        if src not in by_id or dst not in by_id:
            continue
        if src == dst:
            raise WorkflowGraphError(f"工作流画布存在自环连线（节点 {src}），请移除后重试。")
        if (src, dst) in seen_edges:
            continue
        seen_edges.add((src, dst))
        full_adj[src].append(dst)
        full_indeg[dst] += 1

    start_ids = [nid for nid in by_id if _node_kind(nid) == "trigger" or nid == "trigger"]
    if not start_ids:
        start_ids = [nid for nid, deg in full_indeg.items() if deg == 0]

    reachable: set[str] = set()
    bfs_q = deque(sorted(start_ids, key=_pos_key))
    while bfs_q:
        cur = bfs_q.popleft()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in full_adj.get(cur, []):
            if nxt not in reachable:
                bfs_q.append(nxt)

    orphan_action_ids = [
        nid
        for nid in sorted(by_id.keys(), key=_pos_key)
        if nid not in reachable and _node_kind(nid) not in ("trigger", "condition")
    ]

    sub_adj: dict[str, list[str]] = defaultdict(list)
    sub_indeg: dict[str, int] = {nid: 0 for nid in reachable}
    for src, dst in seen_edges:
        if src in reachable and dst in reachable:
            sub_adj[src].append(dst)
            sub_indeg[dst] += 1

    heap: list[tuple[float, float, str]] = [(*_pos_key(nid),) for nid, deg in sub_indeg.items() if deg == 0]
    heapq.heapify(heap)
    ordered_ids: list[str] = []
    while heap:
        _, _, cur = heapq.heappop(heap)
        ordered_ids.append(cur)
        for nxt in sub_adj.get(cur, []):
            sub_indeg[nxt] -= 1
            if sub_indeg[nxt] == 0:
                heapq.heappush(heap, _pos_key(nxt))

    if len(ordered_ids) < len(reachable):
        raise WorkflowGraphError("工作流画布存在循环依赖连线，请移除闭环后重试。")

    steps: list[dict[str, Any]] = []
    for nid in ordered_ids:
        node = by_id[nid]
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        node_kind = _node_kind(nid)
        action_type = str(data.get("action_type") or "").strip()
        if node_kind in ("trigger", "condition"):
            continue
        if action_type in VALID_WORKFLOW_ACTION_TYPES:
            steps.append(
                {
                    "id": nid,
                    "type": action_type,
                    "name": str(data.get("label") or action_type)[:80],
                    "config": data.get("config") if isinstance(data.get("config"), dict) else {},
                    "continue_on_error": bool(data.get("continue_on_error", True)),
                }
            )
    return {"steps": steps, "orphan_action_ids": orphan_action_ids}


def compile_steps_from_graph(nodes_json: list[dict] | None, edges_json: list[dict] | None) -> list[dict[str, Any]]:
    """Compile Vue Flow nodes + directed edges into a topologically ordered list of reachable action steps."""
    return analyze_workflow_graph(nodes_json, edges_json)["steps"]


def build_subject_payload(*, alert=None, incident=None, sample: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize an Alert, Incident, or synthetic Dry-Run payload for `evaluate_matchers`."""
    if incident is not None:
        return incident_to_matcher_event(incident)
    if alert is not None:
        return alert_to_matcher_event(alert)
    s = sample if isinstance(sample, dict) else {}
    return {
        "title": str(s.get("title") or ""),
        "description": str(s.get("description") or ""),
        "severity": str(s.get("severity") or "P2"),
        "status": str(s.get("status") or "firing"),
        "host": str(s.get("host") or ""),
        "labels": dict(s.get("labels") or {}) if isinstance(s.get("labels"), dict) else {},
    }


def analyze_automation_conflicts(
    workspace_id: int,
    trigger_event: str,
    steps: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """
    Read-only multi-entry ownership & overlap analysis (S14-03):
    Inspects active workspace policies (RoutingRule, EscalationPolicy, WorkspaceAiSettings, OutboundConnector)
    to warn administrators BEFORE saving when a Response Automation rule overlaps with another entry.
    Never blocks user-declared distinct intents — surfaces explicit source & impact instead.
    """
    from apps.aiops.models import WorkspaceAiSettings
    from apps.incidents.models import RoutingRule
    from apps.notifications.models import NotificationChannel
    from apps.oncall.models import EscalationStep
    from apps.openplatform.models import OutboundConnector

    conflicts: list[dict[str, Any]] = []
    step_list = [s for s in (steps or []) if isinstance(s, dict)]
    if not step_list:
        return conflicts

    outbound_ev = "alert.created" if trigger_event == "alert.ingested" else trigger_event
    ai_cfg = WorkspaceAiSettings.objects.filter(workspace_id=workspace_id).first()
    warroom_rules = list(
        RoutingRule.objects.select_related("auto_warroom_channel")
        .filter(workspace_id=workspace_id, is_active=True, auto_warroom_enabled=True)
        .only("id", "name", "auto_warroom_channel_id", "auto_warroom_channel__name")
    )
    active_connectors = {
        c.id: c
        for c in OutboundConnector.objects.filter(workspace_id=workspace_id, is_active=True).only(
            "id", "name", "subscribed_events"
        )
    }
    esc_steps = list(
        EscalationStep.objects.select_related("policy")
        .filter(policy__workspace_id=workspace_id, policy__is_active=True)
        .only("policy__name", "notify_channel_ids")
    )
    esc_channel_policies: dict[int, list[str]] = defaultdict(list)
    for es in esc_steps:
        for cid in es.notify_channel_ids or []:
            try:
                esc_channel_policies[int(cid)].append(es.policy.name)
            except (TypeError, ValueError):
                continue

    channels_map = {
        ch.id: ch.name
        for ch in NotificationChannel.objects.filter(workspace_id=workspace_id).only("id", "name")
    }

    for idx, st in enumerate(step_list):
        step_no = idx + 1
        atype = str(st.get("type") or "").strip()
        cfg = st.get("config") if isinstance(st.get("config"), dict) else {}

        if atype == "assign_owner" and trigger_event == "incident.created":
            conflicts.append(
                {
                    "code": "assign_owner_after_routing",
                    "severity": "info",
                    "step_index": step_no,
                    "action_type": atype,
                    "source": "聚合与分派路由",
                    "title": f"步骤 #{step_no} 自动指派将在路由初始分派之后执行",
                    "detail": (
                        "路由规则负责故障创建时的初始归并与首次分派；响应自动化中的「自动指派」会在建单提交后异步执行转派。"
                        "若目标与当前负责人/团队一致则幂等跳过；若不一致则会写入转派时间线并通知新负责人。"
                    ),
                }
            )

        elif atype == "launch_warroom" and warroom_rules:
            ch_id = int(cfg["channel_id"]) if str(cfg.get("channel_id") or "").isdigit() else None
            same_ch_rules = [r.name for r in warroom_rules if ch_id and r.auto_warroom_channel_id == ch_id]
            diff_ch_rules = [r.name for r in warroom_rules if not (ch_id and r.auto_warroom_channel_id == ch_id)]
            if same_ch_rules:
                detail = (
                    f"路由规则「{'、'.join(same_ch_rules[:3])}」已开启同渠道自动拉起作战室。"
                    "系统会按故障 ID 串行防重，同渠道已就绪时将幂等复用、不会重复建群或重发欢迎卡。"
                )
            else:
                detail = (
                    f"路由规则「{'、'.join(diff_ch_rules[:3])}」已开启自动拉起作战室（其他渠道）。"
                    "若同时命中同一故障，此步骤会将作战室切换至当前所选渠道并补发开场卡片。"
                )
            conflicts.append(
                {
                    "code": "warroom_routing_overlap",
                    "severity": "warning" if diff_ch_rules and not same_ch_rules else "info",
                    "step_index": step_no,
                    "action_type": atype,
                    "source": "路由自动作战室",
                    "title": f"步骤 #{step_no} 自动拉起作战室与路由规则存在入口重叠",
                    "detail": detail,
                }
            )

        elif atype == "trigger_ai_diagnosis" and ai_cfg is not None:
            overlaps_policy = (
                (trigger_event == "alert.ingested" and ai_cfg.auto_alert_enabled)
                or (trigger_event == "incident.created" and ai_cfg.auto_incident_enabled)
            )
            if overlaps_policy:
                quota_val = 100 if ai_cfg.auto_daily_quota is None else int(ai_cfg.auto_daily_quota)
                cd_val = max(1, int(ai_cfg.auto_cooldown_minutes or 30))
                conflicts.append(
                    {
                        "code": "ai_auto_policy_overlap",
                        "severity": "info",
                        "step_index": step_no,
                        "action_type": atype,
                        "source": "空间 AI 自动研判策略",
                        "title": f"步骤 #{step_no} 触发 AI 研判与空间自动策略存在入口重叠",
                        "detail": (
                            f"当前空间已开启对应事件的内置自动 AI 研判策略。两个入口共享每日配额（{quota_val} 次/天）"
                            f"与同目标冷却（{cd_val} 分钟），同一事件最多放行 1 次自动研判，其余请求记为「已跳过」且不消耗配额。"
                        ),
                    }
                )

        elif atype == "dispatch_outbound":
            conn_id = int(cfg["connector_id"]) if str(cfg.get("connector_id") or "").isdigit() else None
            conn = active_connectors.get(conn_id) if conn_id else None
            if conn and outbound_ev in (conn.subscribed_events or []):
                conflicts.append(
                    {
                        "code": "outbound_subscription_overlap",
                        "severity": "warning",
                        "step_index": step_no,
                        "action_type": atype,
                        "source": f"出站连接器订阅（{conn.name}）",
                        "title": f"步骤 #{step_no} 出站连接器「{conn.name}」已订阅事件 {outbound_ev}",
                        "detail": (
                            f"连接器「{conn.name}」在「出站集成与 OpenAPI」中已启用对 {outbound_ev} 的自动订阅投递。"
                            "同时在此处配置显式出站动作会导致同一事件向该连接器投递 2 次（分别对应订阅出站与自动化出站），请确认是否二选一。"
                        ),
                    }
                )

        elif atype == "send_notification":
            ch_id = int(cfg["channel_id"]) if str(cfg.get("channel_id") or "").isdigit() else None
            if ch_id and ch_id in esc_channel_policies:
                pol_names = list(dict.fromkeys(esc_channel_policies[ch_id]))[:3]
                ch_name = channels_map.get(ch_id, f"渠道 #{ch_id}")
                conflicts.append(
                    {
                        "code": "notification_escalation_overlap",
                        "severity": "warning",
                        "step_index": step_no,
                        "action_type": atype,
                        "source": f"升级策略（{'、'.join(pol_names)}）",
                        "title": f"步骤 #{step_no} 通知渠道「{ch_name}」已被升级策略绑定",
                        "detail": (
                            f"渠道「{ch_name}」同时被启用中的升级策略「{'、'.join(pol_names)}」用于值班派单通知。"
                            "若故障命中该升级策略且触发本自动化，该渠道将分别收到值班派单卡片与本条补充播报。"
                        ),
                    }
                )

    return conflicts
