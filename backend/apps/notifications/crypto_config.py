"""Encrypt & mask sensitive notification channel credentials at rest via shared `apps.common.secrets`."""
from __future__ import annotations

import logging
from typing import Any

from apps.common.secrets import decrypt_config_dict, encrypt_config_dict, mask_config_dict

logger = logging.getLogger(__name__)

SENSITIVE_CONFIG_KEYS = {
    "webhook_url",
    "secret",
    "corp_secret",
    "token",
    "encoding_aes_key",
    "smtp_password",
    "password",
    "authorization",
}


def _get_sensitive_keys() -> set[str]:
    keys = set(SENSITIVE_CONFIG_KEYS)
    try:
        from apps.notifications.plugins.registry import channel_plugin_registry

        keys.update(channel_plugin_registry.all_sensitive_keys())
    except Exception:
        logger.warning("Failed to load notification channel sensitive keys", exc_info=True)
    return keys


def encrypt_channel_config(
    new_config: dict[str, Any],
    existing_config: dict[str, Any] | None = None,
    *,
    clear_keys: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """Encrypt sensitive fields before saving to DB; empty/masked inputs preserve existing ciphertext unless in clear_keys."""
    return encrypt_config_dict(
        new_config,
        sensitive_keys=_get_sensitive_keys(),
        existing_config=existing_config,
        preserve_empty=True,
        clear_keys=clear_keys,
    )


def decrypt_channel_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return decrypt_config_dict(stored_config)


def mask_channel_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return mask_config_dict(stored_config, sensitive_keys=_get_sensitive_keys())
