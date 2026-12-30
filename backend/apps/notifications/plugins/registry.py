"""
Central Channel Plugin Registry with built-in plugins + Python entry_points discovery.

Adding a new IM connector (Telegram, Slack, Teams, customer OA, or test MockIMPlugin) only requires:
  1. Implementing `BaseChannelPlugin` or `BaseLongConnectionPlugin`
  2. Registering it here (built-in) OR publishing an entry point under `bubusentry.channel_plugins`
No changes are needed in War Room, ChatOps, Dispatcher, On-Call, Workflows, or Frontend pages (AGENTS.md Rule 11).
"""
from __future__ import annotations

import logging
from importlib import metadata as importlib_metadata
from typing import Any

from .base import BaseChannelPlugin, BaseLongConnectionPlugin
from .dingtalk_stream import DingTalkStreamPlugin
from .feishu_ws import FeishuWsPlugin
from .slack_app import SlackAppPlugin
from .stateless import (
    DingTalkBotPlugin,
    EmailPlugin,
    FeishuBotPlugin,
    OutboundWebhookPlugin,
    SmsPlugin,
    VoiceCallPlugin,
    WeComBotPlugin,
)
from .wecom_aibot import WeComAIBotPlugin
from .wecom_app import WeComAppPlugin

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "bubusentry.channel_plugins"


class ChannelPluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, BaseChannelPlugin] = {}
        self._initialized = False

    def register(self, plugin: BaseChannelPlugin) -> None:
        ctype = plugin.manifest.channel_type
        self._plugins[ctype] = plugin

    def unregister(self, channel_type: str) -> BaseChannelPlugin | None:
        return self._plugins.pop(channel_type, None)

    def _ensure_loaded(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._register_builtins()
        self._discover_external_plugins()

    def _register_builtins(self) -> None:
        builtins: list[BaseChannelPlugin] = [
            WeComBotPlugin(),
            WeComAIBotPlugin(),
            FeishuWsPlugin(),
            DingTalkStreamPlugin(),
            SlackAppPlugin(),
            WeComAppPlugin(),
            DingTalkBotPlugin(),
            FeishuBotPlugin(),
            EmailPlugin(),
            OutboundWebhookPlugin(),
            SmsPlugin(),
            VoiceCallPlugin(),
        ]
        for plugin in builtins:
            self.register(plugin)

    def _discover_external_plugins(self) -> None:
        """Auto-load third-party / customer commercial plugins registered via Python entry_points."""
        try:
            eps = importlib_metadata.entry_points(group=ENTRY_POINT_GROUP)
        except Exception as exc:
            logger.debug("Skipping entry_points plugin discovery: %s", exc)
            return

        for ep in eps:
            try:
                loaded = ep.load()
                plugin = loaded() if isinstance(loaded, type) else loaded
                if isinstance(plugin, BaseChannelPlugin):
                    plugin.manifest.builtin = False
                    self.register(plugin)
                    logger.info("Loaded external BubuSentry channel plugin: %s", plugin.manifest.channel_type)
            except Exception as exc:
                logger.warning("Failed loading channel plugin entry_point %s: %s", ep.name, exc)

    def get(self, channel_type: str) -> BaseChannelPlugin:
        self._ensure_loaded()
        plugin = self._plugins.get(channel_type)
        if not plugin:
            raise ValueError(f"Unsupported notification channel plugin: {channel_type}")
        return plugin

    def get_or_none(self, channel_type: str) -> BaseChannelPlugin | None:
        self._ensure_loaded()
        return self._plugins.get(channel_type)

    def all_plugins(self) -> list[BaseChannelPlugin]:
        self._ensure_loaded()
        return list(self._plugins.values())

    def plugins_with_capability(self, capability: str) -> list[BaseChannelPlugin]:
        self._ensure_loaded()
        return [p for p in self._plugins.values() if p.has_capability(capability)]

    def get_by_callback_slug(self, slug: str) -> BaseChannelPlugin | None:
        """Resolve a registered HTTP-callback plugin strictly by its declared `callback_slug` / URL template."""
        self._ensure_loaded()
        norm = str(slug or "").strip().lower()
        if not norm:
            return None
        for plugin in self._plugins.values():
            if not (plugin.has_capability("http_callback") or plugin.manifest.effective_callback_slug()):
                continue
            if plugin.manifest.effective_callback_slug() == norm:
                return plugin
        return None

    def list_identity_providers(self) -> list[dict[str, Any]]:
        """
        Build deduplicated external identity provider metadata dynamically from registered plugins (Rule 11).
        Used by personal profile & admin IM-binding forms so new plugins appear without frontend code edits.
        """
        from apps.notifications.models import LEGACY_IDENTITY_COLUMN_MAP

        self._ensure_loaded()
        by_provider: dict[str, dict[str, Any]] = {}
        for plugin in self._plugins.values():
            raw_prov = plugin.identity_provider().strip().lower()
            if not raw_prov:
                continue
            item = by_provider.get(raw_prov)
            if item is None:
                item = {
                    "provider": raw_prov,
                    "label": plugin.manifest.effective_identity_label() or f"{raw_prov} UserID",
                    "placeholder": plugin.manifest.identity_provider_placeholder or "留空表示解绑",
                    "accent_color": plugin.manifest.accent_color,
                    "legacy_field": LEGACY_IDENTITY_COLUMN_MAP.get(raw_prov, ""),
                    "plugin_types": [plugin.manifest.channel_type],
                }
                by_provider[raw_prov] = item
            else:
                if plugin.manifest.channel_type not in item["plugin_types"]:
                    item["plugin_types"].append(plugin.manifest.channel_type)
                if not item["placeholder"] and plugin.manifest.identity_provider_placeholder:
                    item["placeholder"] = plugin.manifest.identity_provider_placeholder
                if plugin.manifest.identity_provider_label and item["label"].endswith(f"({raw_prov})"):
                    item["label"] = plugin.manifest.identity_provider_label
        return list(by_provider.values())

    def long_connection_types(self) -> list[str]:
        self._ensure_loaded()
        return [
            ctype
            for ctype, plugin in self._plugins.items()
            if isinstance(plugin, BaseLongConnectionPlugin)
        ]

    def list_manifests(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        return [p.describe_manifest() for p in self._plugins.values()]

    def all_sensitive_keys(self) -> set[str]:
        self._ensure_loaded()
        keys: set[str] = set()
        for plugin in self._plugins.values():
            keys.update(plugin.manifest.sensitive_keys())
        return keys


channel_plugin_registry = ChannelPluginRegistry()
