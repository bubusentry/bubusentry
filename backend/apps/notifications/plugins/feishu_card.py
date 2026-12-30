"""
Feishu / Lark Interactive Card Rendering, Update API & Inbound Event Helpers (S19-03).

Extracted from `feishu_ws.py` so Feishu Card JSON rendering, `PATCH` in-place refresh,
message retrieval for evidence capture, and Card-First button / `select_static` parsing
stay cleanly separated from the WebSocket transport loop.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

import requests
from django.core.cache import cache

from application.url_utils import build_web_url
from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.common.secrets import sanitize_secret_text
from apps.notifications.card_spec import (
    IncidentCardSpec,
    build_incident_card_spec_from_context,
)
from apps.notifications.notifiers.base import NotificationResult, render_template

from .base import CardUpdateResult

logger = logging.getLogger(__name__)

DEFAULT_FEISHU_API_BASE = "https://open.feishu.cn"
DEFAULT_FEISHU_CAPTURE_EMOJI_TYPES = "PIN"

# Feishu IM Open API error codes indicating the target message/card is permanently non-updatable
# (withdrawn, deleted, invalid message_id, card update window expired, or not a card).
FEISHU_CARD_EXPIRED_CODES: frozenset[int] = frozenset({230002, 230011, 230025, 230072, 231003})

_QUOTED_CAPTURE_TIMELINE_HINTS = ("收录", "记入时间线", "加入时间线", "写入时间线", "/capture", "capture")
_QUOTED_CAPTURE_ACTION_HINTS = ("记入改进", "加入改进", "转改进", "转待办", "action_item")


def get_feishu_tenant_access_token(
    api_base: str,
    app_id: str,
    app_secret: str,
    *,
    use_cache: bool = True,
) -> tuple[str, str]:
    base = (api_base or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    clean_id = (app_id or "").strip()
    clean_secret = (app_secret or "").strip()
    if not (clean_id and clean_secret):
        return "", "缺少飞书 app_id 或 app_secret"
    secret_hash = hashlib.sha256(f"{base}:{clean_secret}".encode("utf-8")).hexdigest()[:12]
    cache_key = f"bubusentry:feishu:tenant_token:{clean_id}:{secret_hash}"
    if use_cache:
        cached = cache.get(cache_key)
        if cached:
            return str(cached), ""
    try:
        resp = requests.post(
            f"{base}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": clean_id, "app_secret": clean_secret},
            timeout=(3.0, 8.0),
        )
        data = resp.json() if resp.content else {}
        if resp.status_code == 200 and data.get("code") == 0 and data.get("tenant_access_token"):
            token = str(data["tenant_access_token"])
            if use_cache:
                ttl = max(300, int(data.get("expire", 7200)) - 200)
                cache.set(cache_key, token, timeout=ttl)
            return token, ""
        return "", f"获取飞书 tenant_access_token 失败: {data.get('msg') or resp.text[:200]}"
    except Exception as exc:
        return "", f"请求飞书鉴权接口异常: {exc}"


def sanitize_feishu_card_markdown(text: str) -> str:
    """Feishu Card JSON 1.0 `markdown` (lark_md) does not support inline backtick spans (`code`)."""
    if not text or "`" not in text:
        return text
    return re.sub(r"`([^`\n]+)`", r"\1", text)


def _format_duration_cn(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem}s" if rem else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h {rem_m}m" if rem_m else f"{hours}h"


def list_workspace_reassign_candidates(workspace_id: int, *, limit: int = 20) -> list[dict[str, str]]:
    """Return active workspace MEMBER+ users only (never VIEWER or cross-workspace users)."""
    from apps.workspace.models import WORKSPACE_ROLE_RANK, WorkspaceMember, WorkspaceRole

    min_rank = WORKSPACE_ROLE_RANK[WorkspaceRole.MEMBER]
    allowed_roles = [role for role, rank in WORKSPACE_ROLE_RANK.items() if rank >= min_rank]
    members = (
        WorkspaceMember.objects.select_related("user")
        .filter(
            workspace_id=workspace_id,
            role_code__in=allowed_roles,
            user__is_active=True,
        )
        .order_by("user_id")[:limit]
    )
    out: list[dict[str, str]] = []
    seen: set[int] = set()
    for m in members:
        u = m.user
        if not u or u.id in seen:
            continue
        seen.add(u.id)
        label = (getattr(u, "name", "") or u.username or f"User#{u.id}")[:40]
        out.append({"user_id": str(u.id), "label": label})
    return out


def build_feishu_card_from_spec(
    spec: IncidentCardSpec,
    *,
    template_override: str = "",
    context: dict[str, Any] | None = None,
    reassign_candidates: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Render a vendor-neutral `IncidentCardSpec` into a rich Card-First Feishu Interactive Card."""
    sev = spec.severity or "P2"
    status_val = spec.status or "triggered"
    header_color = "red" if sev in ("P0", "P1") else "orange" if sev == "P2" else "blue"
    if status_val == "resolved":
        header_color = "green"
    elif status_val == "acknowledged":
        header_color = "turquoise"

    if (template_override or "").strip() and isinstance(context, dict):
        body_md = sanitize_feishu_card_markdown(render_template(template_override, context))
    else:
        assignee_txt = spec.assignee_name or "待认领"
        if spec.team_name:
            assignee_txt = f"{assignee_txt}（{spec.team_name}）"
        lines = [
            f"**故障单号**：{spec.incident_no}　|　**级别**：{sev}　|　**状态**：{spec.status_display}",
            f"**负责人**：{assignee_txt}　|　**聚合告警**：{spec.alert_count} 条　|　**持续**：{_format_duration_cn(spec.duration_seconds)}",
        ]
        if status_val == "resolved" and (spec.mtta_seconds is not None or spec.mttr_seconds is not None):
            lines.append(
                f"**响应耗时**：MTTA {_format_duration_cn(spec.mtta_seconds)}　|　MTTR {_format_duration_cn(spec.mttr_seconds)}"
            )
        if spec.snoozed_until and status_val != "resolved":
            lines.append(f"**通知暂缓至**：{spec.snoozed_until[:19].replace('T', ' ')}")
        if spec.cmdb_summary:
            cmdb_pairs = " · ".join(f"{k}={v}" for k, v in list(spec.cmdb_summary.items())[:6])
            lines.append(f"**归属与影响面**：{cmdb_pairs}")
        if spec.recent_change is not None:
            chg = spec.recent_change
            ver = f" ({chg.version})" if chg.version else ""
            op = f" · {chg.operator}" if chg.operator else ""
            lines.append(f"**近期关联变更**：{chg.title}{ver}{op}")
        if spec.warroom is not None:
            lines.append(f"**活跃作战室**：{spec.warroom.chat_name}")
        body_md = sanitize_feishu_card_markdown("\n".join(lines))

    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": body_md}]

    if spec.ai_summary is not None and spec.ai_summary.summary_lines:
        ai = spec.ai_summary
        cite_txt = (
            f"已核验 {ai.verified_citations}/{ai.total_citations} 条引用"
            if ai.total_citations > 0
            else "无外部引用"
        )
        ai_lines = [f"**🤖 AI 只读研判摘要**（{cite_txt}）"]
        for line in ai.summary_lines[:2]:
            ai_lines.append(f"- {line}")
        ai_lines.append(f"*{ai.read_only_notice}*")
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": sanitize_feishu_card_markdown("\n".join(ai_lines))})

    button_actions: list[dict[str, Any]] = []
    picker_actions: list[dict[str, Any]] = []

    for act in spec.allowed_actions:
        if act.action_type in ("ack", "resolve", "create_warroom", "ai_triage"):
            icon_prefix = {
                "ack": "✅ ",
                "resolve": "🎉 ",
                "create_warroom": "🚨 ",
                "ai_triage": "🤖 ",
            }.get(act.action_type, "")
            btn_type = "primary" if act.style == "primary" else "danger" if act.style == "danger" else "default"
            button_actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": f"{icon_prefix}{act.label}"},
                    "type": btn_type,
                    "value": {
                        "action_key": act.key,
                        "action": act.action_type,
                        "incident_id": spec.incident_id,
                    },
                }
            )
        elif act.action_type in ("snooze", "severity") and act.options:
            placeholder = "⏸ 暂缓通知" if act.action_type == "snooze" else "⚡ 调整级别"
            picker_actions.append(
                {
                    "tag": "select_static",
                    "placeholder": {"tag": "plain_text", "content": placeholder},
                    "value": {"action_type": act.action_type, "incident_id": spec.incident_id},
                    "options": [
                        {"text": {"tag": "plain_text", "content": opt["label"]}, "value": opt["value"]}
                        for opt in act.options
                    ],
                }
            )
        elif act.action_type == "reassign":
            cands = (
                reassign_candidates
                if reassign_candidates is not None
                else list_workspace_reassign_candidates(spec.workspace_id)
            )
            if cands:
                picker_actions.append(
                    {
                        "tag": "select_static",
                        "placeholder": {"tag": "plain_text", "content": "👤 转派处理人"},
                        "value": {"action_type": "reassign", "incident_id": spec.incident_id},
                        "options": [
                            {
                                "text": {"tag": "plain_text", "content": c["label"]},
                                "value": f"reassign:{spec.incident_id}:user:{c['user_id']}",
                            }
                            for c in cands
                        ],
                    }
                )

    detail_url = spec.detail_url or build_web_url(f"/bubusentry/incidents?incident_id={spec.incident_id}")
    if status_val == "resolved":
        button_actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "📑 查看详情 / 复盘"},
                "type": "default",
                "url": spec.postmortem_url or detail_url,
            }
        )
    else:
        button_actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔍 查看详情"},
                "type": "default",
                "url": detail_url,
            }
        )

    if button_actions:
        elements.append({"tag": "action", "actions": button_actions})
    if picker_actions:
        elements.append({"tag": "action", "actions": picker_actions})

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"[{sev}] {spec.title[:90]}"},
            "template": header_color,
        },
        "elements": elements,
    }


