"""Encrypt & mask sensitive identity provider credentials at rest via shared `apps.common.secrets`."""
from __future__ import annotations

import logging
from typing import Any

from apps.common.secrets import decrypt_config_dict, encrypt_config_dict, mask_config_dict

logger = logging.getLogger(__name__)

SENSITIVE_IDENTITY_KEYS = {
    "corp_secret",
    "app_secret",
    "client_secret",
    "secret",
    "api_token",
    "token",
    "bind_password",
    "password",
    "authorization",
}


def _get_sensitive_keys() -> set[str]:
    keys = set(SENSITIVE_IDENTITY_KEYS)
    try:
        from .plugins.registry import identity_plugin_registry

        keys.update(identity_plugin_registry.all_sensitive_keys())
    except Exception:
        logger.warning("Failed to load identity plugin sensitive keys", exc_info=True)
    return keys


def encrypt_identity_config(
    new_config: dict[str, Any],
    existing_config: dict[str, Any] | None = None,
    *,
    clear_keys: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    return encrypt_config_dict(
        new_config,
        sensitive_keys=_get_sensitive_keys(),
        existing_config=existing_config,
        preserve_empty=True,
        clear_keys=clear_keys,
    )


def decrypt_identity_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return decrypt_config_dict(stored_config)


def mask_identity_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return mask_config_dict(stored_config, sensitive_keys=_get_sensitive_keys())
