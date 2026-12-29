"""Multi-business dependency topology engine: per-business views, cross-business shared hubs, BFS correlation & RCA."""
from __future__ import annotations

from collections import deque
from datetime import timedelta
from typing import Any

from django.db.models import Q
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus

from .models import Incident, IncidentStatus, TopologyEdge, TopologyGraph, TopologyRelationType

NodeId = tuple[str, str]


def _norm_node(key: str, val: str) -> NodeId | None:
    k = str(key or "").strip().lower()[:64]
    v = str(val or "").strip()[:128]
    if not k or not v:
        return None
    return (k, v)


def _node_label(node: NodeId) -> str:
    return f"{node[0]}:{node[1]}"


def extract_event_nodes(event_dict: dict[str, Any], known_keys: set[str] | None = None) -> set[NodeId]:
    """Extract candidate topology nodes `(key, value)` from a normalized event dict (`host` + `labels`)."""
    nodes: set[NodeId] = set()
    labels = event_dict.get("labels") if isinstance(event_dict, dict) else {}
    if isinstance(labels, dict):
        for k, v in labels.items():
            if v is None:
                continue
            lk = str(k).strip().lower()
            if known_keys is None or lk in known_keys:
                n = _norm_node(lk, str(v))
                if n:
                    nodes.add(n)
    raw_host_val = event_dict.get("host") if isinstance(event_dict, dict) else ""
    if raw_host_val:
        raw_host = str(raw_host_val).strip()
        host_candidates = [raw_host]
        if raw_host.count(":") == 1:
            h_part, p_part = raw_host.rsplit(":", 1)
            if h_part and p_part.isdigit():
                host_candidates.append(h_part)
        for h_val in host_candidates:
            if known_keys is None or "host" in known_keys:
                n = _norm_node("host", h_val)
                if n:
                    nodes.add(n)
            if known_keys is None or "instance" in known_keys:
                n = _norm_node("instance", h_val)
                if n:
                    nodes.add(n)
    return nodes


def extract_alert_nodes(alert: Alert, known_keys: set[str] | None = None) -> set[NodeId]:
    """Extract candidate topology nodes `(key, value)` from an Alert's host & labels_json."""
    return extract_event_nodes(
        {"host": alert.host, "labels": alert.labels_json or {}},
        known_keys=known_keys,
    )


def _load_workspace_graph(
    workspace_id: int,
    graph_id: int | None = None,
) -> tuple[
    list[TopologyEdge],
    dict[NodeId, list[tuple[NodeId, TopologyEdge]]],
    dict[NodeId, list[tuple[NodeId, TopologyEdge]]],
    set[str],
    dict[NodeId, list[dict[str, Any]]],
]:
    """
    Load active topology edges for a workspace (optionally filtered to a single business `graph_id`).
    Also returns `node_graphs_map` across ALL active graphs in the workspace so shared cross-business
    hubs (e.g. 清结算 shared by 收单 & 商户) are always discoverable.
    """
    all_active_edges = list(
        TopologyEdge.objects.select_related("graph")
        .filter(workspace_id=workspace_id, is_active=True)
        .filter(Q(graph__isnull=True) | Q(graph__is_active=True))
    )

    node_graphs_seen: dict[NodeId, dict[int, dict[str, Any]]] = {}
    for e in all_active_edges:
        if e.graph_id and e.graph:
            g_meta = {
                "id": e.graph_id,
                "name": e.graph.name,
                "business_domain": e.graph.business_domain or "",
            }
            for raw_k, raw_v in (
                (e.upstream_key, e.upstream_value),
                (e.downstream_key, e.downstream_value),
            ):
                n = _norm_node(raw_k, raw_v)
                if n:
                    node_graphs_seen.setdefault(n, {})[e.graph_id] = g_meta

    node_graphs_map: dict[NodeId, list[dict[str, Any]]] = {
        n: list(gdict.values()) for n, gdict in node_graphs_seen.items()
    }

    if graph_id is None:
        edges = all_active_edges
    elif graph_id == 0:
        edges = [e for e in all_active_edges if e.graph_id is None]
    else:
        edges = [e for e in all_active_edges if e.graph_id == graph_id]

    downstream_adj: dict[NodeId, list[tuple[NodeId, TopologyEdge]]] = {}
    upstream_adj: dict[NodeId, list[tuple[NodeId, TopologyEdge]]] = {}
    known_keys: set[str] = set()
    for e in edges:
        u = _norm_node(e.upstream_key, e.upstream_value)
        d = _norm_node(e.downstream_key, e.downstream_value)
        if not u or not d:
            continue
        known_keys.add(u[0])
        known_keys.add(d[0])
        downstream_adj.setdefault(u, []).append((d, e))
        upstream_adj.setdefault(d, []).append((u, e))
    return edges, downstream_adj, upstream_adj, known_keys, node_graphs_map


