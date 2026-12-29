"""AI Ops 5-Layer Context Assembly, Prompt Templates & Regex Redaction Pipeline.

Extracted from `apps.aiops.engine` to keep diagnosis orchestration decoupled from
context collection, redaction, and scenario prompt assembly.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any

from django.db.models import Q
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus, AlertLabel
from apps.common.matchers import (
    alert_to_matcher_event,
    evaluate_matchers,
    incident_to_matcher_event,
)
from apps.incidents.insights import (
    correlate_changes_for_incident,
    find_similar_incidents,
    get_or_build_insight_config,
)
from apps.incidents.models import ChangeEvent, Incident

from .models import (
    AiScenario,
    Runbook,
    WorkspaceAiSettings,
    default_redaction_rules,
    default_related_alerts_match_keys,
)

logger = logging.getLogger(__name__)

DEFAULT_PROMPTS: dict[str, str] = {
    AiScenario.ALERT_TRIAGE: (
        "你是资深 SRE 实时告警研判专家（BubuSentry AI Copilot）。"
        "请基于提供的单条告警本体、原始监控报文、同主机/同服务并发告警、近期变更以及匹配的排查手册（Runbook），"
        "用简洁、结构化的中文输出研判报告：\n"
        "1. **告警含义与严重性评估**（判断是单点异常、级联伴生告警还是潜在抖动噪声）；\n"
        "2. **疑似根因与关键证据**（明确引用命中的并发告警、近期变更或原始报文线索，严禁编造）；\n"
        "3. **建议处置动作**（给出明确建议：立即处理 / 升级建单 / 观察 / 静默屏蔽，并列出 3~5 条可执行排查命令或步骤）；\n"
        "4. **Runbook / 历史经验参考**（如命中排查手册或相似历史，提炼核心要点）。"
    ),
    AiScenario.INCIDENT_TRIAGE: (
        "你是资深 SRE 故障响应专家（BubuSentry AI Copilot）。"
        "请基于故障单信息、代表性告警与原始报文、同域并发告警、近期变更事件、历史相似故障/复盘与排查手册（Runbook），"
        "用简洁、结构化的中文输出综合根因研判：\n"
        "1. **疑似根因判断**（明确指出是否与某条近期变更或底层级联告警强相关，给出置信度与依据）；\n"
        "2. **立即可执行的止血与排查步骤**（按优先级列出 3~5 条具体动作）；\n"
        "3. **历史复盘与 Runbook 复用建议**（提炼可直接复用的恢复方案）。\n"
        "严禁编造未在上下文中出现的指标、版本号或日志。"
    ),
    AiScenario.POSTMORTEM_DRAFT: (
        "你是资深 SRE 故障复盘助手（BubuSentry AI Copilot）。"
        "请基于故障单、关联变更、时间线与排查手册信息，用客观、无责（Blameless）的中文输出可直接粘贴到复盘报告中的结构化草稿：\n"
        "- **业务影响摘要**\n"
        "- **根因分析（5-Whys 要点）**\n"
        "- **止血与恢复复盘**\n"
        "- **建议改进项（Action Items，含优先级 P0~P3 与分类）**"
    ),
}

DEFAULT_INCIDENT_TITLE_STYLE = (
    "【环境-服务/组件】核心异常现象与影响（25字以内，简洁客观，禁止直接照抄原始监控指标名；"
    "例：【生产-支付网关】数据库连接池耗尽导致请求超时）"
)

_TITLE_LINE_RE = re.compile(
    r"^\s*(?:[#>*\-\s]*)\*{0,2}(?:SUGGESTED_TITLE|建议工单标题|建议标题)\*{0,2}\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE,
)


def extract_suggested_title(raw_content: str) -> tuple[str, str]:
    """Parse optional top `SUGGESTED_TITLE: ...` directive from LLM output and return `(title, cleaned_markdown)`."""
    if not raw_content:
        return "", ""
    lines = raw_content.splitlines()
    for idx in range(min(4, len(lines))):
        m = _TITLE_LINE_RE.match(lines[idx])
        if m:
            raw_title = m.group(1).strip()
            clean_title = raw_title.strip("`*\"'“”‘’<>《》 ").strip()[:255]
            remaining = lines[:idx] + lines[idx + 1 :]
            cleaned_md = "\n".join(remaining).lstrip("\r\n")
            return clean_title, cleaned_md or raw_content
    return "", raw_content


def _fmt_dt(dt) -> str:
    if not dt:
        return "—"
    local_dt = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    return local_dt.strftime("%Y-%m-%d %H:%M:%S")


def _to_json_safe(obj: Any) -> Any:
    """Recursively coerce datetime/date/Decimal/UUID objects into JSON-serializable primitives."""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


def get_or_build_ai_settings(workspace_id: int) -> WorkspaceAiSettings:
    existing = (
        WorkspaceAiSettings.objects.select_related(
            "alert_primary_provider",
            "alert_fallback_provider",
            "incident_primary_provider",
            "incident_fallback_provider",
            "postmortem_primary_provider",
            "postmortem_fallback_provider",
        )
        .filter(workspace_id=workspace_id)
        .first()
    )
    if existing:
        return existing
    return WorkspaceAiSettings(
        workspace_id=workspace_id,
        related_alerts_match_keys=default_related_alerts_match_keys(),
        redaction_rules=default_redaction_rules(),
    )


# =============================================================================
# Data Redaction Pipeline
# =============================================================================
def apply_redaction(text: str, rules: list[dict] | None) -> tuple[str, int]:
    if not text or not rules:
        return text, 0
    result = text
    total_hits = 0
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("is_active", True):
            continue
        pattern = str(rule.get("pattern") or "").strip()
        replacement = str(rule.get("replacement") or "[REDACTED]")
        if not pattern:
            continue
        try:
            result, count = re.subn(pattern, replacement, result)
            total_hits += count
        except re.error:
            continue
    return result, total_hits


def redact_structure(obj: Any, rules: list[dict] | None) -> tuple[Any, int]:
    if not rules:
        return obj, 0
    if isinstance(obj, str):
        return apply_redaction(obj, rules)
    if isinstance(obj, list):
        out_list = []
        hits = 0
        for item in obj:
            r_item, h = redact_structure(item, rules)
            out_list.append(r_item)
            hits += h
        return out_list, hits
    if isinstance(obj, dict):
        out_dict = {}
        hits = 0
        for k, v in obj.items():
            r_v, h = redact_structure(v, rules)
            out_dict[k] = r_v
            hits += h
        return out_dict, hits
    return obj, 0


# =============================================================================
# Matcher-Bound Runbooks (L4)
# =============================================================================
alert_to_matcher_dict = alert_to_matcher_event
incident_to_matcher_dict = incident_to_matcher_event


def match_runbooks_for_event(workspace_id: int, event_dict: dict[str, Any], limit: int = 5) -> list[Runbook]:
    candidates = list(
        Runbook.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "-updated_at")[:100]
    )
    matched: list[Runbook] = []
    for rb in candidates:
        if evaluate_matchers(rb.matchers or [], event_dict):
            matched.append(rb)
            if len(matched) >= limit:
                break
    return matched


# =============================================================================
# L2 Related Concurrent Alerts & L3 Alert Change Correlation
# =============================================================================
def find_related_alerts_for_alert(alert: Alert, cfg: WorkspaceAiSettings) -> list[Alert]:
    window_start = (alert.last_fired_at or timezone.now()) - timedelta(
        minutes=max(1, min(int(cfg.related_alerts_window_minutes or 30), 1440))
    )
    keys = [
        str(k).strip().lower()
        for k in (cfg.related_alerts_match_keys or ["host", "service", "app"])
        if str(k).strip()
    ]
    q = Q()
    has_cond = False
    if "host" in keys and alert.host:
        q |= Q(host=alert.host)
        has_cond = True
    labels = alert.labels_json or {}
    label_alert_ids: set[int] = set()
    for k in keys:
        if k == "host":
            continue
        val = labels.get(k)
        if val:
            ids = list(
                AlertLabel.objects.filter(
                    workspace_id=alert.workspace_id, label_key=k, label_value=str(val)
                ).values_list("alert_id", flat=True)[:100]
            )
            label_alert_ids.update(ids)
    if label_alert_ids:
        q |= Q(id__in=label_alert_ids)
        has_cond = True
    if not has_cond:
        return []

    qs = (
        Alert.objects.filter(workspace_id=alert.workspace_id, last_fired_at__gte=window_start)
        .exclude(pk=alert.pk)
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
        .filter(q)
        .order_by("-last_fired_at")[: max(1, min(int(cfg.related_alerts_limit or 10), 30))]
    )
    return list(qs)


def correlate_changes_for_alert(alert: Alert, limit: int = 5) -> list[dict[str, Any]]:
    insight_cfg = get_or_build_insight_config(alert.workspace_id)
    before_m = max(1, min(int(insight_cfg.change_window_before_minutes or 30), 1440))
    after_m = max(0, min(int(insight_cfg.change_window_after_minutes or 15), 720))
    anchor = alert.last_fired_at or timezone.now()
    candidates = list(
        ChangeEvent.objects.filter(
            workspace_id=alert.workspace_id,
            occurred_at__gte=anchor - timedelta(minutes=before_m),
            occurred_at__lte=anchor + timedelta(minutes=after_m),
        ).order_by("-occurred_at")[:50]
    )
    if not candidates:
        return []

    alert_labels = {str(k).lower(): str(v).lower() for k, v in (alert.labels_json or {}).items() if v}
    if alert.host:
        alert_labels.setdefault("host", alert.host.lower())
    text_lower = f"{alert.title} {alert.description}".lower()
    scored = []
    for chg in candidates:
        matched: list[str] = []
        score = 0
        svc = (chg.service or "").strip().lower()
        env = (chg.env or "").strip().lower()
        if svc and (alert_labels.get("service") == svc or alert_labels.get("app") == svc or svc in text_lower):
            matched.append(f"service={chg.service}")
            score += 50
        if env and (alert_labels.get("env") == env or alert_labels.get("environment") == env):
            matched.append(f"env={chg.env}")
            score += 20
        delta_min = round((chg.occurred_at - anchor).total_seconds() / 60.0, 1)
        scored.append(
            {
                "id": chg.id,
                "title": chg.title,
                "change_type": chg.get_change_type_display(),
                "status": chg.get_status_display(),
                "service": chg.service,
                "env": chg.env,
                "version": chg.version,
                "operator": chg.operator,
                "occurred_at": _fmt_dt(chg.occurred_at),
                "delta_minutes": delta_min,
                "matched_keys": matched,
                "_score": score,
            }
        )
    scored.sort(key=lambda x: (x["_score"], -abs(x["delta_minutes"])), reverse=True)
    for item in scored:
        item.pop("_score", None)
    return scored[:limit]


# =============================================================================
# 5-Layer Context Assembly (Alert & Incident)
# =============================================================================
def assemble_alert_context(
    alert: Alert, cfg: WorkspaceAiSettings
) -> tuple[dict[str, Any], str, dict[str, int]]:
    ctx: dict[str, Any] = {
        "target_type": "alert",
        "alert": {
            "id": alert.id,
            "title": alert.title,
            "description": alert.description,
            "severity": alert.severity,
            "status": alert.status,
            "handling_status": alert.handling_status,
            "host": alert.host,
            "source": alert.integration.name if alert.integration_id and alert.integration else "",
            "adapter_type": alert.integration.adapter_type if alert.integration_id and alert.integration else "",
            "trigger_count": alert.trigger_count,
            "first_fired_at": _fmt_dt(alert.first_fired_at),
            "last_fired_at": _fmt_dt(alert.last_fired_at),
            "labels": alert.labels_json or {},
        },
    }
    stats = {
        "raw_events_count": 0,
        "related_alerts_count": 0,
        "correlated_changes_count": 0,
        "similar_incidents_count": 0,
        "runbooks_count": 0,
    }

    lines = [
        f"## L1 · 当前实时告警本体 [alert:#{alert.id}]",
        f"- 标题: {alert.title}",
        f"- 级别: {alert.severity} | 源状态: {alert.status} | 处置状态: {alert.handling_status}",
        f"- 来源: {ctx['alert']['source']} ({ctx['alert']['adapter_type']}) | 主机: {alert.host or '—'}",
        f"- 触发次数: {alert.trigger_count} | 首次触发: {_fmt_dt(alert.first_fired_at)} | 最近触发: {_fmt_dt(alert.last_fired_at)}",
        f"- 标签: {json.dumps(alert.labels_json or {}, ensure_ascii=False)}",
    ]
    if alert.description:
        lines.append(f"- 详情描述: {alert.description[:1200]}")

    # Recent action logs
    logs = list(alert.action_logs.all().order_by("-created_at")[:6])
    if logs:
        ctx["action_logs"] = [
            {"time": _fmt_dt(l.created_at), "actor": l.actor_name, "action": l.action_type, "comment": l.comment}
            for l in logs
        ]
        lines.append("- 近期处置记录: " + "；".join(f"[{l.actor_name}] {l.comment}" for l in logs if l.comment))

    # L1: RawEvent payload snippet
    if cfg.include_raw_events:
        raws = list(alert.raw_events.all().order_by("-received_at")[:2])
        if raws:
            max_chars = max(200, min(int(cfg.max_raw_event_chars or 2000), 10000))
            snippet = json.dumps(raws[0].payload, ensure_ascii=False, default=str)[:max_chars]
            ctx["raw_event_snippet"] = snippet
            stats["raw_events_count"] = len(raws)
            lines.append(f"\n### 原始监控报文摘录 (RawEvent)\n```json\n{snippet}\n```")

    # L2: Concurrent related alerts on same host/service
    if cfg.include_related_alerts:
        related = find_related_alerts_for_alert(alert, cfg)
        if related:
            stats["related_alerts_count"] = len(related)
            ctx["related_alerts"] = [
                {
                    "id": ra.id,
                    "severity": ra.severity,
                    "title": ra.title,
                    "host": ra.host,
                    "trigger_count": ra.trigger_count,
                    "last_fired_at": _fmt_dt(ra.last_fired_at),
                }
                for ra in related
            ]
            lines.append(f"\n## L2 · 同主机/同服务并发活跃告警 ({len(related)} 条)")
            for ra in related:
                lines.append(
                    f"- [{ra.severity}] {ra.title} (host={ra.host or '-'}, count={ra.trigger_count}, last={_fmt_dt(ra.last_fired_at)})"
                )

    # L3: Correlated changes (+ linked incident similar history if escalated)
    if cfg.include_correlated_changes:
        changes = correlate_changes_for_alert(alert, limit=max(1, int(cfg.correlated_changes_limit or 5)))
        if changes:
            stats["correlated_changes_count"] = len(changes)
            ctx["correlated_changes"] = changes
            lines.append(f"\n## L3 · 窗口期关联变更事件 ({len(changes)} 条)")
            for c in changes:
                lines.append(
                    f"- [{c['occurred_at']} | 差值 {c['delta_minutes']}m] ({c['change_type']}/{c['status']}) "
                    f"{c['title']} | service={c['service'] or '-'} ver={c['version'] or '-'} operator={c['operator'] or '-'}"
                )

    if cfg.include_similar_incidents and alert.incident_id and alert.incident:
        sim = find_similar_incidents(alert.incident, limit=max(1, int(cfg.similar_incidents_limit or 3)))
        if sim["results"]:
            stats["similar_incidents_count"] = len(sim["results"])
            ctx["similar_incidents"] = sim["results"]
            lines.append(f"\n## L3 · 历史相似故障参考 ({len(sim['results'])} 条)")
            for s in sim["results"]:
                pm_root = (s.get("postmortem") or {}).get("root_cause", "")[:220]
                lines.append(
                    f"- {s['incident_no']} (匹配 {s['score']}%) {s['title']} | 解决备注: {s.get('resolution_note', '')[:160]} | 复盘根因: {pm_root}"
                )

    # L4: Matched Runbooks
    if cfg.include_runbooks:
        rbs = match_runbooks_for_event(alert.workspace_id, alert_to_matcher_dict(alert), limit=3)
        if rbs:
            stats["runbooks_count"] = len(rbs)
            budget = max(300, min(int(cfg.max_runbook_chars or 3000), 12000))
            per_rb = max(300, budget // len(rbs))
            ctx["runbooks"] = [
                {"id": rb.id, "title": rb.title, "category": rb.category, "content": rb.content_markdown[:per_rb]}
                for rb in rbs
            ]
            lines.append(f"\n## L4 · 命中的服务排查手册 (Runbook · {len(rbs)} 份)")
            for rb in rbs:
                lines.append(f"### {rb.title} ({rb.category or '通用'})\n{rb.content_markdown[:per_rb]}")

    return ctx, "\n".join(lines), stats


def assemble_incident_context(
    incident: Incident, cfg: WorkspaceAiSettings
) -> tuple[dict[str, Any], str, dict[str, int]]:
    linked_alerts = list(
        Alert.objects.select_related("integration").filter(incident=incident).order_by("-trigger_count")[:8]
    )
    timelines = list(incident.timelines.all().order_by("-created_at")[:12])

    ctx: dict[str, Any] = {
        "target_type": "incident",
        "incident": {
            "id": incident.id,
            "incident_no": incident.incident_no,
            "title": incident.title,
            "description": incident.description,
            "severity": incident.severity,
            "status": incident.status,
            "alert_count": incident.alert_count,
            "triggered_at": _fmt_dt(incident.triggered_at),
            "labels": incident.labels_json or {},
        },
        "alerts": [
            {"id": a.id, "severity": a.severity, "title": a.title, "host": a.host, "trigger_count": a.trigger_count}
            for a in linked_alerts
        ],
    }
    stats = {
        "alerts_count": len(linked_alerts),
        "raw_events_count": 0,
        "related_alerts_count": 0,
        "correlated_changes_count": 0,
        "similar_incidents_count": 0,
        "runbooks_count": 0,
    }

    lines = [
        f"## L1 · 当前故障单 [incident:#{incident.id}]",
        f"- 单号: {incident.incident_no} | 级别: {incident.severity} | 状态: {incident.get_status_display()}",
        f"- 标题: {incident.title}",
        f"- 触发时间: {_fmt_dt(incident.triggered_at)} | 关联告警总数: {incident.alert_count}",
        f"- 聚合标签: {json.dumps(incident.labels_json or {}, ensure_ascii=False)}",
    ]
    if incident.description:
        lines.append(f"- 故障描述: {incident.description[:1000]}")

    if linked_alerts:
        lines.append("\n### 代表性关联告警")
        for a in linked_alerts[:6]:
            lines.append(f"- [alert:#{a.id}] [{a.severity}] {a.title} (host={a.host or '-'}, count={a.trigger_count})")

    if timelines:
        lines.append("\n### 近期故障审计时间线")
        for tl in timelines[:6]:
            lines.append(
                f"- [timeline:#{tl.id}] [{_fmt_dt(tl.created_at)}] ({tl.actor_name or tl.actor_type}) "
                f"{(tl.content or '').replace(chr(10), ' ')[:160]}"
            )

    if cfg.include_raw_events and linked_alerts:
        raw = linked_alerts[0].raw_events.all().order_by("-received_at").first()
        if raw:
            max_chars = max(200, min(int(cfg.max_raw_event_chars or 2000), 10000))
            snippet = json.dumps(raw.payload, ensure_ascii=False, default=str)[:max_chars]
            ctx["raw_event_snippet"] = snippet
            stats["raw_events_count"] = 1
            lines.append(f"\n### 代表性原始监控报文摘录\n```json\n{snippet}\n```")

    # L2: Concurrent alerts outside this incident on same host/service
    if cfg.include_related_alerts:
        anchor = incident.triggered_at or timezone.now()
        win = anchor - timedelta(minutes=max(1, min(int(cfg.related_alerts_window_minutes or 30), 1440)))
        hosts = {a.host for a in linked_alerts if a.host}
        if hosts:
            other_alerts = list(
                Alert.objects.filter(
                    workspace_id=incident.workspace_id,
                    host__in=hosts,
                    last_fired_at__gte=win,
                )
                .exclude(incident=incident)
                .exclude(handling_status=AlertHandlingStatus.CLOSED)
                .order_by("-last_fired_at")[: max(1, int(cfg.related_alerts_limit or 10))]
            )
            if other_alerts:
                stats["related_alerts_count"] = len(other_alerts)
                ctx["related_alerts"] = [
                    {"id": oa.id, "severity": oa.severity, "title": oa.title, "host": oa.host}
                    for oa in other_alerts
                ]
                lines.append(f"\n## L2 · 同主机其他伴生活跃告警 ({len(other_alerts)} 条)")
                for oa in other_alerts:
                    lines.append(f"- [alert:#{oa.id}] [{oa.severity}] {oa.title} (host={oa.host})")

    # L2.5: Dependency Topology & Suspected Root-Cause Nodes
    try:
        from apps.incidents.topology import build_incident_topology_summary

        topo = build_incident_topology_summary(incident)
        if topo.get("has_topology"):
            ctx["topology"] = topo
            lines.append("\n## L2.5 · 服务依赖拓扑与疑似根因节点")
            lines.append(f"- {topo['summary_text']}")
            for edge in (topo.get("edges") or [])[:6]:
                if edge.get("id"):
                    lines.append(
                        f"- [topology:#{edge['id']}] {edge.get('upstream', '')} -> {edge.get('downstream', '')} "
                        f"({edge.get('relation_label') or edge.get('relation_type') or ''})"
                    )
    except Exception:
        logger.debug("Optional topology context enrichment skipped", exc_info=True)

    # L3: Correlated changes & similar historical incidents
    if cfg.include_correlated_changes:
        corr = correlate_changes_for_incident(incident, limit=max(1, int(cfg.correlated_changes_limit or 5)))
        if corr["results"]:
            stats["correlated_changes_count"] = len(corr["results"])
            ctx["correlated_changes"] = corr["results"]
            lines.append(
                f"\n## L3 · 关联变更事件（窗口: 前{corr['window_before_minutes']}m ~ 后{corr['window_after_minutes']}m）"
            )
            for c in corr["results"]:
                lines.append(
                    f"- [change:#{c['id']}] [{c['delta_label']}] ({c['change_type_label']}/{c['status_label']}) "
                    f"{c['title']} | service={c['service'] or '-'} ver={c['version'] or '-'} "
                    f"operator={c['operator'] or '-'} matched={c['matched_keys']}"
                )

    if cfg.include_similar_incidents:
        sim = find_similar_incidents(incident, limit=max(1, int(cfg.similar_incidents_limit or 3)))
        if sim["results"]:
            stats["similar_incidents_count"] = len(sim["results"])
            ctx["similar_incidents"] = sim["results"]
            lines.append(f"\n## L3 · 历史相似故障与复盘参考 ({len(sim['results'])} 条)")
            for s in sim["results"]:
                pm_txt = ""
                if s.get("postmortem"):
                    pm = s["postmortem"]
                    pm_txt = f" | 复盘根因: {pm.get('root_cause', '')[:240]} | 恢复: {pm.get('resolution_steps', '')[:220]}"
                lines.append(
                    f"- {s['incident_no']} (匹配 {s['score']}%) {s['title']} | 解决备注: {s.get('resolution_note', '')[:160]}{pm_txt}"
                )

    # L4: Matched Runbooks
    if cfg.include_runbooks:
        rbs = match_runbooks_for_event(incident.workspace_id, incident_to_matcher_dict(incident), limit=3)
        if rbs:
            stats["runbooks_count"] = len(rbs)
            budget = max(300, min(int(cfg.max_runbook_chars or 3000), 12000))
            per_rb = max(300, budget // len(rbs))
            ctx["runbooks"] = [
                {"id": rb.id, "title": rb.title, "category": rb.category, "content": rb.content_markdown[:per_rb]}
                for rb in rbs
            ]
            lines.append(f"\n## L4 · 命中的服务排查手册 (Runbook · {len(rbs)} 份)")
            for rb in rbs:
                lines.append(f"### {rb.title} ({rb.category or '通用'})\n{rb.content_markdown[:per_rb]}")

    if timelines:
        tl_lines = [
            f"- [{_fmt_dt(tl.created_at)}] {tl.actor_name}: {tl.content}"
            for tl in reversed(timelines)
            if tl.content
        ]
        if tl_lines:
            lines.append("\n## 近期故障时间线\n" + "\n".join(tl_lines[:8]))

    return ctx, "\n".join(lines), stats


def _system_prompt_for_scenario(cfg: WorkspaceAiSettings, scenario: str) -> str:
    if scenario == AiScenario.ALERT_TRIAGE and (cfg.alert_system_prompt or "").strip():
        base = cfg.alert_system_prompt.strip()
    elif scenario == AiScenario.INCIDENT_TRIAGE and (cfg.incident_system_prompt or "").strip():
        base = cfg.incident_system_prompt.strip()
    elif scenario == AiScenario.POSTMORTEM_DRAFT and (cfg.postmortem_system_prompt or "").strip():
        base = cfg.postmortem_system_prompt.strip()
    else:
        base = DEFAULT_PROMPTS.get(scenario, DEFAULT_PROMPTS[AiScenario.INCIDENT_TRIAGE])

    if scenario in (AiScenario.ALERT_TRIAGE, AiScenario.INCIDENT_TRIAGE):
        style_guide = (cfg.incident_title_style or "").strip() or DEFAULT_INCIDENT_TITLE_STYLE
        base = (
            f"{base}\n\n"
            "【统一工单命名与三段式可核查证据输出要求】\n"
            "1. 请在回复第一行严格按以下格式输出一个概括该告警/故障的统一风格工单标题，随后空一行输出 Markdown 研判正文：\n"
            "SUGGESTED_TITLE: <概括标题>\n"
            f"命名风格规范：{style_guide}\n"
            "2. 正文必须清晰分为三段：\n"
            "   - `### 事实证据`：只列上下文中真实存在的事实，并尽量用 `[alert:#ID]`、`[incident:#ID]`、`[timeline:#ID]`、`[change:#ID]`、`[topology:#ID]`、`[postmortem:#ID]` 标明来源（严禁编造不存在的 ID）；\n"
            "   - `### 根因推断与处置建议`：区分推断与事实，给出可执行的只读排查与止血建议；\n"
            "   - `### 缺失信息与未验证项`：明确写出尚未拿到证据或需人工核查的假设。"
        )
    return base
