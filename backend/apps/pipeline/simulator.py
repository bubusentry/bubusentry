"""
End-to-End Read-Only Alert Pipeline Simulator (S20-01).

Reuses the exact production evaluation logic across all 7 stages with ZERO database
mutations, ZERO outbound notifications, and ZERO analytics/SLA pollution:
  1. Adapter unpack & field/regex normalization (`run_mapping_pipeline` / `Alert` / direct event)
  2. Label enrichment (StaticTable + synced CMDB + optional read-only HTTP probe) & `TagRule`
  3. Noise reduction (`DropRule` -> `SilenceRule` -> `InhibitRule`)
  4. Routing & topology correlation (`preview_routing_decision` / `match_routing_rule`)
  5. On-Call / Escalation recipient resolution & per-channel preference / IM identity binding check
  6. Platform-agnostic rich card preview (`build_incident_card_spec` on in-memory proxy)

Design invariants (AGENTS.md Rules 1, 3, 4, 6, 7, 8, 11):
  - 100% same decision code as production execution; never forks parallel rule logic.
  - Strict workspace isolation and sanitized read-only projections (zero secrets/tokens leaked).
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import time
from typing import Any

from django.utils import timezone

from apps.alerts.drop import match_drop_rule
from apps.alerts.inhibit import match_inhibit_rule
from apps.alerts.models import Alert, AlertStatus
from apps.alerts.silence import match_silence_rule
from apps.enrichments.engine import run_enrichment, run_tag_rules
from apps.incidents.models import Incident, IncidentStatus, RoutingRule, RoutingTargetType
from apps.incidents.routing_decision import (
    match_routing_rule,
    preview_routing_decision,
    resolve_routing_rule_targets,
)
from apps.integrations.adapters import adapter_registry
from apps.integrations.mapping import execute_mapping, merge_mapping_config, validate_mapping_config
from apps.integrations.headers import prepare_adapter_headers
from apps.notifications.card_spec import (
    CardAiSummary,
    CardChangeSummary,
    CardWarRoomSummary,
    _build_allowed_actions,
    _extract_cmdb_summary,
    _find_recent_change,
    build_incident_card_spec,
    resolve_card_policy,
)
from apps.notifications.models import NotificationChannel, get_users_external_id_map
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.preferences import filter_recipients_by_preferences
from apps.workspace.models import Workspace

MAX_SIMULATED_EVENTS = 20


def _user_label(user) -> str:
    if not user:
        return ""
    return str(getattr(user, "name", "") or getattr(user, "username", "") or f"User#{getattr(user, 'id', '')}")


class _SimulatedIncidentProxy:
    """Pure in-memory Incident stand-in for `build_incident_card_spec` (zero DB writes)."""

    def __init__(
        self,
        *,
        workspace: Workspace,
        title: str,
        description: str = "",
        severity: str,
        status: str,
        labels_json: dict[str, Any],
        assignee=None,
        team=None,
        alert_count: int = 1,
        now=None,
    ):
        self.pk = None
        self.id = 0
        self.workspace_id = workspace.id
        self.workspace = workspace
        self.incident_no = "INC-SIM-PREVIEW"
        self.title = title[:255]
        self.description = description
        self.severity = severity
        self.status = status
        self.labels_json = dict(labels_json or {})
        self.assignee = assignee
        self.team = team
        self.alert_count = alert_count
        self.triggered_at = now or timezone.now()
        self.updated_at = self.triggered_at
        self.resolved_at = None
        self.mtta_seconds = None
        self.mttr_seconds = None
        self.snoozed_until = None

    def get_status_display(self) -> str:
        return str(dict(IncidentStatus.choices).get(self.status, self.status))


def _evaluate_channels_and_card_preview(
    workspace: Workspace,
    *,
    normalized: dict[str, Any],
    rule: RoutingRule | None,
    routing_preview: dict[str, Any] | None,
    now,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Evaluate Stage 5 (On-Call/Recipients/Preferences/IM identity check) & Stage 6 (Card Preview)."""
    if rule is None or routing_preview is None:
        return {
            "evaluated": False,
            "reason": "未命中任何启用的路由规则，告警将停留在实时告警台",
            "primary_assignee": "",
            "team": "",
            "recipients": [],
            "channels": [],
            "deliverable_channel_count": 0,
            "warnings": [],
        }, None

    decision = str(routing_preview.get("predicted_action") or "")
    notif_impact = routing_preview.get("notification_impact") or {}
    will_notify_by_route = bool(notif_impact.get("will_notify"))
    route_skip_reason = str(notif_impact.get("skipped_reason") or "")
    target_inc_ref = routing_preview.get("target_incident")
    live_inc: Incident | None = None
    if isinstance(target_inc_ref, dict) and target_inc_ref.get("id"):
        live_inc = (
            Incident.objects.select_related("workspace", "assignee", "team", "routing_rule", "escalation_policy")
            .filter(workspace_id=workspace.id, pk=int(target_inc_ref["id"]))
            .first()
        )

    # S20-R05: When merging into an existing incident without cross-team dual notify, reuse the exact
    # shared group-summary target resolver so reassigned owners and channels match production 100%.
    use_existing_route = bool(
        live_inc is not None
        and decision in ("merge_by_group_key", "merge_by_topology")
        and not routing_preview.get("notify_both_teams")
    )
    eval_rule = (
        live_inc.routing_rule
        if (use_existing_route and live_inc is not None and live_inc.routing_rule is not None)
        else rule
    )
    if use_existing_route and live_inc is not None:
        from .dispatch_service import resolve_incident_group_summary_targets

        recipients, channel_ids = resolve_incident_group_summary_targets(live_inc)
        primary = live_inc.assignee
        team = live_inc.team or (eval_rule.target_team if eval_rule else None)
    else:
        primary, team, recipients, channel_ids = resolve_routing_rule_targets(eval_rule)

    policy_inactive = bool(
        eval_rule.target_type == RoutingTargetType.ESCALATION_POLICY
        and eval_rule.escalation_policy
        and not eval_rule.escalation_policy.is_active
    )

    # Load all referenced channels (active & inactive) within this workspace only
    unique_cids = list(dict.fromkeys(channel_ids))
    channel_map = {
        c.id: c
        for c in NotificationChannel.objects.filter(workspace_id=workspace.id, id__in=unique_cids)
    }

    sev = str(normalized.get("severity") or "P2").upper()
    channel_results: list[dict[str, Any]] = []
    warnings: list[str] = []
    deliverable_count = 0
    preview_channel_id: int | None = None
    preview_channel_name = ""
    preview_channel_cfg: dict[str, Any] | None = None
    preview_channel_caps: set[str] | None = None

    for cid in unique_cids:
        ch = channel_map.get(cid)
        if ch is None:
            warnings.append(f"规则引用的通知渠道 #{cid} 不存在或不属于当前空间")
            channel_results.append(
                {
                    "channel_id": cid,
                    "channel_name": f"#{cid}",
                    "channel_type": "",
                    "is_active": False,
                    "will_deliver": False,
                    "allowed_recipients": [],
                    "skipped_by_preferences": [],
                    "missing_external_identities": [],
                    "skip_reason": "通知渠道不存在或不属于当前协作空间",
                }
            )
            continue

        plugin = channel_plugin_registry.get_or_none(ch.channel_type)
        ch_cfg = ch.get_decrypted_config()
        caps = set(plugin.manifest.capabilities) if plugin is not None else set()

        if not ch.is_active:
            warnings.append(f"通知渠道「{ch.name}」已停用，不会外发通知")
            channel_results.append(
                {
                    "channel_id": ch.id,
                    "channel_name": ch.name,
                    "channel_type": ch.channel_type,
                    "is_active": False,
                    "will_deliver": False,
                    "allowed_recipients": [],
                    "skipped_by_preferences": [],
                    "missing_external_identities": [],
                    "skip_reason": "通知渠道已停用",
                }
            )
            continue

        if preview_channel_cfg is None:
            preview_channel_id = ch.id
            preview_channel_name = ch.name
            preview_channel_cfg = ch_cfg
            preview_channel_caps = caps

        allowed_users, skipped_prefs = filter_recipients_by_preferences(
            recipients,
            channel_type=ch.channel_type,
            severity=sev,
            workspace_id=workspace.id,
            now=now,
        )

        # Check IM external identity binding without ever exposing raw external_user_id
        missing_identities: list[str] = []
        ident_provider = plugin.identity_provider() if plugin is not None else ""
        if ident_provider and allowed_users:
            allowed_uids = [u.id for u in allowed_users if getattr(u, "id", None) is not None]
            ext_map = get_users_external_id_map(allowed_uids, ident_provider)
            for u in allowed_users:
                if not str(ext_map.get(u.id) or "").strip():
                    missing_identities.append(_user_label(u))
            if missing_identities:
                warnings.append(
                    f"渠道「{ch.name}」有 {len(missing_identities)} 名目标接收人未绑定 {ident_provider} 外部身份："
                    + "、".join(missing_identities[:5])
                )

        ch_skip_reason = ""
        will_deliver = True
        if policy_inactive:
            will_deliver = False
            ch_skip_reason = f"绑定的升级策略「{eval_rule.escalation_policy.name}」已停用"
        elif not will_notify_by_route:
            will_deliver = False
            ch_skip_reason = route_skip_reason or "当前归并/路由策略不触发首轮派单通知"
        elif recipients and not allowed_users and skipped_prefs:
            will_deliver = False
            ch_skip_reason = "全部接收人均受个人通知偏好或免打扰时段过滤"
        elif decision in ("merge_by_group_key", "merge_by_topology") and not routing_preview.get("notify_both_teams"):
            ch_skip_reason = "并入已有故障：仅在规则配置了增量汇总间隔时发送增量摘要"

        if will_deliver:
            deliverable_count += 1

        channel_results.append(
            {
                "channel_id": ch.id,
                "channel_name": ch.name,
                "channel_type": ch.channel_type,
                "is_active": True,
                "will_deliver": will_deliver,
                "allowed_recipients": [_user_label(u) for u in allowed_users],
                "skipped_by_preferences": skipped_prefs,
                "missing_external_identities": missing_identities,
                "identity_provider": ident_provider,
                "skip_reason": ch_skip_reason,
            }
        )

    if not unique_cids:
        warnings.append("当前命中路由规则及关联排班/升级策略未配置任何通知渠道")
    if policy_inactive:
        warnings.append(f"绑定的升级策略「{eval_rule.escalation_policy.name}」已停用，将跳过自动派单")

    # Stage 6: Build platform-agnostic rich IncidentCardSpec preview (100% read-only)
    card_preview: dict[str, Any] | None = None
    if live_inc is not None:
        spec = build_incident_card_spec(
            live_inc,
            channel_config=preview_channel_cfg,
            capabilities=preview_channel_caps,
            now=now,
        )
        card_preview = _serialize_card_preview(
            spec,
            is_existing_incident=True,
            preview_channel_id=preview_channel_id,
            preview_channel_name=preview_channel_name,
        )

    if card_preview is None:
        eff_policy = resolve_card_policy(workspace.settings, preview_channel_cfg)
        proxy = _SimulatedIncidentProxy(
            workspace=workspace,
            title=str(normalized.get("title") or "Untitled Alert"),
            description=str(normalized.get("description") or ""),
            severity=sev,
            status=IncidentStatus.TRIGGERED,
            labels_json=dict(normalized.get("labels") or {}),
            assignee=primary,
            team=team,
            alert_count=1,
            now=now,
        )
        recent_change = (
            _find_recent_change(proxy, window_minutes=eff_policy["change_window_minutes"], now=now)
            if eff_policy["show_recent_change"]
            else None
        )
        cmdb_summary = (
            _extract_cmdb_summary(proxy.labels_json)
            if eff_policy["show_cmdb_summary"]
            else {}
        )
        actions = _build_allowed_actions(
            proxy,
            enabled_actions=eff_policy["enabled_actions"],
            has_active_warroom=False,
            capabilities=preview_channel_caps,
        )
        card_preview = {
            "is_existing_incident": False,
            "preview_channel_id": preview_channel_id,
            "preview_channel_name": preview_channel_name,
            "incident_no": proxy.incident_no,
            "title": proxy.title,
            "severity": proxy.severity,
            "status": proxy.status,
            "status_display": proxy.get_status_display(),
            "alert_count": proxy.alert_count,
            "assignee_name": _user_label(primary),
            "team_name": team.name if team else "",
            "cmdb_summary": cmdb_summary,
            "recent_change": asdict(recent_change) if isinstance(recent_change, CardChangeSummary) else None,
            "ai_summary": None,
            "warroom": None,
            "allowed_actions": [
                {"action_type": a.action_type, "label": a.label, "style": a.style, "read_only": a.read_only}
                for a in actions
            ],
            "change_window_minutes": eff_policy["change_window_minutes"],
        }

    oncall_stage = {
        "evaluated": True,
        "evaluated_rule_id": eval_rule.id,
        "evaluated_rule_name": eval_rule.name,
        "merged_into_existing_incident": use_existing_route,
        "target_type": eval_rule.target_type,
        "escalation_policy": eval_rule.escalation_policy.name if eval_rule.escalation_policy else "",
        "escalation_policy_active": bool(eval_rule.escalation_policy.is_active) if eval_rule.escalation_policy else None,
        "target_schedule": eval_rule.target_schedule.name if eval_rule.target_schedule else "",
        "primary_assignee": _user_label(primary),
        "team": team.name if team else "",
        "recipients": [
            {"id": u.id, "name": _user_label(u)} for u in recipients if getattr(u, "id", None) is not None
        ],
        "channels": channel_results,
        "deliverable_channel_count": deliverable_count,
        "warnings": list(dict.fromkeys(warnings)),
    }
    return oncall_stage, card_preview


