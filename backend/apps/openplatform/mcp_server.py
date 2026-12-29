"""Outbound BubuSentry MCP Server (Streamable HTTP JSON-RPC 2.0) for Cursor / Claude Code / Antigravity."""
from __future__ import annotations

import json
import logging
from typing import Any

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import Alert, AlertStatus
from apps.common.secrets import is_sensitive_header_name, mask_secret_value
from apps.incidents.models import Incident, IncidentStatus
from apps.incidents.commands import ack_incident, add_incident_comment, resolve_incident
from apps.incidents.topology import build_incident_topology_summary
from apps.oncall.engine import resolve_oncall_user
from apps.oncall.models import OnCallSchedule
from apps.statuspage.models import NoticeImpact, NoticeStatus, StatusNotice, StatusNoticeUpdate, StatusPage
from apps.statuspage.services import polish_incident_for_status_page
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import has_workspace_role, resolve_workspace_id

from .authentication import _scope_satisfied

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_active_incidents",
        "required_scope": "incidents:read",
        "required_role": WorkspaceRole.VIEWER,
        "description": "查询当前协作空间的故障事件列表（默认返回活跃未解决的故障单，可按级别与状态筛选）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "triggered / acknowledged / resolved / active（默认 active）"},
                "severity": {"type": "string", "description": "可选：P0 / P1 / P2 / P3 / P4"},
                "limit": {"type": "integer", "description": "返回条数上限（默认 20，最大 50）"},
            },
        },
    },
    {
        "name": "get_incident_detail",
        "required_scope": "incidents:read",
        "required_role": WorkspaceRole.VIEWER,
        "description": "获取指定故障单的完整上下文（基本信息、关联告警、最近时间线与依赖拓扑根因摘要）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "integer", "description": "故障单 ID"},
                "incident_no": {"type": "string", "description": "或故障单号（如 INC-20261211-0001）"},
            },
        },
    },
    {
        "name": "ack_incident",
        "required_scope": "incidents:write",
        "required_role": WorkspaceRole.MEMBER,
        "description": "认领接手指定故障单（Acknowledge），并写入审计时间线。",
        "inputSchema": {
            "type": "object",
            "required": ["incident_id"],
            "properties": {
                "incident_id": {"type": "integer", "description": "故障单 ID"},
                "comment": {"type": "string", "description": "认领说明（可选）"},
            },
        },
    },
    {
        "name": "resolve_incident",
        "required_scope": "incidents:write",
        "required_role": WorkspaceRole.MEMBER,
        "description": "将指定故障单标记为已解决（Resolve），可选同步关闭关联告警。",
        "inputSchema": {
            "type": "object",
            "required": ["incident_id"],
            "properties": {
                "incident_id": {"type": "integer", "description": "故障单 ID"},
                "comment": {"type": "string", "description": "恢复与处理说明"},
                "sync_close_alerts": {"type": "boolean", "description": "是否同步关闭关联告警（默认 true）"},
            },
        },
    },
    {
        "name": "add_incident_note",
        "required_scope": "incidents:write",
        "required_role": WorkspaceRole.MEMBER,
        "description": "向指定故障单的审计时间线追加排查进展或根因备注（支持 Markdown）。",
        "inputSchema": {
            "type": "object",
            "required": ["incident_id", "content"],
            "properties": {
                "incident_id": {"type": "integer", "description": "故障单 ID"},
                "content": {"type": "string", "description": "Markdown 排查进展内容"},
            },
        },
    },
    {
        "name": "list_active_alerts",
        "required_scope": "alerts:read",
        "required_role": WorkspaceRole.VIEWER,
        "description": "查询当前协作空间正在触发中（firing）的实时告警列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "description": "可选：P0 / P1 / P2 / P3 / P4"},
                "host": {"type": "string", "description": "可选：按主机名模糊匹配"},
                "limit": {"type": "integer", "description": "返回条数上限（默认 20，最大 50）"},
            },
        },
    },
    {
        "name": "who_is_oncall",
        "required_scope": "oncall:read",
        "required_role": WorkspaceRole.VIEWER,
        "description": "查询当前协作空间各值班排班表此时此刻正在值班的负责人。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "schedule_id": {"type": "integer", "description": "可选：仅查询指定排班表 ID"},
            },
        },
    },
    {
        "name": "create_status_notice_draft",
        "required_scope": "statuspage:write",
        "required_role": WorkspaceRole.ADMIN,
        "description": "基于内部故障单在指定状态页生成一条【未发布】的脱敏对外通报草稿（绝不绕过人工审核直接对外发布）。",
        "inputSchema": {
            "type": "object",
            "required": ["status_page_id", "incident_id"],
            "properties": {
                "status_page_id": {"type": "integer", "description": "目标状态页 ID"},
                "incident_id": {"type": "integer", "description": "关联内部故障单 ID"},
                "impact": {
                    "type": "string",
                    "enum": ["none", "minor", "major", "critical", "maintenance"],
                    "description": "可选：显式指定通报影响等级（未传时优先采用 AI 评估值，否则为待定 none）",
                },
                "use_ai_polish": {"type": "boolean", "description": "是否调用空间已配 AI 模型自动脱敏润色（默认 false）"},
            },
        },
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in MCP_TOOLS}


