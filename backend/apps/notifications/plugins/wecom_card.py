"""
Shared Enterprise WeChat (WeCom) Template Card Rendering & Callback Helpers (S19-04).

Shared between:
  - `wecom_app.py` (Enterprise WeChat Self-Built App: HTTP callback + 72h single-use `update_template_card`)
  - `wecom_aibot.py` (Enterprise WeChat Intelligent Robot WS: 5s callback `aibot_respond_update_msg`)

Consumes vendor-neutral `IncidentCardSpec` (and `build_incident_card_spec_from_context` for retry
content fidelity) and renders Card-First `template_card` payloads (`button_interaction` with up to
6 buttons + `button_selection` quick action picker, or `text_notice` when resolved).
"""
from __future__ import annotations

import logging
import re
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any

from application.url_utils import build_web_url
from apps.notifications.card_spec import (
    IncidentCardSpec,
    build_incident_card_spec_from_context,
    list_workspace_reassign_candidates,
)
from apps.notifications.notifiers.base import render_template

logger = logging.getLogger(__name__)

# Official WeCom `update_template_card` response_code lifetime (72 hours, single-use)
WECOM_RESPONSE_CODE_TTL_SECONDS = 72 * 3600

# Official WeCom error codes indicating response_code is expired, already consumed, or invalid
WECOM_CARD_EXPIRED_ERRCODES: frozenset[int] = frozenset({60140})

WECOM_ERROR_HINTS: dict[int, str] = {
    846601: "机器人未开启长连接模式（请在企微管理后台切换为 API 长连接模式）",
    846607: "发送命中限制（企微要求必须先有用户在该群/单聊中给机器人发过消息，或已触发频控 30条/分钟）",
    846609: "机器人未完成长连接订阅 (aibot_subscribe)",
    853000: "无效的 BotID 或 Secret，请核对企微长连接凭证",
    93019: "不合法的机器人 ID",
}

_CAPTURE_ACTION_RE = re.compile(r"^(?:记入改进项|记入改进|加入改进|转改进|转待办|action_item)[:：\s]+(.+)$", re.IGNORECASE | re.DOTALL)
_CAPTURE_TIMELINE_RE = re.compile(r"^(?:收录|记入时间线|加入时间线|写入时间线|/capture|capture)[:：\s]+(.+)$", re.IGNORECASE | re.DOTALL)


def format_wecom_error(errcode: int, errmsg: str) -> str:
    hint = WECOM_ERROR_HINTS.get(errcode)
    if hint:
        return f"[{errcode}] {hint} ({errmsg})"
    return f"[{errcode}] {errmsg or 'unknown error'}"


def build_wecom_aibot_frame(
    cmd: str,
    body: dict[str, Any] | None = None,
    req_id: str | None = None,
) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "cmd": cmd,
        "headers": {"req_id": req_id or uuid.uuid4().hex},
    }
    if body is not None:
        frame["body"] = body
    return frame


