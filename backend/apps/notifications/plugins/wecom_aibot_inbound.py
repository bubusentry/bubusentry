"""
Enterprise WeChat AI Bot (Long-Connection WebSocket) Inbound Callback Handlers (S19-04).

Extracted from `wecom_aibot.py` so message discovery / ChatOps / explicit evidence capture and
5-second `template_card_event` callback refreshes stay cleanly separated from the WS transport loop.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from application.url_utils import build_web_url
from apps.notifications.models import NotificationChannel

from .base import CallbackActionIntent
from .inbound import execute_inbound_intent, record_discovered_session
from .wecom_card import (
    build_wecom_aibot_frame,
    build_wecom_template_card_from_spec,
    detect_wecom_evidence_capture,
    parse_wecom_aibot_card_action,
)

logger = logging.getLogger(__name__)


def build_wecom_aibot_callback_card(
    plugin,
    *,
    channel_id: int,
    inc_id: Any,
    ok: bool,
    status_text: str,
    from_userid: str,
    card_task_id: str,
    action_key: str,
) -> dict[str, Any]:
    """Build updated template_card inside WeCom AI Bot's 5s callback window (fail-closed tenant check)."""
    if ok and inc_id:
        try:
            from apps.incidents.models import Incident
            from apps.notifications.card_spec import build_incident_card_spec

            ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
            if ch_obj is not None:
                inc = (
                    Incident.objects.select_related("workspace", "assignee", "team")
                    .filter(pk=int(inc_id), workspace_id=ch_obj.workspace_id)
                    .first()
                )
                if inc is not None:
                    spec = build_incident_card_spec(
                        inc,
                        channel_config=ch_obj.get_decrypted_config(),
                        capabilities=plugin.manifest.capabilities,
                    )
                    return build_wecom_template_card_from_spec(
                        spec,
                        task_id=card_task_id,
                        force_button_interaction=True,
                    )
        except Exception:
            logger.debug("[WeComAIBot ch=%s] Fallback callback card for inc=%s", channel_id, inc_id, exc_info=True)

    detail_path = f"/bubusentry/incidents?incident_id={inc_id}" if inc_id else "/bubusentry/incidents"
    fallback_buttons = (
        [
            {"text": "认领接手", "style": 1, "key": f"ack:{inc_id}"},
            {"text": "标记解决", "style": 2, "key": f"resolve:{inc_id}"},
        ]
        if inc_id
        else [{"text": "查看详情", "style": 2, "key": "noop:0"}]
    )
    card: dict[str, Any] = {
        "card_type": "button_interaction",
        "source": {"desc": "BubuSentry · 状态已更新" if ok else "BubuSentry · 操作提示"},
        "main_title": {
            "title": (status_text if ok else "操作未完成")[:40],
            "desc": (f"操作人：{from_userid}" if ok else status_text)[:40],
        },
        "sub_title_text": status_text[:110],
        "card_action": {"type": 1, "url": build_web_url(detail_path)},
        "button_list": fallback_buttons,
    }
    if card_task_id:
        card["task_id"] = card_task_id
    return card


def build_wecom_aibot_failed_outbox_result(
    *,
    recipient: str,
    frame: dict[str, Any],
    response_body: str,
    raw_error: str,
):
    """Map failed vs in-flight-ambiguous gateway outbox records into honest NotificationResult (S19-R06)."""
    from .base import NotificationResult

    err_str = str(raw_error or "")
    if err_str.startswith("[ambiguous_in_flight]"):
        clean_err = err_str.removeprefix("[ambiguous_in_flight]").strip()
        return NotificationResult(
            success=False,
            recipient=recipient,
            payload=frame,
            response_body=response_body,
            error=clean_err or "消息已发出但等待长连接网关回执超时，投递结果未知",
            delivery_status="unknown",
            evidence={
                "source": "wecom_aibot_gateway_in_flight_timeout",
                "ambiguous_network_error": True,
                "manual_verification_required": True,
            },
        )
    return NotificationResult(
        success=False,
        recipient=recipient,
        payload=frame,
        response_body=response_body,
        error=err_str or "长连接网关发送失败",
        delivery_status="failed",
        evidence={"source": "wecom_aibot_gateway_rejected"},
    )


