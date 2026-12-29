"""Fernet encryption & masking helpers for CMDB connector credentials via shared `apps.common.secrets`."""
from __future__ import annotations

import logging
from typing import Any

from apps.common.secrets import decrypt_config_dict, encrypt_config_dict, mask_config_dict

logger = logging.getLogger(__name__)

BASE_SENSITIVE_KEYS = {
    "authorization",
    "api_token",
    "api_key",
    "api_secret",
    "bk_app_secret",
    "bk_token",
    "password",
    "secret",
    "token",
}


def _sensitive_keys(plugin_type: str = "") -> set[str]:
    keys = set(BASE_SENSITIVE_KEYS)
    if plugin_type:
        try:
            from .cmdb_plugins.registry import cmdb_plugin_registry

            plugin = cmdb_plugin_registry.get(plugin_type)
            if plugin:
                keys.update(plugin.sensitive_keys)
        except Exception:
            logger.warning("Failed to load CMDB sensitive keys for plugin=%s", plugin_type, exc_info=True)
    return keys


def encrypt_cmdb_config(
    new_config: dict[str, Any],
    existing_config: dict[str, Any] | None = None,
    plugin_type: str = "",
    *,
    clear_keys: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    return encrypt_config_dict(
        new_config,
        sensitive_keys=_sensitive_keys(plugin_type),
        existing_config=existing_config,
        preserve_empty=True,
        clear_keys=clear_keys,
    )


def decrypt_cmdb_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return decrypt_config_dict(stored_config)


def mask_cmdb_config(stored_config: dict[str, Any] | None, plugin_type: str = "") -> dict[str, Any]:
    return mask_config_dict(stored_config, sensitive_keys=_sensitive_keys(plugin_type))
