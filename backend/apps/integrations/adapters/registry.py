"""Pluggable inbound alert adapter registry (builtin + entry_points + drop-in directory)."""
from __future__ import annotations

import inspect
import logging
import os
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from django.conf import settings

from apps.common.plugin_loader import (
    StagingRegistryProxy,
    atomic_registry_transaction,
    discover_dropin_entries,
    is_class_from_loaded_module,
    load_dropin_module,
    purge_module_tree,
)

from .aliyun import AliyunAdapter
from .aliyun_arms import AliyunARMSAdapter
from .aliyun_cms2 import AliyunCMS2Adapter
from .aliyun_sls import AliyunSLSAdapter
from .base import BaseAlertAdapter
from .prometheus import PrometheusAdapter
from .tencent import TencentAdapter
from .webhook import GenericWebhookAdapter
from .zabbix import ZabbixAdapter

logger = logging.getLogger(__name__)

_BUILTIN_ADAPTER_CLASSES = (
    ZabbixAdapter,
    PrometheusAdapter,
    AliyunAdapter,
    AliyunSLSAdapter,
    AliyunARMSAdapter,
    AliyunCMS2Adapter,
    TencentAdapter,
    GenericWebhookAdapter,
)


class InboundAdapterRegistry:
    """
    Plugin registry for multi-source inbound alert adapters.

    Supports three zero-core-modification extension paths for private deployment:
      1. Built-in adapters shipped with BubuSentry.
      2. Installed Python packages declaring `entry_points` under group
         `bubusentry.inbound_adapters`.
      3. Drop-in `.py` files or package folders placed under
         `settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR` (or env `BUBUSENTRY_ADAPTER_PLUGINS_DIR`,
         default `<BASE_DIR>/plugins/inbound_adapters`).
    """

    ENTRY_POINT_GROUP = "bubusentry.inbound_adapters"

    def __init__(self):
        self._adapters: dict[str, BaseAlertAdapter] = {}
        self._loaded = False
        self._active_load_source: str | None = None

    def _validate_adapter_registration(self, adapter: BaseAlertAdapter, *, source: str | None = None):
        if not isinstance(adapter, BaseAlertAdapter):
            raise TypeError("Inbound adapter must be an instance of BaseAlertAdapter.")
        key = (adapter.adapter_type or "").strip()
        if not key:
            raise ValueError("Inbound adapter must define a non-empty `adapter_type`.")
        return key

    def register(self, adapter: BaseAlertAdapter, *, source: str | None = None):
        key = self._validate_adapter_registration(adapter, source=source)
        effective_source = source
        if not effective_source and self._active_load_source and adapter.source == "builtin":
            effective_source = self._active_load_source
        if effective_source:
            adapter.source = effective_source
        self._adapters[key] = adapter

    def unregister(self, adapter_type: str):
        self._adapters.pop(adapter_type, None)

    def _register_from_object(self, obj: Any, source: str, target=None):
        dest = target if target is not None else self
        if inspect.isclass(obj) and issubclass(obj, BaseAlertAdapter) and obj is not BaseAlertAdapter:
            if not inspect.isabstract(obj):
                dest.register(obj(), source=source)
        elif isinstance(obj, BaseAlertAdapter):
            dest.register(obj, source=source)

    def _load_entry_points(self):
        try:
            eps = entry_points(group=self.ENTRY_POINT_GROUP)
            for ep in eps:
                prev_source = self._active_load_source
                self._active_load_source = "entry_point"
                staging = StagingRegistryProxy(
                    self.register,
                    validate_fn=self._validate_adapter_registration,
                )
                try:
                    with atomic_registry_transaction(self._adapters):
                        loaded = ep.load()
                        if callable(loaded) and not (
                            inspect.isclass(loaded) and issubclass(loaded, BaseAlertAdapter)
                        ):
                            # Support factory function returning an adapter or registering via registry
                            res = loaded()
                            if res is not None:
                                self._register_from_object(res, source="entry_point", target=staging)
                        else:
                            self._register_from_object(loaded, source="entry_point", target=staging)
                        staging.commit()
                    logger.info("Loaded external inbound adapter plugin via entry_point: %s", ep.name)
                except Exception as exc:
                    staging.discard()
                    logger.warning("Failed loading inbound adapter entry_point '%s': %s", ep.name, exc)
                finally:
                    self._active_load_source = prev_source
        except Exception as exc:
            logger.debug("entry_points lookup skipped for %s: %s", self.ENTRY_POINT_GROUP, exc)

    def _resolve_plugins_dir(self) -> Path | None:
        raw_dir = getattr(settings, "BUBUSENTRY_ADAPTER_PLUGINS_DIR", None) or os.environ.get(
            "BUBUSENTRY_ADAPTER_PLUGINS_DIR", ""
        )
        if not raw_dir:
            base_dir = getattr(settings, "BASE_DIR", None)
            if base_dir:
                raw_dir = str(Path(base_dir) / "plugins" / "inbound_adapters")
        if not raw_dir:
            return None
        path = Path(raw_dir)
        return path if path.is_dir() else None

    def _load_dropin_module(self, module_name: str, file_path: Path):
        prev_source = self._active_load_source
        self._active_load_source = "dropin"
        staging = StagingRegistryProxy(
            self.register,
            validate_fn=self._validate_adapter_registration,
        )
        try:
            with atomic_registry_transaction(self._adapters):
                module = load_dropin_module(module_name, file_path)
                if module is None:
                    return

                register_hook = getattr(module, "register", None)
                if callable(register_hook):
                    register_hook(staging)
                else:
                    for _, member in inspect.getmembers(module):
                        if is_class_from_loaded_module(member, module_name, BaseAlertAdapter):
                            staging.register(member(), source="dropin")

                staging.commit()
        except Exception:
            staging.discard()
            purge_module_tree(module_name)
            raise
        finally:
            self._active_load_source = prev_source

    def _load_dropin_directory(self):
        plugins_dir = self._resolve_plugins_dir()
        if plugins_dir is None:
            return
        for entry_key, target_file in discover_dropin_entries(plugins_dir):
            mod_name = f"bubusentry_dropin_adapter_{entry_key}"
            try:
                self._load_dropin_module(mod_name, target_file)
                logger.info("Loaded drop-in inbound adapter plugin from %s", target_file)
            except Exception as exc:
                logger.warning("Failed loading drop-in inbound adapter '%s': %s", target_file, exc)

    def _ensure_loaded(self):
        if self._loaded:
            return
        self._loaded = True
        for cls in _BUILTIN_ADAPTER_CLASSES:
            self.register(cls(), source="builtin")
        self._load_entry_points()
        self._load_dropin_directory()

    def reload(self):
        """Clear and re-discover all builtin, entry_point, and drop-in adapters."""
        self._adapters.clear()
        self._loaded = False
        self._ensure_loaded()

    def get(self, adapter_type: str) -> BaseAlertAdapter:
        self._ensure_loaded()
        adapter = self._adapters.get(adapter_type)
        if adapter is None:
            raise ValueError(f"Unsupported adapter_type: {adapter_type}")
        return adapter

    def get_or_none(self, adapter_type: str) -> BaseAlertAdapter | None:
        self._ensure_loaded()
        return self._adapters.get(adapter_type)

    def list_all(self) -> list[BaseAlertAdapter]:
        self._ensure_loaded()
        return list(self._adapters.values())

    def list_metadata(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        return [adapter.get_metadata() for adapter in self._adapters.values()]

    def as_dict(self) -> dict[str, BaseAlertAdapter]:
        self._ensure_loaded()
        return self._adapters


adapter_registry = InboundAdapterRegistry()
# Backward-compatible live dict reference (loaded lazily on first access or eagerly populated below)
ADAPTER_REGISTRY: dict[str, BaseAlertAdapter] = adapter_registry.as_dict()


def get_adapter(adapter_type: str) -> BaseAlertAdapter:
    return adapter_registry.get(adapter_type)


def list_adapters_metadata() -> list[dict[str, Any]]:
    return adapter_registry.list_metadata()