def _bfs_reachable(
    start_nodes: set[NodeId],
    downstream_adj: dict[NodeId, list[tuple[NodeId, TopologyEdge]]],
    upstream_adj: dict[NodeId, list[tuple[NodeId, TopologyEdge]]],
    max_hops: int,
) -> dict[NodeId, list[str]]:
    """Bounded undirected BFS returning `{node: path_description_list}` within `max_hops`."""
    max_hops = max(1, min(int(max_hops or 2), 3))
    visited: dict[NodeId, list[str]] = {n: [_node_label(n)] for n in start_nodes}
    queue: deque[tuple[NodeId, int, list[str]]] = deque((n, 0, [_node_label(n)]) for n in start_nodes)

    while queue:
        curr, depth, path = queue.popleft()
        if depth >= max_hops:
            continue
        for nxt, edge in downstream_adj.get(curr, []):
            if nxt not in visited:
                new_path = path + [f"--({edge.relation_type})-->", _node_label(nxt)]
                visited[nxt] = new_path
                queue.append((nxt, depth + 1, new_path))
        for nxt, edge in upstream_adj.get(curr, []):
            if nxt not in visited:
                new_path = path + [f"<--({edge.relation_type})--", _node_label(nxt)]
                visited[nxt] = new_path
                queue.append((nxt, depth + 1, new_path))
    return visited


