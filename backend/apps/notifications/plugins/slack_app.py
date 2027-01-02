"""
Native Slack Bidirectional App Plugin (`slack_app`, Socket Mode & HTTP Dual-Mode, S19-06).

Zero business-layer intrusion (AGENTS.md Rule 11):
  - Rich Block Kit interactive cards (`chat.postMessage`) + unlimited in-place refresh (`chat.update`)
  - Full War Room channel lifecycle (`conversations.create` / `invite` / `rename` / `archive`)
  - Socket Mode (`apps.connections.open` via `run_im_gateway` when `app_token` is configured)
    AND HTTP Events / Interactivity (`/api/v1/callbacks/slack/{channel_id}/` when `signing_secret` is configured)
  - Explicit evidence capture via `reaction_added` (configurable `capture_emoji_types`, default `pushpin`)
    and explicit `app_mention` / reply capture directives
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qs

import requests

from apps.common.secrets import sanitize_secret_text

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
from .inbound import (
    execute_inbound_intent,
    record_discovered_session,
    update_gateway_state,
)
from .slack_api import (
    archive_slack_channel_via_api,
    create_slack_warroom_channel_via_api,
    fetch_slack_message_text,
    open_slack_dm_channel,
    post_slack_message_via_api,
    rename_slack_channel_via_api,
    sync_slack_channel_members_via_api,
    update_slack_message_via_api,
    verify_slack_signature,
)
from .slack_blocks import (
    DEFAULT_SLACK_API_BASE,
    DEFAULT_SLACK_CAPTURE_EMOJI_TYPES,
    build_slack_blocks_from_spec,
    build_slack_message_from_context,
    detect_slack_evidence_capture,
    parse_slack_block_action_key,
    parse_slack_capture_emoji_types,
)

logger = logging.getLogger(__name__)


class SlackAppPlugin(BaseLongConnectionPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.SLACK_APP,
        name="Slack 双向协同应用（Block Kit + Socket/HTTP）",
        description="原生 Slack App 插件，支持 Block Kit 富交互卡片原地刷新、专属作战频道自动创建/补拉/改名/归档、表情收录及 Socket Mode / HTTP 双模回调。",
        mode="long_connection",
        platform="slack",
        identity_provider="slack",
        identity_provider_label="Slack User ID",
        identity_provider_placeholder="如 U0123456789（留空表示解绑）",
        accent_color="#4A154B",
        badge="Block Kit + Socket/HTTP",
        icon="chat",
        callback_slug="slack",
        callback_url_template="/api/v1/callbacks/slack/{channel_id}/",
        callback_label="Slack 回调 URL",
        capabilities=[
            "long_connection",
            "http_callback",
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
            ConfigFieldSpec(
                key="bot_token",
                label="Bot User OAuth Token",
                field_type="password",
                required=True,
                sensitive=True,
                placeholder="xoxb-xxxxxxxxxxxx",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="app_token",
                label="App-Level Token（Socket Mode 可选）",
                field_type="password",
                required=False,
                sensitive=True,
                placeholder="xapp-1-xxxxxxxxxxxx",
                help_text="配置后由 run_im_gateway 自动建立 Slack Socket Mode 长连接（免公网域名）。",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="signing_secret",
                label="Signing Secret（HTTP 回调验签可选）",
                field_type="password",
                required=False,
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="channel_id",
                label="默认通知频道 Channel ID（可选）",
                placeholder="C0123456789",
                help_text="留空时单聊将自动按值班人绑定的 Slack User ID 经 conversations.open 发起私聊推送。",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="warroom_is_private",
                label="自动创建的作战频道设为私有频道",
                field_type="switch",
                default=False,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="capture_emoji_types",
                label="收录时间线触发表情（可选）",
                default=DEFAULT_SLACK_CAPTURE_EMOJI_TYPES,
                placeholder="pushpin,memo",
                help_text="在作战频道对关键消息添加对应 Slack 表情（默认 pushpin）即可收录进故障时间线，逗号分隔，置空停用。",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="api_base",
                label="Slack API 基地址",
                default=DEFAULT_SLACK_API_BASE,
                placeholder=DEFAULT_SLACK_API_BASE,
                col_span=24,
            ),
        ],
    )

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("channel_id") or "").strip()

    def create_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_name: str,
        members: list[Any],
    ) -> WarRoomGroupResult:
        return create_slack_warroom_channel_via_api(
            config,
            chat_name=chat_name,
            members=members,
            identity_provider=self.identity_provider() or "slack",
            extra_secrets=self.sensitive_values_from_config(config),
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
        return update_slack_message_via_api(
            config,
            receipt=receipt,
            card_spec=card_spec,
            extra_secrets=self.sensitive_values_from_config(config),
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
        return sync_slack_channel_members_via_api(
            config,
            chat_id=chat_id,
            members=members,
            identity_provider=self.identity_provider() or "slack",
            extra_secrets=self.sensitive_values_from_config(config),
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
        return rename_slack_channel_via_api(
            config,
            chat_id=chat_id,
            new_name=new_name,
            extra_secrets=self.sensitive_values_from_config(config),
            post_fn=requests.post,
        )

    def archive_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
    ) -> WarRoomLifecycleResult:
        return archive_slack_channel_via_api(
            config,
            chat_id=chat_id,
            extra_secrets=self.sensitive_values_from_config(config),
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
        channel_id = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            channel_id = target.chat_id.strip()
        elif "channel_id" in override:
            channel_id = str(override.get("channel_id") or "").strip()
        else:
            channel_id = str(config.get("channel_id") or "").strip()

        addressing_mode = "fixed_chat"
        slack_user_id = ""
        matched_uids: list[int] = []
        if not channel_id and recipients:
            uids = [int(u.id) for u in recipients if getattr(u, "id", None) is not None]
            id_map = get_users_external_id_map(uids, self.identity_provider() or "slack") if uids else {}
            for uid in uids:
                sid = id_map.get(uid, "")
                if sid:
                    slack_user_id = sid
                    matched_uids = [uid]
                    addressing_mode = "user"
                    break

        snap = {
            "delivery_mode": "slack_msg",
            "addressing_mode": addressing_mode,
            "channel_id": channel_id,
            "slack_user_id": slack_user_id,
            "chat_id": channel_id,
            "receive_id": slack_user_id if addressing_mode == "user" else channel_id,
            "recipient_user_ids": matched_uids,
        }
        eff_override: dict[str, Any] = {}
        if channel_id:
            eff_override["channel_id"] = channel_id
        elif slack_user_id:
            eff_override["channel_id"] = ""
            eff_override["_pinned_slack_user_id"] = slack_user_id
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
        channel_id = str(snap.get("channel_id") or "").strip()
        slack_user_id = str(snap.get("slack_user_id") or "").strip()
        if not channel_id and not slack_user_id:
            raise ValueError("该 Slack 通知缺少原始目标频道或私聊用户快照，为避免误发至变更后的默认频道已拒绝重试。")
        addr_mode = "user" if (snap.get("addressing_mode") == "user" or (slack_user_id and not channel_id)) else "fixed_chat"
        preserved_snap = {
            "delivery_mode": "slack_msg",
            "addressing_mode": addr_mode,
            "channel_id": channel_id,
            "slack_user_id": slack_user_id,
            "chat_id": channel_id,
            "receive_id": slack_user_id if addr_mode == "user" else channel_id,
            "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
        }
        override: dict[str, Any] = {"channel_id": channel_id}
        if slack_user_id and not channel_id:
            override["_pinned_slack_user_id"] = slack_user_id
        return override, [], tpl_override, preserved_snap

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
        if snap.get("delivery_mode") == "slack_msg":
            channel_id = str(snap.get("channel_id") or "").strip()
            slack_user_id = str(snap.get("slack_user_id") or "").strip()
            if not channel_id and not slack_user_id:
                return NotificationResult(
                    success=False,
                    error="Slack 未配置目标频道 channel_id，且值班人未绑定 Slack User ID，已拒绝发送。",
                    delivery_status="failed",
                )
            exec_cfg = {**config, "channel_id": channel_id, "_pinned_slack_user_id": slack_user_id}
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
        target_ch = str(config.get("channel_id") or "").strip()
        extra_secrets = self.sensitive_values_from_config(config)
        if not target_ch:
            dm_user = str(config.get("_pinned_slack_user_id") or "").strip()
            if not dm_user and recipients:
                uids = [u.id for u in recipients if getattr(u, "id", None) is not None]
                ext_ids = get_users_external_ids_ordered(uids, self.identity_provider() or "slack")
                dm_user = ext_ids[0] if ext_ids else ""
            if not dm_user:
                return NotificationResult(
                    success=False,
                    error="未配置 Slack 目标频道 channel_id，且值班人未绑定 Slack User ID",
                    delivery_status="failed",
                )
            dm_ch, err = open_slack_dm_channel(
                config, user_id=dm_user, extra_secrets=extra_secrets, post_fn=requests.post
            )
            if err or not dm_ch:
                return NotificationResult(success=False, recipient=dm_user, error=err, delivery_status="failed")
            target_ch = dm_ch

        text, blocks = build_slack_message_from_context(
            context,
            template_override=template_override,
            channel_config=config,
            capabilities=self.manifest.capabilities,
        )
        return post_slack_message_via_api(
            config,
            channel_id=target_ch,
            text=text,
            blocks=blocks,
            extra_secrets=extra_secrets,
            post_fn=requests.post,
        )

    def _parse_event_callback(self, channel, config: dict[str, Any], event_payload: dict[str, Any]) -> CallbackActionIntent:
        ev = event_payload.get("event") if isinstance(event_payload.get("event"), dict) else {}
        ev_type = str(ev.get("type") or "").strip()

        if ev_type == "reaction_added":
            emoji = str(ev.get("reaction") or "").strip().lower()
            allowed = parse_slack_capture_emoji_types(config)
            if not emoji or emoji not in allowed:
                return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
            item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            if item.get("type") != "message":
                return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
            item_ch = str(item.get("channel") or "").strip()
            item_ts = str(item.get("ts") or "").strip()
            user_id = str(ev.get("user") or "").strip()
            if not item_ch or not item_ts or channel is None:
                return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
            from apps.incidents.models import IncidentWarRoom, WarRoomStatus

            if not IncidentWarRoom.objects.filter(
                workspace_id=channel.workspace_id,
                channel_id=channel.id,
                chat_id=item_ch,
                status=WarRoomStatus.ACTIVE,
            ).exists():
                return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
            msg_text = fetch_slack_message_text(
                config,
                channel_id=item_ch,
                message_ts=item_ts,
                extra_secrets=self.sensitive_values_from_config(config),
                get_fn=requests.get,
            )
            if not msg_text:
                return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
            return CallbackActionIntent(
                kind="evidence_capture",
                chat_id=item_ch,
                text=msg_text,
                source_message_id=item_ts,
                capture_target="timeline",
                external_user_id=user_id,
                source_label=f"Slack 表情收录 (:{emoji}:)",
            )

        if ev_type in ("app_mention", "message") and not ev.get("bot_id") and not ev.get("subtype"):
            chan_id = str(ev.get("channel") or "").strip()
            user_id = str(ev.get("user") or "").strip()
            text = str(ev.get("text") or "").strip()
            msg_ts = str(ev.get("ts") or "").strip()
            if chan_id and channel is not None:
                ch_type_str = str(ev.get("channel_type") or "")
                record_discovered_session(
                    channel.id,
                    chat_id=chan_id,
                    chat_type=1 if ch_type_str == "im" else 2,
                    from_user=user_id,
                )
            if chan_id and text:
                cap_target, cap_content = detect_slack_evidence_capture(text)
                if cap_target and cap_content:
                    return CallbackActionIntent(
                        kind="evidence_capture",
                        chat_id=chan_id,
                        text=cap_content,
                        source_message_id=msg_ts,
                        capture_target=cap_target,
                        external_user_id=user_id,
                        source_label="Slack 显式收录",
                    )
                from .slack_blocks import _SLACK_MENTION_RE

                cleaned_cmd = _SLACK_MENTION_RE.sub("", text).strip()
                if not cleaned_cmd:
                    return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")
                return CallbackActionIntent(
                    kind="chatops_command",
                    chat_id=chan_id,
                    text=cleaned_cmd,
                    external_user_id=user_id,
                    source_label="Slack 群聊指令",
                )

        return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")

    def parse_http_callback(
        self,
        channel,
        config: dict[str, Any],
        *,
        method: str,
        query_params: dict[str, str],
        headers: dict[str, str],
        raw_body: bytes,
        data: Any = None,
    ) -> CallbackActionIntent:
        sig = str(headers.get("X-Slack-Signature") or headers.get("x-slack-signature") or "")
        ts = str(headers.get("X-Slack-Request-Timestamp") or headers.get("x-slack-request-timestamp") or "")
        signing_secret = str(config.get("signing_secret") or "").strip()
        if not verify_slack_signature(signing_secret, ts, sig, raw_body):
            return CallbackActionIntent(
                kind="noop",
                response_status=403,
                response_body="Invalid Slack signature",
                response_content_type="text/plain",
            )

        body_str = (raw_body or b"").decode("utf-8", errors="replace").strip()
        payload_obj: dict[str, Any] = {}
        if body_str.startswith("{"):
            try:
                parsed = json.loads(body_str)
                if isinstance(parsed, dict):
                    payload_obj = parsed
            except Exception:
                payload_obj = {}
        else:
            form_qs = parse_qs(body_str)
            raw_payload = (form_qs.get("payload") or [""])[0]
            if not raw_payload and isinstance(data, dict) and data.get("payload"):
                raw_payload = str(data["payload"])
            if raw_payload:
                try:
                    parsed = json.loads(raw_payload)
                    if isinstance(parsed, dict):
                        payload_obj = parsed
                except Exception:
                    payload_obj = {}

        if payload_obj.get("type") == "url_verification" and payload_obj.get("challenge"):
            return CallbackActionIntent(
                kind="challenge",
                response_status=200,
                response_body={"challenge": str(payload_obj["challenge"])},
                response_content_type="application/json",
            )

        if payload_obj.get("type") == "block_actions":
            action_key, user_id, ch_id, msg_ts = parse_slack_block_action_key(payload_obj)
            if action_key:
                return CallbackActionIntent(
                    kind="card_action",
                    action_key=action_key,
                    external_user_id=user_id,
                    chat_id=ch_id,
                    source_label="Slack Block Kit 交互卡片",
                    post_action_meta={"slack_channel": ch_id, "slack_ts": msg_ts},
                )
            return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")

        if payload_obj.get("type") == "event_callback":
            return self._parse_event_callback(channel, config, payload_obj)

        return CallbackActionIntent(kind="noop", response_status=200, response_body="ok", response_content_type="text/plain")

    def _refresh_card_after_action(self, channel, config: dict[str, Any], intent: CallbackActionIntent, outcome: dict[str, Any]) -> None:
        if intent.kind != "card_action" or not outcome.get("ok") or channel is None:
            return
        slack_ch = str(intent.post_action_meta.get("slack_channel") or intent.chat_id or "").strip()
        slack_ts = str(intent.post_action_meta.get("slack_ts") or "").strip()
        inc_id = outcome.get("incident_id")
        if not (slack_ch and slack_ts and inc_id):
            return
        try:
            from apps.incidents.models import Incident
            from apps.notifications.card_spec import build_incident_card_spec

            inc = (
                Incident.objects.select_related("workspace", "assignee", "team")
                .filter(pk=int(inc_id), workspace_id=channel.workspace_id)
                .first()
            )
            if inc is None:
                return
            spec = build_incident_card_spec(
                inc,
                channel_config=config,
                capabilities=self.manifest.capabilities,
            )
            dummy_rcpt = type("ReceiptProxy", (), {"external_message_id": slack_ts, "chat_id": slack_ch, "meta": {"slack_channel": slack_ch, "slack_ts": slack_ts}})()
            update_slack_message_via_api(
                config,
                receipt=dummy_rcpt,
                card_spec=spec,
                extra_secrets=self.sensitive_values_from_config(config),
                post_fn=requests.post,
            )
        except Exception:
            logger.debug("[SlackApp ch=%s] Failed to refresh card after action", channel.id, exc_info=True)

    def format_http_callback_response(
        self,
        channel,
        config: dict[str, Any],
        *,
        intent: CallbackActionIntent,
        outcome: dict[str, Any],
    ) -> tuple[int, Any, str]:
        self._refresh_card_after_action(channel, config, intent, outcome)
        return 200, "ok", "text/plain"

    def handle_socket_envelope(self, channel_id: int, envelope: dict[str, Any]) -> dict[str, Any]:
        """Process a Slack Socket Mode envelope (`interactive` or `events_api`) through the unified domain layer."""
        env_type = str(envelope.get("type") or "").strip()
        payload = envelope.get("payload") if isinstance(envelope.get("payload"), dict) else {}
        ch_obj = NotificationChannel.objects.filter(pk=channel_id, is_active=True).first()
        if ch_obj is None:
            return {"handled": False, "kind": "channel_inactive"}
        cfg = ch_obj.get_decrypted_config()

        intent: CallbackActionIntent | None = None
        if env_type == "interactive" and payload.get("type") == "block_actions":
            action_key, user_id, ch_id, msg_ts = parse_slack_block_action_key(payload)
            if action_key:
                intent = CallbackActionIntent(
                    kind="card_action",
                    action_key=action_key,
                    external_user_id=user_id,
                    chat_id=ch_id,
                    source_label="Slack Socket Mode 交互卡片",
                    post_action_meta={"slack_channel": ch_id, "slack_ts": msg_ts},
                )
        elif env_type == "events_api":
            intent = self._parse_event_callback(ch_obj, cfg, payload)

        if intent is None or intent.kind == "noop":
            return {"handled": False, "kind": env_type or "noop"}

        outcome = execute_inbound_intent(ch_obj, self, intent)
        self._refresh_card_after_action(ch_obj, cfg, intent, outcome)
        return {
            "handled": bool(outcome.get("ok")),
            "kind": intent.kind,
            "outcome": outcome,
        }

    def expects_gateway_connection(self, config: dict[str, Any] | None) -> bool:
        """Slack App only needs a persistent Socket Mode gateway when `app_token` is configured."""
        return bool(str((config or {}).get("app_token") or "").strip())

    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event: asyncio.Event,
    ) -> None:
        api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
        app_token = str(config.get("app_token") or "").strip()
        if not app_token:
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.OFFLINE,
                last_error="",
                meta={"plugin": self.manifest.channel_type, "mode": "http_callback_only"},
            )
            await stop_event.wait()
            return

        import websockets

        extra_secrets = self.sensitive_values_from_config(config)
        while not stop_event.is_set():
            ws_url = ""
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.CONNECTING,
                last_error="",
            )
            try:
                open_resp = await asyncio.to_thread(
                    requests.post,
                    f"{api_base}/apps.connections.open",
                    headers={"Authorization": f"Bearer {app_token}"},
                    timeout=(4.0, 10.0),
                )
                open_data = open_resp.json() if open_resp.content else {}
                ws_url = str(open_data.get("url") or "").strip()
                if open_resp.status_code != 200 or not open_data.get("ok") or not ws_url:
                    raise RuntimeError(f"Slack Socket Mode 握手失败: {open_data.get('error') or open_resp.status_code}")

                async with websockets.connect(ws_url, ping_interval=30, ping_timeout=15) as ws:
                    last_hb_ts = time.monotonic()
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.CONNECTED,
                        heartbeat=True,
                        last_error="",
                        meta={"plugin": self.manifest.channel_type, "mode": "socket_mode"},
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
                            envelope = json.loads(raw)
                            if not isinstance(envelope, dict):
                                continue
                            env_id = str(envelope.get("envelope_id") or "").strip()
                            if env_id:
                                await ws.send(json.dumps({"envelope_id": env_id}))
                            if envelope.get("type") == "disconnect":
                                break
                            await asyncio.to_thread(self.handle_socket_envelope, channel_id, envelope)
                        except Exception as frame_exc:
                            logger.warning(
                                "[SlackApp ch=%s] Ignored malformed/failed socket envelope: %s",
                                channel_id,
                                sanitize_secret_text(frame_exc, max_len=300, extra_secrets=[*extra_secrets, ws_url]),
                            )
            except Exception as exc:
                safe_err = sanitize_secret_text(exc, max_len=500, extra_secrets=[*extra_secrets, ws_url])
                logger.warning("Slack Socket Mode error (channel=%s): %s", channel_id, safe_err)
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
