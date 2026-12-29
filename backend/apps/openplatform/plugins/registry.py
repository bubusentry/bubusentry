"""Outbound connector plugin registry with Python entry_points external extension discovery."""
from __future__ import annotations

import logging
from importlib.metadata import entry_points

from .base import BaseOutboundPlugin
from .generic_webhook import GenericWebhookPlugin
from .gitlab_pipeline import GitLabPipelinePlugin
from .jenkins_job import JenkinsJobPlugin
from .jira import JiraIssuePlugin

logger = logging.getLogger(__name__)


class OutboundPluginRegistry:
    ENTRY_POINT_GROUP = "bubusentry.outbound_plugins"

    def __init__(self):
        self._plugins: dict[str, BaseOutboundPlugin] = {}
        self._loaded = False

    def register(self, plugin: BaseOutboundPlugin):
        if not plugin.plugin_type:
            raise ValueError("Outbound plugin must define non-empty `plugin_type`.")
        self._plugins[plugin.plugin_type] = plugin

    def _ensure_loaded(self):
        if self._loaded:
            return
        self._loaded = True
        for cls in (GenericWebhookPlugin, JiraIssuePlugin, JenkinsJobPlugin, GitLabPipelinePlugin):
            self.register(cls())

        try:
            eps = entry_points(group=self.ENTRY_POINT_GROUP)
            for ep in eps:
                try:
                    loaded = ep.load()
                    inst = loaded() if isinstance(loaded, type) else loaded
                    if isinstance(inst, BaseOutboundPlugin):
                        self.register(inst)
                except Exception as exc:
                    logger.warning("Failed loading external outbound plugin %s: %s", ep.name, exc)
        except Exception as exc:
            logger.debug("entry_points lookup skipped: %s", exc)

    def get(self, plugin_type: str) -> BaseOutboundPlugin | None:
        self._ensure_loaded()
        return self._plugins.get(plugin_type)

    def list_metadata(self) -> list[dict]:
        self._ensure_loaded()
        return [p.get_metadata() for p in self._plugins.values()]

    def all_sensitive_keys(self) -> set[str]:
        self._ensure_loaded()
        keys: set[str] = set()
        for p in self._plugins.values():
            keys.update(p.sensitive_keys or [])
        return keys

    def all_header_dict_keys(self) -> set[str]:
        self._ensure_loaded()
        keys: set[str] = set()
        for p in self._plugins.values():
            keys.update(getattr(p, "header_dict_keys", None) or [])
            for field_def in p.config_schema or []:
                fkey = str(field_def.get("key") or "")
                ftype = str(field_def.get("type") or "").lower()
                if "header" in fkey.lower() and ftype in ("kv", "kv_map", "headers", "json", "json_dict", "dict", "object"):
                    keys.add(fkey)
        return keys


outbound_plugin_registry = OutboundPluginRegistry()