def find_topology_correlated_incident_for_event(
    workspace_id: int,
    event_dict: dict[str, Any],
    *,
    exclude_alert_id: int | None = None,
    max_hops: int = 2,
    window_minutes: int = 15,
    graph_id: int | None = None,
    now=None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """
    Shared read-only topology correlation finder used by BOTH live routing and routing preview (S14-04).
    Returns `(best_match_or_none, diagnostics_dict)` with explicit reasons when no correlation occurs.
    """
    eff_hops = max(1, min(int(max_hops or 2), 3))
    eff_window = max(1, int(window_minutes or 15))
    graph_name = ""
    if graph_id:
        g_obj = TopologyGraph.objects.filter(workspace_id=workspace_id, pk=graph_id).only("name").first()
        graph_name = g_obj.name if g_obj else f"拓扑 #{graph_id}"

    diag: dict[str, Any] = {
        "checked": True,
        "matched": False,
        "max_hops": eff_hops,
        "window_minutes": eff_window,
        "graph_id": graph_id,
        "graph_name": graph_name,
        "edge_count": 0,
        "matched_event_nodes": [],
        "path": "",
        "hops": None,
        "source_node": "",
        "matched_node": "",
        "candidates": [],
        "reason": "",
    }

    edges, downstream_adj, upstream_adj, known_keys, _ = _load_workspace_graph(
        workspace_id, graph_id=graph_id
    )
    diag["edge_count"] = len(edges)
    if not edges:
        diag["reason"] = (
            f"指定业务拓扑「{graph_name}」暂无启用的依赖边"
            if graph_name
            else "当前空间尚未配置启用的依赖拓扑边"
        )
        return None, diag

    graph_nodes = set(downstream_adj) | set(upstream_adj)
    alert_nodes = extract_event_nodes(event_dict, known_keys=known_keys) & graph_nodes
    diag["matched_event_nodes"] = sorted(_node_label(n) for n in alert_nodes)
    if not alert_nodes:
        diag["reason"] = "事件主机与标签未命中依赖拓扑中的任何节点，无法进行拓扑关联"
        return None, diag

    reachable = _bfs_reachable(alert_nodes, downstream_adj, upstream_adj, max_hops=eff_hops)
    if not reachable:
        diag["reason"] = f"在 {eff_hops} 跳范围内未发现可达拓扑邻接节点"
        return None, diag

    now = now or timezone.now()
    cutoff = now - timedelta(minutes=eff_window)
    open_incidents = list(
        Incident.objects.select_related("routing_rule", "escalation_policy", "team", "assignee")
        .filter(workspace_id=workspace_id, triggered_at__gte=cutoff)
        .exclude(status=IncidentStatus.RESOLVED)
        .order_by("-triggered_at")[:50]
    )
    if not open_incidents:
        diag["reason"] = f"近 {eff_window} 分钟内无未解决的活跃故障单可关联"
        return None, diag

    inc_ids = [inc.id for inc in open_incidents]
    inc_map = {inc.id: inc for inc in open_incidents}
    inc_alerts_qs = Alert.objects.filter(workspace_id=workspace_id, incident_id__in=inc_ids)
    if exclude_alert_id:
        inc_alerts_qs = inc_alerts_qs.exclude(pk=exclude_alert_id)
    inc_alerts = list(inc_alerts_qs.only("id", "incident_id", "host", "labels_json", "last_fired_at"))

    best_per_incident: dict[int, dict[str, Any]] = {}
    for cand in inc_alerts:
        cand_nodes = extract_alert_nodes(cand, known_keys=known_keys)
        for cn in cand_nodes:
            if cn in reachable:
                path_tokens = reachable[cn]
                hop_count = len(path_tokens) // 2
                prev = best_per_incident.get(cand.incident_id)
                if prev is None or hop_count < prev["hops"]:
                    best_per_incident[cand.incident_id] = {
                        "incident": inc_map[cand.incident_id],
                        "path": " ".join(path_tokens),
                        "hops": hop_count,
                        "matched_node": _node_label(cn),
                        "source_node": path_tokens[0],
                    }

    if not best_per_incident:
        diag["reason"] = f"近 {eff_window} 分钟活跃故障单均不在 {eff_hops} 跳拓扑可达范围内"
        return None, diag

    sorted_matches = sorted(
        best_per_incident.values(),
        key=lambda m: (
            m["hops"],
            -(m["incident"].triggered_at.timestamp() if m["incident"].triggered_at else 0.0),
            m["incident"].id,
        ),
    )
    diag["candidates"] = [
        {
            "incident_id": m["incident"].id,
            "incident_no": m["incident"].incident_no,
            "title": m["incident"].title,
            "severity": m["incident"].severity,
            "status": m["incident"].status,
            "hops": m["hops"],
            "path": m["path"],
            "source_node": m["source_node"],
            "matched_node": m["matched_node"],
            "team": m["incident"].team.name if m["incident"].team else "",
            "assignee": (
                (getattr(m["incident"].assignee, "name", "") or m["incident"].assignee.username)
                if m["incident"].assignee
                else ""
            ),
            "routing_rule_id": m["incident"].routing_rule_id,
            "routing_rule_name": m["incident"].routing_rule.name if m["incident"].routing_rule else "",
        }
        for m in sorted_matches[:5]
    ]

    best_match = sorted_matches[0]
    target_inc = best_match["incident"]
    diag.update(
        {
            "matched": True,
            "path": best_match["path"],
            "hops": best_match["hops"],
            "source_node": best_match["source_node"],
            "matched_node": best_match["matched_node"],
            "reason": (
                f"在 {best_match['hops']} 跳内命中活跃故障 {target_inc.incident_no}"
                f"（路径：{best_match['path']}）"
            ),
        }
    )
    return best_match, diag


def find_topology_correlated_incident(
    alert: Alert,
    *,
    max_hops: int = 2,
    window_minutes: int = 15,
    graph_id: int | None = None,
    now=None,
) -> dict[str, Any] | None:
    """
    Find an open Incident in the same workspace whose linked active alerts are within `max_hops`
    of `alert` in either a specific business `graph_id` or the cross-business merged graph.
    """
    match, _ = find_topology_correlated_incident_for_event(
        alert.workspace_id,
        {"host": alert.host, "labels": alert.labels_json or {}},
        exclude_alert_id=alert.id,
        max_hops=max_hops,
        window_minutes=window_minutes,
        graph_id=graph_id,
        now=now,
    )
    return match


def build_incident_topology_summary(incident: Incident, max_hops: int = 2) -> dict[str, Any]:
    """
    Build a structured dependency subgraph + suspected root-cause node list + impacted business graphs
    for an Incident (cross-business blast radius ready).
    """
    edges, downstream_adj, upstream_adj, known_keys, node_graphs_map = _load_workspace_graph(
        incident.workspace_id, graph_id=None
    )
    linked_alerts = list(
        Alert.objects.filter(incident=incident).only("id", "title", "severity", "status", "host", "labels_json")
    )
    if not edges or not linked_alerts:
        return {
            "has_topology": False,
            "nodes": [],
            "edges": [],
            "root_cause_nodes": [],
            "affected_graphs": [],
            "summary_text": "",
        }

    graph_nodes = set(downstream_adj) | set(upstream_adj)
    affected_nodes: dict[NodeId, list[dict[str, Any]]] = {}
    for a in linked_alerts:
        for n in extract_alert_nodes(a, known_keys=known_keys) & graph_nodes:
            affected_nodes.setdefault(n, []).append(
                {"id": a.id, "title": a.title, "severity": a.severity, "status": a.status}
            )

    if not affected_nodes:
        return {
            "has_topology": False,
            "nodes": [],
            "edges": [],
            "root_cause_nodes": [],
            "affected_graphs": [],
            "summary_text": "",
        }

    # Expand 1 hop around affected nodes so on-call sees immediate upstream/downstream context
    neighborhood = set(_bfs_reachable(set(affected_nodes.keys()), downstream_adj, upstream_adj, max_hops=1).keys())

    sub_edges: list[dict[str, Any]] = []
    seen_edge_sig: set[tuple[str, str, str, int | None]] = set()
    affected_graphs_map: dict[int, dict[str, Any]] = {}

    for n in affected_nodes:
        for gm in node_graphs_map.get(n, []):
            affected_graphs_map[gm["id"]] = gm

    for e in edges:
        u = _norm_node(e.upstream_key, e.upstream_value)
        d = _norm_node(e.downstream_key, e.downstream_value)
        if not u or not d:
            continue
        if u in neighborhood and d in neighborhood:
            sig = (_node_label(u), _node_label(d), e.relation_type, e.graph_id)
            if sig not in seen_edge_sig:
                seen_edge_sig.add(sig)
                sub_edges.append(
                    {
                        "id": e.id,
                        "upstream": _node_label(u),
                        "downstream": _node_label(d),
                        "relation_type": e.relation_type,
                        "relation_label": e.get_relation_type_display(),
                        "graph_id": e.graph_id,
                        "graph_name": e.graph.name if e.graph else "",
                        "source": e.source,
                    }
                )

    # Directed multi-hop ancestor check so 2~3 hop downstream alerts (even when an
    # intermediate hop did not fire) are not misclassified as root causes.
    rca_hops = max(1, min(int(max_hops or 2), 3))
    affected_has_affected_upstream: set[NodeId] = set()
    for src in affected_nodes:
        seen_down: set[NodeId] = {src}
        q: deque[tuple[NodeId, int]] = deque([(src, 0)])
        while q:
            curr, depth = q.popleft()
            if depth >= rca_hops:
                continue
            for nxt, _ in downstream_adj.get(curr, []):
                if nxt not in seen_down:
                    seen_down.add(nxt)
                    if nxt in affected_nodes:
                        affected_has_affected_upstream.add(nxt)
                    q.append((nxt, depth + 1))

    root_cause_set = {n for n in affected_nodes if n not in affected_has_affected_upstream}
    if not root_cause_set:
        root_cause_set = set(affected_nodes)
    nodes_out: list[dict[str, Any]] = []
    for n in sorted(neighborhood):
        n_alerts = affected_nodes.get(n, [])
        n_graphs = node_graphs_map.get(n, [])
        nodes_out.append(
            {
                "id": _node_label(n),
                "key": n[0],
                "value": n[1],
                "is_affected": bool(n_alerts),
                "is_root_cause": n in root_cause_set,
                "alert_count": len(n_alerts),
                "alerts": n_alerts[:5],
                "graphs": n_graphs,
                "is_shared_hub": len(n_graphs) > 1,
            }
        )

    root_cause_labels = sorted(_node_label(n) for n in root_cause_set)
    affected_graphs = list(affected_graphs_map.values())
    affected_graph_names = [g["name"] for g in affected_graphs]
    chain_desc = "; ".join(f"{e['upstream']} -[{e['relation_type']}]-> {e['downstream']}" for e in sub_edges[:10])
    biz_part = f"波及业务拓扑({len(affected_graph_names)}条): {', '.join(affected_graph_names)}；" if affected_graph_names else ""
    summary_text = (
        f"疑似根因上游节点: {', '.join(root_cause_labels) or '无'}；"
        f"{biz_part}"
        f"涉及受影响节点 {len(affected_nodes)} 个；"
        f"关联依赖链路: {chain_desc or '无直接依赖边'}"
    )
    return {
        "has_topology": True,
        "nodes": nodes_out,
        "edges": sub_edges,
        "root_cause_nodes": root_cause_labels,
        "affected_graphs": affected_graphs,
        "summary_text": summary_text,
    }


def build_workspace_topology_graph(workspace_id: int, graph_id: int | None = None) -> dict[str, Any]:
    """
    Return visual topology graph for either a specific business `graph_id` or the cross-business merged view.
    Every node includes `graphs` and `shared_graphs` (other business lines sharing the same node, e.g. 清结算),
    plus real-time firing alert counts overlaid.
    """
    edges, _, _, known_keys, node_graphs_map = _load_workspace_graph(workspace_id, graph_id=graph_id)
    node_map: dict[NodeId, dict[str, Any]] = {}
    edge_dedup: dict[tuple[str, str, str], dict[str, Any]] = {}

    for e in edges:
        u = _norm_node(e.upstream_key, e.upstream_value)
        d = _norm_node(e.downstream_key, e.downstream_value)
        if not u or not d:
            continue
        for n in (u, d):
            if n not in node_map:
                all_g = node_graphs_map.get(n, [])
                other_g = [g for g in all_g if graph_id is None or g["id"] != graph_id]
                node_map[n] = {
                    "id": _node_label(n),
                    "key": n[0],
                    "value": n[1],
                    "firing_alerts": 0,
                    "active_incidents": [],
                    "in_degree": 0,
                    "out_degree": 0,
                    "graphs": all_g,
                    "shared_graphs": other_g if graph_id is not None else (all_g if len(all_g) > 1 else []),
                    "is_shared_hub": len(all_g) > 1,
                }

        u_lbl = _node_label(u)
        d_lbl = _node_label(d)
        sig = (u_lbl, d_lbl, e.relation_type)
        g_name = e.graph.name if e.graph else ""
        if sig not in edge_dedup:
            node_map[u]["out_degree"] += 1
            node_map[d]["in_degree"] += 1
            edge_dedup[sig] = {
                "id": e.id,
                "upstream": u_lbl,
                "downstream": d_lbl,
                "upstream_key": e.upstream_key,
                "upstream_value": e.upstream_value,
                "downstream_key": e.downstream_key,
                "downstream_value": e.downstream_value,
                "relation_type": e.relation_type,
                "relation_label": e.get_relation_type_display(),
                "source": e.source,
                "description": e.description,
                "graph_id": e.graph_id,
                "graph_names": [g_name] if g_name else [],
            }
        elif g_name and g_name not in edge_dedup[sig]["graph_names"]:
            edge_dedup[sig]["graph_names"].append(g_name)

    if node_map:
        sev_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}
        node_incidents: dict[NodeId, dict[int, dict[str, Any]]] = {}
        firing_alerts = (
            Alert.objects.select_related("incident")
            .filter(
                workspace_id=workspace_id,
                status=AlertStatus.FIRING,
            )
            .exclude(handling_status=AlertHandlingStatus.CLOSED)
            .only(
                "id",
                "host",
                "labels_json",
                "incident_id",
                "incident__id",
                "incident__incident_no",
                "incident__title",
                "incident__severity",
                "incident__status",
            )[:500]
        )
        for a in firing_alerts:
            inc = a.incident if a.incident_id and a.incident and a.incident.status != IncidentStatus.RESOLVED else None
            for n in extract_alert_nodes(a, known_keys=known_keys):
                if n in node_map:
                    node_map[n]["firing_alerts"] += 1
                    if inc is not None:
                        node_incidents.setdefault(n, {})[inc.id] = {
                            "id": inc.id,
                            "incident_no": inc.incident_no,
                            "title": inc.title,
                            "severity": inc.severity,
                            "status": inc.status,
                        }
        for n, inc_dict in node_incidents.items():
            node_map[n]["active_incidents"] = sorted(
                inc_dict.values(),
                key=lambda item: (sev_order.get(item["severity"], 9), -item["id"]),
            )[:5]

    return {
        "graph_id": graph_id,
        "nodes": list(node_map.values()),
        "edges": list(edge_dedup.values()),
    }


