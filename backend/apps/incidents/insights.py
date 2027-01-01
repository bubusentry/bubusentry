"""Sprint 6 SRE Insights Engine:
- B1: ChangeEvent correlation against Incidents (configurable time window & match keys)
- B2: Structured Incident Post-mortem auto-drafting & GitHub-Flavored Markdown export
- B3: Local deterministic historical similar-incident matching + opt-in OpenAI-compatible AI Copilot
"""
from __future__ import annotations

import difflib
import logging
import re
import time
from datetime import timedelta
from typing import Any

import requests
from django.db.models import Prefetch
from django.utils import timezone

from apps.alerts.models import Alert
from apps.common.secrets import mask_secret_value
from apps.integrations.crypto import decrypt_secret, encrypt_secret

from .models import (
    ActionItemStatus,
    ChangeEvent,
    ChangeEventStatus,
    ChangeEventType,
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    IncidentTimeline,
    PostmortemStatus,
    TimelineActorType,
    TimelineEventType,
    WorkspaceInsightConfig,
    default_change_match_keys,
    default_similar_match_keys,
)

_TOKEN_ASCII_RE = re.compile(r"[a-z0-9][a-z0-9_.:/-]{1,}")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")

DEFAULT_TRIAGE_SYSTEM_PROMPT = (
    "你是资深 SRE 故障响应专家（BubuSentry AI Copilot）。"
    "请基于提供的故障单信息、关联告警、近期变更事件以及历史相似故障/复盘记录，"
    "用简洁、结构化的中文输出排障分析：\n"
    "1. **疑似根因判断**（明确指出是否与某条近期变更强相关，给出置信度与依据）；\n"
    "2. **立即可执行的排查与止血步骤**（按优先级列出 3-5 条具体动作）；\n"
    "3. **历史经验参考**（如命中相似故障/复盘，提炼可直接复用的恢复方案）。\n"
    "严禁编造未在上下文中出现的指标、版本号或日志。"
)

DEFAULT_POSTMORTEM_SYSTEM_PROMPT = (
    "你是资深 SRE 故障复盘助手（BubuSentry AI Copilot）。"
    "请基于提供的故障单、关联变更和时间线信息，用专业、客观、无责（Blameless）的中文，"
    "输出一段可直接粘贴到故障复盘报告中的结构化草稿，包含：\n"
    "- **业务影响摘要**\n"
    "- **根因分析（5-Whys 要点）**\n"
    "- **止血与恢复复盘**\n"
    "- **建议改进项（Action Items，含优先级与类别）**"
)


def mask_ai_api_key(encrypted_val: str) -> str:
    if not encrypted_val:
        return ""
    plain = decrypt_ai_api_key(encrypted_val)
    return mask_secret_value(plain) if plain else ""


def encrypt_ai_api_key(raw_key: str) -> str:
    val = (raw_key or "").strip()
    if not val:
        return ""
    return encrypt_secret(val)


def decrypt_ai_api_key(encrypted_val: str) -> str:
    val = (encrypted_val or "").strip()
    if not val:
        return ""
    return decrypt_secret(val)


def get_or_build_insight_config(workspace_id: int) -> WorkspaceInsightConfig:
    """Return workspace's persisted insight config or an unsaved default instance."""
    existing = WorkspaceInsightConfig.objects.filter(workspace_id=workspace_id).first()
    if existing:
        return existing
    return WorkspaceInsightConfig(
        workspace_id=workspace_id,
        change_window_before_minutes=30,
        change_window_after_minutes=15,
        change_match_keys=default_change_match_keys(),
        similar_lookback_days=90,
        similar_match_keys=default_similar_match_keys(),
        similar_min_score=0.15,
        similar_max_results=5,
        ai_enabled=False,
    )


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds}s"
    mins, rem = divmod(seconds, 60)
    if mins < 60:
        return f"{mins}m {rem}s"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h {rem_m}m"


def _format_dt(dt) -> str:
    if not dt:
        return "—"
    local_dt = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    return local_dt.strftime("%Y-%m-%d %H:%M:%S")


def _extract_incident_label_map(incident: Incident, include_linked_alerts: bool = True) -> dict[str, set[str]]:
    """Collect normalized key -> set(values) from Incident labels and linked Alerts."""
    lmap: dict[str, set[str]] = {}

    def _add(k: str, v: Any):
        key = str(k or "").strip().lower()
        val = str(v or "").strip()
        if key and val:
            lmap.setdefault(key, set()).add(val.lower())

    for k, v in (incident.labels_json or {}).items():
        _add(k, v)

    if include_linked_alerts and getattr(incident, "pk", None):
        alerts = Alert.objects.filter(incident=incident).only("host", "labels_json")[:20]
        for al in alerts:
            if al.host:
                _add("host", al.host)
            for k, v in (al.labels_json or {}).items():
                _add(k, v)

    # Convenience aliases for env / service
    if "environment" in lmap and "env" not in lmap:
        lmap["env"] = set(lmap["environment"])
    if "app" in lmap and "service" not in lmap:
        lmap["service"] = set(lmap["app"])
    return lmap


