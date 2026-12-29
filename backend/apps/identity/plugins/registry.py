"""Dynamic Plugin Registry for Enterprise Identity & Directory Sync (`bubusentry.identity_plugins`)."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import logging
import os
from pathlib import Path
from typing import Iterable

from apps.common.plugin_loader import (
    atomic_registry_transaction,
    discover_dropin_entries,
    is_class_from_loaded_module,
    load_dropin_module,
    purge_module_tree,
)

from .base import BaseIdentityPlugin
from .dingtalk import DingTalkDirectoryPlugin
from .feishu import FeishuDirectoryPlugin
from .generic_http import GenericHttpDirectoryPlugin
from .ldap_dir import LdapDirectoryPlugin
from .wecom import WeComDirectoryPlugin

logger = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "bubusentry.identity_plugins"


class IdentityPluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, BaseIdentityPlugin] = {}
        self._discovered = False

    def register(self, plugin: BaseIdentityPlugin) -> None:
        if not plugin.plugin_type:
            raise ValueError("Identity plugin must define a non-empty `plugin_type`.")
        self._plugins[plugin.plugin_type] = plugin

    def autodiscover(self, force: bool = False) -> None:
        if self._discovered and not force:
            return
        self._discovered = True
        for cls in (
            WeComDirectoryPlugin,
            FeishuDirectoryPlugin,
            DingTalkDirectoryPlugin,
            GenericHttpDirectoryPlugin,
            LdapDirectoryPlugin,
        ):
            self.register(cls())

        # 1. Python entry_points
        try:
            eps = importlib.metadata.entry_points()
            group_eps = eps.select(group=ENTRY_POINT_GROUP) if hasattr(eps, "select") else eps.get(ENTRY_POINT_GROUP, [])
            for ep in group_eps:
                try:
                    with atomic_registry_transaction(self._plugins):
                        loaded = ep.load()
                        inst = loaded() if isinstance(loaded, type) else loaded
                        if isinstance(inst, BaseIdentityPlugin):
                            self.register(inst)
                except Exception as exc:
                    logger.warning("Failed to load identity plugin entry_point %s: %s", ep.name, exc)
        except Exception:
            pass

        # 2. Offline drop-in directory
        plugins_dir = os.environ.get("BUBUSENTRY_IDENTITY_PLUGINS_DIR", "").strip()
        if not plugins_dir:
            default_dir = Path(__file__).resolve().parents[3] / "plugins" / "identity_plugins"
            if default_dir.is_dir():
                plugins_dir = str(default_dir)
        if plugins_dir and os.path.isdir(plugins_dir):
            self._load_from_directory(plugins_dir)

    def _load_from_directory(self, directory: str) -> None:
        for entry_key, target_file in discover_dropin_entries(Path(directory)):
            mod_name = f"bubusentry_ext_identity_{entry_key}"
            try:
                with atomic_registry_transaction(self._plugins):
                    mod = load_dropin_module(mod_name, target_file)
                    if not mod:
                        continue
                    instances = [
                        attr()
                        for attr in vars(mod).values()
                        if is_class_from_loaded_module(attr, mod_name, BaseIdentityPlugin)
                    ]
                    for inst in instances:
                        self.register(inst)
            except Exception as exc:
                purge_module_tree(mod_name)
                logger.warning("Failed to load external identity plugin %s: %s", target_file, exc)

    def get(self, plugin_type: str) -> BaseIdentityPlugin:
        self.autodiscover()
        if plugin_type not in self._plugins:
            raise KeyError(f"未注册的身份源插件类型: {plugin_type}")
        return self._plugins[plugin_type]

    def list_plugins(self) -> list[dict]:
        self.autodiscover()
        return [p.describe() for p in self._plugins.values()]

    def all_sensitive_keys(self) -> set[str]:
        self.autodiscover()
        keys: set[str] = set()
        for p in self._plugins.values():
            keys.update(p.sensitive_keys)
        return keys


identity_plugin_registry = IdentityPluginRegistry()
