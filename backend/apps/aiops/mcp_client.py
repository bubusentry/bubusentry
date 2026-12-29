"""MCP Streamable HTTP (JSON-RPC 2.0) & Read-Only HTTP Tool client with strict safety guards."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

import jmespath
import requests

from .crypto import decrypt_provider_config
from .models import AgentToolSource, AgentToolSourceType

logger = logging.getLogger(__name__)
_SAFE_READONLY_METHODS = {"GET", "POST"}
_DANGEROUS_TOOL_NAME_RE = re.compile(
    r"(?i)(delete|remove|drop|destroy|terminate|kill|restart|reboot|exec|shell|write|update|patch|put|create|scale|drain|cordon)"
)


def _validate_endpoint_url(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("接口 URL 必须为合法的 http:// 或 https:// 地址")
    return cleaned


def _build_headers(decrypted_cfg: dict[str, Any], *, is_mcp: bool = False) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/json, text/event-stream" if is_mcp else "application/json",
    }
    if is_mcp:
        headers["Content-Type"] = "application/json"
    auth = str(decrypted_cfg.get("authorization") or "").strip()
    api_key = str(decrypted_cfg.get("api_key") or "").strip()
    if auth:
        headers["Authorization"] = auth
    elif api_key:
        headers["Authorization"] = api_key if " " in api_key else f"Bearer {api_key}"
    extra = decrypted_cfg.get("headers") or decrypted_cfg.get("extra_headers")
    if isinstance(extra, dict):
        for k, v in extra.items():
            if str(k).strip():
                headers[str(k).strip()] = str(v)
    return headers


def _parse_mcp_response(resp: requests.Response) -> dict[str, Any]:
    """Parse either plain JSON-RPC 2.0 response or SSE-framed `data: {...}` stream."""
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "text/event-stream" in ctype:
        last_json: dict[str, Any] | None = None
        for line in (resp.text or "").splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    last_json = parsed
            except Exception:
                continue
        if last_json is not None:
            return last_json
        raise RuntimeError("MCP SSE 响应中未解析到合法的 JSON-RPC 帧")
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("MCP 响应格式非法（非 JSON 对象）")
    return data


def _mcp_rpc_call(
    endpoint_url: str,
    headers: dict[str, str],
    method: str,
    params: dict[str, Any] | None = None,
    timeout_seconds: int = 15,
    rpc_id: int = 1,
) -> dict[str, Any]:
    url = _validate_endpoint_url(endpoint_url)
    payload = {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": method,
        "params": params or {},
    }
    resp = requests.post(
        url,
        json=payload,
        headers=headers,
        timeout=max(3, min(int(timeout_seconds or 15), 60)),
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"MCP Server 返回 HTTP {resp.status_code}: {(resp.text or '')[:240]}")
    body = _parse_mcp_response(resp)
    if "error" in body and body["error"]:
        err = body["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(f"MCP RPC 错误 ({method}): {msg}")
    return body.get("result") if isinstance(body.get("result"), dict) else {"raw": body.get("result")}


def discover_source_tools(source: AgentToolSource) -> tuple[list[dict[str, Any]], str]:
    """Discover tools from an MCP Server (`tools/list`) or synthesize descriptor for `http_readonly`."""
    decrypted = decrypt_provider_config(source.config or {})
    if source.source_type == AgentToolSourceType.HTTP_READONLY:
        _validate_endpoint_url(source.endpoint_url)
        tool_name = str(decrypted.get("tool_name") or f"http_tool_{source.id}").strip()
        tool_desc = str(decrypted.get("tool_description") or source.description or source.name).strip()
        schema = decrypted.get("parameters_schema")
        if not isinstance(schema, dict) or not schema:
            schema = {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "查询参数 / PromQL / LogQL / 资源关键词"},
                },
                "required": [],
            }
        tools = [
            {
                "name": tool_name,
                "description": tool_desc,
                "inputSchema": schema,
                "read_only_hint": True,
                "risk_flag": False,
            }
        ]
        return tools, f"已就绪 1 个只读 HTTP 工具：{tool_name}"

    # MCP Streamable HTTP discovery (`tools/list`)
    headers = _build_headers(decrypted, is_mcp=True)
    result = _mcp_rpc_call(
        source.endpoint_url,
        headers,
        "tools/list",
        {},
        timeout_seconds=source.timeout_seconds or 15,
    )
    raw_tools = result.get("tools") or []
    tools: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"]).strip()
        annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
        ro_hint = bool(annotations.get("readOnlyHint"))
        risk = bool(_DANGEROUS_TOOL_NAME_RE.search(name)) and not ro_hint
        tools.append(
            {
                "name": name,
                "description": str(item.get("description") or "").strip()[:500],
                "inputSchema": item.get("inputSchema")
                if isinstance(item.get("inputSchema"), dict)
                else {"type": "object", "properties": {}},
                "read_only_hint": ro_hint or not risk,
                "risk_flag": risk,
            }
        )
    return tools, f"成功从 MCP Server 发现 {len(tools)} 个工具（请勾选需要放行的只读工具白名单）"


def execute_external_tool(
    source: AgentToolSource,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    enforce_whitelist: bool = True,
) -> tuple[bool, Any, int, str]:
    """Invoke a whitelisted external MCP or read-only HTTP tool and return `(ok, result, duration_ms, error)`."""
    t0 = time.monotonic()
    args = arguments if isinstance(arguments, dict) else {}
    decrypted = decrypt_provider_config(source.config or {})

    if source.source_type == AgentToolSourceType.MCP_HTTP:
        if enforce_whitelist and tool_name not in (source.allowed_tool_names or []):
            return (
                False,
                None,
                int((time.monotonic() - t0) * 1000),
                f"工具 {tool_name} 不在管理员批准的只读白名单内，已拦截。",
            )
        try:
            headers = _build_headers(decrypted, is_mcp=True)
            result = _mcp_rpc_call(
                source.endpoint_url,
                headers,
                "tools/call",
                {"name": tool_name, "arguments": args},
                timeout_seconds=source.timeout_seconds or 15,
            )
            # Extract MCP text content cleanly when available
            content = result.get("content")
            if isinstance(content, list):
                texts = [
                    str(c.get("text"))
                    for c in content
                    if isinstance(c, dict) and c.get("type") == "text" and c.get("text") is not None
                ]
                out: Any = "\n".join(texts) if texts else result
            else:
                out = result
            is_err = bool(result.get("isError"))
            return (not is_err), out, int((time.monotonic() - t0) * 1000), (str(out)[:300] if is_err else "")
        except Exception as exc:
            return False, None, int((time.monotonic() - t0) * 1000), str(exc)[:400]

    # Read-only HTTP tool
    method = str(decrypted.get("method") or "GET").upper()
    if method not in _SAFE_READONLY_METHODS:
        return (
            False,
            None,
            int((time.monotonic() - t0) * 1000),
            f"安全策略拦截：只读 HTTP 工具仅允许 GET / POST，拒绝 {method}",
        )
    try:
        url = _validate_endpoint_url(source.endpoint_url)
        remaining_args = dict(args)
        for k, v in list(remaining_args.items()):
            token = "{" + str(k) + "}"
            if token in url:
                url = url.replace(token, quote(str(v), safe=""))
                remaining_args.pop(k, None)
        headers = _build_headers(decrypted, is_mcp=False)
        timeout = max(3, min(int(source.timeout_seconds or 15), 60))
        if method == "GET":
            resp = requests.get(url, params=remaining_args, headers=headers, timeout=timeout)
        else:
            resp = requests.post(url, json=remaining_args, headers=headers, timeout=timeout)
        if resp.status_code >= 400:
            return (
                False,
                None,
                int((time.monotonic() - t0) * 1000),
                f"HTTP {resp.status_code}: {(resp.text or '')[:300]}",
            )
        try:
            body: Any = resp.json()
        except Exception:
            body = (resp.text or "")[:3000]
        jmes = str(decrypted.get("response_jmespath") or "").strip()
        if jmes and isinstance(body, (dict, list)):
            try:
                extracted = jmespath.search(jmes, body)
                if extracted is not None:
                    body = extracted
            except Exception:
                logger.debug("JMESPath extraction failed for expression=%s", jmes, exc_info=True)
        return True, body, int((time.monotonic() - t0) * 1000), ""
    except Exception as exc:
        return False, None, int((time.monotonic() - t0) * 1000), str(exc)[:400]