def _serialize_card_preview(
    spec,
    *,
    is_existing_incident: bool,
    preview_channel_id: int | None = None,
    preview_channel_name: str = "",
) -> dict[str, Any]:
    return {
        "is_existing_incident": is_existing_incident,
        "preview_channel_id": preview_channel_id,
        "preview_channel_name": preview_channel_name,
        "incident_no": spec.incident_no,
        "title": spec.title,
        "severity": spec.severity,
        "status": spec.status,
        "status_display": spec.status_display,
        "alert_count": spec.alert_count,
        "assignee_name": spec.assignee_name,
        "team_name": spec.team_name,
        "cmdb_summary": dict(spec.cmdb_summary or {}),
        "recent_change": asdict(spec.recent_change) if isinstance(spec.recent_change, CardChangeSummary) else None,
        "ai_summary": asdict(spec.ai_summary) if isinstance(spec.ai_summary, CardAiSummary) else None,
        "warroom": asdict(spec.warroom) if isinstance(spec.warroom, CardWarRoomSummary) else None,
        "allowed_actions": [
            {"action_type": a.action_type, "label": a.label, "style": a.style, "read_only": a.read_only}
            for a in (spec.allowed_actions or [])
        ],
    }


def _simulate_single_normalized_event(
    workspace: Workspace,
    *,
    index: int,
    normalized: dict[str, Any],
    normalize_stage: dict[str, Any],
    run_enrichment_stage: bool,
    allow_http_enrichment: bool,
    now,
    exclude_alert_id: int | None = None,
) -> dict[str, Any]:
    """Run Stages 2~6 for one normalized alert event using live production evaluators."""
    norm = dict(normalized)
    labels_before = dict(norm.get("labels") or {})
    norm["labels"] = dict(labels_before)

    # Stage 2: Enrichment & TagRules (strictly read_only=True so simulation never mutates prod cache/breaker)
    if run_enrichment_stage:
        enrichment_trace = run_enrichment(
            workspace.id, norm, allow_http=allow_http_enrichment, read_only=True
        )
        tag_rules_trace = run_tag_rules(workspace.id, norm)
    else:
        enrichment_trace = {"added_labels": {}, "traces": [], "skipped": True}
        tag_rules_trace = {"added_labels": {}, "removed_keys": [], "matched_rules": [], "skipped": True}

    labels_after = dict(norm.get("labels") or {})
    added_keys = {k: v for k, v in labels_after.items() if k not in labels_before or labels_before.get(k) != v}
    removed_keys = [k for k in labels_before.keys() if k not in labels_after]
    enrichment_stage = {
        "executed": run_enrichment_stage,
        "allow_http_enrichment": bool(allow_http_enrichment),
        "labels_before": labels_before,
        "labels_after": labels_after,
        "diff_added_or_updated": added_keys,
        "diff_removed": removed_keys,
        "source_traces": enrichment_trace.get("traces", []),
        "tag_rules": tag_rules_trace.get("matched_rules", []),
    }

    # Stage 3: Noise Reduction (only DropRule applies to resolved events; matches live dedup/ingest parity)
    is_resolved_event = str(norm.get("status") or "").lower() == AlertStatus.RESOLVED
    noise_stage: dict[str, Any] = {
        "outcome": "passed",
        "blocked_routing": False,
        "drop_match": None,
        "silence_match": None,
        "inhibit_match": None,
        "reason": (
            "恢复事件不受静默/抑制阻断，将推进同指纹活跃告警恢复"
            if is_resolved_event
            else "未命中丢弃/静默/抑制规则，继续进入路由决策"
        ),
    }
    matched_drop = match_drop_rule(workspace.id, norm)
    if matched_drop is not None:
        noise_stage.update(
            {
                "outcome": "dropped",
                "blocked_routing": True,
                "drop_match": {
                    "rule_id": matched_drop.id,
                    "name": matched_drop.name,
                    "description": matched_drop.description,
                },
                "reason": f"命中前置丢弃规则「{matched_drop.name}」，告警将在入库前被丢弃",
            }
        )
    elif not is_resolved_event:
        matched_silence = match_silence_rule(workspace.id, norm, at_time=now)
        if matched_silence is not None:
            noise_stage.update(
                {
                    "outcome": "silenced",
                    "blocked_routing": True,
                    "silence_match": {
                        "rule_id": matched_silence.id,
                        "name": matched_silence.name,
                        "mode": matched_silence.mode,
                        "reason": matched_silence.reason,
                    },
                    "reason": f"命中静默规则「{matched_silence.name}」，告警将入库但抑制路由建单与通知",
                }
            )
        else:
            inhibit_hit = match_inhibit_rule(workspace.id, norm)
            if inhibit_hit is not None:
                inh_rule, src_alert = inhibit_hit
                noise_stage.update(
                    {
                        "outcome": "inhibited",
                        "blocked_routing": True,
                        "inhibit_match": {
                            "rule_id": inh_rule.id,
                            "name": inh_rule.name,
                            "source_alert_id": src_alert.id,
                            "source_alert_title": src_alert.title,
                        },
                        "reason": f"命中根因抑制规则「{inh_rule.name}」（源告警 #{src_alert.id}：{src_alert.title}）",
                    }
                )

    matched_rule: RoutingRule | None = None
    routing_preview: dict[str, Any] | None = None
    oncall_stage: dict[str, Any]
    card_preview: dict[str, Any] | None = None

    if noise_stage["blocked_routing"]:
        verdict = noise_stage["outcome"]
        oncall_stage = {
            "evaluated": False,
            "reason": noise_stage["reason"],
            "primary_assignee": "",
            "team": "",
            "recipients": [],
            "channels": [],
            "deliverable_channel_count": 0,
            "warnings": [],
        }
    elif is_resolved_event:
        verdict = "resolved_event"
        oncall_stage = {
            "evaluated": False,
            "reason": "该事件状态为 resolved（恢复事件），将推进同指纹活跃告警恢复，不创建新故障单",
            "primary_assignee": "",
            "team": "",
            "recipients": [],
            "channels": [],
            "deliverable_channel_count": 0,
            "warnings": [],
        }
    else:
        # Stage 4: Routing & Topology Correlation (shared `now` prevents cross-minute calendar drift)
        matched_rule = match_routing_rule(workspace.id, norm, at_time=now)
        routing_preview = preview_routing_decision(
            workspace.id,
            norm,
            exclude_alert_id=exclude_alert_id,
            at_time=now,
        )
        oncall_stage, card_preview = _evaluate_channels_and_card_preview(
            workspace,
            normalized=norm,
            rule=matched_rule,
            routing_preview=routing_preview,
            now=now,
        )
        verdict = str(routing_preview.get("predicted_action") or "unrouted") if routing_preview else "unrouted"

    warnings = list(normalize_stage.get("warnings") or [])
    if routing_preview and routing_preview.get("warning"):
        warnings.append(str(routing_preview["warning"]))
    warnings.extend(oncall_stage.get("warnings") or [])
    warnings = list(dict.fromkeys(w for w in warnings if w))

    return {
        "index": index,
        "verdict": verdict,
        "normalized": norm,
        "stage_1_normalize": normalize_stage,
        "stage_2_enrichment": enrichment_stage,
        "stage_3_noise_reduction": noise_stage,
        "stage_4_routing": routing_preview,
        "stage_5_oncall": oncall_stage,
        "stage_6_card_preview": card_preview,
        "warnings": warnings,
    }


