"""
BubuSentry Channel Plugin Architecture (AGENTS.md Rule 11).

Provides a unified, vendor-agnostic contract for:
  1. Stateless outbound channels (Webhook, SMTP, SMS, Voice, App APIs) executed directly by Celery/API.
  2. Stateful long-connection IM bot plugins (WeCom AI Bot, Feishu WS, DingTalk Stream, Telegram, Slack,
     or third-party/commercial plugins) hosted inside the unified `run_im_gateway` daemon.

Business modules (War Room, ChatOps, On-Call, Workflows, Dispatcher, Frontend) depend ONLY on the
declared plugin capabilities, manifest metadata, and contract methods here — never on vendor names or
channel_type if/else chains.

Third-party / customer plugins can register via Python entry points without touching BubuSentry core:
    [project.entry-points."bubusentry.channel_plugins"]
    my_custom_im = "my_pkg.plugin:MyCustomIMPlugin"
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
import hashlib
import hmac
import json
import re
from typing import Any, Literal

from apps.common.secrets import extract_secret_tokens_from_config
from apps.notifications.notifiers.base import BaseNotifier, NotificationResult

def compute_channel_config_fingerprint(config: dict[str, Any] | None) -> str:
    """
    Compute a deterministic, non-reversible SHA-256 fingerprint of a decrypted channel config.
    Used by the public notification engine as a default fail-closed safety net so minimal plugins
    that do not implement custom target snapshotting cannot accidentally replay to mutated targets.
    """
    try:
        canonical = json.dumps(config or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        canonical = repr(config or {})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
PluginMode = Literal["stateless", "long_connection"]
PluginIcon = Literal["chat", "robot", "mail", "webhook", "sms", "voice"]


@dataclass
class ConfigFieldSpec:
    """Declarative config field definition used for both UI rendering and automatic encryption."""

    key: str
    label: str
    field_type: Literal["text", "password", "select", "number", "textarea", "switch", "session_picker"] = "text"
    required: bool = False
    placeholder: str = ""
    default: Any = ""
    options: list[dict[str, Any]] = field(default_factory=list)
    help_text: str = ""
    sensitive: bool = False
    col_span: int = 24

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeliveryTarget:
    """Platform-agnostic delivery intent passed from business modules to dispatcher & plugins."""

    kind: Literal["default", "chat", "users"] = "default"
    chat_id: str = ""
    chat_type: str = ""
    recipients: list[Any] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class WarRoomGroupResult:
    """Structured result returned by `plugin.create_warroom_group(...)` (S19 / QA19-02)."""

    chat_id: str = ""
    join_url: str = ""
    note: str = ""
    remote_created: bool = False
    confirmed_member_user_ids: list[int] | None = None
    skipped_member_user_ids: list[int] = field(default_factory=list)


@dataclass
class CardUpdateResult:
    """Structured result returned by `plugin.update_incident_card(...)` (S19-01)."""

    ok: bool = False
    status: Literal["synced", "skipped", "failed", "expired"] = "skipped"
    external_message_id: str = ""
    reason: str = ""
    raw_response: str = ""
    meta_updates: dict[str, Any] = field(default_factory=dict)


@dataclass
class WarRoomMemberSyncResult:
    """Structured result returned by `plugin.sync_warroom_members(...)` (S19-01 / QA19-02)."""

    ok: bool = False
    status: Literal["synced", "skipped", "failed"] = "skipped"
    added_count: int = 0
    skipped_count: int = 0
    confirmed_user_ids: list[int] = field(default_factory=list)
    skipped_user_ids: list[int] = field(default_factory=list)
    reason: str = ""


@dataclass
class WarRoomLifecycleResult:
    """Structured result returned by `rename_warroom_group` / `archive_warroom_group` (S19-01)."""

    ok: bool = False
    status: Literal["applied", "skipped", "failed"] = "skipped"
    reason: str = ""


@dataclass
class CallbackActionIntent:
    """
    Platform-agnostic inbound HTTP callback intent returned by `plugin.parse_http_callback(...)`
    AFTER the plugin has verified vendor signatures/tokens and decrypted/parsed the payload (AGENTS.md Rule 11).
    The platform domain layer enforces tenant isolation, identity binding, and RBAC before executing mutations.
    """

    kind: Literal["noop", "challenge", "card_action", "chatops_command", "voice_dtmf", "evidence_capture"] = "noop"
    response_status: int = 200
    response_body: Any = "ok"
    response_content_type: str = "text/plain"
    action_key: str = ""
    external_user_id: str = ""
    chat_id: str = ""
    text: str = ""
    source_label: str = ""
    incident_id: int | None = None
    dtmf_digit: str = ""
    caller_mobile: str = ""
    source_message_id: str = ""
    capture_target: str = "timeline"
    post_action_meta: dict[str, Any] = field(default_factory=dict)


_CALLBACK_SLUG_RE = re.compile(r"/callbacks/([a-z0-9_-]+)/\{channel_id\}/?$")


@dataclass
class ChannelPluginManifest:
    """Self-describing metadata & capability declaration for a notification / IM bot plugin."""

    channel_type: str
    name: str
    description: str = ""
    mode: PluginMode = "stateless"
    capabilities: list[str] = field(default_factory=list)
    config_schema: list[ConfigFieldSpec] = field(default_factory=list)
    builtin: bool = True
    version: str = "1.0.0"
    platform: str = ""
    identity_provider: str = ""
    identity_provider_label: str = ""
    identity_provider_placeholder: str = ""
    accent_color: str = "#6366F1"
    badge: str = ""
    icon: PluginIcon = "chat"
    callback_slug: str = ""
    callback_url_template: str = ""
    callback_label: str = ""

    def sensitive_keys(self) -> set[str]:
        return {f.key for f in self.config_schema if f.sensitive}

    def effective_platform(self) -> str:
        return (self.platform or self.channel_type or "internal").strip()

    def effective_badge(self) -> str:
        if self.badge:
            return self.badge
        return "长连接插件" if self.mode == "long_connection" else "推送插件"

    def effective_callback_slug(self) -> str:
        if (self.callback_slug or "").strip():
            return self.callback_slug.strip().lower()
        tpl = (self.callback_url_template or "").strip()
        if tpl:
            m = _CALLBACK_SLUG_RE.search(tpl)
            if m:
                return m.group(1).lower()
        return ""

    def effective_identity_label(self) -> str:
        if (self.identity_provider_label or "").strip():
            return self.identity_provider_label.strip()
        ident = (self.identity_provider or "").strip()
        if ident:
            return f"{self.name} UserID ({ident})"
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_type": self.channel_type,
            "name": self.name,
            "description": self.description,
            "mode": self.mode,
            "capabilities": list(self.capabilities),
            "config_schema": [f.to_dict() for f in self.config_schema],
            "builtin": self.builtin,
            "version": self.version,
            "platform": self.effective_platform(),
            "identity_provider": self.identity_provider,
            "identity_provider_label": self.effective_identity_label(),
            "identity_provider_placeholder": self.identity_provider_placeholder,
            "accent_color": self.accent_color,
            "badge": self.effective_badge(),
            "icon": self.icon,
            "callback_slug": self.effective_callback_slug(),
            "callback_url_template": self.callback_url_template,
            "callback_label": self.callback_label,
        }


class BaseChannelPlugin(ABC):
    """Unified contract for all BubuSentry notification channel plugins."""

    manifest: ChannelPluginManifest

    def has_capability(self, capability: str) -> bool:
        return capability in (self.manifest.capabilities or ())

    def platform_key(self) -> str:
        return self.manifest.effective_platform()

    def identity_provider(self) -> str:
        return (self.manifest.identity_provider or "").strip()

    def expects_gateway_connection(self, config: dict[str, Any] | None) -> bool:
        """Whether a channel instance with this config requires an active long-connection gateway."""
        return self.manifest.mode == "long_connection"

    def sensitive_values_from_config(self, config: dict[str, Any] | None) -> list[str]:
        return extract_secret_tokens_from_config(config, self.manifest.sensitive_keys())

    def describe_manifest(self) -> dict[str, Any]:
        """Return manifest dict (subclasses may dynamically enrich schema options from sub-registries)."""
        return self.manifest.to_dict()

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate plugin-specific config values (e.g. sub-provider registration) on channel save."""
        return None

    def uses_channel_default_target_for_test(self, config: dict[str, Any]) -> bool:
        """Whether connectivity test should honor channel-level default target instead of request.user."""
        return False

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        """Return a configured static/bound group chat ID if this plugin supports bound group chats."""
        return ""

    def create_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_name: str,
        members: list[Any],
    ) -> WarRoomGroupResult:
        """
        Resolve or create a War Room chat session for this channel.
        - Plugins without `warroom` capability MUST reject explicitly.
        - Plugins with `warroom` (but without `warroom_create_group`) reuse a bound chat if configured.
        - Plugins with `warroom_create_group` override this method to create a remote group via vendor API.
        """
        if not self.has_capability("warroom"):
            raise ValueError(
                f"通知渠道类型「{self.manifest.name}」未声明作战室能力 (warroom)，无法用于拉起故障作战室。"
            )
        bound_chat = self.resolve_bound_chat_id(config)
        if bound_chat:
            return WarRoomGroupResult(
                chat_id=bound_chat,
                join_url="",
                note=f"已复用「{self.manifest.name}」已绑定群聊作为作战室（该插件未声明自动建群能力）",
                remote_created=False,
            )
        return WarRoomGroupResult(
            chat_id="",
            join_url="",
            note=f"「{self.manifest.name}」未声明自动建群能力且未配置绑定群聊，已创建站内作战室并推送至渠道默认目标",
            remote_created=False,
        )

    def extract_receipt_meta(
        self,
        result,
        target_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Extract optional non-sensitive plugin receipt metadata for `IncidentMessageReceipt.meta`."""
        raw = getattr(result, "receipt_meta", None)
        return dict(raw) if isinstance(raw, dict) else {}

    def update_incident_card(
        self,
        channel,
        config: dict[str, Any],
        *,
        receipt,
        card_spec,
    ) -> CardUpdateResult:
        """Update a previously delivered interactive card in-place (requires `card_update` capability)."""
        if not self.has_capability("card_update"):
            return CardUpdateResult(
                ok=False,
                status="skipped",
                external_message_id=str(getattr(receipt, "external_message_id", "") or ""),
                reason=f"通知渠道「{self.manifest.name}」未声明卡片原地刷新能力 (card_update)。",
            )
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=str(getattr(receipt, "external_message_id", "") or ""),
            reason=f"通知渠道「{self.manifest.name}」尚未实现 update_incident_card。",
        )

    def sync_warroom_members(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        members: list[Any],
    ) -> WarRoomMemberSyncResult:
        """Add escalated/reassigned responders into an active War Room (requires `warroom_sync_members`)."""
        if not self.has_capability("warroom_sync_members"):
            return WarRoomMemberSyncResult(
                ok=False,
                status="skipped",
                skipped_count=len(members or []),
                reason=f"通知渠道「{self.manifest.name}」未声明作战室动态补拉成员能力 (warroom_sync_members)。",
            )
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(members or []),
            reason=f"通知渠道「{self.manifest.name}」尚未实现 sync_warroom_members。",
        )

    def rename_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
        new_name: str,
    ) -> WarRoomLifecycleResult:
        """Rename an active/resolved War Room group (requires `warroom_rename_group`)."""
        if not self.has_capability("warroom_rename_group"):
            return WarRoomLifecycleResult(
                ok=False,
                status="skipped",
                reason=f"通知渠道「{self.manifest.name}」未声明作战室自动改名能力 (warroom_rename_group)。",
            )
        return WarRoomLifecycleResult(
            ok=False,
            status="skipped",
            reason=f"通知渠道「{self.manifest.name}」尚未实现 rename_warroom_group。",
        )

    def archive_warroom_group(
        self,
        channel,
        config: dict[str, Any],
        *,
        chat_id: str,
    ) -> WarRoomLifecycleResult:
        """Archive/close a War Room group after configured cool-down (requires `warroom_archive_group`)."""
        if not self.has_capability("warroom_archive_group"):
            return WarRoomLifecycleResult(
                ok=False,
                status="skipped",
                reason=f"通知渠道「{self.manifest.name}」未声明作战室自动归档能力 (warroom_archive_group)。",
            )
        return WarRoomLifecycleResult(
            ok=False,
            status="skipped",
            reason=f"通知渠道「{self.manifest.name}」尚未实现 archive_warroom_group。",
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
        """
        Resolve the concrete delivery target and return `(target_snapshot, runtime_config_override)`.
        - `target_snapshot` MUST contain ONLY non-sensitive metadata sufficient to replay the exact
          endpoint, target group/recipients, and mode across retries even if channel config changes.
        - `runtime_config_override` is merged into decrypted `config` for this single delivery attempt.
        """
        recipient_uids = [
            int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None
        ]
        snap: dict[str, Any] = {
            "delivery_mode": "default",
            "addressing_mode": "user" if recipient_uids else "channel_default",
            "recipient_user_ids": recipient_uids,
        }
        override = dict(config_override or {})
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            snap["delivery_mode"] = "chat"
            snap["addressing_mode"] = "fixed_chat"
            snap["chat_id"] = target.chat_id
        return snap, override

    @staticmethod
    def _extract_retry_template(retry_meta: dict[str, Any]) -> str | None:
        if retry_meta.get("has_template_override"):
            val = retry_meta.get("template_override")
            return "" if val is None else str(val)
        if retry_meta.get("has_effective_template"):
            val = retry_meta.get("effective_template")
            return "" if val is None else str(val)
        return None

    def _verify_recipient_external_identities(
        self,
        retry_meta: dict[str, Any],
        snap: dict[str, Any],
        *,
        require_snapshot: bool = False,
    ) -> None:
        """
        Verify in a single batch query that user-addressed deliveries still resolve to the exact same
        active accounts & authoritative external identities captured BEFORE initial I/O.
        Fails closed when `require_snapshot=True` and provenance is missing/incomplete, or whenever any
        recipient is deactivated, unbound/revoked, or rebound to a different external ID (WR-07 / S17.1-01).
        """
        ident_prov = str(retry_meta.get("identity_provider") or self.identity_provider() or "").strip()
        if not ident_prov:
            return
        raw_uids = snap.get("recipient_user_ids") or retry_meta.get("recipient_user_ids") or []
        uid_list: list[int] = []
        for item in raw_uids:
            try:
                uid_list.append(int(item))
            except (TypeError, ValueError):
                continue
        if not uid_list:
            if require_snapshot:
                raise ValueError(
                    "该用户寻址通知缺少原始收件人账号快照，为避免沿用已撤销身份已拒绝重试。"
                )
            return

        saved_map = retry_meta.get("resolved_external_identities")
        if not isinstance(saved_map, dict) or not saved_map:
            if require_snapshot:
                raise ValueError(
                    "该通知日志缺少原始收件人外部身份快照，为避免沿用失效身份或误发至新身份已拒绝重试。"
                )
            return

        from django.contrib.auth import get_user_model
        from apps.notifications.models import get_users_external_id_map

        User = get_user_model()
        users_by_id = {u.id: u for u in User.objects.filter(id__in=uid_list).only("id", "is_active")}
        curr_ext_map = get_users_external_id_map(uid_list, ident_prov)
        for uid in uid_list:
            if str(uid) not in saved_map:
                if require_snapshot:
                    raise ValueError(
                        "该通知日志缺少部分收件人的原始外部身份快照，为避免误发已拒绝重试。"
                    )
                continue
            orig_ext = str(saved_map.get(str(uid)) or "").strip()
            user_obj = users_by_id.get(uid)
            if user_obj is None or not getattr(user_obj, "is_active", False):
                raise ValueError(
                    "原始收件人账号不存在或已停用，为避免沿用失效身份已拒绝重试。"
                )
            curr_ext = str(curr_ext_map.get(uid, "") or "").strip()
            if curr_ext != orig_ext:
                raise ValueError(
                    "收件人的外部通知身份已变更或撤销，为避免沿用失效身份或误发至新身份已拒绝重试。"
                )
            if require_snapshot and not orig_ext:
                raise ValueError(
                    "首发时收件人未绑定有效外部通知身份，无法安全还原原始目标，已拒绝重试。"
                )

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
        """
        Reconstruct the exact target, recipients, and template for retrying a previous `NotificationLog`.
        Returns `(config_override, effective_recipients, template_override, target_snapshot)`.
        Raises `ValueError` whenever original target/content cannot be faithfully restored (AGENTS.md Rule 11).

        Engine-level fail-closed safety net:
          - If a plugin did not override `build_delivery_snapshot` (i.e. `delivery_mode` is `"default"` or
            missing), verify `config_fingerprint` matches the original channel config, verify external
            identities of recipients did not change or get revoked, AND require verifiable target evidence
            (`recipient_user_ids` or non-empty `log.recipient` or explicit `chat_id`), refusing otherwise
            so minimal plugins are safe by default.
        """
        raw_snap = retry_meta.get("target_snapshot")
        snap = dict(raw_snap) if isinstance(raw_snap, dict) else {}
        tpl_override = self._extract_retry_template(retry_meta)
        payload = log.payload if isinstance(log.payload, dict) else {}
        raw_event_type = str(retry_meta.get("event_type") or payload.get("event_type") or "")
        is_warroom_log = raw_event_type.startswith("warroom.") or bool(payload.get("warroom_id"))
        if is_warroom_log and (tpl_override is None or not str(tpl_override).strip()):
            raise ValueError(
                "该作战室通知缺少原始消息模板元数据，无法按原样重试，请在故障作战室中重新推送。"
            )

        delivery_mode = str(snap.get("delivery_mode") or "").strip()
        if delivery_mode in ("", "default"):
            expected_fp = str(retry_meta.get("config_fingerprint") or "").strip()
            if not expected_fp:
                raise ValueError(
                    "该通知日志缺少原始目标快照与渠道配置指纹，为避免误发至变更后的目标已默认拒绝重试。"
                )
            current_fp = compute_channel_config_fingerprint(config)
            if not hmac.compare_digest(expected_fp, current_fp):
                raise ValueError(
                    f"渠道「{channel.name}」配置已变更且插件未提供独立原始目标还原快照，为避免误发至新目标已拒绝重试。"
                )
            has_target_evidence = bool(
                snap.get("recipient_user_ids")
                or str(snap.get("chat_id") or "").strip()
                or str(getattr(log, "recipient", "") or "").strip()
            )
            if not has_target_evidence:
                raise ValueError(
                    "该通知日志缺少可验证的原始投递目标证据，为避免扩大接收范围已拒绝重试。"
                )
            if snap.get("addressing_mode") == "user" or snap.get("recipient_user_ids"):
                raw_expected = snap.get("recipient_user_ids") or retry_meta.get("recipient_user_ids") or []
                expected_uids: list[int] = []
                for item in raw_expected:
                    try:
                        expected_uids.append(int(item))
                    except (TypeError, ValueError):
                        continue
                actual_uids = [
                    int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None
                ]
                if not expected_uids or actual_uids != expected_uids:
                    raise ValueError(
                        "无法按首发收件人顺序完整恢复候选账号，为避免自动顺延至其他成员已拒绝重试。"
                    )
                snap["addressing_mode"] = "user"
                snap["recipient_user_ids"] = expected_uids

        return None, recipients, tpl_override, snap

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
        """
        Execute a concrete delivery using optional `target_snapshot`.
        Default delegates to `self.send(...)` so simple plugins only need to implement `send()`.
        """
        return self.send(
            channel=channel,
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )

    def send_direct_email(
        self,
        config: dict[str, Any],
        *,
        to_emails: list[str],
        subject: str,
        body_text: str,
        timeout: int = 6,
    ) -> dict[str, Any]:
        """Direct email delivery contract implemented by plugins declaring `push_email` (reused by StatusPage)."""
        raise ValueError(f"通知渠道插件「{self.manifest.name}」未声明邮件发送能力 (push_email)。")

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
        """
        Verify vendor signature/token and parse an inbound HTTP callback into a `CallbackActionIntent`.
        Plugins declaring `http_callback` override this without modifying `callback_urls.py` or views.
        """
        return CallbackActionIntent(
            kind="noop",
            response_status=404,
            response_body={"ok": False, "detail": f"插件「{self.manifest.name}」未实现 HTTP 回调处理。"},
            response_content_type="application/json",
        )

    def format_http_callback_response(
        self,
        channel,
        config: dict[str, Any],
        *,
        intent: CallbackActionIntent,
        outcome: dict[str, Any],
    ) -> tuple[int, Any, str]:
        """Format platform-specific HTTP receipt `(status_code, body, content_type)` after domain execution."""
        status_code = int(outcome.get("http_status") or 200)
        return status_code, outcome, "application/json"

    @abstractmethod
    def send(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        """Dispatch an outbound notification and return a structured NotificationResult."""


class StatelessNotifierPlugin(BaseChannelPlugin):
    """Adapter wrapping stateless BaseNotifier implementations into the Plugin Registry."""

    def __init__(self, manifest: ChannelPluginManifest, notifier: BaseNotifier):
        self.manifest = manifest
        self._notifier = notifier

    def send(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        return self._notifier.send(
            config=config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )


class BaseLongConnectionPlugin(BaseChannelPlugin):
    """
    Base class for stateful long-connection IM bot plugins
    (WeCom AI Bot WebSocket, Feishu WS, DingTalk Stream, Telegram Bot, Slack Socket Mode, etc.).
    """

    @abstractmethod
    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event,
    ) -> None:
        """
        Maintain a single persistent connection for `channel_id` until `stop_event` is set.
        Implementations should:
          - Authenticate / subscribe
          - Send periodic heartbeats & update ChannelGatewayState
          - Poll / consume pending GatewayOutboundCommand items for `channel_id`
          - Handle inbound messages (chat discovery) and interactive card clicks via plugins.inbound
        """
