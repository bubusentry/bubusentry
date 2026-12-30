"""
DingTalk Stream Mode Long-Connection Robot Plugin (`dingtalk_stream`, bidirectional cards & ChatOps).

Uses official DingTalk Open APIs:
  - Access Token: POST {api_base}/v1.0/oauth2/accessToken
  - Interactive Stream Card (when `card_template_id` configured): POST {api_base}/v1.0/card/instances/createAndDeliver
  - Interactive Card In-Place Update: PUT {api_base}/v1.0/card/instances
  - Robot ActionCard / Markdown Group Message: POST {api_base}/v1.0/robot/groupMessages/send
  - Robot ActionCard / Markdown User DM: POST {api_base}/v1.0/robot/oToMessages/batchSend
  - Scene Group War Room (when `scene_group_template_id` configured):
      POST /v1.0/im/sceneGroup/create, /member/add, /update, /v1.0/im/chat/scenegroup/disband
  - Stream Registration: POST {api_base}/v1.0/gateway/connections/open
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import requests
from django.core.cache import cache

from apps.common.secrets import sanitize_secret_text

from apps.notifications.models import (
    GatewayConnectionStatus,
    NotificationChannel,
    NotificationChannelType,
    get_users_external_id_map,
)
from apps.notifications.notifiers.base import NotificationResult

from .base import (
    BaseLongConnectionPlugin,
    CallbackActionIntent,
    CardUpdateResult,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
    WarRoomGroupResult,
    WarRoomLifecycleResult,
    WarRoomMemberSyncResult,
)
from .dingtalk_card import (  # noqa: F401 - re-exported for caller/test compatibility
    DEFAULT_DINGTALK_API_BASE,
    _safe_resp_json,
    build_dingtalk_action_card_message,
    build_dingtalk_card_param_map_from_spec,
    build_dingtalk_interactive_card_payload,
    get_dingtalk_access_token as _get_dingtalk_access_token_impl,
    send_dingtalk_stream_message as _send_dingtalk_stream_message_impl,
)
from .dingtalk_chat import (
    archive_dingtalk_scenegroup_via_api,
    create_dingtalk_scenegroup_via_api,
    detect_dingtalk_evidence_capture,
    extract_dingtalk_card_action_key,
    rename_dingtalk_scenegroup_via_api,
    sync_dingtalk_scenegroup_members_via_api,
    update_dingtalk_card_via_api,
)
from .inbound import (
    execute_inbound_intent,
    record_discovered_session,
    update_gateway_state,
)

logger = logging.getLogger(__name__)


def get_dingtalk_access_token(api_base: str, client_id: str, client_secret: str) -> tuple[str, str]:
    """Wrapper preserving module-level `requests.post` patchability for tests."""
    return _get_dingtalk_access_token_impl(api_base, client_id, client_secret, post_fn=requests.post)


def send_dingtalk_stream_message(
    config: dict[str, Any],
    context: dict[str, Any],
    recipients: list | None = None,
    template_override: str = "",
    *,
    capabilities: list[str] | set[str] | None = None,
) -> NotificationResult:
    """Wrapper preserving module-level `get_dingtalk_access_token` / `requests.post` patchability."""
    return _send_dingtalk_stream_message_impl(
        config,
        context=context,
        recipients=recipients,
        template_override=template_override,
        capabilities=capabilities,
        token_getter=get_dingtalk_access_token,
        post_fn=requests.post,
    )


class DingTalkStreamPlugin(BaseLongConnectionPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        name="钉钉 Stream 长连接机器人（双向卡片）",
        description="基于钉钉 Stream 长连接协议（免公网域名），支持群聊/单聊动作卡片、双向互动卡片原地刷新及可选场景群作战室全生命周期协同。",
        mode="long_connection",
        platform="dingtalk",
        identity_provider="dingtalk",
        identity_provider_label="钉钉 UserID",
        identity_provider_placeholder="如 manager1234（留空表示解绑）",
        accent_color="#0284C7",
        badge="Stream 长连接",
        icon="robot",
        capabilities=[
            "long_connection",
            "push_card",
            "bidirectional_action",
            "card_update",
            "auto_discover_chat",
            "chat_discovery",
            "warroom",
            "warroom_create_group",
            "warroom_sync_members",
            "warroom_rename_group",
            "warroom_archive_group",
            "chatops_inbound",
        ],
        config_schema=[
            ConfigFieldSpec(key="client_id", label="AppKey / Client ID", required=True, col_span=12),
            ConfigFieldSpec(
                key="client_secret",
                label="AppSecret / Client Secret",
                field_type="password",
                required=True,
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(key="robot_code", label="RobotCode（留空默认同 Client ID）", col_span=12),
            ConfigFieldSpec(
                key="open_conversation_id",
                label="目标群 openConversationId（可选）",
                placeholder="cidxxxxxxxx",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="card_template_id",
                label="互动卡片模板 ID（可选，配置后启用 Stream 双向回调卡片）",
                placeholder="钉钉卡片平台发布后的 cardTemplateId（留空默认发送带认领/解决/详情入口的 ActionCard）",
                help_text="配置后将调用 /v1.0/card/instances/createAndDeliver (callbackType=STREAM) 推送双向互动卡片并支持跨入口原地刷新；留空则使用 ActionCard 动作卡片。",
                col_span=24,
            ),
            ConfigFieldSpec(
                key="scene_group_template_id",
                label="场景群模板 ID（可选）",
                placeholder="钉钉开放平台场景群 template_id",
                help_text="配置后自动拉起钉钉专属场景群作战室并支持动态补拉成员、结案改名与归档解散；留空则保留站内作战室或绑定已有群。",
                col_span=24,
            ),
            ConfigFieldSpec(
                key="api_base",
                label="API 基地址",
                default=DEFAULT_DINGTALK_API_BASE,
            ),
        ],
    )

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("open_conversation_id") or "").strip()

    def create_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_name: str,
        members: list[Any],
    ) -> WarRoomGroupResult:
        return create_dingtalk_scenegroup_via_api(
            config,
            chat_name=chat_name,
            members=members,
            identity_provider=self.identity_provider() or "dingtalk",
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_dingtalk_access_token,
            post_fn=requests.post,
        )

    def update_incident_card(
        self,
        channel,
        config: dict[str, Any],
        *,
        receipt,
        card_spec,
    ) -> CardUpdateResult:
        return update_dingtalk_card_via_api(
            config,
            receipt=receipt,
            card_spec=card_spec,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_dingtalk_access_token,
            put_fn=requests.put,
            post_fn=requests.post,
        )

    def sync_warroom_members(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        members: list[Any],
    ) -> WarRoomMemberSyncResult:
        return sync_dingtalk_scenegroup_members_via_api(
            config,
            chat_id=chat_id,
            members=members,
            identity_provider=self.identity_provider() or "dingtalk",
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_dingtalk_access_token,
            post_fn=requests.post,
        )

    def rename_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        new_name: str,
    ) -> WarRoomLifecycleResult:
        return rename_dingtalk_scenegroup_via_api(
            config,
            chat_id=chat_id,
            new_name=new_name,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_dingtalk_access_token,
            post_fn=requests.post,
        )

    def archive_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
    ) -> WarRoomLifecycleResult:
        return archive_dingtalk_scenegroup_via_api(
            config,
            chat_id=chat_id,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_dingtalk_access_token,
            post_fn=requests.post,
        )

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
        conv_id = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            conv_id = target.chat_id.strip()
        elif "open_conversation_id" in override:
            conv_id = str(override.get("open_conversation_id") or "").strip()
        else:
            conv_id = str(config.get("open_conversation_id") or "").strip()

        prefer_markdown = bool(override.get("_prefer_markdown") or (target and target.extra.get("prefer_markdown")))
        card_template_id = str(
            override.get("card_template_id")
            if "card_template_id" in override
            else config.get("card_template_id") or ""
        ).strip()

        if conv_id:
            snap = {
                "delivery_mode": "group",
                "addressing_mode": "fixed_chat",
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return snap, {
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "_prefer_markdown": prefer_markdown,
            }

        pinned_ids = [str(x).strip() for x in (override.get("_pinned_user_ids") or []) if str(x).strip()]
        uids = [int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None]
        matched_uids: list[int] = []
        if not pinned_ids:
            id_map = get_users_external_id_map(uids, self.identity_provider() or "dingtalk") if uids else {}
            for uid in uids:
                ext_id = id_map.get(uid, "")
                if ext_id:
                    matched_uids.append(uid)
                    if ext_id not in pinned_ids:
                        pinned_ids.append(ext_id)
        else:
            matched_uids = uids
        snap = {
            "delivery_mode": "users",
            "addressing_mode": "user",
            "user_ids": pinned_ids,
            "recipient_user_ids": matched_uids,
            "card_template_id": card_template_id,
            "prefer_markdown": prefer_markdown,
        }
        return snap, {
            "open_conversation_id": "",
            "_pinned_user_ids": pinned_ids,
            "card_template_id": card_template_id,
            "_prefer_markdown": prefer_markdown,
        }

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
        _, eff_recipients, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        mode = str(snap.get("delivery_mode") or "").strip()
        card_template_id = str(snap.get("card_template_id") or "").strip()
        prefer_markdown = bool(snap.get("prefer_markdown"))

        if mode == "group":
            conv_id = str(snap.get("open_conversation_id") or "").strip()
            if not conv_id:
                raise ValueError("该钉钉 Stream 群通知缺少原始 open_conversation_id，已拒绝重试。")
            preserved_snap = {
                "delivery_mode": "group",
                "addressing_mode": "fixed_chat",
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return (
                {
                    "open_conversation_id": conv_id,
                    "card_template_id": card_template_id,
                    "_prefer_markdown": prefer_markdown,
                },
                [],
                tpl_override,
                preserved_snap,
            )

        if mode == "users":
            user_ids = [str(x).strip() for x in (snap.get("user_ids") or []) if str(x).strip()]
            if not user_ids:
                raise ValueError("该钉钉 Stream 私聊通知缺少原始接收人信息，为避免误发至默认群已拒绝重试。")
            preserved_snap = {
                "delivery_mode": "users",
                "addressing_mode": "user",
                "user_ids": user_ids,
                "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return (
                {
                    "open_conversation_id": "",
                    "_pinned_user_ids": user_ids,
                    "card_template_id": card_template_id,
                    "_prefer_markdown": prefer_markdown,
                },
                [],
                tpl_override,
                preserved_snap,
            )

        legacy_cfg = retry_meta.get("config_override") if isinstance(retry_meta.get("config_override"), dict) else {}
        legacy_conv = str(legacy_cfg.get("open_conversation_id") or "").strip()
        if legacy_conv:
            return (
                {"open_conversation_id": legacy_conv, "card_template_id": card_template_id},
                [],
                tpl_override,
                {"delivery_mode": "group", "open_conversation_id": legacy_conv, "card_template_id": card_template_id},
            )

        raise ValueError(
            "该钉钉 Stream 通知缺少原始目标会话或收件人快照，为避免误发至变更后的默认群已拒绝重试。"
        )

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
        mode = str(snap.get("delivery_mode") or "").strip()
        extra_card_cfg: dict[str, Any] = {}
        if "card_template_id" in snap:
            extra_card_cfg["card_template_id"] = str(snap.get("card_template_id") or "").strip()
        if "prefer_markdown" in snap:
            extra_card_cfg["_prefer_markdown"] = bool(snap.get("prefer_markdown"))

        if mode == "group":
            conv_id = str(snap.get("open_conversation_id") or "").strip()
            if not conv_id:
                return NotificationResult(
                    success=False,
                    error="钉钉 Stream 缺少目标群 open_conversation_id，已拒绝发送。",
                    delivery_status="failed",
                )
            return self.send(
                channel=channel,
                config={**config, **extra_card_cfg, "open_conversation_id": conv_id},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        if mode == "users":
            user_ids = [str(x).strip() for x in (snap.get("user_ids") or []) if str(x).strip()]
            if not user_ids:
                return NotificationResult(
                    success=False,
                    error="未配置目标群 open_conversation_id，且值班人未绑定钉钉 UserID，已拒绝发送。",
                    delivery_status="failed",
                )
            return self.send(
                channel=channel,
                config={**config, **extra_card_cfg, "open_conversation_id": "", "_pinned_user_ids": user_ids},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return self.send(
            channel=channel,
            config={**config, **extra_card_cfg},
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
        return send_dingtalk_stream_message(
            config,
            context=context,
            recipients=recipients,
            template_override=template_override,
            capabilities=self.manifest.capabilities,
        )

    @staticmethod
    def _extract_card_action_key(data: dict[str, Any]) -> str:
        return extract_dingtalk_card_action_key(data)

    def _build_callback_param_map(
        self,
        *,
        channel_id: int,
        incident_id: Any,
        inc_status: str,
        status_text: str,
    ) -> dict[str, str]:
        if incident_id:
            try:
                from apps.incidents.models import Incident
                from apps.notifications.card_spec import build_incident_card_spec

                ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
                if ch_obj is not None:
                    inc = (
                        Incident.objects.select_related("workspace", "assignee", "team")
                        .filter(pk=int(incident_id), workspace_id=ch_obj.workspace_id)
                        .first()
                    )
                    if inc is not None:
                        spec = build_incident_card_spec(
                            inc,
                            channel_config=ch_obj.get_decrypted_config(),
                            capabilities=self.manifest.capabilities,
                        )
                        return build_dingtalk_card_param_map_from_spec(spec, status_text=status_text)
            except Exception:
                logger.debug("[DingTalkStream ch=%s] Fallback param map for inc=%s", channel_id, incident_id, exc_info=True)
        return {
            "status": inc_status,
            "status_text": status_text,
            "can_ack": "false" if inc_status in ("acknowledged", "resolved") else "true",
            "can_resolve": "false" if inc_status == "resolved" else "true",
        }

    def handle_stream_frame(self, channel_id: int, frame: dict[str, Any]) -> dict[str, Any]:
        """Handle incoming DingTalk Stream CALLBACK/EVENT frame with dedup, card refresh & explicit capture."""
        headers = frame.get("headers") or {}
        topic = str(headers.get("topic") or "")
        msg_id = str(headers.get("messageId") or "").strip()
        raw_data = frame.get("data")
        if isinstance(raw_data, str) and raw_data.strip().startswith("{"):
            try:
                data = json.loads(raw_data)
            except Exception:
                data = {}
        else:
            data = raw_data if isinstance(raw_data, dict) else {}

        if topic == "/v1.0/card/instances/callback" or (isinstance(data, dict) and data.get("content")):
            action_key = self._extract_card_action_key(data)
            if action_key:
                dedup_key = f"bubusentry:dt_stream:card_cb:{channel_id}:{msg_id}" if msg_id else ""
                if dedup_key:
                    cached = cache.get(dedup_key)
                    if isinstance(cached, dict):
                        return {**cached, "deduplicated": True, "applied": False}

                outcome = execute_inbound_intent(
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="card_action",
                        action_key=action_key,
                        external_user_id=str(data.get("userId") or "").strip(),
                        source_label="钉钉 Stream 交互卡片",
                    ),
                )
                inc_status = str(outcome.get("incident_status") or "")
                status_text = str(outcome.get("status_text") or "")
                result: dict[str, Any] = {
                    "handled": bool(outcome.get("ok")),
                    "kind": "card_action",
                    "applied": bool(outcome.get("applied")),
                    "idempotent_replay": bool(outcome.get("idempotent_replay")),
                    "incident_status": inc_status,
                    "message": status_text,
                }
                if outcome.get("ok") and inc_status:
                    param_map = self._build_callback_param_map(
                        channel_id=channel_id,
                        incident_id=outcome.get("incident_id"),
                        inc_status=inc_status,
                        status_text=status_text,
                    )
                    result["card_update_response"] = {"cardData": {"cardParamMap": param_map}}
                if dedup_key and outcome.get("ok"):
                    cache.set(dedup_key, result, timeout=300)
                return result
            return {"handled": False, "kind": "card_action", "message": "无效的卡片动作参数"}

        if isinstance(data, dict) and data.get("conversationId"):
            conv_id = str(data["conversationId"])
            sender_id = str(data.get("senderStaffId") or data.get("senderId") or "")
            chat_type = 2 if str(data.get("conversationType")) == "2" else 1
            record_discovered_session(channel_id, chat_id=conv_id, chat_type=chat_type, from_user=sender_id)
            text = str((data.get("text") or {}).get("content") or "").strip()
            if text:
                cap_target, cap_content = detect_dingtalk_evidence_capture(text)
                if cap_target and cap_content:
                    src_msg_id = str(data.get("msgId") or msg_id or "").strip()
                    cap_res = execute_inbound_intent(
                        channel_id,
                        self,
                        CallbackActionIntent(
                            kind="evidence_capture",
                            chat_id=conv_id,
                            text=cap_content,
                            source_message_id=src_msg_id,
                            capture_target=cap_target,
                            external_user_id=sender_id,
                            source_label="钉钉群聊显式收录",
                        ),
                    )
                    return {
                        "handled": bool(cap_res.get("ok")),
                        "kind": "evidence_capture",
                        "chat_id": conv_id,
                        "capture_result": cap_res,
                    }

                cmd_res = execute_inbound_intent(
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="chatops_command",
                        chat_id=conv_id,
                        text=text,
                        external_user_id=sender_id,
                        source_label="钉钉群聊指令",
                    ),
                )
                return {"handled": True, "kind": "message", "chat_id": conv_id, "command_result": cmd_res}

        return {"handled": False, "topic": topic}

    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event: asyncio.Event,
    ) -> None:
        api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
        client_id = str(config.get("client_id") or "").strip()
        client_secret = str(config.get("client_secret") or "").strip()
        if not client_id or not client_secret:
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.ERROR,
                last_error="缺少钉钉 client_id / client_secret",
            )
            await stop_event.wait()
            return

        import websockets

        extra_secrets = self.sensitive_values_from_config(config)
        while not stop_event.is_set():
            ticket = ""
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.CONNECTING,
                last_error="",
            )
            try:
                open_resp = await asyncio.to_thread(
                    requests.post,
                    f"{api_base}/v1.0/gateway/connections/open",
                    json={
                        "clientId": client_id,
                        "clientSecret": client_secret,
                        "subscriptions": [
                            {"type": "CALLBACK", "topic": "/v1.0/im/bot/messages/get"},
                            {"type": "CALLBACK", "topic": "/v1.0/card/instances/callback"},
                        ],
                    },
                    timeout=(4.0, 10.0),
                )
                open_data = _safe_resp_json(open_resp) or {}
                endpoint = open_data.get("endpoint") or ""
                ticket = open_data.get("ticket") or ""
                if not endpoint or not ticket:
                    raise RuntimeError(
                        f"钉钉 Stream 握手失败: {open_data.get('message') or (open_resp.text or '')[:200]}"
                    )

                ws_url = f"{endpoint}?ticket={ticket}"
                async with websockets.connect(ws_url, ping_interval=30, ping_timeout=15) as ws:
                    last_hb_ts = time.monotonic()
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.CONNECTED,
                        heartbeat=True,
                        last_error="",
                    )
                    while not stop_event.is_set():
                        now_mono = time.monotonic()
                        if now_mono - last_hb_ts >= 30.0:
                            await asyncio.to_thread(
                                update_gateway_state,
                                channel_id,
                                status=GatewayConnectionStatus.CONNECTED,
                                heartbeat=True,
                                last_error="",
                            )
                            last_hb_ts = now_mono
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        try:
                            frame = json.loads(raw)
                            if not isinstance(frame, dict):
                                continue
                            f_type = frame.get("type")
                            msg_id = (frame.get("headers") or {}).get("messageId", "")
                            if f_type == "SYSTEM":
                                ack = {
                                    "code": 200,
                                    "headers": {"contentType": "application/json", "messageId": msg_id},
                                    "message": "OK",
                                    "data": frame.get("data") or "{}",
                                }
                                await ws.send(json.dumps(ack))
                                if time.monotonic() - last_hb_ts >= 15.0:
                                    await asyncio.to_thread(
                                        update_gateway_state,
                                        channel_id,
                                        status=GatewayConnectionStatus.CONNECTED,
                                        heartbeat=True,
                                        last_error="",
                                    )
                                    last_hb_ts = time.monotonic()
                            else:
                                handled_res = await asyncio.to_thread(self.handle_stream_frame, channel_id, frame)
                                if msg_id:
                                    ack_payload = (
                                        handled_res.get("card_update_response")
                                        if isinstance(handled_res, dict) and handled_res.get("card_update_response")
                                        else {"response": {}}
                                    )
                                    ack = {
                                        "code": 200,
                                        "headers": {"contentType": "application/json", "messageId": msg_id},
                                        "message": "OK",
                                        "data": json.dumps(ack_payload, ensure_ascii=False),
                                    }
                                    await ws.send(json.dumps(ack))
                        except Exception as frame_exc:
                            logger.warning(
                                "[DingTalkStream ch=%s] Ignored malformed/failed stream frame: %s",
                                channel_id,
                                sanitize_secret_text(frame_exc, max_len=300, extra_secrets=[*extra_secrets, ticket]),
                            )
            except Exception as exc:
                safe_err = sanitize_secret_text(exc, max_len=500, extra_secrets=[*extra_secrets, ticket])
                logger.warning("DingTalk Stream error (channel=%s): %s", channel_id, safe_err)
                await asyncio.to_thread(
                    update_gateway_state,
                    channel_id,
                    status=GatewayConnectionStatus.RECONNECTING,
                    last_error=safe_err,
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