def _format_duration_short(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m{rem}s" if rem else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h{rem_m}m" if rem_m else f"{hours}h"


def build_wecom_template_card_from_spec(
    spec: IncidentCardSpec,
    *,
    task_id: str = "",
    template_override: str = "",
    context: dict[str, Any] | None = None,
    reassign_candidates: list[dict[str, str]] | None = None,
    force_button_interaction: bool = False,
) -> dict[str, Any]:
    """
    Render a vendor-neutral `IncidentCardSpec` into an official WeCom `template_card`.
    - Active incidents use `button_interaction` (action buttons + `button_selection` picker <= 10 options).
    - Resolved incidents use `text_notice` (or disabled button summary if `force_button_interaction=True`)
      with a direct link to the postmortem / incident detail page.
    """
    sev = spec.severity or "P2"
    status_val = spec.status or "triggered"
    is_resolved = status_val == "resolved"

    assignee_txt = spec.assignee_name or "待认领"
    if spec.team_name:
        assignee_txt = f"{assignee_txt} ({spec.team_name})"

    horizontal_list: list[dict[str, Any]] = [
        {"keyname": "负责人", "value": assignee_txt[:32]},
        {"keyname": "状态 / 告警", "value": f"{spec.status_display} · {spec.alert_count}条"[:32]},
    ]
    if is_resolved and (spec.mtta_seconds is not None or spec.mttr_seconds is not None):
        horizontal_list.append(
            {
                "keyname": "响应耗时",
                "value": f"MTTA {_format_duration_short(spec.mtta_seconds)} / MTTR {_format_duration_short(spec.mttr_seconds)}"[:32],
            }
        )
    else:
        horizontal_list.append({"keyname": "持续时长", "value": _format_duration_short(spec.duration_seconds)[:32]})

    if spec.cmdb_summary and len(horizontal_list) < 6:
        cmdb_txt = " · ".join(f"{k}={v}" for k, v in list(spec.cmdb_summary.items())[:3])
        horizontal_list.append({"keyname": "归属资产", "value": cmdb_txt[:32]})
    if spec.recent_change is not None and len(horizontal_list) < 6:
        chg_txt = f"{spec.recent_change.title}"
        if spec.recent_change.version:
            chg_txt = f"{chg_txt} ({spec.recent_change.version})"
        horizontal_list.append({"keyname": "近期变更", "value": chg_txt[:32]})
    if spec.warroom is not None and len(horizontal_list) < 6:
        horizontal_list.append({"keyname": "活跃作战室", "value": spec.warroom.chat_name[:32]})

    if (template_override or "").strip() and isinstance(context, dict):
        sub_title = render_template(template_override, context).replace("\n", " ").strip()[:110]
    else:
        sub_parts: list[str] = []
        if spec.snoozed_until and not is_resolved:
            sub_parts.append(f"暂缓至 {spec.snoozed_until[:16].replace('T', ' ')}")
        if spec.ai_summary is not None and spec.ai_summary.summary_lines:
            sub_parts.append(f"AI只读研判：{spec.ai_summary.summary_lines[0]}")
        elif isinstance(context, dict) and (context.get("action_comment") or "").strip():
            sub_parts.append(str(context.get("action_comment")).strip())
        elif isinstance(context, dict) and ((context.get("incident") or {}).get("description") or "").strip():
            sub_parts.append(str((context.get("incident") or {}).get("description")).strip())
        sub_title = (" | ".join(sub_parts) or ("故障已恢复，点击查看详情或复盘" if is_resolved else "请尽快认领处置"))[:110]

    detail_url = spec.detail_url or build_web_url(f"/bubusentry/incidents?incident_id={spec.incident_id}")
    cta_url = (spec.postmortem_url or detail_url) if is_resolved else detail_url

    button_list: list[dict[str, Any]] = []
    selection_options: list[dict[str, str]] = []

    if not is_resolved:
        max_direct_buttons = 5
        for act in spec.allowed_actions:
            if act.action_type in ("ack", "resolve", "create_warroom", "ai_triage") and len(button_list) < max_direct_buttons:
                style_val = 1 if act.style == "primary" else 3 if act.style == "danger" else 2
                button_list.append(
                    {
                        "text": act.label[:10],
                        "style": style_val,
                        "key": act.key,
                    }
                )
            elif act.action_type == "snooze" and act.options:
                for opt in act.options[:3]:
                    if len(selection_options) < 10:
                        selection_options.append({"id": opt["value"], "text": f"暂缓 {opt['label']}"[:16]})
            elif act.action_type == "severity" and act.options:
                for opt in act.options[:3]:
                    if len(selection_options) < 10:
                        selection_options.append({"id": opt["value"], "text": f"改级为 {opt['label']}"[:16]})
            elif act.action_type == "reassign":
                cands = (
                    reassign_candidates
                    if reassign_candidates is not None
                    else list_workspace_reassign_candidates(spec.workspace_id, limit=4)
                )
                for c in cands:
                    if len(selection_options) < 10:
                        selection_options.append(
                            {
                                "id": f"reassign:{spec.incident_id}:user:{c['user_id']}",
                                "text": f"转派 {c['label']}"[:16],
                            }
                        )

    if selection_options and not is_resolved:
        button_list = button_list[:5] + [
            {"text": "执行所选", "style": 1, "key": f"quick_action:{spec.incident_id}"}
        ]

    use_button_card = (not is_resolved and (bool(button_list) or bool(selection_options))) or force_button_interaction
    card: dict[str, Any] = {
        "card_type": "button_interaction" if use_button_card else "text_notice",
        "source": {
            "desc": f"BubuSentry · {'已恢复' if is_resolved else sev}",
            "desc_color": 0,
        },
        "main_title": {
            "title": f"[{sev}] {spec.title}"[:40],
            "desc": f"单号 {spec.incident_no}"[:40],
        },
        "sub_title_text": sub_title,
        "horizontal_content_list": horizontal_list[:6],
        "card_action": {"type": 1, "url": cta_url},
    }

    if use_button_card:
        card["task_id"] = task_id or f"bs-card-{spec.incident_id}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        if button_list:
            card["button_list"] = button_list
        else:
            card["button_list"] = [{"text": "已解决", "style": 2, "key": f"resolve:{spec.incident_id}"}]
        if selection_options and not is_resolved:
            card["button_selection"] = {
                "question_key": f"quick_action:{spec.incident_id}",
                "title": "更多处置",
                "option_list": selection_options[:10],
            }
    else:
        card["jump_list"] = [{"type": 1, "url": cta_url, "title": "查看详情 / 复盘" if is_resolved else "查看故障详情"}]

    return card


def build_wecom_template_card_from_context(
    context: dict[str, Any],
    *,
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
    task_id: str = "",
    template_override: str = "",
) -> dict[str, Any]:
    """Build WeCom template_card from notification context with frozen-snapshot retry fidelity."""
    try:
        spec = build_incident_card_spec_from_context(
            context,
            channel_config=channel_config,
            capabilities=capabilities,
        )
        if spec is not None:
            return build_wecom_template_card_from_spec(
                spec,
                task_id=task_id,
                template_override=template_override,
                context=context,
            )
    except Exception:
        logger.debug("Fallback to lightweight WeCom card for context", exc_info=True)

    # Lightweight fallback for test pings or standalone non-incident notifications
    inc = (context or {}).get("incident") or {}
    incident_id = inc.get("id", 0)
    event_type = str((context or {}).get("event_type") or "incident.triggered")
    is_status_update = event_type in ("incident.acknowledged", "incident.resolved")
    detail_url = (context or {}).get("detail_url", "") or build_web_url("/bubusentry/incidents")
    sev = str(inc.get("severity", "P2"))
    prefix = (
        "✅ 已认领"
        if event_type == "incident.acknowledged"
        else "🎉 已恢复"
        if event_type == "incident.resolved"
        else sev
    )
    sub_text = (
        render_template(template_override, context).replace("\n", " ").strip()[:110]
        if (template_override or "").strip() and isinstance(context, dict)
        else (
            str((context or {}).get("action_comment") or "")[:110]
            if is_status_update
            else (str(inc.get("description", ""))[:110] or "请尽快认领处置")
        )
    )
    card: dict[str, Any] = {
        "card_type": "text_notice" if (is_status_update or not incident_id) else "button_interaction",
        "source": {"desc": f"BubuSentry · {prefix}"},
        "main_title": {
            "title": f"[{prefix}] {str(inc.get('title', 'BubuSentry 告警'))[:40]}",
            "desc": f"单号 {inc.get('incident_no', '-')}",
        },
        "sub_title_text": sub_text,
        "horizontal_content_list": [
            {
                "keyname": "处理人" if is_status_update else "值班负责人",
                "value": str((context or {}).get("actor_name") or (context or {}).get("assignee_name", "待认领"))[:32],
            },
            {"keyname": "关联告警数", "value": str(inc.get("alert_count", 1))},
        ],
        "card_action": {"type": 1, "url": detail_url},
    }
    if incident_id and not is_status_update:
        card["task_id"] = task_id or f"bs-inc-{incident_id}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        card["button_list"] = [
            {"text": "认领接手", "style": 1, "key": f"ack:{incident_id}"},
            {"text": "标记解决", "style": 2, "key": f"resolve:{incident_id}"},
        ]
    return card


