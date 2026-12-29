"""
WeCom Intelligent Robot (企业微信智能机器人 · WebSocket 长连接模式) Plugin.

Implements official WeCom AI Bot WebSocket API protocol (docs 101805 / 101833 / 101834 / 101835 / 101836 / 101837 / 101780):
  - Endpoint: `wss://openws.work.weixin.qq.com` (configurable via `ws_url`)
  - Auth: `cmd: "aibot_subscribe"` with `body: {bot_id, secret}`
  - Heartbeat: `cmd: "ping"` every 30s
  - Active push: `cmd: "aibot_send_msg"` with `body: {chatid, chat_type, msgtype, markdown|template_card}`
  - Inbound callbacks:
      - `aibot_msg_callback`: auto-discovers group/single `chatid` and optionally replies via `aibot_respond_msg`
      - `aibot_event_callback`: handles `template_card_event` (ack/resolve + 5s `aibot_respond_update_msg`) & `disconnected_event`
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from django.utils import timezone

from application.url_utils import build_web_url
from apps.notifications.models import (
    ChannelGatewayState,
    GatewayCommandStatus,
    GatewayConnectionStatus,
    GatewayOutboundCommand,
    NotificationChannelType,
    get_users_external_id_map,
    get_users_external_ids_ordered,
)
from apps.notifications.notifiers.base import NotificationResult, render_template
from apps.pipeline.locks import sqlite_write_lock

from .base import (
    BaseLongConnectionPlugin,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
)
from .inbound import (
    claim_pending_commands,
    complete_outbound_command,
    handle_incident_card_action,
    record_discovered_session,
    update_gateway_state,
)

logger = logging.getLogger(__name__)

DEFAULT_WECOM_WS_URL = "wss://openws.work.weixin.qq.com"
HEARTBEAT_INTERVAL_SECONDS = 30
OUTBOX_POLL_INTERVAL_SECONDS = 0.4

WECOM_ERROR_HINTS: dict[int, str] = {
    846601: "机器人未开启长连接模式（请在企微管理后台切换为 API 长连接模式）",
    846607: "发送命中限制（企微要求必须先有用户在该群/单聊中给机器人发过消息，或已触发频控 30条/分钟）",
    846609: "机器人未完成长连接订阅 (aibot_subscribe)",
    853000: "无效的 BotID 或 Secret，请核对企微长连接凭证",
    93019: "不合法的机器人 ID",
}


def format_wecom_error(errcode: int, errmsg: str) -> str:
    hint = WECOM_ERROR_HINTS.get(errcode)
    if hint:
        return f"[{errcode}] {hint} ({errmsg})"
    return f"[{errcode}] {errmsg or 'unknown error'}"


def build_wecom_aibot_send_body(
    config: dict[str, Any],
    context: dict[str, Any],
    recipients_wecom_ids: list[str] | None = None,
    template_override: str = "",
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
        event_type = str(context.get("event_type") or "incident.triggered")
        is_status_update = event_type in ("incident.acknowledged", "incident.resolved")
        detail_url = context.get("detail_url", "") or build_web_url("/bubusentry/incidents")
        task_id = f"ah-aibot-{incident_id}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        prefix = (
            "✅ 已认领"
            if event_type == "incident.acknowledged"
            else "🎉 已恢复"
            if event_type == "incident.resolved"
            else str(inc.get("severity", "P2"))
        )
        card: dict[str, Any] = {
            "card_type": "text_notice" if (is_status_update or not incident_id) else "button_interaction",
            "source": {"desc": f"BubuSentry · {prefix}"},
            "main_title": {
                "title": f"[{prefix}] {str(inc.get('title', 'BubuSentry 告警'))[:40]}",
                "desc": f"单号 {inc.get('incident_no', '-')}",
            },
            "sub_title_text": (
                str(context.get("action_comment") or "")[:110]
                if is_status_update
                else (str(inc.get("description", ""))[:110] or "请尽快认领处置")
            ),
            "horizontal_content_list": [
                {
                    "keyname": "处理人" if is_status_update else "值班负责人",
                    "value": str(context.get("actor_name") or context.get("assignee_name", "待认领"))[:32],
                },
                {"keyname": "关联告警数", "value": str(inc.get("alert_count", 1))},
                {
                    "keyname": "耗时" if is_status_update else "升级阶梯",
                    "value": (
                        f"MTTR {inc.get('mttr_seconds')}s"
                        if event_type == "incident.resolved" and inc.get("mttr_seconds") is not None
                        else f"MTTA {inc.get('mtta_seconds')}s"
                        if event_type == "incident.acknowledged" and inc.get("mtta_seconds") is not None
                        else f"L{inc.get('current_escalation_level', 1)}"
                    ),
                },
            ],
            "card_action": {"type": 1, "url": detail_url},
        }
        if incident_id and not is_status_update:
            card["task_id"] = task_id
            card["button_list"] = [
                {"text": "认领接手", "style": 1, "key": f"ack:{incident_id}"},
                {"text": "标记解决", "style": 2, "key": f"resolve:{incident_id}"},
            ]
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


def build_wecom_aibot_frame(cmd: str, body: dict[str, Any] | None = None, req_id: str | None = None) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "cmd": cmd,
        "headers": {"req_id": req_id or uuid.uuid4().hex},
    }
    if body is not None:
        frame["body"] = body
    return frame


class WeComAIBotPlugin(BaseLongConnectionPlugin):
    """First built-in long-connection IM plugin implementing WeCom AI Bot WebSocket API."""

    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.WECOM_AIBOT,
        name="企业微信智能机器人（长连接）",
        description="基于企微最新 WebSocket 长连接模式（文档 101805），无需公网 IP 与加解密，支持主动推告警、自动发现群 ChatID 及交互卡片认领/解决。",
        mode="long_connection",
        platform="wecom",
        identity_provider="wecom",
        identity_provider_label="企业微信 UserID",
        identity_provider_placeholder="如 zhangsan（留空表示解绑）",
        accent_color="#0EA5E9",
        badge="长连接双向交互",
        icon="robot",
        capabilities=[
            "long_connection",
            "push_markdown",
            "interactive_card",
            "chat_discovery",
            "bidirectional_action",
            "warroom",
            "chatops_inbound",
        ],
        config_schema=[
            ConfigFieldSpec(
                key="bot_id",
                label="机器人 BotID",
                field_type="text",
                required=True,
                placeholder="企微管理后台 -> 智能机器人 -> API 长连接模式复制",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="secret",
                label="长连接密钥 Secret（编辑留空不修改）",
                field_type="password",
                required=True,
                sensitive=True,
                placeholder="长连接专用 Secret（加密存库）",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="chat_type",
                label="推送会话类型",
                field_type="select",
                required=True,
                default=2,
                options=[
                    {"label": "群聊 (chat_type = 2)", "value": 2},
                    {"label": "单聊 (chat_type = 1)", "value": 1},
                ],
                col_span=8,
            ),
            ConfigFieldSpec(
                key="chatid",
                label="目标会话 ChatID / UserID",
                field_type="session_picker",
                required=False,
                placeholder="群聊填回调发现的 chatid；单聊填成员 userid（留空将尝试取值班人企微 UserID）",
                help_text="企微要求先在群聊 @机器人 或私聊发一条消息后才允许主动推送（错误码 846607）。运行长连接网关后可自动发现并下拉选择。",
                col_span=16,
            ),
            ConfigFieldSpec(
                key="msg_mode",
                label="告警消息样式",
                field_type="select",
                default="markdown",
                options=[
                    {"label": "Markdown 富文本（推荐，兼容所有会话）", "value": "markdown"},
                    {"label": "模板交互卡片（支持认领/解决按钮回写）", "value": "template_card"},
                ],
                col_span=12,
            ),
            ConfigFieldSpec(
                key="ws_url",
                label="WebSocket 接入地址",
                field_type="text",
                default=DEFAULT_WECOM_WS_URL,
                placeholder=DEFAULT_WECOM_WS_URL,
                help_text="公有云保持默认 wss://openws.work.weixin.qq.com，私有化企微可替换为内部网关地址。",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="auto_reply_bind",
                label="收到 @消息时自动回复会话 ChatID（便于快速绑定）",
                field_type="switch",
                default=True,
                col_span=24,
            ),
        ],
    )

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("chatid") or "").strip()

    def build_delivery_snapshot(
        self,
        channel,
        config: dict[str, Any],
        *,
        context: dict[str, Any],
        recipients: list[Any] | None = None,
        target: DeliveryTarget | None = None,
        config_override: dict[str, Any] | None = None,
        template_override: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        override = dict(config_override or {})
        chat_type = int(override.get("chat_type") or config.get("chat_type") or 2)
        msg_mode = str(override.get("msg_mode") or config.get("msg_mode") or "markdown").strip()
        if target and target.extra.get("prefer_markdown"):
            msg_mode = "markdown"

        chatid = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            chatid = target.chat_id.strip()
            chat_type = 2
        elif "chatid" in override:
            chatid = str(override.get("chatid") or "").strip()
        else:
            chatid = str(config.get("chatid") or "").strip()

        addressing_mode = "fixed_chat"
        matched_uids: list[int] = []
        if chat_type == 1 and not chatid and recipients:
            uids = [int(u.id) for u in recipients if getattr(u, "id", None) is not None]
            id_map = get_users_external_id_map(uids, self.identity_provider() or "wecom") if uids else {}
            for uid in uids:
                wid = id_map.get(uid, "")
                if wid:
                    chatid = wid
                    matched_uids = [uid]
                    addressing_mode = "user"
                    break

        snap = {
            "delivery_mode": "aibot",
            "addressing_mode": addressing_mode,
            "chatid": chatid,
            "chat_type": chat_type,
            "msg_mode": msg_mode,
            "recipient_user_ids": matched_uids,
        }
        eff_override: dict[str, Any] = {"msg_mode": msg_mode, "chat_type": chat_type}
        if chatid:
            eff_override["chatid"] = chatid
        return snap, eff_override

    def restore_retry_delivery(
        self,
        channel,
        config: dict[str, Any],
        *,
        log,
        retry_meta: dict[str, Any],
        recipients: list[Any],
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, list[Any], str | None, dict[str, Any]]:
        _, _eff_recipients, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        chatid = str(snap.get("chatid") or "").strip()
        chat_type = snap.get("chat_type")
        msg_mode = str(snap.get("msg_mode") or "").strip()
        if not chatid:
            legacy_cfg = retry_meta.get("config_override") if isinstance(retry_meta.get("config_override"), dict) else {}
            chatid = str(legacy_cfg.get("chatid") or "").strip()
            msg_mode = msg_mode or str(legacy_cfg.get("msg_mode") or "").strip()
        if not chatid:
            raise ValueError(
                "该企微智能机器人通知缺少原始目标会话 chatid 快照，为避免误发至变更后的默认会话已拒绝重试。"
            )
        addr_mode = str(snap.get("addressing_mode") or "").strip()
        is_user_addressed = addr_mode == "user" or (
            not addr_mode
            and chat_type == 1
            and bool(snap.get("recipient_user_ids") or retry_meta.get("recipient_user_ids"))
        )
        eff_override: dict[str, Any] = {"chatid": chatid}
        if chat_type in (1, 2):
            eff_override["chat_type"] = int(chat_type)
        if msg_mode:
            eff_override["msg_mode"] = msg_mode
        return eff_override, [], tpl_override, {
            "delivery_mode": "aibot",
            "addressing_mode": "user" if is_user_addressed else (addr_mode or "fixed_chat"),
            "chatid": chatid,
            "chat_type": int(chat_type) if chat_type in (1, 2) else int(config.get("chat_type") or 2),
            "msg_mode": msg_mode or str(config.get("msg_mode") or "markdown"),
            "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
        }

    def deliver(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
        *,
        target_snapshot: dict[str, Any] | None = None,
    ) -> NotificationResult:
        snap = target_snapshot if isinstance(target_snapshot, dict) else {}
        if snap.get("delivery_mode") == "aibot":
            chatid = str(snap.get("chatid") or "").strip()
            if not chatid:
                return NotificationResult(
                    success=False,
                    error="企微智能机器人未解析到目标会话 chatid 或已绑定成员企微 UserID，已拒绝发送。",
                )
            exec_cfg = {
                **config,
                "chatid": chatid,
                "chat_type": snap.get("chat_type", config.get("chat_type", 2)),
                "msg_mode": snap.get("msg_mode", config.get("msg_mode", "markdown")),
            }
            return self.send(
                channel=channel,
                config=exec_cfg,
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return self.send(
            channel=channel,
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )

    def send(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        """
        Dispatch via the active persistent gateway connection if online (avoids kicking it offline!).
        Falls back to a clean one-shot WebSocket subscribe+send ONLY when gateway is verified offline.
        """
        bot_id = str(config.get("bot_id") or "").strip()
        secret = str(config.get("secret") or "").strip()
        if not bot_id or not secret:
            return NotificationResult(success=False, error="企微智能机器人缺少 bot_id 或 secret")

        uids = [int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None]
        wecom_ids = get_users_external_ids_ordered(uids, self.identity_provider() or "wecom") if uids else []

        chatid, chat_type, body, err = build_wecom_aibot_send_body(
            config=config,
            context=context,
            recipients_wecom_ids=wecom_ids,
            template_override=template_override,
        )
        if err:
            return NotificationResult(success=False, recipient=chatid, error=err)

        frame = build_wecom_aibot_frame("aibot_send_msg", body=body)
        state = ChannelGatewayState.objects.filter(channel_id=channel.id).first()

        # Route through the persistent single-connection gateway if online (respects WeCom 1-conn limit)
        if state and state.is_online():
            return self._send_via_gateway_outbox(channel.id, chatid, frame)

        # Gateway is offline -> safe to do a clean one-shot WS send for testing / low-traffic dev
        ws_url = str(config.get("ws_url") or DEFAULT_WECOM_WS_URL).strip()
        return self._send_oneshot_sync(ws_url=ws_url, bot_id=bot_id, secret=secret, recipient=chatid, send_frame=frame)

    def _send_via_gateway_outbox(self, channel_id: int, recipient: str, frame: dict[str, Any]) -> NotificationResult:
        with sqlite_write_lock():
            cmd = GatewayOutboundCommand.objects.create(
                channel_id=channel_id,
                recipient=recipient,
                payload={"frame": frame},
            )

        deadline = time.monotonic() + 10.0
        req_id = str((frame.get("headers") or {}).get("req_id") or "")
        while time.monotonic() < deadline:
            cmd.refresh_from_db()
            if cmd.status == GatewayCommandStatus.SUCCEEDED:
                return NotificationResult(
                    success=True,
                    recipient=recipient,
                    payload=frame,
                    response_body=cmd.response_body,
                    delivery_status="success",
                    external_message_id=req_id,
                    evidence={"source": "wecom_aibot_gateway_ack", "errcode": 0},
                )
            if cmd.status == GatewayCommandStatus.FAILED:
                return NotificationResult(
                    success=False,
                    recipient=recipient,
                    payload=frame,
                    response_body=cmd.response_body,
                    error=cmd.error or "长连接网关发送失败",
                    delivery_status="failed",
                    evidence={"source": "wecom_aibot_gateway_rejected"},
                )
            time.sleep(0.15)

        return NotificationResult(
            success=False,
            recipient=recipient,
            payload=frame,
            error="等待长连接网关发送响应超时（10s），投递结果未知，请核对企微会话状态及 run_im_gateway 进程",
            delivery_status="unknown",
            evidence={
                "source": "wecom_aibot_gateway_timeout",
                "ambiguous_network_error": True,
                "manual_verification_required": True,
            },
        )

    def _send_oneshot_sync(
        self,
        *,
        ws_url: str,
        bot_id: str,
        secret: str,
        recipient: str,
        send_frame: dict[str, Any],
    ) -> NotificationResult:
        try:
            return asyncio.run(
                self._send_oneshot_async(
                    ws_url=ws_url,
                    bot_id=bot_id,
                    secret=secret,
                    recipient=recipient,
                    send_frame=send_frame,
                )
            )
        except Exception as exc:
            return NotificationResult(
                success=False,
                recipient=recipient,
                payload=send_frame,
                error=f"WebSocket 长连接发送异常: {exc}",
            )

    async def _send_oneshot_async(
        self,
        *,
        ws_url: str,
        bot_id: str,
        secret: str,
        recipient: str,
        send_frame: dict[str, Any],
    ) -> NotificationResult:
        import websockets

        async with websockets.connect(ws_url, open_timeout=8, close_timeout=3) as ws:
            # Step 1: Subscribe
            sub_frame = build_wecom_aibot_frame(
                "aibot_subscribe",
                body={"bot_id": bot_id, "secret": secret},
            )
            sub_req_id = sub_frame["headers"]["req_id"]
            await ws.send(json.dumps(sub_frame, ensure_ascii=False))
            sub_resp = await self._wait_for_req_id(ws, sub_req_id, timeout=8.0)
            if sub_resp.get("errcode", -1) != 0:
                return NotificationResult(
                    success=False,
                    recipient=recipient,
                    payload=send_frame,
                    response_body=json.dumps(sub_resp, ensure_ascii=False),
                    error=format_wecom_error(int(sub_resp.get("errcode", -1)), str(sub_resp.get("errmsg", ""))),
                )

            # Step 2: Send message
            msg_req_id = send_frame["headers"]["req_id"]
            await ws.send(json.dumps(send_frame, ensure_ascii=False))
            try:
                msg_resp = await self._wait_for_req_id(ws, msg_req_id, timeout=8.0)
            except (TimeoutError, asyncio.TimeoutError) as exc:
                return NotificationResult(
                    success=False,
                    recipient=recipient,
                    payload=send_frame,
                    error=f"已发出 WebSocket 消息帧但等待企微 ACK 超时，投递结果未知: {exc}",
                    delivery_status="unknown",
                    evidence={
                        "source": "wecom_aibot_ack_timeout",
                        "ambiguous_network_error": True,
                        "manual_verification_required": True,
                    },
                )
            errcode = int(msg_resp.get("errcode", -1))
            ok = errcode == 0
            return NotificationResult(
                success=ok,
                recipient=recipient,
                payload=send_frame,
                response_body=json.dumps(msg_resp, ensure_ascii=False),
                error="" if ok else format_wecom_error(errcode, str(msg_resp.get("errmsg", ""))),
                delivery_status="success" if ok else "failed",
                external_message_id=str(msg_resp.get("msgid") or msg_req_id) if ok else "",
                evidence={
                    "source": "wecom_aibot_ws_ack" if ok else "wecom_aibot_ws_rejected",
                    "errcode": errcode,
                },
            )

    @staticmethod
    async def _wait_for_req_id(ws, target_req_id: str, timeout: float = 8.0) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"等待企微响应超时 (req_id={target_req_id})")
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            data = json.loads(raw)
            if (data.get("headers") or {}).get("req_id") == target_req_id:
                return data

    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event: asyncio.Event,
    ) -> None:
        """
        Persistent single-connection loop for `run_im_gateway`:
          - Connect -> `aibot_subscribe` -> 30s `ping` heartbeat
          - Outbox poller -> sends `aibot_send_msg` & resolves Future by `headers.req_id`
          - Inbound listener -> auto-discovers `chatid` + handles interactive card clicks
        """
        import websockets

        bot_id = str(config.get("bot_id") or "").strip()
        secret = str(config.get("secret") or "").strip()
        ws_url = str(config.get("ws_url") or DEFAULT_WECOM_WS_URL).strip()
        auto_reply_bind = bool(config.get("auto_reply_bind", True))

        if not bot_id or not secret:
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.ERROR,
                last_error="缺少 bot_id 或 secret，无法建立长连接",
            )
            return

        backoff = 2.0
        while not stop_event.is_set():
            pending_futures: dict[str, asyncio.Future] = {}
            try:
                await asyncio.to_thread(
                    update_gateway_state,
                    channel_id,
                    status=GatewayConnectionStatus.CONNECTING,
                    last_error="",
                    meta={"plugin": self.manifest.channel_type, "ws_url": ws_url},
                )
                async with websockets.connect(ws_url, open_timeout=10, ping_interval=None) as ws:
                    # 1. Authenticate with aibot_subscribe
                    sub_frame = build_wecom_aibot_frame(
                        "aibot_subscribe",
                        body={"bot_id": bot_id, "secret": secret},
                    )
                    await ws.send(json.dumps(sub_frame, ensure_ascii=False))
                    sub_resp = await self._wait_for_req_id(ws, sub_frame["headers"]["req_id"], timeout=10.0)
                    errcode = int(sub_resp.get("errcode", -1))
                    if errcode != 0:
                        err_msg = format_wecom_error(errcode, str(sub_resp.get("errmsg", "")))
                        logger.error("[WeComAIBot ch=%s] Subscribe failed: %s", channel_id, err_msg)
                        await asyncio.to_thread(
                            update_gateway_state,
                            channel_id,
                            status=GatewayConnectionStatus.ERROR,
                            last_error=err_msg,
                        )
                        # Fatal auth errors wait longer before retry
                        await self._sleep_or_stop(stop_event, 30.0)
                        continue

                    backoff = 2.0
                    logger.info("[WeComAIBot ch=%s] Subscribed successfully (%s)", channel_id, ws_url)
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.CONNECTED,
                        last_error="",
                        heartbeat=True,
                        meta={"plugin": self.manifest.channel_type, "bot_id": bot_id},
                    )

                    disconnected_flag = asyncio.Event()
                    hb_task = asyncio.create_task(
                        self._heartbeat_loop(channel_id, ws, pending_futures, stop_event, disconnected_flag)
                    )
                    outbox_task = asyncio.create_task(
                        self._outbox_loop(channel_id, ws, pending_futures, stop_event, disconnected_flag)
                    )
                    recv_task = asyncio.create_task(
                        self._receive_loop(
                            channel_id, ws, pending_futures, auto_reply_bind, stop_event, disconnected_flag
                        )
                    )

                    done, pending = await asyncio.wait(
                        {hb_task, outbox_task, recv_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    disconnected_flag.set()
                    for t in pending:
                        t.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    for t in done:
                        if not t.cancelled() and t.exception():
                            raise t.exception()

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("[WeComAIBot ch=%s] Connection lost: %s", channel_id, exc)
                if not stop_event.is_set():
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.RECONNECTING,
                        last_error=str(exc),
                    )
                    await self._sleep_or_stop(stop_event, backoff)
                    backoff = min(backoff * 2.0, 60.0)
            finally:
                for fut in pending_futures.values():
                    if not fut.done():
                        fut.set_exception(ConnectionError("WebSocket connection closed"))

        await asyncio.to_thread(
            update_gateway_state,
            channel_id,
            status=GatewayConnectionStatus.OFFLINE,
        )

    @staticmethod
    async def _sleep_or_stop(stop_event: asyncio.Event, seconds: float) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _send_and_wait(
        self,
        ws,
        pending_futures: dict[str, asyncio.Future],
        frame: dict[str, Any],
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        req_id = frame["headers"]["req_id"]
        fut = asyncio.get_running_loop().create_future()
        pending_futures[req_id] = fut
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            pending_futures.pop(req_id, None)

    async def _heartbeat_loop(
        self,
        channel_id: int,
        ws,
        pending_futures: dict[str, asyncio.Future],
        stop_event: asyncio.Event,
        disconnected_flag: asyncio.Event,
    ) -> None:
        while not stop_event.is_set() and not disconnected_flag.is_set():
            await self._sleep_or_stop(stop_event, HEARTBEAT_INTERVAL_SECONDS)
            if stop_event.is_set() or disconnected_flag.is_set():
                break
            ping_frame = build_wecom_aibot_frame("ping")
            resp = await self._send_and_wait(ws, pending_futures, ping_frame, timeout=10.0)
            if int(resp.get("errcode", -1)) != 0:
                raise ConnectionError(f"Ping failed: {resp}")
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.CONNECTED,
                heartbeat=True,
            )

    async def _outbox_loop(
        self,
        channel_id: int,
        ws,
        pending_futures: dict[str, asyncio.Future],
        stop_event: asyncio.Event,
        disconnected_flag: asyncio.Event,
    ) -> None:
        while not stop_event.is_set() and not disconnected_flag.is_set():
            cmds = await asyncio.to_thread(claim_pending_commands, channel_id, 10)
            for cmd in cmds:
                frame = (cmd.payload or {}).get("frame")
                if not frame:
                    await asyncio.to_thread(
                        complete_outbound_command,
                        cmd.id,
                        success=False,
                        error="空出站帧载荷",
                    )
                    continue
                try:
                    resp = await self._send_and_wait(ws, pending_futures, frame, timeout=8.0)
                    errcode = int(resp.get("errcode", -1))
                    ok = errcode == 0
                    await asyncio.to_thread(
                        complete_outbound_command,
                        cmd.id,
                        success=ok,
                        recipient=cmd.recipient,
                        response_body=json.dumps(resp, ensure_ascii=False),
                        error="" if ok else format_wecom_error(errcode, str(resp.get("errmsg", ""))),
                    )
                except Exception as exc:
                    await asyncio.to_thread(
                        complete_outbound_command,
                        cmd.id,
                        success=False,
                        recipient=cmd.recipient,
                        error=str(exc),
                    )
            await self._sleep_or_stop(stop_event, OUTBOX_POLL_INTERVAL_SECONDS)

    async def _receive_loop(
        self,
        channel_id: int,
        ws,
        pending_futures: dict[str, asyncio.Future],
        auto_reply_bind: bool,
        stop_event: asyncio.Event,
        disconnected_flag: asyncio.Event,
    ) -> None:
        async for raw in ws:
            if stop_event.is_set():
                break
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue

            headers = data.get("headers") or {}
            req_id = headers.get("req_id")
            cmd = data.get("cmd")

            # Response to our outbound request (ping / aibot_send_msg / aibot_respond_*)
            if not cmd and req_id and req_id in pending_futures:
                fut = pending_futures[req_id]
                if not fut.done():
                    fut.set_result(data)
                continue

            # Inbound server-pushed callbacks (or unmatched response frames — include errcode/errmsg!)
            if not cmd:
                logger.info(
                    "[WeComAIBot ch=%s] Response frame: req_id=%s errcode=%s errmsg=%s body=%s",
                    channel_id,
                    req_id,
                    data.get("errcode"),
                    data.get("errmsg"),
                    json.dumps(data.get("body") or {}, ensure_ascii=False)[:300],
                )
                continue

            logger.info(
                "[WeComAIBot ch=%s] Inbound frame: cmd=%s req_id=%s body=%s",
                channel_id,
                cmd,
                req_id,
                json.dumps(data.get("body") or {}, ensure_ascii=False)[:800],
            )
            if cmd == "aibot_msg_callback":
                asyncio.create_task(
                    self._handle_msg_callback(channel_id, ws, req_id, data.get("body") or {}, auto_reply_bind)
                )
            elif cmd == "aibot_event_callback":
                body = data.get("body") or {}
                event_type = (body.get("event") or {}).get("eventtype") or ""
                if event_type == "disconnected_event":
                    logger.warning(
                        "[WeComAIBot ch=%s] Received disconnected_event (another instance subscribed with same BotID)",
                        channel_id,
                    )
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.RECONNECTING,
                        last_error="收到 disconnected_event：同一 BotID 在别处建立了新连接，当前连接已断开",
                    )
                    disconnected_flag.set()
                    break
                asyncio.create_task(self._handle_event_callback(channel_id, ws, req_id, body))

    async def _handle_msg_callback(
        self,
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

            # Route War Room ChatOps commands when this group is bound to an active IncidentWarRoom
            msg_text = str((body.get("text") or {}).get("content") or "").strip()
            if not msg_text and isinstance(body.get("mixed"), dict):
                parts = [
                    str((it.get("text") or {}).get("content") or "").strip()
                    for it in (body["mixed"].get("msg_item") or [])
                    if isinstance(it, dict) and it.get("msgtype") == "text"
                ]
                msg_text = " ".join(p for p in parts if p).strip()

            if chat_id and msg_text:
                from .base import CallbackActionIntent
                from .inbound import execute_inbound_intent

                cmd_res = await asyncio.to_thread(
                    execute_inbound_intent,
                    channel_id,
                    self,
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

    async def _handle_event_callback(
        self,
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
                from .base import CallbackActionIntent
                from .inbound import execute_inbound_intent

                card_evt = event.get("template_card_event") or event
                event_key = str(card_evt.get("event_key") or "").strip()
                card_task_id = str(card_evt.get("task_id") or "").strip()
                outcome = await asyncio.to_thread(
                    execute_inbound_intent,
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="card_action",
                        action_key=event_key,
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
                    event_key,
                    card_task_id,
                    from_userid,
                    ok,
                    inc_status,
                    status_text,
                )
                if req_id:
                    detail_path = f"/bubusentry/incidents?incident_id={inc_id}" if inc_id else "/bubusentry/incidents"
                    if ok and inc_status == "acknowledged" and inc_id:
                        updated_buttons = [
                            {"text": "✅ 已认领", "style": 2, "key": f"ack:{inc_id}"},
                            {"text": "标记解决", "style": 1, "key": f"resolve:{inc_id}"},
                        ]
                    elif ok and inc_status == "resolved":
                        updated_buttons = [
                            {"text": "🎉 已解决", "style": 2, "key": f"resolve:{inc_id or 0}"},
                        ]
                    else:
                        # Permission denied or error: preserve original action buttons so authorized users can still act
                        updated_buttons = (
                            [
                                {"text": "认领接手", "style": 1, "key": f"ack:{inc_id}"},
                                {"text": "标记解决", "style": 2, "key": f"resolve:{inc_id}"},
                            ]
                            if inc_id
                            else [{"text": "查看详情", "style": 2, "key": event_key or "noop"}]
                        )
                    updated_card: dict[str, Any] = {
                        "card_type": "button_interaction",
                        "source": {"desc": "BubuSentry · 状态已更新" if ok else "BubuSentry · 操作提示"},
                        "main_title": {
                            "title": (status_text if ok else "操作未完成")[:40],
                            "desc": (f"操作人：{from_userid}" if ok else status_text)[:40],
                        },
                        "sub_title_text": status_text[:110],
                        "card_action": {"type": 1, "url": build_web_url(detail_path)},
                        "button_list": updated_buttons,
                    }
                    if card_task_id:
                        updated_card["task_id"] = card_task_id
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
