"""
Sprint 18 · Structured Evidence Report, Server-Side Workspace-Isolated Citation Verification,
and Unified Read-Only AI Degradation Semantics (S18-01 & S18-02).

Strictly adheres to AGENTS.md Rules 4, 5, 7, 9, 10:
  - Enforces 3-section structure: `facts` (with clickable, server-verified internal references),
    `inferences` (root-cause hypotheses & suggested actions — never constituting write authority),
    and `unverified_gaps` (missing context, unverified assumptions, and degraded/failed tools).
  - Performs O(1) batch existence verification strictly scoped to `workspace_id` so LLMs cannot
    fabricate internal IDs or leak cross-tenant object titles.
  - Surfaces clear read-only degradation info when no AI provider is configured, workspace quota is
    exhausted, cooldown is active, or an LLM/Agent tool times out — never blocking core response chains.
"""
from __future__ import annotations

import json
import re
from typing import Any

from django.utils import timezone

VALID_REF_TYPES = ("alert", "incident", "timeline", "change", "topology", "postmortem")

_REF_TYPE_ALIASES: dict[str, str] = {
    "alert": "alert",
    "alerts": "alert",
    "告警": "alert",
    "incident": "incident",
    "incidents": "incident",
    "故障": "incident",
    "timeline": "timeline",
    "timelines": "timeline",
    "时间线": "timeline",
    "change": "change",
    "changes": "change",
    "变更": "change",
    "topology": "topology",
    "topo": "topology",
    "edge": "topology",
    "拓扑": "topology",
    "postmortem": "postmortem",
    "pm": "postmortem",
    "复盘": "postmortem",
}

_INLINE_REF_RE = re.compile(
    r"\[?(alert|incident|timeline|change|topology|postmortem)\s*[:：]?\s*#(\d+)\]?",
    re.IGNORECASE,
)

_EVIDENCE_FENCE_RE = re.compile(
    r"```(?:evidence_json|json)\s*\n(\{[\s\S]*?\})\s*\n```",
    re.IGNORECASE,
)

_HEADING_RE = re.compile(r"^\s{0,3}#{1,4}\s+(.+?)\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+(.+?)\s*$")


def _normalize_ref_type(raw: Any) -> str:
    key = str(raw or "").strip().lower()
    return _REF_TYPE_ALIASES.get(key, "")