def compute_graph_firing_counts(workspace_id: int) -> dict[int, int]:
    """Compute active firing alert counts per TopologyGraph ID for the sidebar business directory."""
    edges = list(
        TopologyEdge.objects.filter(workspace_id=workspace_id, is_active=True, graph_id__isnull=False).only(
            "graph_id", "upstream_key", "upstream_value", "downstream_key", "downstream_value"
        )
    )
    if not edges:
        return {}
    node_to_graphs: dict[NodeId, set[int]] = {}
    known_keys: set[str] = set()
    for e in edges:
        for k, v in ((e.upstream_key, e.upstream_value), (e.downstream_key, e.downstream_value)):
            n = _norm_node(k, v)
            if n:
                known_keys.add(n[0])
                node_to_graphs.setdefault(n, set()).add(e.graph_id)

    counts: dict[int, int] = {}
    firing_alerts = Alert.objects.filter(
        workspace_id=workspace_id, status=AlertStatus.FIRING
    ).exclude(handling_status=AlertHandlingStatus.CLOSED).only("id", "host", "labels_json")[:500]
    for a in firing_alerts:
        matched_gids: set[int] = set()
        for n in extract_alert_nodes(a, known_keys=known_keys):
            matched_gids.update(node_to_graphs.get(n, set()))
        for gid in matched_gids:
            counts[gid] = counts.get(gid, 0) + 1
    return counts