def build_feishu_interactive_card(
    context: dict[str, Any],
    template_override: str = "",
    *,
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Build Feishu interactive card, preferring `IncidentCardSpec` with frozen-context retry fidelity."""
    try:
        spec = build_incident_card_spec_from_context(
            context,
            channel_config=channel_config,
            capabilities=capabilities,
        )
        if spec is not None:
            return build_feishu_card_from_spec(spec, template_override=template_override, context=context)
    except Exception:
        logger.debug("Fallback to lightweight Feishu card for context", exc_info=True)

    inc = context.get("incident") or {}

    # Lightweight fallback for test pings or standalone non-incident notifications
    inc_no = inc.get("incident_no", "-")
    sev = inc.get("severity", "P2")
    title = inc.get("title", "BubuSentry 通知")
    status_val = inc.get("status", "triggered")
    detail_url = context.get("detail_url", "") or build_web_url("/bubusentry/incidents")
    assignee = context.get("assignee_name", "待认领")

    header_color = "red" if sev in ("P0", "P1") else "orange" if sev == "P2" else "blue"
    if status_val == "resolved":
        header_color = "green"
    elif status_val == "acknowledged":
        header_color = "turquoise"

    body_md = (
        sanitize_feishu_card_markdown(render_template(template_override, context))
        if (template_override or "").strip()
        else (
            f"**故障单号**：{inc_no}　|　**级别**：{sev}\n"
            f"**当班负责人**：{assignee}　|　**聚合告警**：{inc.get('alert_count', 1)} 条\n"
            f"**说明**：{(inc.get('description') or '请尽快介入排查')[:400]}"
        )
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"[{sev}] {title[:90]}"},
            "template": header_color,
        },
        "elements": [
            {"tag": "markdown", "content": body_md},
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🔍 查看详情"},
                        "type": "default",
                        "url": detail_url,
                    }
                ],
            },
        ],
    }


def send_feishu_card_via_api(
    config: dict[str, Any],
    *,
    receive_id: str,
    receive_id_type: str = "chat_id",
    card_dict: dict[str, Any],
    token_getter=None,
) -> NotificationResult:
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        return NotificationResult(success=False, error="飞书长连接插件缺少 app_id 或 app_secret")
    if not receive_id:
        return NotificationResult(success=False, error="未配置飞书接收会话 chat_id / open_id")

    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err:
        return NotificationResult(
            success=False,
            recipient=receive_id,
            error=sanitize_secret_text(err, max_len=300, extra_secrets=[app_secret]),
        )
    secrets_list = [app_secret, token]

    payload = {
        "receive_id": receive_id,
        "msg_type": "interactive",
        "content": json.dumps(card_dict, ensure_ascii=False),
    }
    try:
        resp = requests.post(
            f"{api_base}/open-apis/im/v1/messages",
            params={"receive_id_type": receive_id_type},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
            timeout=(3.0, 10.0),
        )
        body = {}
        try:
            if resp.content:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    body = parsed
        except Exception:
            body = {}
        if resp.status_code == 200 and isinstance(body, dict) and "code" in body:
            ok = body.get("code") == 0
            msg_id = str((body.get("data") or {}).get("message_id") or "").strip()
            return NotificationResult(
                success=ok,
                recipient=receive_id,
                payload=payload,
                response_body=(resp.text or "")[:1000],
                error="" if ok else f"飞书发送失败: {body.get('msg') or (resp.text or '')[:200]}",
                delivery_status="success" if ok else "failed",
                external_message_id=msg_id,
                evidence={
                    "source": "feishu_im_receipt" if ok else "feishu_im_rejected",
                    "http_status": resp.status_code,
                    "code": body.get("code"),
                },
            )
        hdrs = dict(resp.headers.items()) if getattr(resp, "headers", None) and hasattr(resp.headers, "items") else None
        receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", hdrs)
        return NotificationResult(
            success=receipt.ok,
            recipient=receive_id,
            payload=payload,
            response_body=(resp.text or "")[:1000],
            error=receipt.error_msg,
            delivery_status=receipt.delivery_status,
            external_message_id=receipt.external_id,
            evidence=receipt.evidence,
        )
    except Exception as exc:
        safe_err = sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list)
        disp = classify_http_delivery_exception(exc)
        if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            return NotificationResult(
                success=False,
                recipient=receive_id,
                payload=payload,
                error=safe_err,
                delivery_status="unknown",
                evidence={
                    "source": "ambiguous_network_error",
                    "ambiguous_network_error": True,
                    "manual_verification_required": True,
                },
            )
        return NotificationResult(
            success=False,
            recipient=receive_id,
            payload=payload,
            error=safe_err,
            delivery_status="failed",
            evidence={"source": "network_error"},
        )


def patch_feishu_card_via_api(
    config: dict[str, Any],
    *,
    message_id: str,
    card_dict: dict[str, Any],
    extra_secrets: list[str] | None = None,
    token_getter=None,
) -> CardUpdateResult:
    """In-place refresh a delivered Feishu interactive card via `PATCH /open-apis/im/v1/messages/{message_id}`."""
    clean_msg_id = str(message_id or "").strip()
    if not clean_msg_id:
        return CardUpdateResult(ok=False, status="skipped", reason="缺少飞书消息 message_id，无法原地刷新。")

    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]
    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=clean_msg_id,
            reason=sanitize_secret_text(err or "飞书鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    try:
        resp = requests.patch(
            f"{api_base}/open-apis/im/v1/messages/{clean_msg_id}",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"content": json.dumps(card_dict, ensure_ascii=False)},
            timeout=(3.0, 10.0),
        )
        body: dict[str, Any] = {}
        try:
            if resp.content:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    body = parsed
        except Exception:
            body = {}
        code = body.get("code")
        if resp.status_code == 200 and code == 0:
            return CardUpdateResult(
                ok=True,
                status="synced",
                external_message_id=clean_msg_id,
                raw_response=(resp.text or "")[:500],
            )
        if resp.status_code in (404, 410) or (isinstance(code, int) and code in FEISHU_CARD_EXPIRED_CODES):
            return CardUpdateResult(
                ok=False,
                status="expired",
                external_message_id=clean_msg_id,
                reason=sanitize_secret_text(
                    f"飞书卡片已撤回/删除或超更新窗 (http={resp.status_code}, code={code}, msg={body.get('msg', '')})",
                    max_len=300,
                    extra_secrets=secrets_list,
                ),
            )
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=clean_msg_id,
            reason=sanitize_secret_text(
                f"飞书卡片刷新失败 (http={resp.status_code}, code={code}, msg={body.get('msg') or (resp.text or '')[:160]})",
                max_len=300,
                extra_secrets=secrets_list,
            ),
        )
    except Exception as exc:
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=clean_msg_id,
            reason=sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list),
        )


def _extract_feishu_message_text(msg_type: str, raw_content: str) -> str:
    """Extract clean readable text from Feishu `text` or `post` JSON message content."""
    if not raw_content:
        return ""
    try:
        parsed = json.loads(raw_content) if isinstance(raw_content, str) and raw_content.strip().startswith("{") else raw_content
    except Exception:
        return str(raw_content).strip()
    if not isinstance(parsed, dict):
        return str(parsed).strip()
    if msg_type == "text" or "text" in parsed:
        return str(parsed.get("text") or "").strip()
    if msg_type == "post" or "content" in parsed:
        parts: list[str] = []
        title = str(parsed.get("title") or "").strip()
        if title:
            parts.append(title)
        rows = parsed.get("content")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, list):
                    row_txt = "".join(str(el.get("text") or "") for el in row if isinstance(el, dict))
                    if row_txt.strip():
                        parts.append(row_txt.strip())
        return "\n".join(parts).strip()
    return json.dumps(parsed, ensure_ascii=False)[:1000]


def fetch_feishu_message_summary(
    config: dict[str, Any],
    *,
    message_id: str,
    extra_secrets: list[str] | None = None,
    token_getter=None,
) -> tuple[str, str]:
    """Fetch `(chat_id, plain_text)` for a Feishu message_id to support explicit reaction/quote capture."""
    clean_id = str(message_id or "").strip()
    if not clean_id:
        return "", ""
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]
    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        return "", ""
    secrets_list.append(token)
    try:
        resp = requests.get(
            f"{api_base}/open-apis/im/v1/messages/{clean_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        if resp.status_code != 200 or body.get("code") != 0:
            return "", ""
        items = (body.get("data") or {}).get("items") or []
        item = items[0] if isinstance(items, list) and items else (body.get("data") or {})
        if not isinstance(item, dict):
            return "", ""
        chat_id = str(item.get("chat_id") or "").strip()
        msg_type = str(item.get("msg_type") or "text").strip()
        raw_content = str(((item.get("body") or {}).get("content")) or "")
        text = _extract_feishu_message_text(msg_type, raw_content)
        return chat_id, text
    except Exception as exc:
        logger.warning(
            "Failed to fetch Feishu message %s: %s",
            clean_id,
            sanitize_secret_text(exc, max_len=200, extra_secrets=secrets_list),
        )
        return "", ""


def parse_feishu_card_action_key(action_obj: dict[str, Any] | None) -> tuple[str, int | None]:
    """Parse Card-First button clicks, `select_static` dropdown options, and legacy button payloads."""
    if not isinstance(action_obj, dict):
        return "", None
    val = action_obj.get("value") if isinstance(action_obj.get("value"), dict) else {}
    option = str(action_obj.get("option") or "").strip()
    if option and ":" in option:
        parts = option.split(":")
        inc_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        return option, inc_id
    explicit_key = str(val.get("action_key") or "").strip()
    if explicit_key and ":" in explicit_key:
        parts = explicit_key.split(":")
        inc_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        return explicit_key, inc_id
    legacy_act = str(val.get("action") or "").strip()
    legacy_id = val.get("incident_id")
    if legacy_act and str(legacy_id or "").isdigit():
        return f"{legacy_act}:{int(legacy_id)}", int(legacy_id)
    return "", None


def parse_feishu_capture_emoji_types(config: dict[str, Any] | None) -> set[str]:
    """Return normalized upper-case Feishu emoji_type set configured for explicit timeline capture."""
    cfg = config if isinstance(config, dict) else {}
    if "capture_emoji_types" not in cfg or cfg.get("capture_emoji_types") is None:
        raw = DEFAULT_FEISHU_CAPTURE_EMOJI_TYPES
    else:
        raw = str(cfg.get("capture_emoji_types") or "")
    return {tok.strip().upper() for tok in raw.split(",") if tok.strip()}


def detect_quoted_capture_target(reply_text: str) -> str | None:
    """Return `'action_item'` or `'timeline'` ONLY when a quoted reply explicitly requests capture."""
    cleaned = re.sub(r"@[^\s]+\s*", "", (reply_text or "").strip()).strip().lower()
    if not cleaned:
        return None
    if any(hint in cleaned for hint in _QUOTED_CAPTURE_ACTION_HINTS):
        return "action_item"
    if any(hint in cleaned for hint in _QUOTED_CAPTURE_TIMELINE_HINTS):
        return "timeline"
    return None