def _jsonrpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _sanitize_mcp_audit_value(val: Any, *, depth: int = 0) -> Any:
    """Recursively mask sensitive fields and bound payload size before persisting to ApiKeyAccessLog."""
    if depth >= 5:
        return "<truncated>"
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        return val if len(val) <= 500 else (val[:500] + f"... (共 {len(val)} 字)")
    if isinstance(val, list):
        items = [_sanitize_mcp_audit_value(v, depth=depth + 1) for v in val[:15]]
        if len(val) > 15:
            items.append(f"... (+{len(val) - 15} items)")
        return items
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(val.items()):
            if idx >= 25:
                out["__truncated__"] = f"+{len(val) - 25} keys"
                break
            ks = str(k)
            if is_sensitive_header_name(ks) or any(
                s in ks.lower() for s in ("password", "secret", "token", "api_key", "apikey", "credential")
            ):
                out[ks] = mask_secret_value(str(v or "")) if v else ""
            else:
                out[ks] = _sanitize_mcp_audit_value(v, depth=depth + 1)
        return out
    s = str(val)
    return s if len(s) <= 500 else (s[:500] + "...")


def _attach_mcp_audit(
    request,
    *,
    rpc_method: str,
    tool_name: str = "",
    status: str = "ok",
    arguments: Any = None,
    result: Any = None,
    error: str = "",
) -> None:
    """Attach sanitized MCP method/tool-calling context onto raw Django request for RequestIdMiddleware."""
    raw_req = getattr(request, "_request", request)
    base_path = (getattr(raw_req, "path", None) or "/api/v1/openplatform/mcp/").rstrip("/") + "/"
    suffix = f"#tools/call:{tool_name}" if tool_name else f"#{rpc_method or 'unknown'}"
    raw_req._bubusentry_audit_path = f"{base_path}{suffix}"[:255]
    detail: dict[str, Any] = {
        "protocol": "mcp",
        "rpc_method": str(rpc_method or "")[:64],
        "tool_name": str(tool_name or "")[:64],
        "status": str(status or "ok")[:24],
    }
    if arguments is not None:
        detail["arguments"] = _sanitize_mcp_audit_value(arguments)
    if result is not None:
        detail["result"] = _sanitize_mcp_audit_value(result)
    if error:
        detail["error"] = str(error)[:500]
    raw_req._bubusentry_audit_detail = detail


def _is_tool_authorized(request, workspace_id: int, tool: dict[str, Any]) -> tuple[bool, str]:
    ak = getattr(request, "api_key", None) or getattr(getattr(request, "_request", None), "_bubusentry_api_key", None)
    if ak is not None:
        if ak.workspace_id != workspace_id:
            return False, "API 密钥无权访问目标协作空间"
        if not _scope_satisfied(ak.scopes or [], tool["required_scope"]):
            return False, f"当前 API 密钥缺少权限范围：{tool['required_scope']}"
    if not has_workspace_role(request.user, workspace_id, tool["required_role"]):
        return False, f"当前账号角色不足（需要 {tool['required_role']}）"
    return True, ""


def _resolve_incident(workspace_id: int, args: dict[str, Any]) -> Incident | None:
    inc_id = args.get("incident_id")
    inc_no = str(args.get("incident_no") or "").strip()
    qs = Incident.objects.select_related("assignee", "team").filter(workspace_id=workspace_id)
    if inc_id and str(inc_id).isdigit():
        return qs.filter(pk=int(inc_id)).first()
    if inc_no:
        return qs.filter(incident_no=inc_no).first()
    return None