def build_wecom_aibot_send_body(
    config: dict[str, Any],
    context: dict[str, Any],
    recipients_wecom_ids: list[str] | None = None,
    template_override: str = "",
    *,
    capabilities: list[str] | set[str] | None = None,
) -> tuple[str, int, dict[str, Any], str]:
    """
    Build official `aibot_send_msg` body (`chatid`, `chat_type`, `msgtype`, payload).
    Returns (chatid, chat_type, body_dict, error_message).
    """
    chat_type = int(config.get("chat_type") or 2)
    chatid = str(config.get("chatid") or "").strip()

    # For single chat (chat_type=1), allow recipient's bound wecom_userid when chatid is not pinned
    if chat_type == 1 and not chatid and recipients_wecom_ids:
        chatid = recipients_wecom_ids[0]

    if not chatid:
        return (
            "",
            chat_type,
            {},
            "未配置目标会话 chatid（请先启动长连接网关并在企微群/私聊给机器人发一条消息以自动发现，或手动填写）",
        )

    msg_mode = str(config.get("msg_mode") or "markdown").strip()
    inc = context.get("incident") or {}

    if msg_mode == "template_card":
        incident_id = inc.get("id", 0)
        task_id = f"bs-aibot-{incident_id}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        card = build_wecom_template_card_from_context(
            context,
            channel_config=config,
            capabilities=capabilities,
            task_id=task_id,
            template_override=template_override,
        )
        body = {
            "chatid": chatid,
            "chat_type": chat_type,
            "msgtype": "template_card",
            "template_card": card,
        }
    else:
        content = render_template(template_override, context)
        # Official limit: markdown.content <= 20480 bytes UTF-8
        content_bytes = content.encode("utf-8")
        if len(content_bytes) > 20000:
            content = content_bytes[:20000].decode("utf-8", errors="ignore") + "\n..."
        body = {
            "chatid": chatid,
            "chat_type": chat_type,
            "msgtype": "markdown",
            "markdown": {"content": content},
        }

    return chatid, chat_type, body, ""


