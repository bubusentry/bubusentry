"""Dynamic AI Provider Plugin Registry: built-ins + entry_points('bubusentry.ai_plugins') + drop-in dir."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import inspect
import logging
import os
from pathlib import Path
from typing import Any

from django.conf import settings

from apps.common.plugin_loader import (
    atomic_registry_transaction,
    discover_dropin_entries,
    is_class_from_loaded_module,
    load_dropin_module,
    purge_module_tree,
)

from .anthropic import AnthropicClaudePlugin
from .base import BaseAiProviderPlugin
from .custom_http_agent import CustomHttpAgentPlugin
from .dify_workflow import DifyWorkflowPlugin
from .openai_compatible import OpenAICompatiblePlugin

logger = logging.getLogger(__name__)

AI_PLUGIN_ENTRYPOINT_GROUP = "bubusentry.ai_plugins"


class AiProviderRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, BaseAiProviderPlugin] = {}
        self._discovered = False

    def _ensure_loaded(self) -> None:
        if self._discovered:
            return
        self._discovered = True
        for cls in (
            OpenAICompatiblePlugin,
            AnthropicClaudePlugin,
            DifyWorkflowPlugin,
            CustomHttpAgentPlugin,
        ):
            inst = cls()
            inst.source = "builtin"
            self._plugins[inst.plugin_type] = inst

        self._load_entry_points()
        self._load_dropin_dir()

    def _register_candidate(self, obj: Any, source: str) -> None:
        try:
            inst = obj() if inspect.isclass(obj) and issubclass(obj, BaseAiProviderPlugin) else obj
            if isinstance(inst, BaseAiProviderPlugin) and inst.plugin_type:
                inst.source = source
                self._plugins[inst.plugin_type] = inst
        except Exception as exc:
            logger.warning("Failed to register AI provider plugin %r from %s: %s", obj, source, exc)

    def _load_entry_points(self) -> None:
        try:
            eps = importlib.metadata.entry_points()
            selected = (
                eps.select(group=AI_PLUGIN_ENTRYPOINT_GROUP)
                if hasattr(eps, "select")
                else eps.get(AI_PLUGIN_ENTRYPOINT_GROUP, [])
            )
            for ep in selected:
                try:
                    with atomic_registry_transaction(self._plugins):
                        loaded = ep.load()
                        self._register_candidate(loaded, "entry_point")
                except Exception as exc:
                    logger.warning("Failed loading AI plugin entry_point %s: %s", ep.name, exc)
        except Exception as exc:
            logger.warning("Failed scanning entry_points(%s): %s", AI_PLUGIN_ENTRYPOINT_GROUP, exc)

    def _load_dropin_dir(self) -> None:
        plugin_dir = getattr(settings, "BUBUSENTRY_AI_PLUGINS_DIR", None) or os.environ.get(
            "BUBUSENTRY_AI_PLUGINS_DIR", ""
        )
        if not plugin_dir:
            plugin_dir = str(Path(settings.BASE_DIR) / "plugins" / "ai_plugins")
        root = Path(plugin_dir)
        if not root.is_dir():
            return
        for entry_key, target_file in discover_dropin_entries(root):
            mod_name = f"bubusentry_ai_dropin_{entry_key}"
            try:
                with atomic_registry_transaction(self._plugins):
                    mod = load_dropin_module(mod_name, target_file)
                    if not mod:
                        continue
                    staged = [
                        attr
                        for _, attr in inspect.getmembers(mod, inspect.isclass)
                        if is_class_from_loaded_module(attr, mod_name, BaseAiProviderPlugin)
                    ]
                    instances = [cls() for cls in staged]
                    for inst in instances:
                        self._register_candidate(inst, "dropin")
            except Exception as exc:
                purge_module_tree(mod_name)
                logger.warning("Failed loading drop-in AI plugin %s: %s", target_file, exc)

    def register(self, plugin: BaseAiProviderPlugin) -> None:
        self._ensure_loaded()
        if not plugin.plugin_type:
            raise ValueError("AI plugin must define plugin_type")
        self._plugins[plugin.plugin_type] = plugin

    def unregister(self, plugin_type: str) -> None:
        self._ensure_loaded()
        self._plugins.pop(plugin_type, None)

    def get(self, plugin_type: str) -> BaseAiProviderPlugin | None:
        self._ensure_loaded()
        return self._plugins.get(plugin_type)

    def list_metadata(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        return [p.get_metadata() for p in self._plugins.values()]

    def all_sensitive_keys(self) -> set[str]:
        self._ensure_loaded()
        keys: set[str] = set()
        for p in self._plugins.values():
            keys.update(p.sensitive_keys or ())
        return keys

    def valid_types(self) -> set[str]:
        self._ensure_loaded()
        return set(self._plugins.keys())


ai_provider_registry = AiProviderRegistry()