def simulate_alert_pipeline(
    workspace: Workspace,
    *,
    mode: str,
    integration=None,
    payload: Any = None,
    headers: dict[str, str] | None = None,
    mapping_config_override: dict[str, Any] | None = None,
    alert: Alert | None = None,
    normalized_event: dict[str, Any] | None = None,
    allow_http_enrichment: bool = False,
    re_run_enrichment: bool = True,
) -> dict[str, Any]:
    """
    Execute a pure read-only end-to-end alert pipeline simulation for a Workspace (S20-01).
    Guaranteed side-effect-free: zero ORM writes, zero notifications, zero SLA/metric mutations.
    """
    started = time.perf_counter()
    now = timezone.now()
    simulated_events: list[dict[str, Any]] = []
    source_meta: dict[str, Any] = {"mode": mode}
    truncated_count = 0

    if mode == "integration_payload":
        if integration is None:
            raise ValueError("integration_payload 模式必须提供 integration。")
        adapter = adapter_registry.get_or_none(integration.adapter_type)
        if adapter is None:
            raise ValueError(f"适配器插件 '{integration.adapter_type}' 未加载，无法执行仿真。")
        if not adapter.has_capability("dry_run"):
            raise ValueError(f"适配器 '{integration.adapter_type}' 未声明 dry_run 能力。")

        effective_override = (
            mapping_config_override if mapping_config_override is not None else integration.mapping_config
        )
        if effective_override:
            validate_mapping_config(effective_override)
        effective_mapping = merge_mapping_config(adapter.default_mapping(), effective_override)
        safe_headers = prepare_adapter_headers(
            headers or {},
            extra_sensitive_names=adapter.sensitive_header_names(),
        )
        split_items = adapter.split_events(payload, safe_headers)
        if len(split_items) > MAX_SIMULATED_EVENTS:
            truncated_count = len(split_items) - MAX_SIMULATED_EVENTS
            split_items = split_items[:MAX_SIMULATED_EVENTS]

        source_meta.update(
            {
                "integration_id": integration.id,
                "integration_name": integration.name,
                "integration_active": bool(integration.is_active),
                "adapter_type": integration.adapter_type,
                "adapter_name": adapter.display_name,
                "split_count": len(split_items) + truncated_count,
            }
        )
        inactive_warning = (
            [f"接入源「{integration.name}」当前已停用，线上 Webhook 推送将被拒绝"]
            if not integration.is_active
            else []
        )
        for idx, raw_item in enumerate(split_items):
            mapped = execute_mapping(
                raw_event=raw_item,
                mapping_config=effective_mapping,
                workspace_id=workspace.id,
                integration_id=integration.id,
            )
            mapped["normalized"].setdefault("integration_id", str(integration.id) if getattr(integration, "id", None) else "")
            mapped["normalized"].setdefault("integration_name", getattr(integration, "name", "") or "")
            mapped["normalized"].setdefault("source", getattr(integration, "name", "") or "")
            mapped["normalized"].setdefault("adapter_type", getattr(integration, "adapter_type", "") or "")
            norm_stage = {
                "executed": True,
                "adapter_type": integration.adapter_type,
                "title": mapped["normalized"]["title"],
                "severity": mapped["normalized"]["severity"],
                "status": mapped["normalized"]["status"],
                "host": mapped["normalized"]["host"],
                "dedup_key": mapped["dedup_key"],
                "fingerprint": mapped["fingerprint"],
                "regex_matches": mapped["regex_matches"],
                "warnings": [*inactive_warning, *mapped["warnings"]],
            }
            simulated_events.append(
                _simulate_single_normalized_event(
                    workspace,
                    index=idx,
                    normalized=mapped["normalized"],
                    normalize_stage=norm_stage,
                    run_enrichment_stage=True,
                    allow_http_enrichment=allow_http_enrichment,
                    now=now,
                )
            )

    elif mode == "alert":
        if alert is None:
            raise ValueError("alert 模式必须提供有效的 alert。")
        source_meta.update(
            {
                "alert_id": alert.id,
                "alert_title": alert.title,
                "integration_id": alert.integration_id,
                "integration_name": alert.integration.name if alert.integration else "",
            }
        )
        norm = {
            "title": alert.title,
            "description": alert.description or "",
            "severity": alert.severity,
            "status": alert.status,
            "host": alert.host or "",
            "external_url": alert.external_url or "",
            "integration_id": str(alert.integration_id) if alert.integration_id else "",
            "integration_name": alert.integration.name if alert.integration else "",
            "source": alert.integration.name if alert.integration else "",
            "adapter_type": alert.integration.adapter_type if alert.integration else "",
            "labels": dict(alert.labels_json or {}),
            "dedup_key": str(getattr(alert, "dedup_key", "") or f"{alert.title}|{alert.host or ''}"),
            "fingerprint": alert.fingerprint,
        }
        norm_stage = {
            "executed": False,
            "from_alert_id": alert.id,
            "title": norm["title"],
            "severity": norm["severity"],
            "status": norm["status"],
            "host": norm["host"],
            "dedup_key": norm["dedup_key"],
            "fingerprint": norm["fingerprint"],
            "regex_matches": [],
            "warnings": [],
        }
        simulated_events.append(
            _simulate_single_normalized_event(
                workspace,
                index=0,
                normalized=norm,
                normalize_stage=norm_stage,
                run_enrichment_stage=bool(re_run_enrichment),
                allow_http_enrichment=allow_http_enrichment,
                now=now,
                exclude_alert_id=alert.id,
            )
        )

    elif mode == "normalized_event":
        ev = dict(normalized_event or {})
        title = str(ev.get("title") or "").strip()[:512] or "Simulated Alert"
        host = str(ev.get("host") or "").strip()[:128]
        labels = {
            str(k).strip()[:64]: str(v).strip()[:255]
            for k, v in (ev.get("labels") or {}).items()
            if str(k).strip() and v is not None
        }
        if host and "host" not in labels:
            labels["host"] = host
        dedup_key = str(ev.get("dedup_key") or "").strip() or f"{title}|{host}"
        fp = str(ev.get("fingerprint") or "").strip() or hashlib.sha256(
            f"{workspace.id}:sim:{dedup_key}".encode("utf-8")
        ).hexdigest()
        raw_integ_id = ev.get("integration_id")
        integ_id_str = "" if raw_integ_id in (None, "") or isinstance(raw_integ_id, bool) else str(raw_integ_id).strip()
        norm = {
            "title": title,
            "description": str(ev.get("description") or ""),
            "severity": str(ev.get("severity") or "P2").upper(),
            "status": str(ev.get("status") or "firing").lower(),
            "host": host,
            "external_url": "",
            "integration_id": integ_id_str,
            "integration_name": str(ev.get("integration_name") or ""),
            "source": str(ev.get("source") or ev.get("integration_name") or ""),
            "adapter_type": str(ev.get("adapter_type") or ""),
            "labels": labels,
            "dedup_key": dedup_key,
            "fingerprint": fp,
        }
        norm_stage = {
            "executed": False,
            "title": norm["title"],
            "severity": norm["severity"],
            "status": norm["status"],
            "host": norm["host"],
            "dedup_key": dedup_key,
            "fingerprint": fp,
            "regex_matches": [],
            "warnings": [],
        }
        simulated_events.append(
            _simulate_single_normalized_event(
                workspace,
                index=0,
                normalized=norm,
                normalize_stage=norm_stage,
                run_enrichment_stage=bool(re_run_enrichment),
                allow_http_enrichment=allow_http_enrichment,
                now=now,
            )
        )
    else:
        raise ValueError(f"不支持的仿真模式：{mode}")

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "dry_run": True,
        "persisted": False,
        "workspace_id": workspace.id,
        "simulated_at": now.isoformat(),
        "duration_ms": duration_ms,
        "allow_http_enrichment": bool(allow_http_enrichment),
        "truncated_count": truncated_count,
        "source": source_meta,
        "event_count": len(simulated_events),
        "events": simulated_events,
    }
