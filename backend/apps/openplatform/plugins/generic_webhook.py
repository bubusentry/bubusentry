"""Built-in Generic Outbound Event Webhook plugin (HMAC-SHA256 + custom headers + optional Jinja2 template)."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from jinja2.sandbox import SandboxedEnvironment

from .base import BaseOutboundPlugin, OutboundHttpRequest

_JINJA_ENV = SandboxedEnvironment(autoescape=False)


class GenericWebhookPlugin(BaseOutboundPlugin):
    plugin_type = "generic_webhook"
    display_name = "通用事件 Webhook"
    category = "webhook"
    icon_key = "webhook"
    accent_color = "#18181B"
    description = "向任意 HTTP/HTTPS 接口推送实时故障与告警事件，支持 HMAC-SHA256 防伪签名、自定义 Header 与 Jinja2 模板。"
    default_events = ["incident.created", "incident.acknowledged", "incident.resolved"]
    sensitive_keys = ["secret"]
    header_dict_keys = ["custom_headers"]
    config_schema = [
        {
            "key": "url",
            "label": "目标回调地址 (URL)",
            "type": "url",
            "required": True,
            "placeholder": "https://itsm.example.com/hooks/bubusentry",
        },
        {
            "key": "method",
            "label": "HTTP 方法",
            "type": "select",
            "default": "POST",
            "options": [
                {"label": "POST", "value": "POST"},
                {"label": "PUT", "value": "PUT"},
            ],
        },
        {
            "key": "secret",
            "label": "签名密钥 (HMAC-SHA256)",
            "type": "password",
            "required": False,
            "placeholder": "可选：配置后请求头自动附带 X-BubuSentry-Signature: sha256=...",
        },
        {
            "key": "custom_headers",
            "label": "自定义请求头 (Headers)",
            "type": "kv",
            "required": False,
            "placeholder": "例如 Authorization / X-Tenant-Id",
        },
        {
            "key": "payload_template",
            "label": "自定义 JSON 模板 (可选 Jinja2)",
            "type": "textarea",
            "required": False,
            "placeholder": '留空发送标准 JSON 信封；支持 {{ event_type }} / {{ incident.title }} / {{ alert.host }} 等变量',
        },
    ]

    def build_request(
        self,
        *,
        config: dict[str, Any],
        event_type: str,
        context: dict[str, Any],
        event_id: str,
        existing_external_ref: str = "",
    ) -> OutboundHttpRequest:
        url = str(config.get("url") or "").strip()
        method = str(config.get("method") or "POST").upper()
        if method not in ("POST", "PUT"):
            method = "POST"

        tpl_str = str(config.get("payload_template") or "").strip()
        if tpl_str:
            rendered = _JINJA_ENV.from_string(tpl_str).render(
                event_id=event_id,
                event_type=event_type,
                external_ref=existing_external_ref,
                **context,
            )
            body = rendered
        else:
            envelope = {
                "event_id": event_id,
                "event_type": event_type,
                "timestamp": context.get("timestamp", ""),
                "workspace": context.get("workspace") or {},
                "actor": context.get("actor") or {},
                "incident": context.get("incident"),
                "alert": context.get("alert"),
                "meta": context.get("meta") or {},
            }
            body = json.dumps(envelope, ensure_ascii=False, default=str)

        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "BubuSentry-Outbound/1.0",
            "X-BubuSentry-Event": event_type,
            "X-BubuSentry-Delivery": event_id,
        }
        custom_headers = config.get("custom_headers")
        if isinstance(custom_headers, dict):
            for k, v in custom_headers.items():
                if str(k).strip():
                    headers[str(k).strip()] = str(v)

        secret = str(config.get("secret") or "").strip()
        if secret:
            from apps.common.secrets import sign_hmac_sha256

            headers["X-BubuSentry-Signature"] = sign_hmac_sha256(body.encode("utf-8"), secret)

        return OutboundHttpRequest(method=method, url=url, headers=headers, body=body)
