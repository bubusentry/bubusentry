"""
Feishu / Lark Long-Connection Robot Plugin (`feishu_ws`, WebSocket bidirectional interactive cards).

Uses official Feishu Open APIs:
  - Tenant Access Token: POST {api_base}/open-apis/auth/v3/tenant_access_token/internal
  - Send Interactive Card: POST {api_base}/open-apis/im/v1/messages?receive_id_type=chat_id|open_id
  - Long-Connection Endpoint: POST {api_base}/callback/ws/endpoint (hosted inside `run_im_gateway`)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

from apps.notifications.models import (
    GatewayConnectionStatus,
    NotificationChannel,
    NotificationChannelType,
    get_users_external_id_map,
    get_users_external_ids_ordered,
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
from .feishu_card import (  # noqa: F401 - re-exported for caller compatibility
    DEFAULT_FEISHU_API_BASE,
    DEFAULT_FEISHU_CAPTURE_EMOJI_TYPES,
    build_feishu_card_from_spec,
    build_feishu_interactive_card,
    detect_quoted_capture_target,
    fetch_feishu_message_summary,
    get_feishu_tenant_access_token,
    parse_feishu_capture_emoji_types,
    parse_feishu_card_action_key,
    patch_feishu_card_via_api,
    sanitize_feishu_card_markdown,
    send_feishu_card_via_api,
)
from .feishu_chat import (
    archive_feishu_chat_via_api,
    create_feishu_chat_via_api,
    rename_feishu_chat_via_api,
    sync_feishu_chat_members_via_api,
)
from .feishu_codec import (  # noqa: F401 - re-exported for caller/test compatibility
    PBBP2_METHOD_CONTROL,
    PBBP2_METHOD_DATA,
    Pbbp2Frame,
    build_feishu_ws_ack_frame,
    decode_pbbp2_frame,
    encode_pbbp2_frame,
)
from .inbound import (
    claim_pending_commands,
    complete_outbound_command,
    execute_inbound_intent,
    record_discovered_session,
    update_gateway_state,
)

logger = logging.getLogger(__name__)


class FeishuWsPlugin(BaseLongConnectionPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.FEISHU_WS,
        name="飞书长连接机器人（WebSocket 双向卡片）",
        description="基于飞书企业自建应用长连接（免公网回调域名），支持自动建群、动态补拉成员、全功能交互卡片原地刷新与表情/引用收录时间线。",
        mode="long_connection",
        platform="feishu",
        identity_provider="feishu",
        identity_provider_label="飞书 OpenID / UserID",
        identity_provider_placeholder="如 ou_xxxxxxxx（留空表示解绑）",
        accent_color="#4F46E5",
        badge="WebSocket 长连接",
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
            ConfigFieldSpec(key="app_id", label="飞书 App ID", required=True, col_span=12, placeholder="cli_xxxxxxxx"),
            ConfigFieldSpec(
                key="app_secret",
                label="飞书 App Secret",
                field_type="password",
                required=True,
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="chat_id",
                label="默认通知群 chat_id（可选，支持单聊自动匹配飞书 UserID）",
                placeholder="oc_xxxxxxxxxxxxxxxx",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="receive_id_type",
                label="接收 ID 类型",
                field_type="select",
                default="chat_id",
                col_span=12,
                options=[
                    {"label": "群聊 (chat_id)", "value": "chat_id"},
                    {"label": "个人 OpenID (open_id)", "value": "open_id"},
                    {"label": "个人 UserID (user_id)", "value": "user_id"},
                ],
            ),
            ConfigFieldSpec(
                key="api_base",
                label="API 基地址（国际版 Lark 可改）",
                default=DEFAULT_FEISHU_API_BASE,
                placeholder="https://open.feishu.cn",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="capture_emoji_types",
                label="收录时间线触发表情（可选）",
                default=DEFAULT_FEISHU_CAPTURE_EMOJI_TYPES,
                placeholder="PIN,OK",
                help_text="在作战群对关键消息添加对应飞书表情（默认 PIN）即可一键收录进故障时间线，逗号分隔多个表情类型。",
                col_span=12,
            ),
        ],
    )

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("chat_id") or "").strip()

    def create_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_name: str,
        members: list[Any],
    ) -> WarRoomGroupResult:
        return create_feishu_chat_via_api(
            config,
            chat_name=chat_name,
            members=members,
            identity_provider=self.identity_provider() or "feishu",
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_feishu_tenant_access_token,
        )

    def update_incident_card(
        self,
        channel,
        config: dict[str, Any],
        *,
        receipt,
        card_spec,
    ) -> CardUpdateResult:
        card_dict = build_feishu_card_from_spec(card_spec)
        return patch_feishu_card_via_api(
            config,
            message_id=str(getattr(receipt, "external_message_id", "") or ""),
            card_dict=card_dict,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_feishu_tenant_access_token,
        )

    def sync_warroom_members(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        members: list[Any],
    ) -> WarRoomMemberSyncResult:
        return sync_feishu_chat_members_via_api(
            config,
            chat_id=chat_id,
            members=members,
            identity_provider=self.identity_provider() or "feishu",
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_feishu_tenant_access_token,
        )

    def rename_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        new_name: str,
    ) -> WarRoomLifecycleResult:
        return rename_feishu_chat_via_api(
            config,
            chat_id=chat_id,
            new_name=new_name,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_feishu_tenant_access_token,
        )

    def archive_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
    ) -> WarRoomLifecycleResult:
        return archive_feishu_chat_via_api(
            config,
            chat_id=chat_id,
            extra_secrets=self.sensitive_values_from_config(config),
            token_getter=get_feishu_tenant_access_token,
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
        receive_id = ""
        receive_id_type = str(override.get("receive_id_type") or config.get("receive_id_type") or "chat_id").strip()

        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            receive_id = target.chat_id.strip()
            receive_id_type = "chat_id"
        elif "chat_id" in override:
            receive_id = str(override.get("chat_id") or "").strip()
        else:
            receive_id = str(config.get("chat_id") or "").strip()

        addressing_mode = "fixed_chat"
        matched_uids: list[int] = []
        if not receive_id and recipients:
            uids = [int(u.id) for u in recipients if getattr(u, "id", None) is not None]
            id_map = get_users_external_id_map(uids, self.identity_provider() or "feishu") if uids else {}
            for uid in uids:
                ext_id = id_map.get(uid, "")
                if ext_id:
                    receive_id = ext_id
                    matched_uids = [uid]
                    addressing_mode = "user"
                    if receive_id_type == "chat_id":
                        receive_id_type = "open_id" if receive_id.startswith("ou_") else "user_id"
                    break

        snap = {
            "delivery_mode": "im_message",
            "addressing_mode": addressing_mode,
            "receive_id": receive_id,
            "receive_id_type": receive_id_type,
            "recipient_user_ids": matched_uids,
        }
        eff_override = {"chat_id": receive_id, "receive_id_type": receive_id_type} if receive_id else {}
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
        receive_id = str(snap.get("receive_id") or "").strip()
        receive_id_type = str(snap.get("receive_id_type") or "chat_id").strip()
        if not receive_id:
            legacy_cfg = retry_meta.get("config_override") if isinstance(retry_meta.get("config_override"), dict) else {}
            receive_id = str(legacy_cfg.get("chat_id") or "").strip()
            receive_id_type = str(legacy_cfg.get("receive_id_type") or receive_id_type or "chat_id").strip()
        if not receive_id:
            raise ValueError(
                "该飞书长连接通知缺少原始目标会话/收件人快照，为避免误发至变更后的默认群已拒绝重试。"
            )
        addr_mode = str(snap.get("addressing_mode") or "").strip()
        is_user_addressed = addr_mode == "user" or (
            not addr_mode
            and receive_id_type != "chat_id"
            and bool(snap.get("recipient_user_ids") or retry_meta.get("recipient_user_ids"))
        )
        preserved_snap = {
            "delivery_mode": "im_message",
            "addressing_mode": "user" if is_user_addressed else (addr_mode or "fixed_chat"),
            "receive_id": receive_id,
            "receive_id_type": receive_id_type,
            "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
        }
        return (
            {"chat_id": receive_id, "receive_id_type": receive_id_type},
            [],
            tpl_override,
            preserved_snap,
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
        if snap.get("delivery_mode") == "im_message":
            receive_id = str(snap.get("receive_id") or "").strip()
            receive_id_type = str(snap.get("receive_id_type") or "chat_id").strip()
            if not receive_id:
                return NotificationResult(
                    success=False,
                    error="飞书长连接未配置目标群 chat_id，且值班人未绑定飞书身份，已拒绝发送。",
                )
            exec_cfg = {**config, "chat_id": receive_id, "receive_id_type": receive_id_type}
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
        receive_id_type = str(config.get("receive_id_type") or "chat_id").strip()
        receive_id = str(config.get("chat_id") or "").strip()
        if not receive_id and recipients:
            uids = [u.id for u in recipients if getattr(u, "id", None) is not None]
            ext_ids = get_users_external_ids_ordered(uids, self.identity_provider() or "feishu")
            if ext_ids:
                receive_id = ext_ids[0]
                if receive_id_type == "chat_id":
                    receive_id_type = "open_id" if receive_id.startswith("ou_") else "user_id"

        card = build_feishu_interactive_card(
            context,
            template_override=template_override,
            channel_config=config,
            capabilities=self.manifest.capabilities,
        )
        return send_feishu_card_via_api(
            config,
            receive_id=receive_id,
            receive_id_type=receive_id_type,
            card_dict=card,
            token_getter=get_feishu_tenant_access_token,
        )

    def handle_inbound_event(self, channel_id: int, event_payload: dict[str, Any]) -> dict[str, Any]:
        """Process Feishu card action (buttons + select_static), reaction capture, or IM message event."""
        header = event_payload.get("header") or {}
        event_type = str(header.get("event_type") or event_payload.get("type") or "")
        ev = event_payload.get("event") or event_payload

        # 1. Interactive card action (buttons + select_static dropdowns + legacy value format)
        action_obj = ev.get("action") or {}
        action_key, inc_id_int = parse_feishu_card_action_key(action_obj)
        if action_key and inc_id_int:
            operator = ev.get("operator") or {}
            op_id = str(operator.get("open_id") or operator.get("user_id") or "")
            outcome = execute_inbound_intent(
                channel_id,
                self,
                CallbackActionIntent(
                    kind="card_action",
                    action_key=action_key,
                    external_user_id=op_id,
                    source_label="飞书长连接交互卡片",
                ),
            )
            ok = bool(outcome.get("ok"))
            status_text = str(outcome.get("status_text") or ("操作成功" if ok else "操作未完成"))
            card_resp: dict[str, Any] = {
                "toast": {
                    "type": "success" if ok else "error",
                    "content": status_text,
                }
            }
            if ok:
                try:
                    from apps.incidents.models import Incident
                    from apps.notifications.card_spec import build_incident_card_spec

                    ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
                    ch_cfg = ch_obj.get_decrypted_config() if ch_obj else {}
                    inc = (
                        Incident.objects.select_related("workspace", "assignee", "team")
                        .filter(pk=inc_id_int)
                        .first()
                    )
                    if ch_obj is not None and inc is not None and inc.workspace_id == ch_obj.workspace_id:
                        spec = build_incident_card_spec(
                            inc,
                            channel_config=ch_cfg,
                            capabilities=self.manifest.capabilities,
                        )
                        card_resp["card"] = {
                            "type": "raw",
                            "data": build_feishu_card_from_spec(spec),
                        }
                except Exception:
                    logger.exception("[FeishuWS ch=%s] Failed to build refreshed card for incident=%s", channel_id, inc_id_int)
            return {
                "handled": ok,
                "kind": "card_action",
                "message": status_text,
                "card_response": card_resp,
            }

        # 2. Explicit reaction emoji capture (`im.message.reaction.created_v1`, e.g. PIN 📌)
        if event_type == "im.message.reaction.created_v1":
            if str(ev.get("operator_type") or "user").lower() != "user":
                return {"handled": False, "kind": "reaction_ignored_bot"}
            emoji_type = str(((ev.get("reaction_type") or {}).get("emoji_type")) or "").strip().upper()
            ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
            if not ch_obj:
                return {"handled": False, "kind": "reaction_channel_inactive"}
            ch_cfg = ch_obj.get_decrypted_config()
            allowed_emojis = parse_feishu_capture_emoji_types(ch_cfg)
            if not emoji_type or emoji_type not in allowed_emojis:
                return {"handled": False, "kind": "reaction_not_configured", "emoji_type": emoji_type}

            msg_id = str(ev.get("message_id") or "").strip()
            user_id_obj = ev.get("user_id") if isinstance(ev.get("user_id"), dict) else (
                ev.get("operator_id") if isinstance(ev.get("operator_id"), dict) else {}
            )
            op_id = str(user_id_obj.get("open_id") or user_id_obj.get("user_id") or "").strip()
            ev_chat_id = str(ev.get("chat_id") or "").strip()
            fetched_chat_id, msg_text = fetch_feishu_message_summary(
                ch_cfg,
                message_id=msg_id,
                extra_secrets=self.sensitive_values_from_config(ch_cfg),
                token_getter=get_feishu_tenant_access_token,
            )
            eff_chat_id = ev_chat_id or fetched_chat_id
            if not eff_chat_id or not msg_text:
                return {"handled": False, "kind": "reaction_empty_message", "message_id": msg_id}

            cap_res = execute_inbound_intent(
                ch_obj,
                self,
                CallbackActionIntent(
                    kind="evidence_capture",
                    chat_id=eff_chat_id,
                    text=msg_text,
                    source_message_id=msg_id,
                    capture_target="timeline",
                    external_user_id=op_id,
                    source_label=f"飞书表情收录 ({emoji_type})",
                ),
            )
            return {
                "handled": bool(cap_res.get("ok")),
                "kind": "evidence_capture",
                "message": str(cap_res.get("reply") or ""),
                "capture_result": cap_res,
            }

        # 3. Inbound chat message (auto-discover chat_id + quoted explicit capture or War Room ChatOps)
        msg = ev.get("message") or {}
        chat_id = str(msg.get("chat_id") or "")
        if chat_id:
            sender = ev.get("sender") or {}
            sender_id_obj = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}
            sender_id = str(sender_id_obj.get("open_id") or sender_id_obj.get("user_id") or "")
            chat_type = 2 if msg.get("chat_type") == "group" else 1
            record_discovered_session(
                channel_id,
                chat_id=chat_id,
                chat_type=chat_type,
                from_user=sender_id,
            )
            raw_content = msg.get("content") or ""
            text = ""
            try:
                text = str(json.loads(raw_content).get("text") or "") if raw_content.startswith("{") else str(raw_content)
            except Exception:
                text = str(raw_content)

            parent_id = str(msg.get("parent_id") or "").strip()
            capture_target = detect_quoted_capture_target(text) if parent_id else None
            if parent_id and capture_target:
                ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
                if ch_obj:
                    ch_cfg = ch_obj.get_decrypted_config()
                    _, quoted_text = fetch_feishu_message_summary(
                        ch_cfg,
                        message_id=parent_id,
                        extra_secrets=self.sensitive_values_from_config(ch_cfg),
                        token_getter=get_feishu_tenant_access_token,
                    )
                    if quoted_text:
                        cap_res = execute_inbound_intent(
                            ch_obj,
                            self,
                            CallbackActionIntent(
                                kind="evidence_capture",
                                chat_id=chat_id,
                                text=quoted_text,
                                source_message_id=parent_id,
                                capture_target=capture_target,
                                external_user_id=sender_id,
                                source_label="飞书引用收录",
                            ),
                        )
                        return {
                            "handled": bool(cap_res.get("ok")),
                            "kind": "evidence_capture",
                            "chat_id": chat_id,
                            "capture_result": cap_res,
                        }

            if text.strip():
                cmd_res = execute_inbound_intent(
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="chatops_command",
                        chat_id=chat_id,
                        text=text,
                        external_user_id=sender_id,
                        source_label="飞书群聊指令",
                    ),
                )
                return {"handled": True, "kind": "message", "chat_id": chat_id, "command_result": cmd_res}

        return {"handled": False, "event_type": event_type}

    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event: asyncio.Event,
    ) -> None:
        api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
        app_id = str(config.get("app_id") or "").strip()
        app_secret = str(config.get("app_secret") or "").strip()
        if not app_id or not app_secret:
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.ERROR,
                last_error="缺少飞书 app_id / app_secret",
            )
            await stop_event.wait()
            return

        import websockets

        while not stop_event.is_set():
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.CONNECTING,
                last_error="",
            )
            try:
                ep_resp = await asyncio.to_thread(
                    requests.post,
                    f"{api_base}/callback/ws/endpoint",
                    json={"AppID": app_id, "AppSecret": app_secret},
                    headers={"locale": "zh"},
                    timeout=(4.0, 10.0),
                )
                ep_data = ep_resp.json() if ep_resp.content else {}
                ep_payload = ep_data.get("data") or {}
                ws_url = ep_payload.get("URL") or ""
                if not ws_url:
                    raise RuntimeError(f"获取飞书长连接地址失败: {ep_data.get('msg') or ep_resp.text[:200]}")

                qs = parse_qs(urlparse(ws_url).query)
                service_id = int((qs.get("service_id") or ["0"])[0] or 0)
                client_cfg = ep_payload.get("ClientConfig") or {}
                ping_interval = max(15, int(client_cfg.get("PingInterval") or 90))
                chunk_cache: dict[str, tuple[float, dict[int, bytes]]] = {}
                last_ping_ts = time.monotonic()

                async with websockets.connect(ws_url, ping_interval=None, max_size=4 * 1024 * 1024) as ws:
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.CONNECTED,
                        heartbeat=True,
                        last_error="",
                        meta={"plugin": self.manifest.channel_type, "service_id": service_id, "ping_interval": ping_interval},
                    )
                    logger.info(
                        "[FeishuWS ch=%s] Connected to Feishu WS long connection (service_id=%s, ping_interval=%ss)",
                        channel_id,
                        service_id,
                        ping_interval,
                    )
                    while not stop_event.is_set():
                        # Periodic Feishu Protobuf CONTROL ping frame
                        now_mono = time.monotonic()
                        if now_mono - last_ping_ts >= ping_interval:
                            ping_frame = Pbbp2Frame(
                                seq_id=0,
                                log_id=0,
                                service=service_id,
                                method=PBBP2_METHOD_CONTROL,
                                headers=[("type", "ping")],
                            )
                            await ws.send(encode_pbbp2_frame(ping_frame))
                            last_ping_ts = now_mono

                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            if isinstance(raw, (bytes, bytearray)) and raw and not raw.lstrip().startswith(b"{"):
                                frame = decode_pbbp2_frame(bytes(raw))
                                msg_type = frame.get_header("type")
                                if frame.method == PBBP2_METHOD_CONTROL:
                                    if msg_type == "pong":
                                        if frame.payload:
                                            try:
                                                pong_cfg = json.loads(frame.payload.decode("utf-8", errors="ignore"))
                                                if isinstance(pong_cfg, dict) and pong_cfg.get("PingInterval"):
                                                    ping_interval = max(15, int(pong_cfg["PingInterval"]))
                                            except Exception:
                                                pass
                                        await asyncio.to_thread(
                                            update_gateway_state,
                                            channel_id,
                                            status=GatewayConnectionStatus.CONNECTED,
                                            heartbeat=True,
                                            last_error="",
                                        )
                                elif frame.method == PBBP2_METHOD_DATA:
                                    msg_id = frame.get_header("message_id")
                                    total_chunks = max(1, int(frame.get_header("sum", "1") or 1))
                                    chunk_seq = max(0, int(frame.get_header("seq", "0") or 0))
                                    payload_bytes = frame.payload
                                    if total_chunks > 1 and msg_id:
                                        now_c = time.monotonic()
                                        if len(chunk_cache) >= 256:
                                            expired_keys = [k for k, (ts_c, _) in chunk_cache.items() if now_c - ts_c > 60.0]
                                            for k in expired_keys:
                                                chunk_cache.pop(k, None)
                                            while len(chunk_cache) >= 256:
                                                chunk_cache.pop(next(iter(chunk_cache)), None)
                                        _, bucket = chunk_cache.setdefault(msg_id, (now_c, {}))
                                        bucket[chunk_seq] = payload_bytes
                                        if len(bucket) < total_chunks:
                                            continue
                                        payload_bytes = b"".join(bucket[i] for i in range(total_chunks) if i in bucket)
                                        chunk_cache.pop(msg_id, None)

                                    t0_ms = time.monotonic()
                                    card_resp_data: dict[str, Any] | None = None
                                    try:
                                        evt = json.loads(payload_bytes.decode("utf-8", errors="ignore"))
                                        logger.info(
                                            "[FeishuWS ch=%s] Inbound DATA frame: type=%s msg_id=%s event_type=%s",
                                            channel_id,
                                            msg_type,
                                            msg_id,
                                            (evt.get("header") or {}).get("event_type") or evt.get("type"),
                                        )
                                        res_evt = await asyncio.to_thread(self.handle_inbound_event, channel_id, evt)
                                        if msg_type == "card" or res_evt.get("kind") == "card_action":
                                            card_resp_data = res_evt.get("card_response")
                                        logger.info(
                                            "[FeishuWS ch=%s] Handled inbound %s: ok=%s msg=%s",
                                            channel_id,
                                            res_evt.get("kind"),
                                            res_evt.get("handled"),
                                            res_evt.get("message", ""),
                                        )
                                    except Exception:
                                        logger.exception("[FeishuWS ch=%s] Error processing DATA frame msg_id=%s", channel_id, msg_id)

                                    biz_rt_ms = int((time.monotonic() - t0_ms) * 1000)
                                    ack_bytes = build_feishu_ws_ack_frame(
                                        frame,
                                        status_code=200,
                                        data_payload=card_resp_data,
                                        biz_rt_ms=biz_rt_ms,
                                    )
                                    await ws.send(ack_bytes)
                            else:
                                # Plain JSON text frame fallback (e.g. local mock servers / tests)
                                raw_str = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
                                if raw_str.strip().startswith("{"):
                                    evt = json.loads(raw_str)
                                    await asyncio.to_thread(self.handle_inbound_event, channel_id, evt)
                        except asyncio.TimeoutError:
                            pass
                        # Drain any queued outbox commands
                        cmds = await asyncio.to_thread(claim_pending_commands, channel_id, 5)
                        for cmd in cmds:
                            res = await asyncio.to_thread(
                                send_feishu_card_via_api,
                                config,
                                receive_id=str(cmd.payload.get("receive_id") or config.get("chat_id") or ""),
                                receive_id_type=str(cmd.payload.get("receive_id_type") or config.get("receive_id_type") or "chat_id"),
                                card_dict=cmd.payload.get("card") or {},
                                token_getter=get_feishu_tenant_access_token,
                            )
                            await asyncio.to_thread(
                                complete_outbound_command,
                                cmd.id,
                                success=res.success,
                                recipient=res.recipient,
                                response_body=res.response_body,
                                error=res.error,
                            )
            except Exception as exc:
                from apps.common.secrets import sanitize_secret_text

                safe_err = sanitize_secret_text(
                    exc,
                    max_len=500,
                    extra_secrets=[*self.sensitive_values_from_config(config), locals().get("ws_url") or ""],
                )
                logger.warning("Feishu WS gateway error (channel=%s): %s", channel_id, safe_err)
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