def parse_wecom_xml_card_action(inner_xml: ET.Element) -> str:
    """
    Extract normalized BubuSentry action_key from decrypted WeCom App XML `template_card_event`.
    Prefers direct `EventKey` (button click) unless it is a `quick_action:*` selection wrapper,
    in which case the selected `<SelectedItems>/<SelectedItem>/<OptionIds>/<OptionId>` is extracted.
    """
    event_key = (inner_xml.findtext("EventKey") or "").strip()
    if event_key and ":" in event_key and not event_key.startswith("quick_action:"):
        return event_key
    for opt in inner_xml.findall(".//SelectedItems/SelectedItem/OptionIds/OptionId"):
        val = (opt.text or "").strip()
        if val and ":" in val:
            return val
    return event_key if (event_key and ":" in event_key) else ""


def parse_wecom_aibot_card_action(card_evt: dict[str, Any] | None) -> str:
    """
    Extract normalized BubuSentry action_key from WeCom AI Bot JSON `template_card_event`.
    Supports both button clicks (`event_key`) and `button_selection` (`selected_items`).
    """
    if not isinstance(card_evt, dict):
        return ""
    event_key = str(card_evt.get("event_key") or "").strip()
    if event_key and ":" in event_key and not event_key.startswith("quick_action:"):
        return event_key

    sel_root = card_evt.get("selected_items")
    items: list[Any] = []
    if isinstance(sel_root, dict):
        raw_items = sel_root.get("selected_item") or sel_root.get("items") or []
        items = raw_items if isinstance(raw_items, list) else [raw_items]
    elif isinstance(sel_root, list):
        items = sel_root

    for item in items:
        if not isinstance(item, dict):
            continue
        opt_ids_obj = item.get("option_ids")
        opt_list: list[Any] = []
        if isinstance(opt_ids_obj, dict):
            raw_opt = opt_ids_obj.get("option_id") or []
            opt_list = raw_opt if isinstance(raw_opt, list) else [raw_opt]
        elif isinstance(opt_ids_obj, list):
            opt_list = opt_ids_obj
        for opt in opt_list:
            s = str(opt or "").strip()
            if s and ":" in s:
                return s
    return event_key if (event_key and ":" in event_key) else ""


def detect_wecom_evidence_capture(raw_text: str) -> tuple[str | None, str]:
    """
    Detect explicit War Room evidence capture directives in WeCom group messages.
    Returns `(capture_target, cleaned_content)` where `capture_target` is `'action_item'` or `'timeline'`,
    or `(None, '')` for ordinary chat messages (never silently captures general conversation).
    """
    cleaned = re.sub(r"@[^\s]+\s*", "", (raw_text or "").strip()).strip()
    if not cleaned:
        return None, ""
    m_act = _CAPTURE_ACTION_RE.match(cleaned)
    if m_act:
        content = m_act.group(1).strip()
        if content:
            return "action_item", content
    m_tl = _CAPTURE_TIMELINE_RE.match(cleaned)
    if m_tl:
        content = m_tl.group(1).strip()
        if content:
            return "timeline", content
    return None, ""
