"""Plugin registry for external CMDB asset sync connectors (bubusentry.cmdb_plugins)."""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import logging
import os
from pathlib import Path
from typing import Any

from apps.common.plugin_loader import (
    atomic_registry_transaction,
    discover_dropin_entries,
    is_class_from_loaded_module,
    load_dropin_module,
    purge_module_tree,
)

from .base import BaseCmdbPlugin
from .blueking import BlueKingCmdbPlugin
from .generic_http import GenericHttpCmdbPlugin
from .netbox import NetBoxCmdbPlugin
from .veops import VeOpsCmdbPlugin

logger = logging.getLogger(__name__)

ENTRYPOINT_GROUP = "bubusentry.cmdb_plugins"


class CmdbPluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, BaseCmdbPlugin] = {}
        self._discovered = False

    def register(self, plugin: BaseCmdbPlugin) -> None:
        if not plugin.plugin_type:
            raise ValueError("CMDB plugin must define a non-empty plugin_type")
        self._plugins[plugin.plugin_type] = plugin

    def _register_builtins(self) -> None:
        for cls in (
            GenericHttpCmdbPlugin,
            BlueKingCmdbPlugin,
            NetBoxCmdbPlugin,
            VeOpsCmdbPlugin,
        ):
            self.register(cls())

    def _discover_entrypoints(self) -> None:
        try:
            eps = importlib.metadata.entry_points()
            selected = eps.select(group=ENTRYPOINT_GROUP) if hasattr(eps, "select") else eps.get(ENTRYPOINT_GROUP, [])
            for ep in selected:
                try:
                    with atomic_registry_transaction(self._plugins):
                        obj = ep.load()
                        inst = obj() if isinstance(obj, type) else obj
                        if isinstance(inst, BaseCmdbPlugin):
                            self.register(inst)
                except Exception as exc:
                    logger.warning("Failed loading CMDB entry_point %s: %s", ep.name, exc)
        except Exception as exc:
            logger.debug("CMDB entry_points discovery skipped: %s", exc)

    def _discover_local_directory(self) -> None:
        raw_dir = os.environ.get("BUBUSENTRY_CMDB_PLUGINS_DIR") or str(
            Path(__file__).resolve().parents[3] / "plugins" / "cmdb_plugins"
        )
        plugin_dir = Path(raw_dir)
        if not plugin_dir.is_dir():
            return
        for entry_key, target_file in discover_dropin_entries(plugin_dir):
            mod_name = f"bubusentry_ext_cmdb_{entry_key}"
            try:
                with atomic_registry_transaction(self._plugins):
                    mod = load_dropin_module(mod_name, target_file)
                    if not mod:
                        continue
                    instances = []
                    for attr in dir(mod):
                        obj = getattr(mod, attr)
                        if is_class_from_loaded_module(obj, mod_name, BaseCmdbPlugin) and getattr(obj, "plugin_type", ""):
                            instances.append(obj())
                    for inst in instances:
                        self.register(inst)
            except Exception as exc:
                purge_module_tree(mod_name)
                logger.warning("Failed loading CMDB plugin %s: %s", target_file, exc)

    def ensure_discovered(self) -> None:
        if self._discovered:
            return
        self._register_builtins()
        self._discover_entrypoints()
        self._discover_local_directory()
        self._discovered = True

    def get(self, plugin_type: str) -> BaseCmdbPlugin | None:
        self.ensure_discovered()
        return self._plugins.get(plugin_type)

    def list_metadata(self) -> list[dict[str, Any]]:
        self.ensure_discovered()
        return [p.get_metadata() for p in self._plugins.values()]


cmdb_plugin_registry = CmdbPluginRegistry()
