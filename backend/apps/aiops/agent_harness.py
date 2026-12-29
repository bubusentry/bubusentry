"""Sprint 9 Controllable Multi-Step SRE Agent Harness:
- Strictly read-only built-in SRE investigation toolset (workspace-isolated)
- Dynamic merging with admin-whitelisted external MCP Server & HTTP read-only tools
- Hard guardrails: max_steps, max_duration_seconds, token_budget, read-only whitelist, outbound redaction
- Native OpenAI Tool Calling + structured JSON ReAct fallback for all LLM providers
- Full Step-by-Step tool execution trace returned for persistence and UI rendering
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import requests
from django.db.models import Q
from django.utils import timezone

from apps.alerts.models import Alert, AlertLabel
from apps.enrichments.models import CmdbAsset
from apps.incidents.models import ChangeEvent, Incident, IncidentPostmortem, IncidentTimeline

from .mcp_client import execute_external_tool
from .models import (
    AgentToolSource,
    AgentToolSourceType,
    Runbook,
    WorkspaceAiSettings,
    default_agent_builtin_tools,
)

logger = logging.getLogger(__name__)

_MAX_TOOL_RESULT_CHARS = 3000


BUILTIN_TOOL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "query_related_alerts",
        "label": "查询同域关联告警",
        "description": "按主机、服务名、标签键值或关键词查询当前空间最近 N 分钟的实时告警，用于识别级联风暴或同类异常。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "告警标题或主机关键词（可选）"},
                "label_key": {"type": "string", "description": "标签键，如 host / service / cmdb_app / cmdb_rack（可选）"},
                "label_value": {"type": "string", "description": "标签值（配合 label_key 使用）"},
                "window_minutes": {"type": "integer", "description": "回溯分钟数，默认 60，最大 1440"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 10，最大 20"},
            },
            "required": [],
        },
    },
    {
        "name": "query_recent_changes",
        "label": "查询近期 CI/CD 变更",
        "description": "查询当前空间最近 N 小时内的发布、配置变更或基础设施变更事件，排查是否由变更诱发故障。",
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "description": "服务/应用名称关键词（可选）"},
                "keyword": {"type": "string", "description": "变更标题或摘要关键词（可选）"},
                "hours": {"type": "integer", "description": "回溯小时数，默认 24，最大 168"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 10，最大 20"},
            },
            "required": [],
        },
    },
    {
        "name": "query_cmdb_asset",
        "label": "查询 CMDB 本地资产档案",
        "description": "按 IP、主机名或应用关键词查询本地同步的 CMDB 资产信息（归属业务、负责人、机架、集群与原始属性）。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "IP 地址、主机名或资产名称"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 5，最大 10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_runbooks",
        "label": "检索排查手册 (Runbook)",
        "description": "按关键词或分类检索当前空间已沉淀的 SRE 排查手册与止血 SOP。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "故障组件、错误码或场景关键词"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 3，最大 5"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "search_similar_postmortems",
        "label": "检索历史相似复盘",
        "description": "按关键词检索当前空间历史复盘报告与已解决故障，复用历史根因结论与恢复方案。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "服务名或故障现象关键词"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 3，最大 5"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "get_incident_timeline",
        "label": "查询故障单时间线",
        "description": "按故障单 ID 或单号获取其最近时间线记录、人工处理备注与关联告警概要。",
        "parameters": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "integer", "description": "故障单 ID（可选）"},
                "incident_no": {"type": "string", "description": "故障单号，如 INC-20261210-0001（可选）"},
            },
            "required": [],
        },
    },
]


def _truncate_json(data: Any, max_chars: int = _MAX_TOOL_RESULT_CHARS) -> str:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"... [truncated {len(text) - max_chars} chars]"


def _run_builtin_tool(workspace_id: int, tool_name: str, args: dict[str, Any]) -> Any:
    if tool_name == "query_related_alerts":
        window_minutes = max(5, min(1440, int(args.get("window_minutes") or 60)))
        limit = max(1, min(20, int(args.get("limit") or 10)))
        since = timezone.now() - timedelta(minutes=window_minutes)
        qs = Alert.objects.filter(workspace_id=workspace_id, last_fired_at__gte=since)
        lkey = str(args.get("label_key") or "").strip()
        lval = str(args.get("label_value") or "").strip()
        if lkey and lval:
            alert_ids = AlertLabel.objects.filter(
                workspace_id=workspace_id, label_key=lkey, label_value__icontains=lval
            ).values_list("alert_id", flat=True)[:200]
            qs = qs.filter(id__in=list(alert_ids))
        kw = str(args.get("keyword") or "").strip()
        if kw:
            qs = qs.filter(Q(title__icontains=kw) | Q(description__icontains=kw) | Q(host__icontains=kw))
        rows = []
        for a in qs.order_by("-last_fired_at")[:limit]:
            rows.append(
                {
                    "id": a.id,
                    "title": a.title,
                    "host": a.host,
                    "severity": a.severity,
                    "status": a.status,
                    "handling_status": a.handling_status,
                    "trigger_count": a.trigger_count,
                    "labels": a.labels_json or {},
                    "last_fired_at": str(a.last_fired_at),
                }
            )
        return {"count": len(rows), "alerts": rows}

    if tool_name == "query_recent_changes":
        hours = max(1, min(168, int(args.get("hours") or 24)))
        limit = max(1, min(20, int(args.get("limit") or 10)))
        since = timezone.now() - timedelta(hours=hours)
        qs = ChangeEvent.objects.filter(workspace_id=workspace_id, occurred_at__gte=since)
        svc = str(args.get("service") or "").strip()
        if svc:
            qs = qs.filter(Q(service__icontains=svc) | Q(title__icontains=svc))
        kw = str(args.get("keyword") or "").strip()
        if kw:
            qs = qs.filter(Q(title__icontains=kw) | Q(summary__icontains=kw) | Q(version__icontains=kw))
        rows = [
            {
                "id": c.id,
                "title": c.title,
                "service": c.service,
                "env": c.env,
                "change_type": c.change_type,
                "version": c.version,
                "operator": c.operator,
                "occurred_at": str(c.occurred_at),
                "summary": (c.summary or "")[:300],
            }
            for c in qs.order_by("-occurred_at")[:limit]
        ]
        return {"count": len(rows), "changes": rows}

    if tool_name == "query_cmdb_asset":
        query = str(args.get("query") or "").strip()
        limit = max(1, min(10, int(args.get("limit") or 5)))
        qs = CmdbAsset.objects.select_related("source").filter(workspace_id=workspace_id, is_stale=False)
        if query:
            qs = qs.filter(
                Q(primary_ip__icontains=query)
                | Q(hostname__icontains=query)
                | Q(name__icontains=query)
                | Q(external_id__icontains=query)
            )
        rows = [
            {
                "id": a.id,
                "source": a.source.name,
                "asset_type": a.asset_type,
                "name": a.name,
                "primary_ip": a.primary_ip,
                "hostname": a.hostname,
                "mapped_labels": a.mapped_labels or {},
                "attributes": a.attributes or {},
            }
            for a in qs[:limit]
        ]
        return {"count": len(rows), "assets": rows}

    if tool_name == "search_runbooks":
        kw = str(args.get("keyword") or "").strip()
        limit = max(1, min(5, int(args.get("limit") or 3)))
        qs = Runbook.objects.filter(workspace_id=workspace_id, is_active=True)
        if kw:
            qs = qs.filter(
                Q(title__icontains=kw) | Q(description__icontains=kw) | Q(content_markdown__icontains=kw) | Q(category__icontains=kw)
            )
        rows = [
            {
                "id": rb.id,
                "title": rb.title,
                "category": rb.category,
                "content_markdown": (rb.content_markdown or "")[:900],
            }
            for rb in qs.order_by("priority", "-updated_at")[:limit]
        ]
        return {"count": len(rows), "runbooks": rows}

    if tool_name == "search_similar_postmortems":
        kw = str(args.get("keyword") or "").strip()
        limit = max(1, min(5, int(args.get("limit") or 3)))
        qs = IncidentPostmortem.objects.select_related("incident").filter(workspace_id=workspace_id)
        if kw:
            qs = qs.filter(
                Q(title__icontains=kw)
                | Q(root_cause__icontains=kw)
                | Q(impact_summary__icontains=kw)
                | Q(resolution_steps__icontains=kw)
                | Q(lessons_learned__icontains=kw)
            )
        rows = [
            {
                "id": pm.id,
                "incident_no": pm.incident.incident_no if pm.incident_id else "",
                "title": pm.title,
                "root_cause_category": pm.root_cause_category,
                "root_cause": (pm.root_cause or "")[:500],
                "resolution_steps": (pm.resolution_steps or "")[:400],
                "lessons_learned": (pm.lessons_learned or "")[:400],
            }
            for pm in qs.order_by("-updated_at")[:limit]
        ]
        return {"count": len(rows), "postmortems": rows}

    if tool_name == "get_incident_timeline":
        inc_id = args.get("incident_id")
        inc_no = str(args.get("incident_no") or "").strip()
        qs = Incident.objects.filter(workspace_id=workspace_id)
        inc = qs.filter(id=int(inc_id)).first() if inc_id else (qs.filter(incident_no=inc_no).first() if inc_no else None)
        if not inc:
            return {"found": False, "detail": "未找到匹配的故障单"}
        timeline = [
            {
                "event_type": t.event_type,
                "actor_name": t.actor_name,
                "content": (t.content or "")[:400],
                "created_at": str(t.created_at),
            }
            for t in IncidentTimeline.objects.filter(incident=inc).order_by("-created_at")[:12]
        ]
        return {
            "found": True,
            "incident_no": inc.incident_no,
            "title": inc.title,
            "status": inc.status,
            "severity": inc.severity,
            "timeline": timeline,
        }

    raise ValueError(f"未知的内置只读工具：{tool_name}")


@dataclass
class _RegisteredTool:
    name: str
    description: str
    parameters: dict[str, Any]
    source: str  # "builtin" | "mcp_http" | "http_readonly"
    source_name: str
    source_obj: AgentToolSource | None = None
    external_tool_name: str = ""


def build_active_tool_registry(workspace_id: int, cfg: WorkspaceAiSettings) -> dict[str, _RegisteredTool]:
    """Assemble the strict read-only whitelist of built-in + approved external tools for this workspace."""
    tools: dict[str, _RegisteredTool] = {}

    enabled_builtins = cfg.agent_enabled_builtin_tools
    if not isinstance(enabled_builtins, list):
        enabled_builtins = default_agent_builtin_tools()
    enabled_set = set(enabled_builtins)

    for spec in BUILTIN_TOOL_CATALOG:
        if spec["name"] in enabled_set:
            tools[spec["name"]] = _RegisteredTool(
                name=spec["name"],
                description=spec["description"],
                parameters=spec["parameters"],
                source="builtin",
                source_name="BubuSentry 内置只读工具",
            )

    for src in AgentToolSource.objects.filter(workspace_id=workspace_id, is_active=True).order_by("id"):
        if src.source_type == AgentToolSourceType.HTTP_READONLY:
            tname = str((src.config or {}).get("tool_name") or f"http_tool_{src.id}").strip()
            tdesc = str((src.config or {}).get("tool_description") or src.description or src.name).strip()
            schema = (src.config or {}).get("parameters_schema")
            if not isinstance(schema, dict) or not schema:
                schema = {"type": "object", "properties": {"query": {"type": "string"}}}
            # Namespace if colliding with builtin
            reg_name = tname if tname not in tools else f"ext_{src.id}_{tname}"
            tools[reg_name] = _RegisteredTool(
                name=reg_name,
                description=f"[外部只读 HTTP: {src.name}] {tdesc}",
                parameters=schema,
                source=src.source_type,
                source_name=src.name,
                source_obj=src,
                external_tool_name=tname,
            )
        elif src.source_type == AgentToolSourceType.MCP_HTTP:
            allowed = set(src.allowed_tool_names or [])
            if not allowed:
                continue
            discovered_by_name = {
                str(t.get("name")): t
                for t in (src.discovered_tools or [])
                if isinstance(t, dict) and t.get("name")
            }
            for ext_name in sorted(allowed):
                meta = discovered_by_name.get(ext_name) or {}
                reg_name = ext_name if ext_name not in tools else f"mcp_{src.id}_{ext_name}"
                tools[reg_name] = _RegisteredTool(
                    name=reg_name,
                    description=f"[MCP: {src.name}] {meta.get('description') or ext_name}",
                    parameters=meta.get("inputSchema")
                    if isinstance(meta.get("inputSchema"), dict)
                    else {"type": "object", "properties": {}},
                    source=src.source_type,
                    source_name=src.name,
                    source_obj=src,
                    external_tool_name=ext_name,
                )

    return tools


@dataclass
class AgentHarnessResult:
    content: str
    model: str
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    redacted_hits: int = 0
    stop_reason: str = "completed"


def _dispatch_tool(
    workspace_id: int,
    reg_tools: dict[str, _RegisteredTool],
    tool_name: str,
    arguments: dict[str, Any],
    *,
    redaction_rules: list[dict[str, Any]],
    redact_fn,
) -> tuple[dict[str, Any], str, int]:
    t0 = time.monotonic()
    tool = reg_tools.get(tool_name)
    if not tool:
        trace = {
            "tool_name": tool_name,
            "source": "blocked",
            "source_name": "安全白名单拦截",
            "arguments": arguments,
            "ok": False,
            "duration_ms": 0,
            "result_preview": "",
            "error": f"工具 {tool_name} 未在只读白名单中，已拒绝执行。",
        }
        return trace, json.dumps({"error": trace["error"]}, ensure_ascii=False), 0

    if tool.source == "builtin":
        try:
            raw_res = _run_builtin_tool(workspace_id, tool.name, arguments)
            ok = True
            err = ""
            dur = int((time.monotonic() - t0) * 1000)
        except Exception as exc:
            raw_res = {"error": str(exc)}
            ok = False
            err = str(exc)[:300]
            dur = int((time.monotonic() - t0) * 1000)
    else:
        assert tool.source_obj is not None
        ok, raw_res, dur, err = execute_external_tool(
            tool.source_obj, tool.external_tool_name or tool.name, arguments, enforce_whitelist=True
        )
        if not ok:
            raw_res = {"error": err or "外部工具调用失败"}

    serialized = _truncate_json(raw_res)
    redacted_text, hits = redact_fn(serialized, redaction_rules) if redaction_rules else (serialized, 0)
    trace = {
        "tool_name": tool.name,
        "source": tool.source,
        "source_name": tool.source_name,
        "arguments": arguments,
        "ok": ok,
        "duration_ms": dur,
        "result_preview": redacted_text[:500],
        "error": err,
    }
    return trace, redacted_text, hits


def _openai_chat_turn(
    decrypted_cfg: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    openai_tools: list[dict[str, Any]] | None,
    temperature: float,
    max_tokens: int,
    timeout_seconds: int,
) -> dict[str, Any]:
    from .plugins.openai_compatible import post_openai_chat_completions

    data, _ = post_openai_chat_completions(
        decrypted_cfg,
        messages=messages,
        tools=openai_tools,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
        max_timeout=120,
    )
    return data


def run_agent_harness(
    *,
    workspace_id: int,
    cfg: WorkspaceAiSettings,
    provider,
    plugin,
    decrypted_cfg: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    context: dict[str, Any],
    scenario: str,
    redaction_rules: list[dict[str, Any]],
    redact_fn,
) -> AgentHarnessResult:
    """Execute bounded multi-step SRE Agent investigation loop with strict safety guardrails."""
    t_start = time.monotonic()
    max_steps = max(1, min(12, int(cfg.agent_max_steps or 5)))
    max_duration = max(10, min(180, int(cfg.agent_max_duration_seconds or 45)))
    token_budget = max(0, int(cfg.agent_token_budget or 0))

    reg_tools = build_active_tool_registry(workspace_id, cfg)
    if not reg_tools:
        # No tools enabled -> single normal call
        res = plugin.invoke(
            decrypted_cfg,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            context=context,
            scenario=scenario,
            timeout_seconds=provider.timeout_seconds or 45,
            temperature=provider.temperature if provider.temperature is not None else 0.2,
            max_tokens=provider.max_tokens or 1800,
        )
        return AgentHarnessResult(
            content=res.content,
            model=res.model,
            usage=res.usage or {},
            latency_ms=res.latency_ms,
            tool_trace=[],
            stop_reason="no_tools_enabled",
        )

    agent_system = (
        f"{system_prompt}\n\n"
        f"【SRE 多步只读调查模式说明】\n"
        f"你可以使用已授权的只读工具进一步核查告警关联、近期变更、CMDB 资产归属、Runbook 与历史复盘（最多 {max_steps} 步）。\n"
        f"所有工具均为只读调查工具；若已有足够证据，请直接输出最终中文 Markdown 研判报告，无需无意义重复调用。"
    )

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_tokens = 0
    total_redacted_hits = 0
    tool_trace: list[dict[str, Any]] = []
    model_used = str(decrypted_cfg.get("model") or provider.plugin_type)
    stop_reason = "completed"

    # Fast native Tool Calling path for openai_compatible providers
    if provider.plugin_type == "openai_compatible":
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in reg_tools.values()
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent_system},
            {"role": "user", "content": user_prompt},
        ]
        final_content = ""
        step_idx = 0

        while step_idx < max_steps:
            elapsed = time.monotonic() - t_start
            if elapsed >= max_duration:
                stop_reason = "max_duration_reached"
                break
            if token_budget > 0 and total_tokens >= token_budget:
                stop_reason = "token_budget_reached"
                break

            remaining_timeout = max(5, int(max_duration - elapsed))
            data = _openai_chat_turn(
                decrypted_cfg,
                messages=messages,
                openai_tools=openai_tools,
                temperature=provider.temperature if provider.temperature is not None else 0.2,
                max_tokens=provider.max_tokens or 1800,
                timeout_seconds=min(provider.timeout_seconds or 45, remaining_timeout + 5),
            )
            model_used = data.get("model") or model_used
            usage = data.get("usage") or {}
            total_prompt_tokens += int(usage.get("prompt_tokens") or 0)
            total_completion_tokens += int(usage.get("completion_tokens") or 0)
            total_tokens += int(usage.get("total_tokens") or (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))

            choices = data.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
            tool_calls = msg.get("tool_calls") or []

            if not tool_calls:
                final_content = (msg.get("content") or "").strip()
                stop_reason = "completed"
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tool_calls,
                }
            )
            for tc_idx, tc in enumerate(tool_calls):
                if step_idx >= max_steps:
                    stop_reason = "max_steps_reached"
                    # OpenAI tool-calling requires a matching role="tool" message for every tool_call_id
                    for skipped_idx, skipped_tc in enumerate(tool_calls[tc_idx:], start=tc_idx + 1):
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(skipped_tc.get("id") or f"call_skip_{skipped_idx}"),
                                "content": json.dumps(
                                    {"skipped": True, "reason": "max_steps_reached"},
                                    ensure_ascii=False,
                                ),
                            }
                        )
                    break
                step_idx += 1
                fn = tc.get("function") or {}
                tname = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                except Exception:
                    parsed_args = {}

                trace_item, tool_out, hits = _dispatch_tool(
                    workspace_id,
                    reg_tools,
                    tname,
                    parsed_args,
                    redaction_rules=redaction_rules,
                    redact_fn=redact_fn,
                )
                trace_item["step"] = step_idx
                tool_trace.append(trace_item)
                total_redacted_hits += hits

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or f"call_{step_idx}"),
                        "content": tool_out,
                    }
                )
            if step_idx >= max_steps:
                stop_reason = "max_steps_reached"

        # If loop ended due to step/duration/budget cap without final answer, request one clean wrap-up turn
        if not final_content:
            messages.append(
                {
                    "role": "user",
                    "content": "调查步数或预算已达到上限，请基于以上已获取的全部工具证据直接输出最终中文 Markdown 研判结论。",
                }
            )
            data = _openai_chat_turn(
                decrypted_cfg,
                messages=messages,
                openai_tools=None,
                temperature=provider.temperature if provider.temperature is not None else 0.2,
                max_tokens=provider.max_tokens or 1800,
                timeout_seconds=min(provider.timeout_seconds or 45, 30),
            )
            model_used = data.get("model") or model_used
            usage = data.get("usage") or {}
            total_prompt_tokens += int(usage.get("prompt_tokens") or 0)
            total_completion_tokens += int(usage.get("completion_tokens") or 0)
            total_tokens += int(usage.get("total_tokens") or (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))
            choices = data.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
            final_content = (msg.get("content") or "").strip()

        return AgentHarnessResult(
            content=final_content,
            model=model_used,
            usage={
                "prompt_tokens": total_prompt_tokens,
                "completion_tokens": total_completion_tokens,
                "total_tokens": total_tokens,
                "stop_reason": stop_reason,
            },
            latency_ms=int((time.monotonic() - t_start) * 1000),
            tool_trace=tool_trace,
            redacted_hits=total_redacted_hits,
            stop_reason=stop_reason,
        )

    # Generic plugin fallback (Anthropic / Dify / Custom Agent): structured JSON ReAct loop
    tool_catalog_desc = "\n".join(
        f"- `{t.name}`: {t.description} 参数: {json.dumps(t.parameters.get('properties') or {}, ensure_ascii=False)}"
        for t in reg_tools.values()
    )
    react_sys = (
        f"{agent_system}\n\n"
        f"可用只读工具列表：\n{tool_catalog_desc}\n\n"
        f"若需调用工具，请仅输出单行 JSON：{{\"tool_call\": {{\"name\": \"工具名\", \"arguments\": {{...}}}}}}；"
        f"若证据充分，请直接输出最终中文 Markdown 研判报告。"
    )
    transcript = user_prompt
    final_content = ""
    for step_idx in range(1, max_steps + 1):
        if time.monotonic() - t_start >= max_duration:
            stop_reason = "max_duration_reached"
            break
        if token_budget > 0 and total_tokens >= token_budget:
            stop_reason = "token_budget_reached"
            break
        inv = plugin.invoke(
            decrypted_cfg,
            system_prompt=react_sys,
            user_prompt=transcript,
            context=context,
            scenario=scenario,
            timeout_seconds=provider.timeout_seconds or 45,
            temperature=provider.temperature if provider.temperature is not None else 0.2,
            max_tokens=provider.max_tokens or 1800,
        )
        model_used = inv.model or model_used
        u = inv.usage or {}
        total_prompt_tokens += int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
        total_completion_tokens += int(u.get("completion_tokens") or u.get("output_tokens") or 0)
        total_tokens += int(u.get("total_tokens") or (int(u.get("prompt_tokens") or u.get("input_tokens") or 0) + int(u.get("completion_tokens") or u.get("output_tokens") or 0)))

        raw = (inv.content or "").strip()
        call_obj = None
        if raw.startswith("{") and "tool_call" in raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and isinstance(parsed.get("tool_call"), dict):
                    call_obj = parsed["tool_call"]
            except Exception:
                call_obj = None
        if not call_obj:
            final_content = raw
            stop_reason = "completed"
            break
        tname = str(call_obj.get("name") or "").strip()
        targs = call_obj.get("arguments") if isinstance(call_obj.get("arguments"), dict) else {}
        trace_item, tool_out, hits = _dispatch_tool(
            workspace_id,
            reg_tools,
            tname,
            targs,
            redaction_rules=redaction_rules,
            redact_fn=redact_fn,
        )
        trace_item["step"] = step_idx
        tool_trace.append(trace_item)
        total_redacted_hits += hits
        transcript += f"\n\n[Tool Step {step_idx}: {tname}({json.dumps(targs, ensure_ascii=False)})]\n{tool_out}\n"
        if step_idx >= max_steps:
            stop_reason = "max_steps_reached"

    if not final_content:
        inv = plugin.invoke(
            decrypted_cfg,
            system_prompt=system_prompt,
            user_prompt=transcript + "\n\n请基于以上全部调查证据直接给出最终中文 Markdown 研判报告。",
            context=context,
            scenario=scenario,
            timeout_seconds=provider.timeout_seconds or 45,
            temperature=provider.temperature if provider.temperature is not None else 0.2,
            max_tokens=provider.max_tokens or 1800,
        )
        final_content = inv.content
        model_used = inv.model or model_used

    return AgentHarnessResult(
        content=final_content,
        model=model_used,
        usage={
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "total_tokens": total_tokens,
            "stop_reason": stop_reason,
        },
        latency_ms=int((time.monotonic() - t_start) * 1000),
        tool_trace=tool_trace,
        redacted_hits=total_redacted_hits,
        stop_reason=stop_reason,
    )
