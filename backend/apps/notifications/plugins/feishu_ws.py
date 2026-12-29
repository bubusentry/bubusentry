"""
Feishu / Lark Long-Connection Robot Plugin (`feishu_ws`, WebSocket bidirectional interactive cards).

Uses official Feishu Open APIs:
  - Tenant Access Token: POST {api_base}/open-apis/auth/v3/tenant_access_token/internal
  - Send Interactive Card: POST {api_base}/open-apis/im/v1/messages?receive_id_type=chat_id|open_id
  - Long-Connection Endpoint: POST {api_base}/callback/ws/endpoint (hosted inside `run_im_gateway`)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from django.core.cache import cache

from application.url_utils import build_web_url
from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.common.secrets import sanitize_secret_text
from apps.notifications.models import (
    GatewayConnectionStatus,
    NotificationChannelType,
    get_users_external_id_map,
    get_users_external_ids_ordered,
)
from apps.notifications.notifiers.base import NotificationResult, render_template

from .base import (
    BaseLongConnectionPlugin,
    CallbackActionIntent,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
    WarRoomGroupResult,
)
from .inbound import (
    claim_pending_commands,
    complete_outbound_command,
    execute_inbound_intent,
    record_discovered_session,
    update_gateway_state,
)

logger = logging.getLogger(__name__)

DEFAULT_FEISHU_API_BASE = "https://open.feishu.cn"

# ---------------------------------------------------------------------------
# Feishu / Lark Long-Connection Protobuf `pbbp2.Frame` Wire Codec (Zero Extra Deps)
# Matches official lark-oapi `pbbp2.proto`:
#   Header: 1=key(string), 2=value(string)
#   Frame:  1=SeqID(uint64), 2=LogID(uint64), 3=service(int32), 4=method(int32: 0=CONTROL, 1=DATA),
#           5=headers(repeated Header), 6=payload_encoding(string), 7=payload_type(string),
#           8=payload(bytes), 9=LogIDNew(string)
# ---------------------------------------------------------------------------

PBBP2_METHOD_CONTROL = 0
PBBP2_METHOD_DATA = 1


@dataclass
class Pbbp2Frame:
    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: list[tuple[str, str]] = field(default_factory=list)
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""
    log_id_new: str = ""

    def get_header(self, key: str, default: str = "") -> str:
        for k, v in self.headers:
            if k == key:
                return v
        return default


def _pb_encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        to_write = value & 0x7F
        value >>= 7
        if value:
            out.append(to_write | 0x80)
        else:
            out.append(to_write)
            break
    return bytes(out)


def _pb_decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 64:
            raise ValueError("Invalid protobuf varint")
    raise ValueError("Truncated protobuf varint")


def _pb_encode_bytes(field_num: int, data: bytes) -> bytes:
    tag = _pb_encode_varint((field_num << 3) | 2)
    return tag + _pb_encode_varint(len(data)) + data


def _pb_encode_uint(field_num: int, value: int) -> bytes:
    tag = _pb_encode_varint((field_num << 3) | 0)
    return tag + _pb_encode_varint(value)


def _pb_decode_header(buf: bytes) -> tuple[str, str]:
    pos = 0
    n = len(buf)
    k = ""
    v = ""
    while pos < n:
        tag, pos = _pb_decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 2:
            length, pos = _pb_decode_varint(buf, pos)
            raw = buf[pos : pos + length]
            pos += length
            if field_num == 1:
                k = raw.decode("utf-8", errors="replace")
            elif field_num == 2:
                v = raw.decode("utf-8", errors="replace")
        elif wire_type == 0:
            _, pos = _pb_decode_varint(buf, pos)
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return k, v


def decode_pbbp2_frame(buf: bytes) -> Pbbp2Frame:
    frame = Pbbp2Frame()
    pos = 0
    n = len(buf)
    while pos < n:
        tag, pos = _pb_decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _pb_decode_varint(buf, pos)
            if field_num == 1:
                frame.seq_id = val
            elif field_num == 2:
                frame.log_id = val
            elif field_num == 3:
                frame.service = val if val < (1 << 31) else val - (1 << 64)
            elif field_num == 4:
                frame.method = val if val < (1 << 31) else val - (1 << 64)
        elif wire_type == 2:
            length, pos = _pb_decode_varint(buf, pos)
            raw = buf[pos : pos + length]
            pos += length
            if field_num == 5:
                frame.headers.append(_pb_decode_header(raw))
            elif field_num == 6:
                frame.payload_encoding = raw.decode("utf-8", errors="replace")
            elif field_num == 7:
                frame.payload_type = raw.decode("utf-8", errors="replace")
            elif field_num == 8:
                frame.payload = raw
            elif field_num == 9:
                frame.log_id_new = raw.decode("utf-8", errors="replace")
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return frame


def encode_pbbp2_frame(frame: Pbbp2Frame) -> bytes:
    parts: list[bytes] = []
    if frame.seq_id:
        parts.append(_pb_encode_uint(1, frame.seq_id))
    if frame.log_id:
        parts.append(_pb_encode_uint(2, frame.log_id))
    if frame.service:
        parts.append(_pb_encode_uint(3, frame.service))
    if frame.method:
        parts.append(_pb_encode_uint(4, frame.method))
    for k, v in frame.headers:
        hb = b""
        if k:
            hb += _pb_encode_bytes(1, k.encode("utf-8"))
        if v:
            hb += _pb_encode_bytes(2, v.encode("utf-8"))
        parts.append(_pb_encode_bytes(5, hb))
    if frame.payload_encoding:
        parts.append(_pb_encode_bytes(6, frame.payload_encoding.encode("utf-8")))
    if frame.payload_type:
        parts.append(_pb_encode_bytes(7, frame.payload_type.encode("utf-8")))
    if frame.payload:
        parts.append(_pb_encode_bytes(8, frame.payload))
    if frame.log_id_new:
        parts.append(_pb_encode_bytes(9, frame.log_id_new.encode("utf-8")))
    return b"".join(parts)


def build_feishu_ws_ack_frame(
    req_frame: Pbbp2Frame,
    *,
    status_code: int = 200,
    data_payload: dict[str, Any] | None = None,
    biz_rt_ms: int = 0,
) -> bytes:
    """Build official Feishu WS DATA ACK frame carrying JSON `Response` envelope."""
    resp_obj: dict[str, Any] = {"code": status_code}
    if data_payload is not None:
        raw_json = json.dumps(data_payload, ensure_ascii=False).encode("utf-8")
        resp_obj["data"] = base64.b64encode(raw_json).decode("ascii")
    headers = list(req_frame.headers)
    headers.append(("biz_rt", str(max(0, int(biz_rt_ms)))))
    ack = Pbbp2Frame(
        seq_id=req_frame.seq_id,
        log_id=req_frame.log_id,
        service=req_frame.service,
        method=req_frame.method,
        headers=headers,
        payload_encoding=req_frame.payload_encoding,
        payload_type=req_frame.payload_type,
        payload=json.dumps(resp_obj, ensure_ascii=False).encode("utf-8"),
        log_id_new=req_frame.log_id_new,
    )
    return encode_pbbp2_frame(ack)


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


def build_feishu_interactive_card(context: dict[str, Any], template_override: str = "") -> dict[str, Any]:
    inc = context.get("incident") or {}
    inc_id = inc.get("id", 0)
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

    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": body_md},
    ]
    if inc_id and status_val != "resolved":
        actions: list[dict[str, Any]] = []
        if status_val == "triggered":
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "✅ 认领故障"},
                    "type": "primary",
                    "value": {"action": "ack", "incident_id": inc_id},
                }
            )
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🎉 标记解决"},
                "type": "danger",
                "value": {"action": "resolve", "incident_id": inc_id},
            }
        )
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔍 查看详情"},
                "type": "default",
                "url": detail_url,
            }
        )
        elements.append({"tag": "action", "actions": actions})
    else:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🔍 查看详情 / 复盘"},
                        "type": "default",
                        "url": detail_url,
                    }
                ],
            }
        )

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"[{sev}] {title[:90]}"},
            "template": header_color,
        },
        "elements": elements,
    }


def send_feishu_card_via_api(
    config: dict[str, Any],
    *,
    receive_id: str,
    receive_id_type: str = "chat_id",
    card_dict: dict[str, Any],
) -> NotificationResult:
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        return NotificationResult(success=False, error="飞书长连接插件缺少 app_id 或 app_secret")
    if not receive_id:
        return NotificationResult(success=False, error="未配置飞书接收会话 chat_id / open_id")

    token, err = get_feishu_tenant_access_token(api_base, app_id, app_secret)
    if err:
        return NotificationResult(success=False, recipient=receive_id, error=err)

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
        disp = classify_http_delivery_exception(exc)
        if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            return NotificationResult(
                success=False,
                recipient=receive_id,
                payload=payload,
                error=str(exc),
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
            error=str(exc),
            delivery_status="failed",
            evidence={"source": "network_error"},
        )


class FeishuWsPlugin(BaseLongConnectionPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.FEISHU_WS,
        name="飞书长连接机器人（WebSocket 双向卡片）",
        description="基于飞书企业自建应用长连接（免公网回调域名），支持自动建群、群内双向交互卡片一键认领/解决与作战室 @机器人 指令。",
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
            "auto_discover_chat",
            "chat_discovery",
            "warroom",
            "warroom_create_group",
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
        api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
        app_id = str(config.get("app_id") or "").strip()
        app_secret = str(config.get("app_secret") or "").strip()
        extra_secrets = self.sensitive_values_from_config(config)

        member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
        all_open_ids = get_users_external_ids_ordered(member_uids, self.identity_provider() or "feishu")
        open_ids = all_open_ids[:30]
        trunc_hint = (
            f"（受平台单次建群上限限制，已拉入前 30/{len(all_open_ids)} 名成员）"
            if len(all_open_ids) > 30
            else ""
        )

        token, err = get_feishu_tenant_access_token(api_base, app_id, app_secret)
        if err or not token:
            safe_err = sanitize_secret_text(err or "缺少 app_id/app_secret", max_len=300, extra_secrets=extra_secrets)
            return WarRoomGroupResult(
                note=f"飞书获取 Token 失败（已降级为群绑定模式）：{safe_err}",
                remote_created=False,
            )

        try:
            resp = requests.post(
                f"{api_base}/open-apis/im/v1/chats",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"name": chat_name[:60], "user_id_list": open_ids, "chat_mode": "group"},
                timeout=(3.0, 8.0),
            )
            body = resp.json() if resp.content else {}
            cid = (body.get("data") or {}).get("chat_id")
            if resp.status_code == 200 and body.get("code") == 0 and cid:
                return WarRoomGroupResult(
                    chat_id=str(cid),
                    join_url="",
                    note=f"已通过飞书开放平台自动拉起专属作战群{trunc_hint}",
                    remote_created=True,
                )
            safe_msg = sanitize_secret_text(
                body if isinstance(body, dict) and body else resp.status_code,
                max_len=300,
                extra_secrets=[*extra_secrets, token],
            )
            return WarRoomGroupResult(
                note=f"飞书建群未成功（未外发至默认群，仅保留站内作战室）：{safe_msg}",
                remote_created=False,
            )
        except Exception as exc:
            safe_exc = sanitize_secret_text(exc, max_len=300, extra_secrets=[*extra_secrets, token])
            logger.info("Feishu WS warroom group creation failed: %s", safe_exc)
            return WarRoomGroupResult(
                note=f"远端建群超时或受限（未外发至默认群，仅保留站内作战室）：{safe_exc}",
                remote_created=False,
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

        card = build_feishu_interactive_card(context, template_override=template_override)
        return send_feishu_card_via_api(
            config,
            receive_id=receive_id,
            receive_id_type=receive_id_type,
            card_dict=card,
        )

    def handle_inbound_event(self, channel_id: int, event_payload: dict[str, Any]) -> dict[str, Any]:
        """Process Feishu card action or IM message event (used by both WS loop and unit tests)."""
        header = event_payload.get("header") or {}
        event_type = str(header.get("event_type") or event_payload.get("type") or "")
        ev = event_payload.get("event") or event_payload

        # 1. Interactive card button click -> unified inbound executor + Feishu sync card refresh payload
        action_obj = ev.get("action") or {}
        action_val = action_obj.get("value") if isinstance(action_obj, dict) else None
        if isinstance(action_val, dict) and action_val.get("action") and action_val.get("incident_id"):
            operator = ev.get("operator") or {}
            op_id = str(operator.get("open_id") or operator.get("user_id") or "")
            inc_id_int = int(action_val["incident_id"])
            outcome = execute_inbound_intent(
                channel_id,
                self,
                CallbackActionIntent(
                    kind="card_action",
                    action_key=f"{action_val['action']}:{inc_id_int}",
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
                    from apps.notifications.dispatcher import build_incident_notification_context

                    inc = Incident.objects.select_related("assignee", "team").filter(pk=inc_id_int).first()
                    if inc is not None:
                        ev_name = (
                            "incident.resolved"
                            if inc.status == "resolved"
                            else "incident.acknowledged"
                            if inc.status == "acknowledged"
                            else "incident.triggered"
                        )
                        ctx = build_incident_notification_context(
                            inc,
                            event_type=ev_name,
                            action_comment=status_text,
                        )
                        card_resp["card"] = {
                            "type": "raw",
                            "data": build_feishu_interactive_card(ctx),
                        }
                except Exception:
                    logger.exception("[FeishuWS ch=%s] Failed to build refreshed card for incident=%s", channel_id, inc_id_int)
            return {
                "handled": ok,
                "kind": "card_action",
                "message": status_text,
                "card_response": card_resp,
            }

        # 2. Inbound chat message (auto-discover chat_id + War Room @bot ChatOps command via unified executor)
        msg = ev.get("message") or {}
        chat_id = str(msg.get("chat_id") or "")
        if chat_id:
            sender = ev.get("sender") or {}
            sender_id = str((sender.get("sender_id") or {}).get("open_id") or "")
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
                chunk_cache: dict[str, dict[int, bytes]] = {}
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
                                        bucket = chunk_cache.setdefault(msg_id, {})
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
                logger.warning("Feishu WS gateway error (channel=%s): %s", channel_id, exc)
                await asyncio.to_thread(
                    update_gateway_state,
                    channel_id,
                    status=GatewayConnectionStatus.RECONNECTING,
                    last_error=str(exc)[:500],
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