def _tokenize(text: str) -> set[str]:
    """Bilingual tokenizer producing lowercase ASCII tokens and CJK character bigrams."""
    if not text:
        return set()
    lower = text.lower()
    tokens: set[str] = set(_TOKEN_ASCII_RE.findall(lower))
    for seq in _CJK_SEQ_RE.findall(lower):
        if len(seq) == 1:
            tokens.add(seq)
        else:
            for i in range(len(seq) - 1):
                tokens.add(seq[i : i + 2])
    return tokens


# =============================================================================
# B1: Change Event Correlation
# =============================================================================
def correlate_changes_for_incident(
    incident: Incident,
    *,
    window_before_minutes: int | None = None,
    window_after_minutes: int | None = None,
    match_keys: list[str] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Find and rank ChangeEvents around an Incident's triggered_at timestamp."""
    cfg = get_or_build_insight_config(incident.workspace_id)
    before_m = int(
        cfg.change_window_before_minutes if window_before_minutes is None else window_before_minutes
    )
    after_m = int(
        cfg.change_window_after_minutes if window_after_minutes is None else window_after_minutes
    )
    before_m = max(1, min(before_m, 1440))
    after_m = max(0, min(after_m, 720))

    raw_keys = cfg.change_match_keys if match_keys is None else match_keys
    norm_keys = [str(k).strip().lower() for k in (raw_keys or []) if str(k).strip()]
    if not norm_keys:
        norm_keys = default_change_match_keys()

    anchor = incident.triggered_at or timezone.now()
    window_start = anchor - timedelta(minutes=before_m)
    window_end = anchor + timedelta(minutes=after_m)

    candidates = list(
        ChangeEvent.objects.filter(
            workspace_id=incident.workspace_id,
            occurred_at__gte=window_start,
            occurred_at__lte=window_end,
        ).order_by("-occurred_at")[:100]
    )

    inc_labels = _extract_incident_label_map(incident, include_linked_alerts=True)
    inc_text_lower = f"{incident.title} {incident.description}".lower()

    results: list[dict[str, Any]] = []
    for chg in candidates:
        chg_labels: dict[str, str] = {}
        for k, v in (chg.labels_json or {}).items():
            lk = str(k or "").strip().lower()
            lv = str(v or "").strip().lower()
            if lk and lv:
                chg_labels[lk] = lv
        if chg.service:
            chg_labels["service"] = chg.service.strip().lower()
        if chg.env:
            chg_labels["env"] = chg.env.strip().lower()

        matched_keys: list[str] = []
        score = 0.0

        for key in norm_keys:
            chg_val = chg_labels.get(key)
            if not chg_val:
                continue
            inc_vals = inc_labels.get(key, set())
            if chg_val in inc_vals:
                matched_keys.append(f"{key}={chg_val}")
                score += 45.0 if key in ("service", "app", "host") else 22.0

        # Secondary check: service name directly mentioned in incident title/description
        svc_lower = (chg.service or "").strip().lower()
        if svc_lower and not any(m.startswith("service=") for m in matched_keys):
            if len(svc_lower) >= 2 and svc_lower in inc_text_lower:
                matched_keys.append(f"title~{svc_lower}")
                score += 32.0

        delta_sec = (chg.occurred_at - anchor).total_seconds()
        delta_minutes = round(delta_sec / 60.0, 1)

        # Changes occurring shortly BEFORE the incident are stronger suspects
        if delta_sec <= 0:
            proximity = max(0.0, 1.0 - (abs(delta_sec) / max(before_m * 60.0, 60.0)))
            time_bonus = 20.0 * proximity + 5.0
        else:
            proximity = max(0.0, 1.0 - (delta_sec / max(after_m * 60.0, 60.0)))
            time_bonus = 8.0 * proximity

        total_score = round(min(100.0, score + time_bonus), 1)
        if any(m.startswith(("service=", "app=", "host=", "title~")) for m in matched_keys):
            match_level = "high"
        elif matched_keys:
            match_level = "medium"
        else:
            match_level = "window_only"

        abs_min = abs(delta_minutes)
        if abs_min < 1:
            delta_label = "几乎同时发生"
        elif delta_minutes < 0:
            delta_label = f"触发前 {int(round(abs_min))} 分钟"
        else:
            delta_label = f"触发后 {int(round(abs_min))} 分钟"

        results.append(
            {
                "id": chg.id,
                "external_id": chg.external_id,
                "title": chg.title,
                "summary": chg.summary,
                "change_type": chg.change_type,
                "change_type_label": chg.get_change_type_display(),
                "status": chg.status,
                "status_label": chg.get_status_display(),
                "source": chg.source,
                "service": chg.service,
                "env": chg.env,
                "version": chg.version,
                "commit_sha": chg.commit_sha,
                "operator": chg.operator,
                "external_url": chg.external_url,
                "labels_json": chg.labels_json or {},
                "occurred_at": chg.occurred_at,
                "delta_minutes": delta_minutes,
                "delta_label": delta_label,
                "match_level": match_level,
                "matched_keys": matched_keys,
                "relevance_score": total_score,
            }
        )

    level_rank = {"high": 3, "medium": 2, "window_only": 1}
    results.sort(
        key=lambda item: (
            level_rank.get(item["match_level"], 0),
            item["relevance_score"],
            -abs(item["delta_minutes"]),
        ),
        reverse=True,
    )

    return {
        "window_before_minutes": before_m,
        "window_after_minutes": after_m,
        "match_keys": norm_keys,
        "total": len(results),
        "results": results[:limit],
    }


# =============================================================================
# B3: Local Deterministic Similar Incident Recommendation
# =============================================================================
def find_similar_incidents(
    incident: Incident,
    *,
    lookback_days: int | None = None,
    min_score: float | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Find historically similar incidents using multi-signal local scoring (no external LLM required)."""
    cfg = get_or_build_insight_config(incident.workspace_id)
    days = int(cfg.similar_lookback_days if lookback_days is None else lookback_days)
    days = max(1, min(days, 365))
    threshold = float(cfg.similar_min_score if min_score is None else min_score)
    max_items = int(cfg.similar_max_results if limit is None else limit)
    max_items = max(1, min(max_items, 20))

    match_keys = [
        str(k).strip().lower()
        for k in (cfg.similar_match_keys or default_similar_match_keys())
        if str(k).strip()
    ]

    cutoff = timezone.now() - timedelta(days=days)
    candidates = list(
        Incident.objects.filter(
            workspace_id=incident.workspace_id,
            triggered_at__gte=cutoff,
        )
        .exclude(pk=incident.pk)
        .select_related("team", "assignee", "routing_rule", "postmortem")
        .prefetch_related(
            Prefetch(
                "timelines",
                queryset=IncidentTimeline.objects.filter(event_type=TimelineEventType.RESOLVED).order_by(
                    "-created_at"
                ),
                to_attr="_resolved_timelines",
            )
        )
        .order_by("-triggered_at")[:200]
    )

    src_labels = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in (incident.labels_json or {}).items()
        if str(k).strip() and str(v).strip()
    }
    src_tokens = _tokenize(f"{incident.title} {incident.description}")
    src_title_norm = (incident.title or "").strip().lower()

    scored: list[dict[str, Any]] = []
    for cand in candidates:
        cand_labels = {
            str(k).strip().lower(): str(v).strip().lower()
            for k, v in (cand.labels_json or {}).items()
            if str(k).strip() and str(v).strip()
        }

        # 1. Label similarity
        matched_labels: list[str] = []
        label_score = 0.0
        has_labels = bool(src_labels and cand_labels)
        if has_labels:
            all_keys = set(src_labels.keys()) | set(cand_labels.keys())
            weighted_hit = 0.0
            weighted_total = 0.0
            for k in all_keys:
                w = 2.0 if k in match_keys else 1.0
                weighted_total += w
                if k in src_labels and k in cand_labels and src_labels[k] == cand_labels[k]:
                    weighted_hit += w
                    matched_labels.append(f"{k}={cand_labels[k]}")
            label_score = (weighted_hit / weighted_total) if weighted_total > 0 else 0.0

        # 2. Text similarity (bilingual token Jaccard + title SequenceMatcher)
        cand_tokens = _tokenize(f"{cand.title} {cand.description}")
        if src_tokens and cand_tokens:
            token_jaccard = len(src_tokens & cand_tokens) / len(src_tokens | cand_tokens)
        else:
            token_jaccard = 0.0
        seq_ratio = difflib.SequenceMatcher(
            None, src_title_norm, (cand.title or "").strip().lower()
        ).ratio()
        text_score = 0.65 * token_jaccard + 0.35 * seq_ratio

        # 3. Context similarity
        ctx_score = 0.0
        same_rule = bool(incident.routing_rule_id and incident.routing_rule_id == cand.routing_rule_id)
        same_team = bool(incident.team_id and incident.team_id == cand.team_id)
        same_sev = incident.severity == cand.severity
        if same_rule:
            ctx_score += 0.45
        if same_team:
            ctx_score += 0.35
        if same_sev:
            ctx_score += 0.20

        if has_labels:
            final_score = 0.50 * label_score + 0.35 * text_score + 0.15 * ctx_score
        else:
            final_score = 0.75 * text_score + 0.25 * ctx_score

        if final_score < threshold:
            continue

        reasons: list[str] = []
        if matched_labels:
            reasons.append(f"命中相同标签: {', '.join(matched_labels[:4])}")
        if text_score >= 0.35:
            reasons.append(f"故障症状高度相似 ({int(round(text_score * 100))}%)")
        if same_rule or same_team:
            reasons.append("命中相同路由规则或负责团队")

        pm = getattr(cand, "postmortem", None)
        pm_summary = None
        if pm:
            reasons.append(f"已沉淀复盘报告（{pm.get_status_display()}）")
            pm_summary = {
                "id": pm.id,
                "title": pm.title,
                "status": pm.status,
                "root_cause_category": pm.root_cause_category,
                "root_cause": (pm.root_cause or "")[:400],
                "resolution_steps": (pm.resolution_steps or "")[:400],
            }

        resolved_tls = getattr(cand, "_resolved_timelines", [])
        resolution_note = resolved_tls[0].content if resolved_tls else ""

        assignee_name = ""
        if cand.assignee:
            assignee_name = getattr(cand.assignee, "name", "") or cand.assignee.username

        scored.append(
            {
                "id": cand.id,
                "incident_no": cand.incident_no,
                "title": cand.title,
                "severity": cand.severity,
                "status": cand.status,
                "team_name": cand.team.name if cand.team else "",
                "assignee_name": assignee_name,
                "alert_count": cand.alert_count,
                "triggered_at": cand.triggered_at,
                "resolved_at": cand.resolved_at,
                "mtta_seconds": cand.mtta_seconds,
                "mttr_seconds": cand.mttr_seconds,
                "labels_json": cand.labels_json or {},
                "score": round(final_score * 100.0, 1),
                "matched_labels": matched_labels,
                "reasons": reasons,
                "resolution_note": resolution_note,
                "postmortem": pm_summary,
                "_has_pm": 1 if pm else 0,
                "_is_resolved": 1 if cand.status == IncidentStatus.RESOLVED else 0,
            }
        )

    scored.sort(
        key=lambda x: (x["score"], x["_has_pm"], x["_is_resolved"], x["triggered_at"]),
        reverse=True,
    )
    cleaned = []
    for item in scored[:max_items]:
        item.pop("_has_pm", None)
        item.pop("_is_resolved", None)
        cleaned.append(item)

    return {
        "lookback_days": days,
        "min_score": threshold,
        "total": len(scored),
        "results": cleaned,
    }


# =============================================================================
# B2: Incident Post-mortem Auto-Draft & Markdown Export
# =============================================================================
def generate_postmortem_draft(
    incident: Incident, *, actor=None, refresh: bool = False, expected_postmortem_id: int | None = None
) -> tuple[IncidentPostmortem, bool]:
    """Idempotently create (or refresh draft fields of) an IncidentPostmortem from real incident data."""
    from .postmortem_service import resolve_postmortem_for_generate

    existing = resolve_postmortem_for_generate(incident, expected_postmortem_id=expected_postmortem_id)
    if existing and not refresh:
        return existing, False

    corr = correlate_changes_for_incident(incident, limit=10)
    changes = corr["results"]
    high_or_med_changes = [c for c in changes if c["match_level"] in ("high", "medium")]
    related_change_ids = [c["id"] for c in (high_or_med_changes or changes[:3])]

    linked_alerts = list(
        Alert.objects.select_related("integration").filter(incident=incident).order_by("first_fired_at")[:20]
    )
    timelines = list(incident.timelines.all().order_by("created_at")[:50])

    # Build curated timeline snapshot (merging correlated changes + incident timelines)
    snapshot: list[dict[str, str]] = []
    for c in reversed(high_or_med_changes[:5]):
        snapshot.append(
            {
                "time": _format_dt(c["occurred_at"]),
                "actor": c["operator"] or c["source"] or "CI/CD",
                "event": f"关联变更 · {c['change_type_label']}",
                "note": f"{c['title']}" + (f" ({c['version']})" if c["version"] else ""),
            }
        )
    for tl in timelines:
        snapshot.append(
            {
                "time": _format_dt(tl.created_at),
                "actor": tl.actor_name or "BubuSentry 系统",
                "event": tl.get_event_type_display(),
                "note": tl.content or "",
            }
        )
    snapshot.sort(key=lambda row: row["time"])

    # Impact summary
    svc = (incident.labels_json or {}).get("service") or (incident.labels_json or {}).get("app") or "相关业务服务"
    env = (incident.labels_json or {}).get("env") or (incident.labels_json or {}).get("environment") or ""
    env_text = f"（环境：{env}）" if env else ""
    duration_text = _format_duration(incident.mttr_seconds) if incident.mttr_seconds is not None else "持续处理中"
    impact_summary = (
        f"故障单 {incident.incident_no} 影响服务「{svc}」{env_text}，最高定级 {incident.severity}，"
        f"共聚合关联告警 {incident.alert_count} 条。\n"
        f"- 触发时间：{_format_dt(incident.triggered_at)}\n"
        f"- 响应耗时 (MTTA)：{_format_duration(incident.mtta_seconds)}\n"
        f"- 恢复耗时 (MTTR)：{duration_text}"
    )

    # Trigger & detection
    sources = sorted({al.integration.name for al in linked_alerts if al.integration_id and al.integration})
    hosts = sorted({al.host for al in linked_alerts if al.host})
    trigger_lines = [
        f"告警由 {', '.join(sources) if sources else 'BubuSentry 手动建单'} 触发上报，"
        f"经路由规则「{incident.routing_rule.name if incident.routing_rule else '默认/人工'}」建单并派发给"
        f"「{incident.team.name if incident.team else '未指定团队'}」。"
    ]
    if hosts:
        trigger_lines.append(f"涉及主机/实例：{', '.join(hosts[:8])}" + (" 等" if len(hosts) > 8 else ""))
    trigger_and_detection = "\n".join(trigger_lines)

    # Root cause draft
    rc_lines = []
    adopted_run_ids: set[int] = set()
    # Automatically pull any human-adopted AI diagnosis conclusions linked to this incident or its alerts
    try:
        from django.db.models import Q as _Q
        from apps.aiops.models import AiDiagnosisRun, AiRunStatus

        adopted_runs = list(
            AiDiagnosisRun.objects.filter(
                _Q(incident=incident) | _Q(alert__incident=incident),
                workspace_id=incident.workspace_id,
                status=AiRunStatus.SUCCEEDED,
                adopted_at__isnull=False,
            ).order_by("-adopted_at")[:2]
        )
        for ar in adopted_runs:
            adopted_run_ids.add(ar.id)
            rc_lines.append(
                f"【已采纳的 AI 研判结论（{ar.provider_name} / {ar.model_name}）】\n{ar.output_markdown[:1500]}"
            )
    except Exception:
        logging.getLogger(__name__).debug("Optional adopted AI diagnosis summary unavailable", exc_info=True)

    if high_or_med_changes:
        top_c = high_or_med_changes[0]
        rc_lines.append(
            f"【自动关联线索】故障触发前检测到强相关变更：{top_c['title']}"
            f"（服务：{top_c['service'] or '-'}，版本：{top_c['version'] or '-'}，时间差：{top_c['delta_label']}）。"
        )
    comment_notes = [
        tl.content
        for tl in timelines
        if tl.event_type in (TimelineEventType.COMMENTED, TimelineEventType.RESOLVED)
        and tl.content
        and (tl.meta or {}).get("ai_diagnosis_run_id") not in adopted_run_ids
        and not (adopted_run_ids and "【采纳 AI 研判" in tl.content)
    ]
    if comment_notes:
        rc_lines.append("【排查与解决记录摘录】\n" + "\n".join(f"- {note}" for note in comment_notes[-5:]))
    if not rc_lines:
        rc_lines.append("请补充本次故障的直接原因与深层根因（建议结合 5-Whys 分析）。")
    root_cause = "\n\n".join(rc_lines)

    # Resolution steps draft
    resolved_notes = [tl.content for tl in timelines if tl.event_type == TimelineEventType.RESOLVED and tl.content]
    if resolved_notes:
        resolution_steps = "\n".join(f"- {n}" for n in resolved_notes)
    else:
        resolution_steps = "请记录现场应急止血措施（如回滚发布、限流降级、扩容或配置恢复）及验证方式。"

    lessons_learned = (
        "### 做得好的方面 (What Went Well)\n- \n\n"
        "### 待改进之处 (Where We Got Lucky / To Improve)\n- "
    )

    default_category = ""
    if high_or_med_changes:
        ctype = high_or_med_changes[0]["change_type"]
        cat_map = {
            ChangeEventType.DEPLOY: "代码发布缺陷",
            ChangeEventType.CONFIG: "配置变更失误",
            ChangeEventType.DB: "数据库变更",
            ChangeEventType.INFRA: "网络/基础设施",
        }
        default_category = cat_map.get(ctype, "")

    owner = incident.assignee or actor

    if existing:
        from .postmortem_service import refresh_postmortem_draft

        draft = dict(
            impact_summary=impact_summary, trigger_and_detection=trigger_and_detection,
            root_cause=root_cause, resolution_steps=resolution_steps,
            timeline_snapshot=snapshot, related_change_ids=related_change_ids,
        )
        return refresh_postmortem_draft(existing, draft_fields=draft, default_category=default_category, actor=actor), False

    pm = IncidentPostmortem.objects.create(
        workspace_id=incident.workspace_id,
        incident=incident,
        title=f"{incident.incident_no} 故障复盘：{incident.title}"[:255],
        status=PostmortemStatus.DRAFT,
        severity=incident.severity,
        root_cause_category=default_category,
        impact_summary=impact_summary,
        trigger_and_detection=trigger_and_detection,
        root_cause=root_cause,
        resolution_steps=resolution_steps,
        lessons_learned=lessons_learned,
        timeline_snapshot=snapshot,
        related_change_ids=related_change_ids,
        owner=owner,
        created_by=actor,
        updated_by=actor,
    )

    actor_name = (getattr(actor, "name", "") or getattr(actor, "username", "")) if actor else "BubuSentry 系统"
    IncidentTimeline.objects.create(
        incident=incident,
        actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
        actor=actor,
        actor_name=actor_name or "BubuSentry 系统",
        event_type=TimelineEventType.POSTMORTEM_CREATED,
        content=f"已创建结构化故障复盘草稿：{pm.title}",
        meta={"postmortem_id": pm.id},
    )
    return pm, True


def render_postmortem_markdown(pm: IncidentPostmortem) -> str:
    """Render an IncidentPostmortem and its Action Items as clean GitHub-Flavored Markdown."""
    inc = pm.incident
    owner_name = (getattr(pm.owner, "name", "") or pm.owner.username) if pm.owner else "未指定"
    lines: list[str] = [
        f"# {pm.title}",
        "",
        "| 字段 | 内容 |",
        "| --- | --- |",
        f"| 关联故障单 | `{inc.incident_no}` |",
        f"| 故障定级 | **{pm.severity}** |",
        f"| 复盘状态 | {pm.get_status_display()} |",
        f"| 复盘负责人 | {owner_name} |",
        f"| 根因分类 | {pm.root_cause_category or '待补充'} |",
        f"| 触发时间 | {_format_dt(inc.triggered_at)} |",
        f"| 解决时间 | {_format_dt(inc.resolved_at)} |",
        f"| MTTA / MTTR | {_format_duration(inc.mtta_seconds)} / {_format_duration(inc.mttr_seconds)} |",
        f"| 关联告警数 | {inc.alert_count} |",
        "",
        "## 1. 业务影响摘要",
        pm.impact_summary or "（待补充）",
        "",
        "## 2. 触发与发现过程",
        pm.trigger_and_detection or "（待补充）",
        "",
    ]

    # Related changes table
    related_ids = [int(x) for x in (pm.related_change_ids or []) if str(x).isdigit()]
    if related_ids:
        changes = list(
            ChangeEvent.objects.filter(workspace_id=pm.workspace_id, id__in=related_ids).order_by("occurred_at")
        )
        if changes:
            lines.extend(
                [
                    "## 3. 关联变更事件",
                    "| 时间 | 类型 | 服务 / 环境 | 版本 | 执行人 | 变更标题 |",
                    "| --- | --- | --- | --- | --- | --- |",
                ]
            )
            for c in changes:
                svc_env = f"{c.service or '-'} / {c.env or '-'}"
                lines.append(
                    f"| {_format_dt(c.occurred_at)} | {c.get_change_type_display()} | {svc_env} "
                    f"| {c.version or '-'} | {c.operator or '-'} | {c.title} |"
                )
            lines.append("")

    lines.extend(
        [
            "## 4. 根因分析",
            pm.root_cause or "（待补充）",
            "",
            "## 5. 止血与恢复措施",
            pm.resolution_steps or "（待补充）",
            "",
        ]
    )

    if pm.timeline_snapshot:
        lines.extend(
            [
                "## 6. 关键事件时间线",
                "| 时间 | 事件 | 操作人 | 详情 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for row in pm.timeline_snapshot:
            t = str(row.get("time", "")).replace("|", "\\|")
            ev = str(row.get("event", "")).replace("|", "\\|")
            ac = str(row.get("actor", "")).replace("|", "\\|")
            nt = str(row.get("note", "")).replace("\n", " ").replace("|", "\\|")
            lines.append(f"| {t} | {ev} | {ac} | {nt} |")
        lines.append("")

    lines.extend(
        [
            "## 7. 经验教训与反思",
            pm.lessons_learned or "（待补充）",
            "",
            "## 8. 后续改进项 (Action Items)",
        ]
    )

    actions = list(pm.action_items.select_related("assignee").all())
    if not actions:
        lines.append("（暂无改进项）")
    else:
        for ai in actions:
            check = "x" if ai.status == ActionItemStatus.DONE else " "
            who = (getattr(ai.assignee, "name", "") or ai.assignee.username) if ai.assignee else "待指派"
            due = ai.due_date.isoformat() if ai.due_date else "未设截止日"
            cat = f"[{ai.category}] " if ai.category else ""
            lines.append(
                f"- [{check}] **[{ai.priority}]** {cat}{ai.title} — 跟进人：{who} · 状态：{ai.get_status_display()} · 截止：{due}"
            )
            if ai.description:
                lines.append(f"  - {ai.description.strip()}")

    lines.append("")
    return "\n".join(lines)


# =============================================================================
# B3: Optional Opt-in OpenAI-Compatible AI Copilot
# =============================================================================
def _build_chat_completions_url(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if not clean:
        raise ValueError("尚未配置 AI 模型接口地址 (ai_base_url)。")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


def call_openai_compatible_chat(
    *,
    base_url: str,
    model: str,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int = 30,
    temperature: float = 0.2,
    max_tokens: int = 1200,
) -> dict[str, Any]:
    """Delegate OpenAI-compatible chat invocation to the unified `apps.aiops` OpenAI plugin (BE-P1-4)."""
    if not (base_url or "").strip():
        raise ValueError("尚未配置 AI 模型接口地址 (ai_base_url)。")
    if not (model or "").strip():
        raise ValueError("尚未配置 AI 模型名称 (ai_model)。")

    from apps.aiops.plugins.openai_compatible import OpenAICompatiblePlugin

    plugin = OpenAICompatiblePlugin()
    resp = plugin.invoke(
        {
            "base_url": base_url.strip(),
            "model": model.strip(),
            "api_key": api_key or "",
        },
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        context={},
        scenario="incident_triage",
        timeout_seconds=max(5, min(int(timeout_seconds), 120)),
        temperature=float(temperature),
        max_tokens=max_tokens,
    )
    return {
        "content": resp.content,
        "model": resp.model or model.strip(),
        "usage": resp.usage or {},
        "latency_ms": resp.latency_ms,
    }


def analyze_incident_with_ai(incident: Incident, *, mode: str = "triage") -> dict[str, Any]:
    """Run opt-in AI triage/post-mortem via unified redaction + AiDiagnosisRun audit (BE-P1-4)."""
    cfg = get_or_build_insight_config(incident.workspace_id)
    if not cfg.ai_enabled:
        raise ValueError("当前协作空间尚未启用 AI 辅助研判，请在「集成中心 → AI 模型与 MCP 工具」中配置模型。")
    if not (cfg.ai_base_url or "").strip() or not (cfg.ai_model or "").strip():
        raise ValueError("AI 模型接口地址或模型名称未配置完整，请先完善配置。")

    corr = correlate_changes_for_incident(incident, limit=5)
    sim = find_similar_incidents(incident, limit=3)
    alerts = list(Alert.objects.filter(incident=incident).order_by("-trigger_count")[:5])
    timelines = list(incident.timelines.all().order_by("-created_at")[:10])

    sections = [
        f"## 当前故障单",
        f"- 单号: {incident.incident_no}",
        f"- 标题: {incident.title}",
        f"- 级别: {incident.severity} | 状态: {incident.get_status_display()}",
        f"- 触发时间: {_format_dt(incident.triggered_at)} | 关联告警数: {incident.alert_count}",
        f"- 标签: {incident.labels_json or {}}",
    ]
    if incident.description:
        sections.append(f"- 描述: {incident.description[:600]}")

    if alerts:
        sections.append("\n## 代表性告警")
        for a in alerts:
            sections.append(f"- [{a.severity}] {a.title} (host={a.host or '-'}, count={a.trigger_count})")

    if corr["results"]:
        sections.append(f"\n## 关联变更事件（窗口: 前{corr['window_before_minutes']}m ~ 后{corr['window_after_minutes']}m）")
        for c in corr["results"]:
            sections.append(
                f"- [{c['delta_label']}] ({c['change_type_label']}/{c['status_label']}) "
                f"{c['title']} | service={c['service'] or '-'} env={c['env'] or '-'} "
                f"ver={c['version'] or '-'} operator={c['operator'] or '-'} "
                f"matched={c['matched_keys']}"
            )
    else:
        sections.append("\n## 关联变更事件\n- 窗口期内未检测到变更事件")

    if sim["results"]:
        sections.append("\n## 历史相似故障参考")
        for s in sim["results"]:
            pm_txt = ""
            if s.get("postmortem"):
                pm = s["postmortem"]
                pm_txt = f" | 复盘根因: {pm.get('root_cause', '')[:200]} | 恢复: {pm.get('resolution_steps', '')[:200]}"
            sections.append(
                f"- {s['incident_no']} (相似度 {s['score']}%) {s['title']} "
                f"| MTTR={_format_duration(s['mttr_seconds'])} | 解决备注={s.get('resolution_note', '')[:160]}{pm_txt}"
            )

    comment_lines = [f"- [{_format_dt(tl.created_at)}] {tl.actor_name}: {tl.content}" for tl in reversed(timelines) if tl.content]
    if comment_lines:
        sections.append("\n## 近期时间线记录\n" + "\n".join(comment_lines[:8]))

    raw_user_prompt = "\n".join(sections)
    if mode == "postmortem_draft":
        system_prompt = DEFAULT_POSTMORTEM_SYSTEM_PROMPT
    else:
        system_prompt = (cfg.ai_system_prompt or "").strip() or DEFAULT_TRIAGE_SYSTEM_PROMPT

    # Always enforce workspace AIOps redaction & AiDiagnosisRun audit logging (BE-P1-4)
    from apps.aiops.engine import apply_redaction, get_or_build_ai_settings
    from apps.aiops.models import AiDiagnosisRun, AiRunStatus, AiScenario, AiTargetType, AiTriggerMode

    ai_settings = get_or_build_ai_settings(incident.workspace_id)
    user_prompt, redacted_count = apply_redaction(raw_user_prompt, ai_settings.redaction_rules)
    scenario = AiScenario.POSTMORTEM_DRAFT if mode == "postmortem_draft" else AiScenario.INCIDENT_TRIAGE
    ctx_stats = {
        "alerts_count": len(alerts),
        "correlated_changes_count": len(corr["results"]),
        "similar_incidents_count": len(sim["results"]),
    }

    run = AiDiagnosisRun.objects.create(
        workspace_id=incident.workspace_id,
        target_type=AiTargetType.INCIDENT,
        incident=incident,
        scenario=scenario,
        trigger_mode=AiTriggerMode.MANUAL,
        status=AiRunStatus.RUNNING,
        provider_name=cfg.ai_provider_name or "OpenAI-Compatible",
        plugin_type="openai_compatible",
        model_name=cfg.ai_model.strip(),
        context_snapshot={"prompt_preview": user_prompt[:3000]},
        redacted_count=redacted_count,
        context_stats=ctx_stats,
    )

    api_key = decrypt_ai_api_key(cfg.ai_api_key_encrypted)
    try:
        result = call_openai_compatible_chat(
            base_url=cfg.ai_base_url,
            model=cfg.ai_model,
            api_key=api_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=cfg.ai_timeout_seconds or 30,
            temperature=cfg.ai_temperature if cfg.ai_temperature is not None else 0.2,
        )
    except Exception as exc:
        run.status = AiRunStatus.FAILED
        run.error_msg = str(exc)[:1000]
        run.completed_at = timezone.now()
        run.save(update_fields=["status", "error_msg", "completed_at"])
        raise

    run.status = AiRunStatus.SUCCEEDED
    run.model_name = result.get("model") or cfg.ai_model.strip()
    run.output_markdown = result.get("content") or ""
    run.usage_json = result.get("usage") or {}
    run.latency_ms = result.get("latency_ms") or 0
    run.completed_at = timezone.now()
    run.save(update_fields=["status", "model_name", "output_markdown", "usage_json", "latency_ms", "completed_at"])

    result.update(
        {
            "run_id": run.id,
            "mode": mode,
            "provider_name": cfg.ai_provider_name or "OpenAI-Compatible",
            "redacted_count": redacted_count,
            "context_stats": ctx_stats,
        }
    )
    return result


def test_ai_provider_connection(
    *,
    base_url: str,
    model: str,
    raw_api_key: str | None,
    existing_config: WorkspaceInsightConfig | None = None,
    timeout_seconds: int = 15,
) -> dict[str, Any]:
    """Live connectivity verification for user-configured OpenAI-compatible AI endpoint."""
    key_to_use = ""
    if raw_api_key and "****" not in raw_api_key:
        key_to_use = raw_api_key.strip()
    elif existing_config and existing_config.ai_api_key_encrypted:
        key_to_use = decrypt_ai_api_key(existing_config.ai_api_key_encrypted)

    try:
        res = call_openai_compatible_chat(
            base_url=base_url,
            model=model,
            api_key=key_to_use,
            system_prompt="You are a health check responder.",
            user_prompt="Reply with exactly: OK",
            timeout_seconds=timeout_seconds,
            temperature=0.0,
            max_tokens=16,
        )
        return {
            "ok": True,
            "model": res["model"],
            "latency_ms": res["latency_ms"],
            "reply": res["content"],
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "model": model,
            "latency_ms": None,
            "reply": "",
            "error": str(exc),
        }