async def handle_wecom_aibot_msg_callback(
    plugin,
    channel_id: int,
    ws,
    req_id: str | None,
    body: dict[str, Any],
    auto_reply_bind: bool,
) -> None:
    try:
        # Official doc 101834: callback uses `chattype` ("single" / "group"), also handle numeric fallback
        chattype_raw = body.get("chattype") if body.get("chattype") is not None else body.get("chat_type")
        chattype_str = str(chattype_raw or "").lower()
        from_userid = str((body.get("from") or {}).get("userid") or "").strip()
        if chattype_str in ("group", "2"):
            chat_type = 2
            chat_id = str(body.get("chatid") or body.get("chat_id") or "").strip()
        else:
            chat_type = 1
            chat_id = str(body.get("chatid") or body.get("chat_id") or from_userid).strip()

        if chat_id:
            await asyncio.to_thread(
                record_discovered_session,
                channel_id,
                chat_id=chat_id,
                chat_type=chat_type,
                from_user=from_userid,
            )
            logger.info(
                "[WeComAIBot ch=%s] Discovered session chat_type=%s chat_id=%s from=%s",
                channel_id,
                chat_type,
                chat_id,
                from_userid,
            )

        msg_text = str((body.get("text") or {}).get("content") or "").strip()
        if not msg_text and isinstance(body.get("mixed"), dict):
            parts = [
                str((it.get("text") or {}).get("content") or "").strip()
                for it in (body["mixed"].get("msg_item") or [])
                if isinstance(it, dict) and it.get("msgtype") == "text"
            ]
            msg_text = " ".join(p for p in parts if p).strip()

        if chat_id and msg_text:
            cap_target, cap_content = detect_wecom_evidence_capture(msg_text)
            if cap_target and cap_content:
                src_msg_id = str(body.get("msgid") or req_id or "").strip()
                cap_res = await asyncio.to_thread(
                    execute_inbound_intent,
                    channel_id,
                    plugin,
                    CallbackActionIntent(
                        kind="evidence_capture",
                        chat_id=chat_id,
                        text=cap_content,
                        source_message_id=src_msg_id,
                        capture_target=cap_target,
                        external_user_id=from_userid,
                        source_label="企微智能机器人显式收录",
                    ),
                )
                if (cap_res.get("matched") or cap_res.get("reply")) and req_id:
                    reply_frame = build_wecom_aibot_frame(
                        "aibot_respond_msg",
                        req_id=req_id,
                        body={"msgtype": "markdown", "markdown": {"content": str(cap_res.get("reply") or "")}},
                    )
                    await ws.send(json.dumps(reply_frame, ensure_ascii=False))
                    return

            cmd_res = await asyncio.to_thread(
                execute_inbound_intent,
                channel_id,
                plugin,
                CallbackActionIntent(
                    kind="chatops_command",
                    chat_id=chat_id,
                    text=msg_text,
                    external_user_id=from_userid,
                    source_label="企微智能机器人群聊指令",
                ),
            )
            if cmd_res.get("matched") and req_id:
                reply_frame = build_wecom_aibot_frame(
                    "aibot_respond_msg",
                    req_id=req_id,
                    body={"msgtype": "markdown", "markdown": {"content": str(cmd_res.get("reply") or "")}},
                )
                await ws.send(json.dumps(reply_frame, ensure_ascii=False))
                return

        if auto_reply_bind and req_id and chat_id:
            session_kind = "群聊" if chat_type == 2 else "单聊"
            reply_frame = build_wecom_aibot_frame(
                "aibot_respond_msg",
                req_id=req_id,
                body={
                    "msgtype": "markdown",
                    "markdown": {
                        "content": (
                            f"**BubuSentry 已识别当前{session_kind}会话**\n"
                            f"- `chat_type`: `{chat_type}`\n"
                            f"- `chatid`: `{chat_id}`\n\n"
                            "请在 BubuSentry「通知渠道」页面下拉选择该会话保存即可开始接收主动告警推送。"
                        )
                    },
                },
            )
            await ws.send(json.dumps(reply_frame, ensure_ascii=False))
    except Exception:
        logger.exception("[WeComAIBot ch=%s] Error handling aibot_msg_callback", channel_id)


