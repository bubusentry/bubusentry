"""
Enterprise WeChat Self-Built Application Plugin (`wecom_app`).

Encapsulates all WeCom App protocol specifics (AGENTS.md Rule 11):
  - Dedicated War Room group creation (`appchat/create`) with assignee-first owner selection & 30-member limit notice
  - Dedicated group markdown delivery (`appchat/send`) vs interactive card personal delivery (`message/send`)
  - Exact non-sensitive target snapshotting & faithful retry replay (never widens `appchat` retries to `@all`)
"""
from __future__ import annotations

import logging
from typing import Any
import xml.etree.ElementTree as ET

import requests

from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.common.secrets import sanitize_secret_text
from apps.notifications.models import (
    NotificationChannelType,
    get_users_external_id_map,
)
from apps.notifications.notifiers.base import NotificationResult, render_template
from apps.notifications.notifiers.providers import WeComAppNotifier
from apps.notifications.wecom_crypto import decrypt_wecom_message, verify_wecom_signature

from .base import (
    CallbackActionIntent,
    CardUpdateResult,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
    StatelessNotifierPlugin,
    WarRoomGroupResult,
    WarRoomLifecycleResult,
    WarRoomMemberSyncResult,
)
from .wecom_card import (
    build_wecom_template_card_from_spec,
    parse_wecom_xml_card_action,
)
from .wecom_chat import (
    create_wecom_appchat_via_api,
    rename_wecom_appchat_via_api,
    sync_wecom_appchat_members_via_api,
    update_wecom_template_card_via_api,
)

logger = logging.getLogger(__name__)


