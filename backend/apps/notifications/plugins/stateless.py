"""
Built-in Stateless Notification Channel Plugins (AGENTS.md Rule 11).

Each plugin owns its manifest metadata, capability declaration, connectivity-test default target rule,
and faithful target snapshotting / retry restoration — keeping dispatcher, views, and frontend completely
vendor-agnostic.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any
from urllib.parse import urlsplit

from apps.notifications.models import NotificationChannelType
from apps.notifications.notifiers.base import NotificationResult
from apps.notifications.notifiers.providers import (
    DingTalkNotifier,
    EmailNotifier,
    FeishuNotifier,
    OutboundWebhookNotifier,
    WeComBotNotifier,
)

from .base import (
    CallbackActionIntent,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
    StatelessNotifierPlugin,
)
from .sms_voice import (
    SmsNotifier,
    VoiceCallNotifier,
    _extract_recipient_mobiles,
    compute_sms_delivery_config_fingerprint,
    compute_voice_delivery_config_fingerprint,
    list_sms_provider_options,
    list_voice_provider_options,
    resolve_sms_actual_targets,
    resolve_voice_actual_targets,
)


def _mask_webhook_recipient(url: str) -> str:
    """Return a non-sensitive display target (`scheme://host/…`) for webhook logs without query/path secrets."""
    raw = str(url or "").strip()
    if not raw:
        return "webhook"
    try:
        parsed = urlsplit(raw)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}/..."
    except Exception:
        pass
    return "webhook"


def _endpoint_fingerprint(url: str, *, method: str = "POST") -> str:
    """One-way SHA-256 fingerprint of a webhook endpoint so retries verify target identity without storing secrets."""
    clean_url = str(url or "").strip()
    if not clean_url:
        return ""
    clean_method = str(method or "POST").strip().upper() or "POST"
    return hashlib.sha256(f"{clean_method}|{clean_url}".encode("utf-8")).hexdigest()


class _WebhookBotPlugin(StatelessNotifierPlugin):
    """Shared base for stateless IM group webhook bots (WeCom Bot, DingTalk Bot, Feishu Bot)."""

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
        raw_url = str(config.get("webhook_url") or config.get("url") or "").strip()
        snap: dict[str, Any] = {
            "delivery_mode": "webhook_bot",
            "endpoint_fingerprint": _endpoint_fingerprint(raw_url),
            "endpoint_hint": _mask_webhook_recipient(raw_url),
            "recipient_user_ids": [
                int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None
            ],
        }
        return snap, {}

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
        raw_url = str(config.get("webhook_url") or config.get("url") or "").strip()
        if not raw_url:
            raise ValueError(f"渠道「{channel.name}」缺少 webhook_url，无法执行重试。")
        expected_fp = str(snap.get("endpoint_fingerprint") or "").strip()
        if not expected_fp:
            raise ValueError(
                f"该通知日志缺少原始 Webhook 目标端点指纹，无法核验目标一致性，已拒绝重试。"
            )
        current_fp = _endpoint_fingerprint(raw_url)
        if not hmac.compare_digest(expected_fp, current_fp):
            raise ValueError(
                f"渠道「{channel.name}」的 Webhook 目标地址已变更，为避免将历史告警误发至新目标已拒绝重试。"
            )
        return None, eff_recipients, tpl_override, snap


class WeComBotPlugin(_WebhookBotPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.WECOM_BOT,
        name="企业微信群机器人（Webhook）",
        description="传统企业微信群自定义机器人 Webhook 推送（单向 Markdown）。",
        mode="stateless",
        platform="wecom",
        accent_color="#07C160",
        badge="群 Webhook",
        icon="chat",
        capabilities=["push_markdown", "warroom"],
        config_schema=[
            ConfigFieldSpec(
                key="webhook_url",
                label="企微群机器人 Webhook URL",
                field_type="text",
                required=True,
                sensitive=True,
                placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...",
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=WeComBotNotifier())


class DingTalkBotPlugin(_WebhookBotPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.DINGTALK,
        name="钉钉群机器人（Webhook）",
        description="钉钉群自定义机器人 Markdown 推送与加签校验。",
        mode="stateless",
        platform="dingtalk",
        accent_color="#007FFF",
        badge="群 Webhook",
        icon="chat",
        capabilities=["push_markdown", "warroom"],
        config_schema=[
            ConfigFieldSpec(key="webhook_url", label="机器人 Webhook URL", required=True, sensitive=True),
            ConfigFieldSpec(
                key="secret",
                label="加签密钥 Secret（可选，推荐配置）",
                field_type="password",
                sensitive=True,
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=DingTalkNotifier())


class FeishuBotPlugin(_WebhookBotPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.FEISHU,
        name="飞书群机器人（Webhook）",
        description="飞书群自定义机器人交互卡片推送与加签校验。",
        mode="stateless",
        platform="feishu",
        accent_color="#3370FF",
        badge="群 Webhook",
        icon="chat",
        capabilities=["push_card", "warroom"],
        config_schema=[
            ConfigFieldSpec(key="webhook_url", label="机器人 Webhook URL", required=True, sensitive=True),
            ConfigFieldSpec(
                key="secret",
                label="加签密钥 Secret（可选，推荐配置）",
                field_type="password",
                sensitive=True,
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=FeishuNotifier())


class EmailPlugin(StatelessNotifierPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.EMAIL,
        name="SMTP 邮件通知",
        description="标准 SMTP/SSL/TLS 邮件发送，支持个人邮箱与默认收件人列表。",
        mode="stateless",
        platform="email",
        accent_color="#7C3AED",
        badge="SMTP 邮件",
        icon="mail",
        capabilities=["push_email"],
        config_schema=[
            ConfigFieldSpec(
                key="smtp_host",
                label="SMTP Host",
                required=True,
                placeholder="smtp.exmail.qq.com",
                col_span=16,
            ),
            ConfigFieldSpec(
                key="smtp_port",
                label="SMTP 端口",
                field_type="number",
                default=465,
                col_span=8,
            ),
            ConfigFieldSpec(key="smtp_user", label="SMTP 账号", col_span=12),
            ConfigFieldSpec(
                key="smtp_password",
                label="SMTP 密码 / 授权码",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="default_recipients",
                label="默认收件人（逗号分隔）",
                placeholder="sre@company.com,oncall@company.com",
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=EmailNotifier())

    def send_direct_email(
        self,
        config: dict[str, Any],
        *,
        to_emails: list[str],
        subject: str,
        body_text: str,
        timeout: int = 6,
    ) -> dict[str, Any]:
        from apps.notifications.notifiers import providers as _providers

        return _providers.send_smtp_message(
            config,
            to_emails,
            subject=subject,
            body_text=body_text,
            timeout=timeout,
        )

    def uses_channel_default_target_for_test(self, config: dict[str, Any]) -> bool:
        raw = config.get("default_recipients")
        if isinstance(raw, list):
            return any(str(x).strip() for x in raw)
        return bool(str(raw or "").strip())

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
        to_emails: list[str] = []
        contributing_uids: list[int] = []
        seen_emails: set[str] = set()
        for u in recipients or []:
            em = str(getattr(u, "email", "") or "").strip()
            if em and em not in seen_emails:
                seen_emails.add(em)
                to_emails.append(em)
                uid = getattr(u, "id", None)
                if uid is not None:
                    contributing_uids.append(int(uid))
        if to_emails:
            addressing_mode = "user"
        else:
            raw_default = override.get("default_recipients", config.get("default_recipients")) or []
            if isinstance(raw_default, str):
                to_emails = [e.strip() for e in raw_default.split(",") if e.strip()]
            elif isinstance(raw_default, list):
                to_emails = [str(e).strip() for e in raw_default if str(e).strip()]
            addressing_mode = "channel_default"
        snap = {
            "delivery_mode": "email",
            "addressing_mode": addressing_mode,
            "to_emails": to_emails,
            "recipient_user_ids": contributing_uids,
        }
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
        _, eff_recipients, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        pinned_emails = [str(e).strip() for e in (snap.get("to_emails") or []) if str(e).strip()]
        if pinned_emails:
            addr_mode = str(snap.get("addressing_mode") or "").strip()
            if not addr_mode:
                addr_mode = "user" if snap.get("recipient_user_ids") else "channel_default"
            preserved_snap = {
                "delivery_mode": "email",
                "addressing_mode": addr_mode,
                "to_emails": pinned_emails,
                "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
            }
            return {"default_recipients": pinned_emails}, [], tpl_override, preserved_snap
        raise ValueError("该邮件通知缺少原始收件邮箱快照（或首发时无有效收件人），为避免误发至新增默认收件人已拒绝重试。")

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
        if snap.get("delivery_mode") == "email":
            to_emails = [str(e).strip() for e in (snap.get("to_emails") or []) if str(e).strip()]
            if not to_emails:
                return NotificationResult(
                    success=False,
                    error="未解析到有效收件人邮箱且渠道未配置默认收件人，已拒绝发送。",
                )
            return super().send(
                channel=channel,
                config={**config, "default_recipients": to_emails},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return super().send(
            channel=channel,
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )


class OutboundWebhookPlugin(StatelessNotifierPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.WEBHOOK,
        name="自定义 Outbound Webhook",
        description="通用 HTTP Webhook 回调，支持自定义请求方法、Authorization Header 与 Jinja2 模板。",
        mode="stateless",
        platform="webhook",
        accent_color="#18181B",
        badge="通用协议",
        icon="webhook",
        capabilities=["push_webhook"],
        config_schema=[
            ConfigFieldSpec(key="webhook_url", label="Webhook 目标 URL", required=True, sensitive=True),
            ConfigFieldSpec(
                key="authorization",
                label="Authorization Header（可选）",
                field_type="password",
                sensitive=True,
                placeholder="Bearer ...",
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=OutboundWebhookNotifier())

    def send(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        res = super().send(
            channel=channel,
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )
        # Never expose raw webhook_url (which may contain query/path secrets) in recipient column (WR-05)
        res.recipient = _mask_webhook_recipient(config.get("webhook_url", "") or config.get("url", ""))
        return res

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
        raw_url = str(config.get("webhook_url") or config.get("url") or "").strip()
        method = str(config.get("method") or "POST").strip().upper() or "POST"
        return {
            "delivery_mode": "outbound_webhook",
            "method": method,
            "endpoint_fingerprint": _endpoint_fingerprint(raw_url, method=method),
            "endpoint_hint": _mask_webhook_recipient(raw_url),
        }, {}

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
        raw_url = str(config.get("webhook_url") or config.get("url") or "").strip()
        if not raw_url:
            raise ValueError(f"渠道「{channel.name}」缺少 webhook_url，无法执行重试。")
        method = str(config.get("method") or "POST").strip().upper() or "POST"
        expected_fp = str(snap.get("endpoint_fingerprint") or "").strip()
        if not expected_fp:
            raise ValueError(
                f"该通知日志缺少原始 Webhook 目标端点指纹，无法核验目标一致性，已拒绝重试。"
            )
        current_fp = _endpoint_fingerprint(raw_url, method=method)
        if not hmac.compare_digest(expected_fp, current_fp):
            raise ValueError(
                f"渠道「{channel.name}」的 Webhook 目标地址或请求方法已变更，为避免误发至新端点已拒绝重试。"
            )
        return None, eff_recipients, tpl_override, snap


class _PhoneStrongAlertPlugin(StatelessNotifierPlugin):
    """Shared actual-target resolution, provider validation & faithful retry for SMS and Voice Call plugins."""

    def _resolve_provider_targets(self, provider: str, candidates: list[str]) -> list[str]:
        raise NotImplementedError

    def _provider_options(self) -> list[dict[str, str]]:
        raise NotImplementedError

    def _delivery_config_fingerprint(self, provider: str, config: dict[str, Any]) -> str:
        raise NotImplementedError

    def describe_manifest(self) -> dict[str, Any]:
        data = super().describe_manifest()
        opts = self._provider_options()
        schema = [dict(f) for f in (data.get("config_schema") or [])]
        for field in schema:
            if field.get("key") == "provider":
                field["options"] = opts
        data["config_schema"] = schema
        return data

    def validate_config(self, config: dict[str, Any]) -> None:
        provider = str((config or {}).get("provider") or "generic_http").strip().lower()
        self._resolve_provider_targets(provider, [])

    def uses_channel_default_target_for_test(self, config: dict[str, Any]) -> bool:
        return bool(str(config.get("fallback_mobiles") or "").strip())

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
        eff_cfg = dict(config)
        eff_cfg.update(override)
        provider = str(eff_cfg.get("provider") or "generic_http").strip().lower()

        user_mobile_pairs: list[tuple[int, str]] = []
        seen_m: set[str] = set()
        for u in recipients or []:
            m = str(getattr(u, "mobile", "") or "").strip()
            if m and m not in seen_m:
                seen_m.add(m)
                uid = getattr(u, "id", None)
                if uid is not None:
                    user_mobile_pairs.append((int(uid), m))

        if user_mobile_pairs:
            candidates = [m for _, m in user_mobile_pairs]
            addressing_mode = "user"
        else:
            candidates = _extract_recipient_mobiles(eff_cfg, None)
            addressing_mode = "channel_default"

        try:
            actual_mobiles = self._resolve_provider_targets(provider, candidates)
            delivery_fp = self._delivery_config_fingerprint(provider, eff_cfg)
        except ValueError:
            actual_mobiles = []
            delivery_fp = ""

        contributing_uids: list[int] = []
        if addressing_mode == "user" and actual_mobiles:
            actual_set = set(actual_mobiles)
            exact_uids = [uid for uid, m in user_mobile_pairs if m in actual_set]
            if len(exact_uids) == len(actual_mobiles):
                contributing_uids = exact_uids
            else:
                # Support custom `resolve_targets` adapters that normalize/prefix numbers (e.g. `+86`)
                matched: list[int] = []
                used_idx: set[int] = set()
                for am in actual_mobiles:
                    found_uid = None
                    for idx, (uid, m) in enumerate(user_mobile_pairs):
                        if idx not in used_idx and (am == m or am.endswith(m) or m.endswith(am)):
                            used_idx.add(idx)
                            found_uid = uid
                            break
                    if found_uid is not None:
                        matched.append(found_uid)
                if len(matched) == len(actual_mobiles):
                    contributing_uids = matched
                else:
                    contributing_uids = [uid for uid, _ in user_mobile_pairs[: len(actual_mobiles)]]

        snap = {
            "delivery_mode": self.manifest.channel_type,
            "addressing_mode": addressing_mode,
            "provider": provider,
            "delivery_config_fingerprint": delivery_fp,
            "actual_mobiles": actual_mobiles,
            "candidate_mobiles": candidates,
            "recipient_user_ids": contributing_uids,
        }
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
        _, eff_recipients, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        expected_provider = str(snap.get("provider") or "").strip().lower()
        current_provider = str(config.get("provider") or "generic_http").strip().lower()
        if not expected_provider or expected_provider != current_provider:
            raise ValueError(
                f"渠道「{channel.name}」的供应商已从 `{expected_provider or '未知'}` 变更为 `{current_provider}`，"
                "为避免扩大或改变外呼/发送目标范围已拒绝重试。"
            )
        # Validate current provider is still registered (empty list does NOT invoke custom resolver!)
        self._resolve_provider_targets(current_provider, [])

        expected_fp = str(snap.get("delivery_config_fingerprint") or "").strip()
        if not expected_fp:
            raise ValueError(
                "该短信/语音通知缺少原始网关与模板配置指纹，为避免改投至新网关或变更模板已拒绝重试。"
            )
        current_fp = self._delivery_config_fingerprint(current_provider, config)
        if not hmac.compare_digest(expected_fp, current_fp):
            raise ValueError(
                f"渠道「{channel.name}」的网关地址、模板标识或投递参数已变更，为避免改投至新网关或变更内容已拒绝重试。"
            )

        actual_mobiles = [str(m).strip() for m in (snap.get("actual_mobiles") or []) if str(m).strip()]
        if not actual_mobiles:
            raise ValueError(
                "该短信/语音通知缺少实际外呼/发送号码快照（或首发时无有效目标），为避免误发至新增或候选号码已拒绝重试。"
            )
        addr_mode = str(snap.get("addressing_mode") or "").strip()
        if not addr_mode:
            addr_mode = "user" if snap.get("recipient_user_ids") else "channel_default"
        preserved_snap = {
            "delivery_mode": self.manifest.channel_type,
            "addressing_mode": addr_mode,
            "provider": expected_provider,
            "delivery_config_fingerprint": expected_fp,
            "actual_mobiles": actual_mobiles,
            "candidate_mobiles": list(snap.get("candidate_mobiles") or []),
            "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
        }
        return {"_pinned_actual_mobiles": actual_mobiles}, [], tpl_override, preserved_snap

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
        if snap.get("delivery_mode") == self.manifest.channel_type:
            provider = str(snap.get("provider") or config.get("provider") or "generic_http").strip().lower()
            try:
                self._resolve_provider_targets(provider, [])
            except ValueError as exc:
                return NotificationResult(success=False, error=str(exc))
            actual_mobiles = [str(m).strip() for m in (snap.get("actual_mobiles") or []) if str(m).strip()]
            if not actual_mobiles:
                return NotificationResult(
                    success=False,
                    error="未找到有效的接收手机号（请检查值班人手机号或配置兜底手机号）",
                )
            return super().send(
                channel=channel,
                config={**config, "_pinned_actual_mobiles": actual_mobiles},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return super().send(
            channel=channel,
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )


class SmsPlugin(_PhoneStrongAlertPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.SMS,
        name="短信强叫醒（阿里云/腾讯云/HTTP）",
        description="支持阿里云 SMS、腾讯云 SMS 及企业自建 HTTP 短信网关，同时支持作为手机号验证码登录通道复用。",
        mode="stateless",
        platform="sms",
        accent_color="#D97706",
        badge="短信强叫醒",
        icon="sms",
        capabilities=["push_sms", "strong_alert", "otp_reuse"],
        config_schema=[
            ConfigFieldSpec(
                key="provider",
                label="短信服务商",
                field_type="select",
                default="generic_http",
                required=True,
                col_span=12,
                options=[
                    {"label": "通用企业 HTTP 短信网关", "value": "generic_http"},
                    {"label": "阿里云短信 (Dysmsapi)", "value": "aliyun"},
                    {"label": "腾讯云短信 (SMS)", "value": "tencent"},
                ],
            ),
            ConfigFieldSpec(key="endpoint", label="网关 URL / Endpoint", placeholder="留空使用云厂商默认地址", col_span=12),
            ConfigFieldSpec(key="access_key_id", label="AccessKeyId / SecretId", col_span=12),
            ConfigFieldSpec(
                key="access_key_secret",
                label="AccessKeySecret / Token",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(key="sign_name", label="短信签名 (SignName)", col_span=8),
            ConfigFieldSpec(key="template_code", label="模板编码 / ID", col_span=8),
            ConfigFieldSpec(key="sdk_app_id", label="腾讯云 SdkAppId（可选）", col_span=8),
            ConfigFieldSpec(
                key="fallback_mobiles",
                label="兜底手机号（逗号分隔，无值班人手机号时使用）",
                placeholder="13800138000,13900139000",
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=SmsNotifier())

    def _resolve_provider_targets(self, provider: str, candidates: list[str]) -> list[str]:
        return resolve_sms_actual_targets(provider, candidates)

    def _provider_options(self) -> list[dict[str, str]]:
        return list_sms_provider_options()

    def _delivery_config_fingerprint(self, provider: str, config: dict[str, Any]) -> str:
        return compute_sms_delivery_config_fingerprint(provider, config)


class VoiceCallPlugin(_PhoneStrongAlertPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.VOICE_CALL,
        name="语音电话外呼（阿里云/腾讯云/HTTP）",
        description="P0/P1 凌晨强叫醒 TTS 语音外呼，支持按键 1 认领故障、按键 2 标记解决（DTMF 回调闭环）。",
        mode="stateless",
        platform="voice_call",
        accent_color="#DC2626",
        badge="语音电话强叫醒",
        icon="voice",
        callback_slug="voice-dtmf",
        callback_url_template="/api/v1/callbacks/voice-dtmf/{channel_id}/",
        callback_label="DTMF 回调 URL",
        capabilities=["push_voice", "strong_alert", "dtmf_ack", "http_callback"],
        config_schema=[
            ConfigFieldSpec(
                key="provider",
                label="语音外呼服务商",
                field_type="select",
                default="generic_http",
                required=True,
                col_span=12,
                options=[
                    {"label": "通用企业 HTTP 语音网关", "value": "generic_http"},
                    {"label": "阿里云语音服务 (Dyvmsapi)", "value": "aliyun"},
                    {"label": "腾讯云语音消息 (VMS)", "value": "tencent"},
                ],
            ),
            ConfigFieldSpec(key="endpoint", label="网关 URL / Endpoint", placeholder="留空使用云厂商默认地址", col_span=12),
            ConfigFieldSpec(key="access_key_id", label="AccessKeyId / SecretId", col_span=12),
            ConfigFieldSpec(
                key="access_key_secret",
                label="AccessKeySecret / Token",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(key="tts_code", label="TTS 语音模板 ID", col_span=8),
            ConfigFieldSpec(key="called_show_number", label="主叫显号（可选）", col_span=8),
            ConfigFieldSpec(key="sdk_app_id", label="腾讯云 VoiceSdkAppid（可选）", col_span=8),
            ConfigFieldSpec(
                key="callback_token",
                label="DTMF 回调鉴权 Token（可选）",
                field_type="password",
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(
                key="fallback_mobiles",
                label="兜底外呼手机号（逗号分隔）",
                col_span=12,
            ),
        ],
    )

    def __init__(self) -> None:
        super().__init__(manifest=self.manifest, notifier=VoiceCallNotifier())

    def _resolve_provider_targets(self, provider: str, candidates: list[str]) -> list[str]:
        return resolve_voice_actual_targets(provider, candidates)

    def _provider_options(self) -> list[dict[str, str]]:
        return list_voice_provider_options()

    def _delivery_config_fingerprint(self, provider: str, config: dict[str, Any]) -> str:
        return compute_voice_delivery_config_fingerprint(provider, config)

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
        from apps.integrations.crypto import verify_token_constant_time

        if method.upper() != "POST":
            return CallbackActionIntent(
                kind="noop",
                response_status=405,
                response_body={"ok": False, "detail": "仅支持 POST 请求。"},
                response_content_type="application/json",
            )

        expected_tok = str(config.get("callback_token") or "").strip()
        if not expected_tok:
            return CallbackActionIntent(
                kind="noop",
                response_status=403,
                response_body={"ok": False, "detail": "语音渠道未配置回调鉴权 Token，已禁用 DTMF 回调写操作。"},
                response_content_type="application/json",
            )
        provided = (
            str(headers.get("X-BubuSentry-Token") or headers.get("x-bubusentry-token") or "").strip()
            or str(query_params.get("token") or "").strip()
        )
        if not verify_token_constant_time(provided, expected_tok):
            return CallbackActionIntent(
                kind="noop",
                response_status=403,
                response_body={"ok": False, "detail": "回调 Token 校验失败。"},
                response_content_type="application/json",
            )

        body = data if isinstance(data, dict) else {}
        dtmf = str(body.get("dtmf") or body.get("digit") or "").strip()
        caller_mobile = str(body.get("called_number") or body.get("mobile") or "").strip()
        raw_inc = body.get("incident_id")
        if not raw_inc:
            out_id = str(body.get("out_id") or body.get("session_context") or "")
            if out_id.startswith("incident:") and out_id.split(":", 1)[1].isdigit():
                raw_inc = int(out_id.split(":", 1)[1])

        if not raw_inc or not str(raw_inc).isdigit():
            return CallbackActionIntent(
                kind="noop",
                response_status=400,
                response_body={"ok": False, "detail": "缺少有效的 incident_id 或 out_id。"},
                response_content_type="application/json",
            )

        return CallbackActionIntent(
            kind="voice_dtmf",
            incident_id=int(raw_inc),
            dtmf_digit=dtmf,
            caller_mobile=caller_mobile,
            source_label="语音电话按键",
        )

    def format_http_callback_response(
        self,
        channel,
        config: dict[str, Any],
        *,
        intent: CallbackActionIntent,
        outcome: dict[str, Any],
    ) -> tuple[int, Any, str]:
        status_code = int(outcome.get("http_status") or (200 if outcome.get("ok") else 400))
        payload = {k: v for k, v in outcome.items() if k != "http_status"}
        return status_code, payload, "application/json"