def _run_mcp_tool(tool_name: str, args: dict[str, Any], *, workspace_id: int, actor) -> dict[str, Any]:
    if tool_name == "list_active_incidents":
        status_arg = str(args.get("status") or "active").strip().lower()
        sev_arg = str(args.get("severity") or "").strip().upper()
        limit = max(1, min(int(args.get("limit") or 20), 50))
        qs = Incident.objects.select_related("assignee", "team").filter(workspace_id=workspace_id)
        if status_arg == "active":
            qs = qs.exclude(status=IncidentStatus.RESOLVED)
        elif status_arg in ("triggered", "acknowledged", "resolved"):
            qs = qs.filter(status=status_arg)
        if sev_arg in ("P0", "P1", "P2", "P3", "P4"):
            qs = qs.filter(severity=sev_arg)
        rows = []
        for inc in qs.order_by("-triggered_at")[:limit]:
            rows.append(
                {
                    "id": inc.id,
                    "incident_no": inc.incident_no,
                    "title": inc.title,
                    "severity": inc.severity,
                    "status": inc.status,
                    "assignee": (getattr(inc.assignee, "name", "") or inc.assignee.username) if inc.assignee else "",
                    "team": inc.team.name if inc.team else "",
                    "alert_count": inc.alert_count,
                    "triggered_at": inc.triggered_at.isoformat() if inc.triggered_at else None,
                }
            )
        return {"count": len(rows), "incidents": rows}

    if tool_name == "get_incident_detail":
        inc = _resolve_incident(workspace_id, args)
        if not inc:
            raise ValueError("未找到对应故障单（或不属于当前协作空间）。")
        alerts = list(
            Alert.objects.filter(incident_id=inc.id)
            .values("id", "severity", "title", "host", "status", "trigger_count")[:20]
        )
        timelines = list(
            inc.timelines.order_by("-created_at")
            .values("id", "event_type", "actor_name", "content", "created_at")[:15]
        )
        for tl in timelines:
            if tl["created_at"]:
                tl["created_at"] = tl["created_at"].isoformat()
        topo = build_incident_topology_summary(inc)
        return {
            "id": inc.id,
            "incident_no": inc.incident_no,
            "title": inc.title,
            "description": inc.description,
            "severity": inc.severity,
            "status": inc.status,
            "assignee": (getattr(inc.assignee, "name", "") or inc.assignee.username) if inc.assignee else "",
            "team": inc.team.name if inc.team else "",
            "labels": inc.labels_json or {},
            "alert_count": inc.alert_count,
            "alerts": alerts,
            "recent_timelines": timelines,
            "topology_root_cause_nodes": topo.get("root_cause_nodes", []),
            "topology_summary": topo.get("summary_text", ""),
        }

    if tool_name == "ack_incident":
        inc = _resolve_incident(workspace_id, args)
        if not inc:
            raise ValueError("未找到对应故障单。")
        ack_incident(inc, actor=actor, comment=str(args.get("comment") or "通过 BubuSentry MCP 认领"))
        inc.refresh_from_db()
        return {"ok": True, "incident_no": inc.incident_no, "status": inc.status}

    if tool_name == "resolve_incident":
        inc = _resolve_incident(workspace_id, args)
        if not inc:
            raise ValueError("未找到对应故障单。")
        resolve_incident(
            inc,
            actor=actor,
            comment=str(args.get("comment") or "通过 BubuSentry MCP 标记解决"),
            sync_close_alerts=bool(args.get("sync_close_alerts", True)),
        )
        inc.refresh_from_db()
        return {"ok": True, "incident_no": inc.incident_no, "status": inc.status}

    if tool_name == "add_incident_note":
        inc = _resolve_incident(workspace_id, args)
        if not inc:
            raise ValueError("未找到对应故障单。")
        content = str(args.get("content") or "").strip()
        if not content:
            raise ValueError("备注内容不能为空。")
        tl = add_incident_comment(inc, actor=actor, content=content)
        return {"ok": True, "incident_no": inc.incident_no, "timeline_id": tl.id}

    if tool_name == "list_active_alerts":
        sev_arg = str(args.get("severity") or "").strip().upper()
        host_arg = str(args.get("host") or "").strip()
        limit = max(1, min(int(args.get("limit") or 20), 50))
        qs = Alert.objects.filter(workspace_id=workspace_id, status=AlertStatus.FIRING)
        if sev_arg in ("P0", "P1", "P2", "P3", "P4"):
            qs = qs.filter(severity=sev_arg)
        if host_arg:
            qs = qs.filter(host__icontains=host_arg)
        rows = list(
            qs.order_by("-last_fired_at").values(
                "id", "severity", "title", "host", "handling_status", "trigger_count", "incident_id", "labels_json"
            )[:limit]
        )
        return {"count": len(rows), "alerts": rows}

    if tool_name == "who_is_oncall":
        sched_id = args.get("schedule_id")
        qs = OnCallSchedule.objects.filter(workspace_id=workspace_id, is_active=True)
        if sched_id and str(sched_id).isdigit():
            qs = qs.filter(pk=int(sched_id))
        now = timezone.now()
        results = []
        for sched in qs.order_by("id")[:30]:
            resolved = resolve_oncall_user(sched.id, at_time=now)
            u_info = (resolved or {}).get("user") or {}
            results.append(
                {
                    "schedule_id": sched.id,
                    "schedule_name": sched.name,
                    "oncall_user": u_info.get("name") or u_info.get("username") or "当前无人排班",
                    "oncall_user_id": (resolved or {}).get("user_id"),
                    "layer_name": (resolved or {}).get("layer_name", ""),
                    "mobile": u_info.get("mobile", ""),
                }
            )
        return {"at": now.isoformat(), "schedules": results}

    if tool_name == "create_status_notice_draft":
        page_id = args.get("status_page_id")
        inc = _resolve_incident(workspace_id, args)
        if not inc:
            raise ValueError("未找到对应故障单。")
        page = StatusPage.objects.filter(pk=int(page_id), workspace_id=workspace_id).first() if page_id else None
        if not page:
            raise ValueError("未找到目标状态页（或不属于当前空间）。")
        use_ai = bool(args.get("use_ai_polish", False))
        explicit_impact = str(args.get("impact") or "").strip().lower()
        if explicit_impact and explicit_impact not in NoticeImpact.values:
            raise ValueError(f"无效影响等级：{explicit_impact}，可选：{', '.join(NoticeImpact.values)}")
        draft = (
            polish_incident_for_status_page(incident=inc, target_status=NoticeStatus.INVESTIGATING)
            if use_ai
            else {
                "title": f"部分业务服务出现波动（{inc.severity}）",
                "message": "我们监测到部分业务服务出现异常波动，技术团队已介入调查处理，请稍后关注状态页更新。",
                "suggested_impact": "",
            }
        )
        ai_impact = str(draft.get("suggested_impact") or "").strip().lower()
        resolved_impact = (
            explicit_impact
            if explicit_impact in NoticeImpact.values
            else (ai_impact if ai_impact in NoticeImpact.values else NoticeImpact.NONE)
        )
        notice = StatusNotice.objects.create(
            workspace_id=workspace_id,
            status_page=page,
            linked_incident=inc,
            title=str(draft.get("title") or "服务波动通报草稿")[:200],
            status=NoticeStatus.INVESTIGATING,
            impact=resolved_impact,
            is_published=False,
            created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
        )
        StatusNoticeUpdate.objects.create(
            notice=notice,
            status=NoticeStatus.INVESTIGATING,
            message=str(draft.get("message") or ""),
            is_public=False,
            created_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
        )
        return {
            "ok": True,
            "notice_id": notice.id,
            "status_page": page.name,
            "is_published": False,
            "title": notice.title,
            "message": draft.get("message", ""),
            "used_ai": bool(draft.get("used_ai", False)),
            "fallback_reason": str(draft.get("fallback_reason", "")),
        }

    raise ValueError(f"未知 MCP 工具：{tool_name}")