async def handle_wecom_aibot_event_callback(
    plugin,
    channel_id: int,
    ws,
    req_id: str | None,
    body: dict[str, Any],
) -> None:
    try:
        event = body.get("event") or {}
        event_type = str(event.get("eventtype") or "")
        from_userid = str((body.get("from") or {}).get("userid") or "").strip()
        chattype_raw = body.get("chattype") if body.get("chattype") is not None else body.get("chat_type")
        chattype_str = str(chattype_raw or "").lower()
        chat_type = 2 if chattype_str in ("group", "2") else 1
        chat_id = str(body.get("chatid") or body.get("chat_id") or ("" if chat_type == 2 else from_userid)).strip()
        if chat_id:
            await asyncio.to_thread(
                record_discovered_session,
                channel_id,
                chat_id=chat_id,
                chat_type=chat_type,
                from_user=from_userid,
            )
            logger.info(
                "[WeComAIBot ch=%s] Discovered session via event(%s): chat_type=%s chat_id=%s",
                channel_id,
                event_type,
                chat_type,
                chat_id,
            )

        if event_type == "template_card_event":
            card_evt = event.get("template_card_event") or event
            action_key = parse_wecom_aibot_card_action(card_evt)
            card_task_id = str(card_evt.get("task_id") or "").strip()
            outcome = await asyncio.to_thread(
                execute_inbound_intent,
                channel_id,
                plugin,
                CallbackActionIntent(
                    kind="card_action",
                    action_key=action_key,
                    external_user_id=from_userid,
                    source_label="企微智能机器人长连接卡片",
                ),
            )
            ok = bool(outcome.get("ok"))
            status_text = str(outcome.get("status_text") or "")
            inc_id = outcome.get("incident_id")
            inc_status = str(outcome.get("incident_status") or "")
            logger.info(
                "[WeComAIBot ch=%s] template_card_event handled: key=%s task_id=%s user=%s ok=%s status=%s text=%s",
                channel_id,
                action_key,
                card_task_id,
                from_userid,
                ok,
                inc_status,
                status_text,
            )
            if req_id:
                if not ok:
                    # S19-R04: NEVER overwrite shared group card when an unauthorized/failed click occurs!
                    deny_msg = status_text or "无权执行该操作或操作未完成，原卡片保持不变。"
                    reply_frame = build_wecom_aibot_frame(
                        "aibot_respond_msg",
                        req_id=req_id,
                        body={"msgtype": "markdown", "markdown": {"content": f"⚠️ {deny_msg}"}},
                    )
                    await ws.send(json.dumps(reply_frame, ensure_ascii=False))
                else:
                    updated_card = await asyncio.to_thread(
                        build_wecom_aibot_callback_card,
                        plugin,
                        channel_id=channel_id,
                        inc_id=inc_id,
                        ok=ok,
                        status_text=status_text,
                        from_userid=from_userid,
                        card_task_id=card_task_id,
                        action_key=action_key,
                    )
                    update_frame = build_wecom_aibot_frame(
                        "aibot_respond_update_msg",
                        req_id=req_id,
                        body={
                            "response_type": "update_template_card",
                            "template_card": updated_card,
                        },
                    )
                    await ws.send(json.dumps(update_frame, ensure_ascii=False))
    except Exception:
        logger.exception("[WeComAIBot ch=%s] Error handling aibot_event_callback", channel_id)