def _parse_int_id(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    text = str(raw or "").strip().lstrip("#")
    if text.isdigit():
        val = int(text)
        return val if val > 0 else None
    return None


def _extract_inline_refs(text: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for match in _INLINE_REF_RE.finditer(text or ""):
        rtype = _normalize_ref_type(match.group(1))
        rid = _parse_int_id(match.group(2))
        if rtype and rid and (rtype, rid) not in seen:
            seen.add((rtype, rid))
            out.append((rtype, rid))
    return out


def _classify_heading(heading_text: str) -> str:
    clean = re.sub(r"[*`_：:\d.\s·•\-]+", "", heading_text or "").lower()
    if any(k in clean for k in ("事实证据", "关键证据", "已验证证据", "证据清单", "facts", "evidence")):
        return "facts"
    if any(k in clean for k in ("缺失信息", "未验证", "未知项", "信息缺口", "待核查", "unverified", "missing", "gaps")):
        return "unverified"
    if any(k in clean for k in ("根因推断", "疑似根因", "根因分析", "处置建议", "排查步骤", "行动建议", "建议动作", "inference", "recommendation")):
        return "inferences"
    return ""


def _parse_structured_json_block(raw_markdown: str) -> tuple[str, dict[str, Any] | None]:
    """Extract optional fenced ```evidence_json block if valid and return `(cleaned_markdown, parsed_dict)`."""
    if not raw_markdown:
        return "", None
    for m in _EVIDENCE_FENCE_RE.finditer(raw_markdown):
        blob = m.group(1)
        try:
            parsed = json.loads(blob)
        except Exception:
            continue
        if isinstance(parsed, dict) and any(
            k in parsed for k in ("facts", "evidence", "inferences", "unverified", "unverified_gaps")
        ):
            cleaned = (raw_markdown[: m.start()].rstrip() + "\n\n" + raw_markdown[m.end() :].lstrip()).strip()
            return cleaned or raw_markdown, parsed
    return raw_markdown, None


def _parse_markdown_sections(markdown_text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Fallback parser extracting facts / inferences / unverified_gaps from standard 3-section Markdown."""
    facts: list[dict[str, Any]] = []
    inferences: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []

    current_section = ""
    for raw_line in (markdown_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        hm = _HEADING_RE.match(raw_line)
        if hm:
            sec = _classify_heading(hm.group(1))
            if sec:
                current_section = sec
            continue
        # Also support bold section lines like **事实证据**
        if line.startswith("**") and line.endswith("**") and len(line) <= 40:
            sec = _classify_heading(line)
            if sec:
                current_section = sec
                continue

        lm = _LIST_ITEM_RE.match(raw_line)
        item_text = lm.group(1).strip() if lm else line
        if not current_section or not item_text:
            continue

        if current_section == "facts":
            inline_refs = [{"ref_type": rt, "ref_id": rid} for rt, rid in _extract_inline_refs(item_text)]
            facts.append({"summary": item_text[:600], "refs": inline_refs})
        elif current_section == "inferences":
            inferences.append({"text": item_text[:600]})
        elif current_section == "unverified":
            unverified.append({"text": item_text[:600], "source": "model"})

    return facts[:20], inferences[:20], unverified[:20]


def verify_internal_references_batch(
    workspace_id: int,
    raw_refs: list[tuple[str, int]],
) -> dict[tuple[str, int], dict[str, Any]]:
    """
    Verify existence of internal cited entities strictly within `workspace_id` using at most
    1 SQL query per referenced entity type (O(1) batch, zero N+1, zero cross-tenant leakage).
    """
    from apps.alerts.models import Alert
    from apps.incidents.models import ChangeEvent, Incident, IncidentPostmortem, IncidentTimeline, TopologyEdge

    ids_by_type: dict[str, set[int]] = {}
    for rtype, rid in raw_refs:
        if rtype in VALID_REF_TYPES and rid > 0:
            ids_by_type.setdefault(rtype, set()).add(rid)

    verified_map: dict[tuple[str, int], dict[str, Any]] = {}

    if "alert" in ids_by_type:
        for row in Alert.objects.filter(
            workspace_id=workspace_id, id__in=ids_by_type["alert"]
        ).only("id", "title", "severity", "status"):
            verified_map[("alert", row.id)] = {
                "ref_type": "alert",
                "ref_id": row.id,
                "verified": True,
                "label": f"告警 #{row.id} · [{row.severity}] {(row.title or '')[:60]}",
                "route_path": "/bubusentry/alerts",
                "route_query": {"alert_id": str(row.id)},
            }

    if "incident" in ids_by_type:
        for row in Incident.objects.filter(
            workspace_id=workspace_id, id__in=ids_by_type["incident"]
        ).only("id", "incident_no", "title", "severity", "status"):
            verified_map[("incident", row.id)] = {
                "ref_type": "incident",
                "ref_id": row.id,
                "verified": True,
                "label": f"故障 {row.incident_no} · [{row.severity}] {(row.title or '')[:60]}",
                "route_path": "/bubusentry/incidents",
                "route_query": {"incident_id": str(row.id)},
            }

    if "timeline" in ids_by_type:
        for row in (
            IncidentTimeline.objects.select_related("incident")
            .filter(incident__workspace_id=workspace_id, id__in=ids_by_type["timeline"])
            .only("id", "incident_id", "incident__incident_no", "event_type", "content")
        ):
            inc_no = row.incident.incident_no if row.incident_id and row.incident else f"#{row.incident_id}"
            snippet = (row.content or "").replace("\n", " ").strip()[:48]
            verified_map[("timeline", row.id)] = {
                "ref_type": "timeline",
                "ref_id": row.id,
                "verified": True,
                "label": f"时间线 #{row.id} ({inc_no}) · {snippet}",
                "route_path": "/bubusentry/incidents",
                "route_query": {"incident_id": str(row.incident_id)},
            }

    if "change" in ids_by_type:
        for row in ChangeEvent.objects.filter(
            workspace_id=workspace_id, id__in=ids_by_type["change"]
        ).only("id", "title", "service", "version"):
            svc = f"[{row.service}] " if row.service else ""
            verified_map[("change", row.id)] = {
                "ref_type": "change",
                "ref_id": row.id,
                "verified": True,
                "label": f"变更 #{row.id} · {svc}{(row.title or '')[:55]}",
                "route_path": "/bubusentry/changes",
                "route_query": {"change_id": str(row.id)},
            }

    if "topology" in ids_by_type:
        for row in TopologyEdge.objects.filter(
            workspace_id=workspace_id, id__in=ids_by_type["topology"]
        ).only("id", "upstream_value", "downstream_value", "relation_type"):
            verified_map[("topology", row.id)] = {
                "ref_type": "topology",
                "ref_id": row.id,
                "verified": True,
                "label": f"拓扑边 #{row.id} · {row.upstream_value} → {row.downstream_value}",
                "route_path": "/bubusentry/topology",
                "route_query": {"edge_id": str(row.id)},
            }

    if "postmortem" in ids_by_type:
        for row in IncidentPostmortem.objects.filter(
            workspace_id=workspace_id, id__in=ids_by_type["postmortem"]
        ).only("id", "title", "status"):
            verified_map[("postmortem", row.id)] = {
                "ref_type": "postmortem",
                "ref_id": row.id,
                "verified": True,
                "label": f"复盘 #{row.id} · {(row.title or '')[:55]}",
                "route_path": "/bubusentry/postmortems",
                "route_query": {"postmortem_id": str(row.id)},
            }

    return verified_map


def parse_and_verify_evidence_report(
    raw_markdown: str,
    *,
    workspace_id: int,
    tool_trace: list[dict[str, Any]] | None = None,
    context_stats: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Parse 3-section structured diagnosis output (`facts`, `inferences`, `unverified_gaps`),
    verify every cited internal reference against the database within `workspace_id`, and
    append degraded/failed Agent tool steps into `unverified_gaps`.
    """
    cleaned_md, json_block = _parse_structured_json_block(raw_markdown or "")

    facts: list[dict[str, Any]] = []
    inferences: list[dict[str, Any]] = []
    unverified_gaps: list[dict[str, Any]] = []

    if isinstance(json_block, dict):
        raw_facts = json_block.get("facts") or json_block.get("evidence") or []
        if isinstance(raw_facts, list):
            for item in raw_facts[:20]:
                if isinstance(item, str) and item.strip():
                    inline_refs = [{"ref_type": rt, "ref_id": rid} for rt, rid in _extract_inline_refs(item)]
                    facts.append({"summary": item.strip()[:600], "refs": inline_refs})
                elif isinstance(item, dict):
                    summary = str(item.get("summary") or item.get("text") or item.get("fact") or "").strip()
                    if not summary:
                        continue
                    refs_raw: list[dict[str, Any]] = []
                    seen_r: set[tuple[str, int]] = set()
                    cand_refs = item.get("refs") if isinstance(item.get("refs"), list) else []
                    if item.get("ref_type") and item.get("ref_id") is not None:
                        cand_refs = [*cand_refs, {"ref_type": item.get("ref_type"), "ref_id": item.get("ref_id")}]
                    for rf in cand_refs:
                        if not isinstance(rf, dict):
                            continue
                        rt = _normalize_ref_type(rf.get("ref_type") or rf.get("type"))
                        rid = _parse_int_id(rf.get("ref_id") or rf.get("id"))
                        if rt and rid and (rt, rid) not in seen_r:
                            seen_r.add((rt, rid))
                            refs_raw.append({"ref_type": rt, "ref_id": rid})
                    for rt, rid in _extract_inline_refs(summary):
                        if (rt, rid) not in seen_r:
                            seen_r.add((rt, rid))
                            refs_raw.append({"ref_type": rt, "ref_id": rid})
                    facts.append({"summary": summary[:600], "refs": refs_raw})

        raw_inf = json_block.get("inferences") or json_block.get("recommendations") or []
        if isinstance(raw_inf, list):
            for item in raw_inf[:20]:
                if isinstance(item, str) and item.strip():
                    inferences.append({"text": item.strip()[:600]})
                elif isinstance(item, dict):
                    txt = str(item.get("text") or item.get("summary") or item.get("action") or "").strip()
                    if txt:
                        inferences.append({"text": txt[:600]})

        raw_gaps = json_block.get("unverified_gaps") or json_block.get("unverified") or json_block.get("missing") or []
        if isinstance(raw_gaps, list):
            for item in raw_gaps[:20]:
                if isinstance(item, str) and item.strip():
                    unverified_gaps.append({"text": item.strip()[:600], "source": "model"})
                elif isinstance(item, dict):
                    txt = str(item.get("text") or item.get("summary") or item.get("gap") or "").strip()
                    if txt:
                        unverified_gaps.append({"text": txt[:600], "source": "model"})

    # Merge/fallback from Markdown sections whenever JSON block was absent or partial
    if not (facts or inferences or unverified_gaps):
        md_facts, md_inf, md_gaps = _parse_markdown_sections(cleaned_md)
        facts = md_facts
        inferences = md_inf
        unverified_gaps = md_gaps

    # Also capture any inline citations anywhere in `cleaned_md` if facts had none
    if not facts:
        global_refs = _extract_inline_refs(cleaned_md)
        if global_refs:
            facts.append(
                {
                    "summary": "模型正文内联引用对象（已由服务端核验存在性）",
                    "refs": [{"ref_type": rt, "ref_id": rid} for rt, rid in global_refs],
                }
            )

    # Collect all cited (ref_type, ref_id) pairs and verify in O(1) batch SQL queries
    all_ref_pairs: list[tuple[str, int]] = []
    for fact in facts:
        for rf in fact.get("refs") or []:
            rt = _normalize_ref_type(rf.get("ref_type"))
            rid = _parse_int_id(rf.get("ref_id"))
            if rt and rid:
                all_ref_pairs.append((rt, rid))

    verified_lookup = verify_internal_references_batch(workspace_id, all_ref_pairs) if all_ref_pairs else {}

    total_refs = 0
    verified_refs = 0
    invalid_refs = 0
    invalid_ref_labels: list[str] = []

    for fact in facts:
        enriched_refs: list[dict[str, Any]] = []
        for rf in fact.get("refs") or []:
            rt = _normalize_ref_type(rf.get("ref_type"))
            rid = _parse_int_id(rf.get("ref_id"))
            if not (rt and rid):
                continue
            total_refs += 1
            hit = verified_lookup.get((rt, rid))
            if hit:
                verified_refs += 1
                enriched_refs.append(dict(hit))
            else:
                invalid_refs += 1
                tag = f"{rt}:#{rid}"
                invalid_ref_labels.append(tag)
                enriched_refs.append(
                    {
                        "ref_type": rt,
                        "ref_id": rid,
                        "verified": False,
                        "label": f"{tag}（未核验：当前空间不存在）",
                        "verify_reason": "引用对象在当前协作空间中不存在（疑似模型编造或跨空间引用）",
                        "route_path": "",
                        "route_query": {},
                    }
                )
        fact["refs"] = enriched_refs

    if invalid_ref_labels:
        uniq_bad = list(dict.fromkeys(invalid_ref_labels))[:6]
        unverified_gaps.append(
            {
                "text": f"服务端核验发现 {invalid_refs} 处无效/不存在的内部引用（{', '.join(uniq_bad)}），请勿采信编造单号，以真实告警与日志为准。",
                "source": "citation_guard",
            }
        )

    # Surface failed/timed-out/blocked SRE Agent read-only tools explicitly into `unverified_gaps`
    failed_tools: list[str] = []
    for step in tool_trace or []:
        if not isinstance(step, dict):
            continue
        if step.get("ok") is False:
            tname = str(step.get("tool_name") or "unknown_tool")
            err = str(step.get("error") or "调用失败或超时")[:120]
            failed_tools.append(tname)
            unverified_gaps.append(
                {
                    "text": f"只读调查工具「{tname}」未成功返回（{err}），对应维度数据未经实时核验。",
                    "source": "tool_degraded",
                }
            )

    # If model gave no explicit unverified_gaps and context had missing optional layers, note cleanly
    if not unverified_gaps and isinstance(context_stats, dict):
        missing_layers: list[str] = []
        if not context_stats.get("correlated_changes_count"):
            missing_layers.append("近期变更事件")
        if not context_stats.get("runbooks_count"):
            missing_layers.append("排查手册 (Runbook)")
        if missing_layers:
            unverified_gaps.append(
                {
                    "text": f"本次上下文未命中{'、'.join(missing_layers)}，相关因素尚未验证。",
                    "source": "context_gap",
                }
            )

    ref_accuracy = round((verified_refs / total_refs) * 100, 1) if total_refs > 0 else None

    report: dict[str, Any] = {
        "schema_version": 1,
        "facts": facts,
        "inferences": inferences,
        "unverified_gaps": unverified_gaps,
        "stats": {
            "facts_count": len(facts),
            "inferences_count": len(inferences),
            "unverified_gaps_count": len(unverified_gaps),
            "total_refs": total_refs,
            "verified_refs": verified_refs,
            "invalid_refs": invalid_refs,
            "ref_accuracy_rate": ref_accuracy,
            "has_tool_failures": bool(failed_tools),
            "failed_tools": list(dict.fromkeys(failed_tools)),
        },
    }
    return cleaned_md, report


def build_run_degradation_info(
    run,
    evidence_report: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Produce an explicit, read-only degradation summary for a diagnosis run covering:
    no_provider / quota_exhausted / cooldown_active / provider_timeout / provider_error / partial_degraded.
    Returns `None` when the run succeeded cleanly with zero fallback, tool failure, or invalid citations.
    """
    status_val = str(getattr(run, "status", "") or "")
    err_msg = str(getattr(run, "error_msg", "") or "")
    skip_reason = str(getattr(run, "skip_reason", "") or "")

    if status_val == "skipped":
        low = skip_reason.lower()
        if "尚未配置" in skip_reason or "no_provider" in low:
            code = "no_provider"
        elif "配额" in skip_reason or "quota" in low:
            code = "quota_exhausted"
        elif "冷却" in skip_reason or "cooldown" in low:
            code = "cooldown_active"
        else:
            code = "skipped_policy"
        return {
            "degraded": True,
            "severity": "info",
            "code": code,
            "title": "本次自动研判已按策略跳过（核心告警与值班响应未受影响）",
            "detail": skip_reason or "命中空间配额或冷却限制。",
            "core_chain_affected": False,
        }

    if status_val == "failed":
        low_err = err_msg.lower()
        if "尚未配置" in err_msg or "未配置" in err_msg:
            code = "no_provider"
            title = "当前空间未配置可用 AI 模型（核心响应链路正常工作）"
        elif "timeout" in low_err or "timed out" in low_err or "超时" in err_msg:
            code = "provider_timeout"
            title = "AI 模型调用超时，已降级为人工处置（核心响应链路未受影响）"
        else:
            code = "provider_error"
            title = "AI 研判执行异常，已降级为人工处置（核心响应链路未受影响）"
        return {
            "degraded": True,
            "severity": "warning",
            "code": code,
            "title": title,
            "detail": err_msg[:400] or "模型调用失败，请检查模型配置或稍后重试。",
            "core_chain_affected": False,
        }

    if status_val == "succeeded":
        reasons: list[str] = []
        if getattr(run, "used_fallback", False):
            reasons.append("主模型异常，已自动切换备用模型完成研判")
        stats = (evidence_report or {}).get("stats") if isinstance(evidence_report, dict) else {}
        if isinstance(stats, dict):
            failed_tools = stats.get("failed_tools") or []
            if failed_tools:
                reasons.append(f"部分只读工具不可用或超时（{', '.join(failed_tools[:4])}）")
            inv_cnt = int(stats.get("invalid_refs") or 0)
            if inv_cnt > 0:
                reasons.append(f"拦截了 {inv_cnt} 处模型编造或不存在的内部引用")
        if reasons:
            return {
                "degraded": True,
                "severity": "warning",
                "code": "partial_degraded",
                "title": "研判已完成，但存在部分降级或待核验提示",
                "detail": "；".join(reasons) + "。",
                "core_chain_affected": False,
            }

    return None


def get_workspace_ai_readiness(workspace_id: int) -> dict[str, Any]:
    """Read-only workspace AI availability & quota readiness status for non-blocking UI banners (S18-02)."""
    from .engine import AUTO_TRIGGER_MODES, get_or_build_ai_settings
    from .models import AiDiagnosisRun, AiProvider

    active_provider_count = AiProvider.objects.filter(
        workspace_id=workspace_id, is_active=True
    ).count()
    cfg = get_or_build_ai_settings(workspace_id)
    auto_daily_quota = 100 if cfg.auto_daily_quota is None else int(cfg.auto_daily_quota)
    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_auto_used = (
        AiDiagnosisRun.objects.filter(
            workspace_id=workspace_id,
            trigger_mode__in=AUTO_TRIGGER_MODES,
            created_at__gte=today_start,
        )
        .exclude(status="skipped")
        .count()
    )
    quota_exhausted = auto_daily_quota > 0 and today_auto_used >= auto_daily_quota

    if active_provider_count == 0:
        return {
            "ai_available": False,
            "active_provider_count": 0,
            "quota_exhausted": False,
            "today_auto_used": today_auto_used,
            "auto_daily_quota": auto_daily_quota,
            "degraded_code": "no_provider",
            "degraded_reason": "当前协作空间尚未配置启用的 AI 模型或 Agent 提供方；告警接入、降噪、路由、值班通知与故障处置均正常可用。",
            "action_hint": "如需启用只读 AI 辅助研判，请前往「集成中心 → AI 模型与 MCP 工具」添加模型。",
            "action_route": "/bubusentry/aiops/providers",
        }

    if quota_exhausted:
        return {
            "ai_available": True,
            "active_provider_count": active_provider_count,
            "quota_exhausted": True,
            "today_auto_used": today_auto_used,
            "auto_daily_quota": auto_daily_quota,
            "degraded_code": "quota_exhausted",
            "degraded_reason": f"今日自动研判配额已用尽（{today_auto_used}/{auto_daily_quota}），自动触发将记为跳过；人工按需研判与核心告警响应均不受影响。",
            "action_hint": "可在「AI 智能研判 → 研判策略配置」调整每日配额上限。",
            "action_route": "/bubusentry/aiops/config",
        }

    return {
        "ai_available": True,
        "active_provider_count": active_provider_count,
        "quota_exhausted": False,
        "today_auto_used": today_auto_used,
        "auto_daily_quota": auto_daily_quota,
        "degraded_code": "ready",
        "degraded_reason": "",
        "action_hint": "",
        "action_route": "",
    }
