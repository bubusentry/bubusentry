"""Encrypt & mask sensitive outbound connector credentials at rest via shared `apps.common.secrets`."""
from __future__ import annotations

import logging
from typing import Any

from apps.common.secrets import (
    decrypt_config_dict,
    encrypt_config_dict,
    mask_config_dict,
    mask_request_headers,
)

logger = logging.getLogger(__name__)

BASE_SENSITIVE_KEYS = {
    "secret",
    "api_token",
    "trigger_token",
    "job_token",
    "token",
    "password",
    "authorization",
}


def _all_sensitive_keys() -> set[str]:
    keys = set(BASE_SENSITIVE_KEYS)
    try:
        from .plugins.registry import outbound_plugin_registry

        keys.update(outbound_plugin_registry.all_sensitive_keys())
    except Exception:
        logger.warning("Failed to load outbound plugin sensitive keys", exc_info=True)
    return keys


def _all_header_keys() -> set[str]:
    keys = {"headers", "extra_headers", "custom_headers"}
    try:
        from .plugins.registry import outbound_plugin_registry

        keys.update(outbound_plugin_registry.all_header_dict_keys())
    except Exception:
        logger.warning("Failed to load outbound plugin header keys", exc_info=True)
    return keys


def encrypt_connector_config(
    new_config: dict[str, Any],
    existing_config: dict[str, Any] | None = None,
    *,
    clear_keys: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    return encrypt_config_dict(
        new_config,
        sensitive_keys=_all_sensitive_keys(),
        header_keys=_all_header_keys(),
        existing_config=existing_config,
        preserve_empty=True,
        clear_keys=clear_keys,
    )


def decrypt_connector_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return decrypt_config_dict(stored_config, header_keys=_all_header_keys())


def mask_connector_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return mask_config_dict(
        stored_config,
        sensitive_keys=_all_sensitive_keys(),
        header_keys=_all_header_keys(),
    )


__all__ = [
    "BASE_SENSITIVE_KEYS",
    "encrypt_connector_config",
    "decrypt_connector_config",
    "mask_connector_config",
    "mask_request_headers",
]