class BubuSentryMcpServerView(APIView):
    """
    Standard MCP Streamable HTTP Server endpoint (`/api/v1/openplatform/mcp/`).
    Supports `initialize`, `notifications/initialized`, `ping`, `tools/list`, and `tools/call`.
    Authenticated via Workspace API Key (`X-BubuSentry-Api-Key`) or JWT + `X-Workspace-Id`.
    """

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(summary="查询 BubuSentry MCP Server 元信息与当前凭证可用工具清单")
    def get(self, request):
        ws_id = resolve_workspace_id(request)
        if ws_id is None:
            return Response({"detail": "必须使用空间 API Key 或指定 X-Workspace-Id。"}, status=400)
        allowed = []
        for t in MCP_TOOLS:
            ok, _ = _is_tool_authorized(request, ws_id, t)
            if ok:
                allowed.append(
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "required_scope": t["required_scope"],
                        "inputSchema": t["inputSchema"],
                    }
                )
        _attach_mcp_audit(
            request,
            rpc_method="metadata",
            status="ok",
            result={"tools_count": len(allowed), "tool_names": [t["name"] for t in allowed]},
        )
        return Response(
            {
                "name": "bubusentry-mcp",
                "version": "1.0.0",
                "protocol": "mcp-streamable-http",
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "workspace_id": ws_id,
                "tools": allowed,
            }
        )

    @extend_schema(summary="BubuSentry MCP Server JSON-RPC 2.0 Streamable HTTP 入口")
    def post(self, request):
        ws_id = resolve_workspace_id(request)
        body = request.data if isinstance(request.data, dict) else {}
        req_id = body.get("id")
        method = str(body.get("method") or "").strip()
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        if ws_id is None:
            return Response(_jsonrpc_error(req_id, -32001, "缺少协作空间上下文（请使用空间 API Key 或 X-Workspace-Id）"), status=400)

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            res = {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "bubusentry-mcp", "version": "1.0.0"},
            }
            _attach_mcp_audit(request, rpc_method="initialize", status="ok", arguments=params, result=res)
            return Response(_jsonrpc_ok(req_id, res))

        if method in ("notifications/initialized", "initialized"):
            _attach_mcp_audit(request, rpc_method=method, status="ok", result={})
            return Response(_jsonrpc_ok(req_id, {}))

        if method == "ping":
            res = {"pong": True, "workspace_id": ws_id}
            _attach_mcp_audit(request, rpc_method="ping", status="ok", result=res)
            return Response(_jsonrpc_ok(req_id, res))

        if method == "tools/list":
            tools_out = []
            for t in MCP_TOOLS:
                ok, _ = _is_tool_authorized(request, ws_id, t)
                if ok:
                    tools_out.append(
                        {
                            "name": t["name"],
                            "description": t["description"],
                            "inputSchema": t["inputSchema"],
                        }
                    )
            _attach_mcp_audit(
                request,
                rpc_method="tools/list",
                status="ok",
                result={"tools_count": len(tools_out), "tool_names": [t["name"] for t in tools_out]},
            )
            return Response(_jsonrpc_ok(req_id, {"tools": tools_out}))

        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            tool = TOOLS_BY_NAME.get(tool_name)
            if not tool:
                msg = f"未注册的 MCP 工具：{tool_name}"
                _attach_mcp_audit(
                    request,
                    rpc_method="tools/call",
                    tool_name=tool_name or "unknown",
                    status="error",
                    arguments=arguments,
                    error=msg,
                )
                return Response(_jsonrpc_error(req_id, -32601, msg))
            ok, deny_reason = _is_tool_authorized(request, ws_id, tool)
            if not ok:
                _attach_mcp_audit(
                    request,
                    rpc_method="tools/call",
                    tool_name=tool_name,
                    status="denied",
                    arguments=arguments,
                    error=deny_reason,
                )
                return Response(_jsonrpc_error(req_id, -32003, deny_reason))
            try:
                result_obj = _run_mcp_tool(tool_name, arguments, workspace_id=ws_id, actor=request.user)
                _attach_mcp_audit(
                    request,
                    rpc_method="tools/call",
                    tool_name=tool_name,
                    status="ok",
                    arguments=arguments,
                    result=result_obj,
                )
                return Response(
                    _jsonrpc_ok(
                        req_id,
                        {
                            "content": [{"type": "text", "text": json.dumps(result_obj, ensure_ascii=False, indent=2)}],
                            "structuredContent": result_obj,
                            "isError": False,
                        },
                    )
                )
            except Exception as exc:
                _attach_mcp_audit(
                    request,
                    rpc_method="tools/call",
                    tool_name=tool_name,
                    status="error",
                    arguments=arguments,
                    error=str(exc),
                )
                return Response(
                    _jsonrpc_ok(
                        req_id,
                        {
                            "content": [{"type": "text", "text": f"工具执行失败：{exc}"}],
                            "isError": True,
                        },
                    )
                )

        msg = f"不支持的 MCP 方法：{method}"
        _attach_mcp_audit(request, rpc_method=method or "unknown", status="error", arguments=params, error=msg)
        return Response(_jsonrpc_error(req_id, -32601, msg))