def _parse_dep_token(raw: str, default_key: str = "service") -> NodeId | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if ":" in text:
        k, v = text.split(":", 1)
        return _norm_node(k, v)
    return _norm_node(default_key, text)


def sync_topology_from_cmdb(
    workspace_id: int,
    source_id: int | None = None,
    graph_id: int | None = None,
) -> dict[str, Any]:
    """Derive editable TopologyEdges (`source='cmdb'`) from cached CMDB assets into target or default CMDB graph."""
    from apps.enrichments.models import CmdbAsset

    qs = CmdbAsset.objects.filter(workspace_id=workspace_id, is_stale=False)
    if source_id is not None:
        qs = qs.filter(source_id=source_id)

    target_graph = None
    if graph_id is not None:
        target_graph = TopologyGraph.objects.filter(workspace_id=workspace_id, pk=graph_id).first()
    if target_graph is None and qs.exists():
        target_graph, _ = TopologyGraph.objects.get_or_create(
            workspace_id=workspace_id,
            name="CMDB 自动推导拓扑",
            defaults={
                "business_domain": "CMDB 资产",
                "description": "由本地同步的 CMDB 资产关系自动推导生成，可自由编辑或拆分至各业务拓扑。",
                "sort_order": 900,
            },
        )

    created = 0
    updated = 0
    scanned = 0

    def _upsert_edge(up: NodeId, down: NodeId, rel: str, desc: str):
        nonlocal created, updated
        if up == down:
            return
        obj, was_created = TopologyEdge.objects.get_or_create(
            workspace_id=workspace_id,
            graph=target_graph,
            upstream_key=up[0],
            upstream_value=up[1],
            downstream_key=down[0],
            downstream_value=down[1],
            defaults={
                "relation_type": rel,
                "source": "cmdb",
                "description": desc[:255],
                "is_active": True,
            },
        )
        if was_created:
            created += 1
        elif obj.source == "cmdb" and (obj.relation_type != rel or obj.description != desc[:255]):
            obj.relation_type = rel
            obj.description = desc[:255]
            obj.save(update_fields=["relation_type", "description", "updated_at"])
            updated += 1

    for asset in qs.iterator():
        scanned += 1
        attrs = asset.attributes if isinstance(asset.attributes, dict) else {}
        mapped = asset.mapped_labels if isinstance(asset.mapped_labels, dict) else {}
        merged = {**attrs, **mapped}

        host_val = str(asset.primary_ip or asset.hostname or asset.name or "").strip()
        service_val = str(
            merged.get("service")
            or merged.get("app")
            or merged.get("cmdb_app")
            or merged.get("application")
            or ""
        ).strip()
        cluster_val = str(merged.get("cluster") or merged.get("cmdb_cluster") or "").strip()

        host_node = _norm_node("host", host_val) if host_val else None
        service_node = _norm_node("service", service_val) if service_val else None
        cluster_node = _norm_node("cluster", cluster_val) if cluster_val else None

        if host_node and service_node:
            _upsert_edge(
                host_node,
                service_node,
                TopologyRelationType.HOSTED_ON,
                f"由 CMDB 资产「{asset.name}」推导",
            )
        if cluster_node and host_node:
            _upsert_edge(
                cluster_node,
                host_node,
                TopologyRelationType.CONTAINS,
                f"由 CMDB 资产「{asset.name}」推导",
            )
        elif cluster_node and service_node:
            _upsert_edge(
                cluster_node,
                service_node,
                TopologyRelationType.CONTAINS,
                f"由 CMDB 资产「{asset.name}」推导",
            )

        down_target = service_node or host_node
        if down_target:
            for dep_key in ("depends_on", "upstream", "upstream_services"):
                raw_deps = attrs.get(dep_key) or mapped.get(dep_key)
                if not raw_deps:
                    continue
                items = raw_deps if isinstance(raw_deps, list) else str(raw_deps).split(",")
                for item in items:
                    up_node = _parse_dep_token(str(item), default_key="service")
                    if up_node:
                        _upsert_edge(
                            up_node,
                            down_target,
                            TopologyRelationType.DEPENDS_ON,
                            f"由 CMDB 资产「{asset.name}」.{dep_key} 推导",
                        )

    return {
        "graph_id": target_graph.id if target_graph else None,
        "graph_name": target_graph.name if target_graph else "",
        "scanned_assets": scanned,
        "created": created,
        "updated": updated,
    }