class WeComAppPlugin(StatelessNotifierPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.WECOM_APP,
        name="企业微信自建应用（个人+交互卡片）",
        description="通过企微自建应用 API 推送交互卡片及专属作战群消息，支持自动建群与公网回调认领/解决。",
        mode="stateless",
        platform="wecom",
        identity_provider="wecom",
        identity_provider_label="企业微信 UserID",
        identity_provider_placeholder="如 zhangsan（留空表示解绑）",
        accent_color="#059669",
        badge="应用 + 回调",
        icon="chat",
        callback_slug="wecom",
        callback_url_template="/api/v1/callbacks/wecom/{channel_id}/",
        callback_label="企微回调 URL",
        capabilities=[
            "push_card",
            "http_callback",
            "bidirectional_action",
            "card_update",
            "warroom",
            "warroom_create_group",
            "warroom_sync_members",
            "warroom_rename_group",
        ],
        config_schema=[
            ConfigFieldSpec(key="corp_id", label="CorpID", required=True, col_span=12),
            ConfigFieldSpec(key="agent_id", label="AgentID", required=True, col_span=12),
            ConfigFieldSpec(
                key="corp_secret",
                label="CorpSecret（编辑留空不修改）",
                field_type="password",
                required=True,
                sensitive=True,
            ),
            ConfigFieldSpec(
                key="token",
                label="回调校验 Token",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="encoding_aes_key",
                label="回调 EncodingAESKey (43位)",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="default_touser",
                label="默认接收人（无值班人时显式指定）",
                placeholder="例如 user1|user2（仅确需全员通知时显式填 @all）",
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=WeComAppNotifier())

    def create_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_name: str,
        members: list[Any],
    ) -> WarRoomGroupResult:
        return create_wecom_appchat_via_api(
            config,
            chat_name=chat_name,
            members=members,
            identity_provider=self.identity_provider() or "wecom",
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
        return update_wecom_template_card_via_api(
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
        return sync_wecom_appchat_members_via_api(
            config,
            chat_id=chat_id,
            members=members,
            identity_provider=self.identity_provider() or "wecom",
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
        return rename_wecom_appchat_via_api(
            config,
            chat_id=chat_id,
            new_name=new_name,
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
        chat_id = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            chat_id = target.chat_id.strip()
        elif override.get("chatid") and not str(override.get("chatid")).startswith("wr_"):
            chat_id = str(override.get("chatid")).strip()

        if chat_id:
            snap: dict[str, Any] = {
                "delivery_mode": "appchat",
                "addressing_mode": "fixed_chat",
                "chatid": chat_id,
            }
            if target and target.extra.get("warroom_id"):
                snap["warroom_id"] = target.extra["warroom_id"]
            return snap, {}

        uids = [int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None]
        id_map = get_users_external_id_map(uids, self.identity_provider() or "wecom") if uids else {}
        wecom_ids: list[str] = []
        matched_uids: list[int] = []
        for uid in uids:
            wid = id_map.get(uid, "")
            if wid:
                matched_uids.append(uid)
                if wid not in wecom_ids:
                    wecom_ids.append(wid)
        if wecom_ids:
            pinned_touser = "|".join(wecom_ids)
            addressing_mode = "user"
        else:
            pinned_touser = str(
                override.get("default_touser") or config.get("default_touser") or ""
            ).strip()
            addressing_mode = "channel_default"
        snap = {
            "delivery_mode": "app_card",
            "addressing_mode": addressing_mode,
            "touser": pinned_touser,
            "recipient_user_ids": matched_uids,
        }
        if pinned_touser:
            override["default_touser"] = pinned_touser
        return snap, override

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
        payload = log.payload if isinstance(log.payload, dict) else {}
        raw_snap = retry_meta.get("target_snapshot")
        snap = dict(raw_snap) if isinstance(raw_snap, dict) else {}
        legacy_mode = str(retry_meta.get("dispatch_mode") or "").strip()
        raw_event_type = str(retry_meta.get("event_type") or payload.get("event_type") or "").strip()
        is_warroom_log = raw_event_type.startswith("warroom.") or bool(payload.get("warroom_id"))

        # Support v2 legacy wecom_appchat logs seamlessly while rejecting unrecoverable logs
        if legacy_mode == "wecom_appchat" and not snap:
            chat_id = str(retry_meta.get("chatid") or "").strip()
            md_content = str(retry_meta.get("markdown_content") or "").strip()
            if not chat_id or not md_content:
                raise ValueError("企微专属群通知缺少原始 chatid 或消息内容，已拒绝重试。")
            return None, [], md_content, {"delivery_mode": "appchat", "chatid": chat_id}

        if snap.get("delivery_mode") == "appchat":
            chat_id = str(snap.get("chatid") or "").strip()
            tpl_override = self._extract_retry_template(retry_meta)
            if not chat_id or not str(tpl_override or "").strip():
                raise ValueError("企微专属群通知缺少原始 chatid 或消息内容，已拒绝重试。")
            return None, [], str(tpl_override), {"delivery_mode": "appchat", "chatid": chat_id}

        # Refuse legacy/incomplete appchat / warroom logs that lack snapshot metadata
        if payload.get("chatid") or is_warroom_log:
            raise ValueError(
                "该企微作战室群通知缺少可还原的 appchat 重试元数据，为避免扩大接收范围已拒绝重试，请在故障作战室中重新推送。"
            )

        pinned_touser = str(snap.get("touser") or "").strip()
        if pinned_touser:
            addr_mode = str(snap.get("addressing_mode") or "").strip()
            is_user_addressed = addr_mode == "user" or (not addr_mode and bool(snap.get("recipient_user_ids")))
            tpl_override = self._extract_retry_template(retry_meta)
            preserved_snap = {
                "delivery_mode": "app_card",
                "addressing_mode": "user" if is_user_addressed else (addr_mode or "channel_default"),
                "touser": pinned_touser,
                "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
            }
            return {"default_touser": pinned_touser}, [], tpl_override, preserved_snap

        raise ValueError(
            "无法还原企微自建应用通知的原始接收人快照（或首发时无有效接收人），为避免扩大接收范围已拒绝重试。"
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
        if snap.get("delivery_mode") == "appchat":
            return self._send_appchat(
                config=config,
                chat_id=str(snap.get("chatid") or "").strip(),
                context=context,
                template_override=template_override,
                warroom_id=snap.get("warroom_id"),
            )
        if snap.get("delivery_mode") == "app_card":
            pinned_touser = str(snap.get("touser") or "").strip()
            if not pinned_touser:
                return NotificationResult(
                    success=False,
                    error="企微自建应用未解析到已绑定接收人且渠道未配置显式默认接收人（default_touser），已拒绝发送。",
                )
            exec_cfg = {
                **config,
                "_pinned_touser": pinned_touser,
                "default_touser": pinned_touser,
                "_plugin_capabilities": self.manifest.capabilities,
            }
            return super().send(
                channel=channel,
                config=exec_cfg,
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return super().send(
            channel=channel,
            config={**config, "_plugin_capabilities": self.manifest.capabilities},
            context=context,
            recipients=recipients,
            template_override=template_override,
        )

    def _send_appchat(
        self,
        *,
        config: dict[str, Any],
        chat_id: str,
        context: dict[str, Any],
        template_override: str,
        warroom_id: int | None = None,
    ) -> NotificationResult:
        corp_id = str(config.get("corp_id") or "").strip()
        corp_secret = str(config.get("corp_secret") or "").strip()
        extra_secrets = self.sensitive_values_from_config(config)
        md_text = render_template(template_override, context) if (template_override or "").strip() else render_template("", context)
        payload: dict[str, Any] = {
            "event_type": str(context.get("event_type") or "warroom.created"),
            "chatid": chat_id,
            "msgtype": "markdown",
            "markdown": {"content": md_text},
        }
        if warroom_id:
            payload["warroom_id"] = warroom_id

        if not (corp_id and corp_secret and chat_id):
            return NotificationResult(
                success=False,
                recipient=chat_id,
                payload=payload,
                error="企微自建应用缺少 corp_id / corp_secret / chatid，无法发送群消息",
            )

        token = ""
        try:
            token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
            s_resp = requests.post(
                "https://qyapi.weixin.qq.com/cgi-bin/appchat/send",
                params={"access_token": token},
                json={
                    "chatid": chat_id,
                    "msgtype": "markdown",
                    "markdown": {"content": md_text},
                },
                timeout=(3.0, 8.0),
            )
            s_data = {}
            try:
                if s_resp.content:
                    parsed = s_resp.json()
                    if isinstance(parsed, dict):
                        s_data = parsed
            except Exception:
                s_data = {}
            if s_resp.status_code == 200 and "errcode" in s_data:
                if s_data.get("errcode") == 0:
                    return NotificationResult(
                        success=True,
                        recipient=chat_id,
                        payload=payload,
                        response_body=sanitize_secret_text(s_data, max_len=500, extra_secrets=[*extra_secrets, token]),
                        delivery_status="success",
                        external_message_id=str(s_data.get("msgid") or ""),
                        evidence={"source": "wecom_appchat_receipt", "http_status": 200, "errcode": 0},
                    )
                safe_body = sanitize_secret_text(
                    s_data, max_len=500, extra_secrets=[*extra_secrets, token]
                )
                return NotificationResult(
                    success=False,
                    recipient=chat_id,
                    payload=payload,
                    error=f"企微群消息推送失败：{safe_body}",
                    response_body=safe_body,
                    delivery_status="failed",
                    evidence={"source": "wecom_appchat_rejected", "http_status": 200, "errcode": s_data.get("errcode")},
                )
            hdrs = dict(s_resp.headers.items()) if getattr(s_resp, "headers", None) and hasattr(s_resp.headers, "items") else None
            receipt = classify_http_delivery_receipt(s_resp.status_code, s_resp.text or "", hdrs)
            safe_body = sanitize_secret_text(
                s_resp.text or str(s_resp.status_code), max_len=500, extra_secrets=[*extra_secrets, token]
            )
            return NotificationResult(
                success=receipt.ok,
                recipient=chat_id,
                payload=payload,
                error=receipt.error_msg if not receipt.ok else "",
                response_body=safe_body,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            safe_exc = sanitize_secret_text(exc, max_len=500, extra_secrets=[*extra_secrets, token])
            disp = classify_http_delivery_exception(exc)
            if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
                return NotificationResult(
                    success=False,
                    recipient=chat_id,
                    payload=payload,
                    error=f"企微群消息发送异常（状态未知）：{safe_exc}",
                    delivery_status="unknown",
                    evidence={
                        "source": "ambiguous_network_error",
                        "ambiguous_network_error": True,
                        "manual_verification_required": True,
                    },
                )
            return NotificationResult(
                success=False,
                recipient=chat_id,
                payload=payload,
                error=f"企微群消息发送异常：{safe_exc}",
                delivery_status="failed",
                evidence={"source": "network_error"},
            )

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
        msg_signature = str(query_params.get("msg_signature") or "")
        timestamp = str(query_params.get("timestamp") or "")
        nonce = str(query_params.get("nonce") or "")
        token = str(config.get("token") or "")
        encoding_aes_key = str(config.get("encoding_aes_key") or "")
        corp_id = str(config.get("corp_id") or "")

        if method.upper() == "GET":
            echostr = str(query_params.get("echostr") or "")
            if not verify_wecom_signature(token, timestamp, nonce, echostr, msg_signature):
                return CallbackActionIntent(
                    kind="noop",
                    response_status=403,
                    response_body="Invalid signature",
                    response_content_type="text/plain",
                )
            try:
                plain = decrypt_wecom_message(encoding_aes_key, corp_id, echostr)
            except Exception as exc:
                logger.warning("WeCom GET echostr decrypt failed: %s", exc)
                return CallbackActionIntent(
                    kind="noop",
                    response_status=400,
                    response_body="Decrypt failed",
                    response_content_type="text/plain",
                )
            return CallbackActionIntent(
                kind="challenge",
                response_status=200,
                response_body=plain,
                response_content_type="text/plain",
            )

        try:
            outer_xml = ET.fromstring((raw_body or b"").decode("utf-8"))
            encrypt_node = outer_xml.find("Encrypt")
            encrypted_str = encrypt_node.text.strip() if encrypt_node is not None and encrypt_node.text else ""
        except Exception:
            return CallbackActionIntent(
                kind="noop",
                response_status=400,
                response_body="Invalid XML",
                response_content_type="text/plain",
            )

        if not verify_wecom_signature(token, timestamp, nonce, encrypted_str, msg_signature):
            return CallbackActionIntent(
                kind="noop",
                response_status=403,
                response_body="Invalid signature",
                response_content_type="text/plain",
            )

        try:
            inner_xml_str = decrypt_wecom_message(encoding_aes_key, corp_id, encrypted_str)
            inner = ET.fromstring(inner_xml_str)
        except Exception as exc:
            logger.warning("WeCom POST decrypt failed: %s", exc)
            return CallbackActionIntent(
                kind="noop",
                response_status=400,
                response_body="Decrypt failed",
                response_content_type="text/plain",
            )

        event = (inner.findtext("Event") or "").strip()
        action_key = parse_wecom_xml_card_action(inner)
        from_user = (inner.findtext("FromUserName") or "").strip()
        response_code = (inner.findtext("ResponseCode") or "").strip()
        task_id = (inner.findtext("TaskId") or "").strip()

        if event == "template_card_event" and action_key:
            return CallbackActionIntent(
                kind="card_action",
                action_key=action_key,
                external_user_id=from_user,
                source_label="企微卡片",
                post_action_meta={"response_code": response_code, "task_id": task_id},
            )

        return CallbackActionIntent(
            kind="noop",
            response_status=200,
            response_body="success",
            response_content_type="text/plain",
        )

    def format_http_callback_response(
        self,
        channel,
        config: dict[str, Any],
        *,
        intent: CallbackActionIntent,
        outcome: dict[str, Any],
    ) -> tuple[int, Any, str]:
        if intent.kind == "card_action" and outcome.get("ok"):
            response_code = str(intent.post_action_meta.get("response_code") or "").strip()
            task_id = str(intent.post_action_meta.get("task_id") or "").strip()
            status_text = str(outcome.get("status_text") or "").strip()
            if response_code and status_text:
                refreshed_card: dict[str, Any] | None = None
                inc_id = outcome.get("incident_id")
                refreshed_spec = None
                if inc_id and channel is not None:
                    try:
                        from apps.incidents.models import Incident
                        from apps.notifications.card_spec import build_incident_card_spec

                        inc = (
                            Incident.objects.select_related("workspace", "assignee", "team")
                            .filter(pk=int(inc_id), workspace_id=channel.workspace_id)
                            .first()
                        )
                        if inc is not None:
                            refreshed_spec = build_incident_card_spec(
                                inc,
                                channel_config=config,
                                capabilities=self.manifest.capabilities,
                            )
                            refreshed_card = build_wecom_template_card_from_spec(refreshed_spec, task_id=task_id)
                    except Exception:
                        logger.debug("Fallback to button replace_name for WeCom callback", exc_info=True)
                if refreshed_card is not None:
                    upd_ok = WeComAppNotifier.update_card_status(
                        config, response_code, status_text, template_card=refreshed_card
                    )
                    if upd_ok and refreshed_spec is not None and channel is not None and inc_id:
                        from apps.notifications.card_sync import mark_incident_card_receipt_synced

                        mark_incident_card_receipt_synced(
                            channel_id=channel.id,
                            incident_id=int(inc_id),
                            content_hash=refreshed_spec.content_hash,
                            task_id=task_id,
                        )
                else:
                    WeComAppNotifier.update_card_status(config, response_code, status_text)
        return 200, "success", "text/plain"
