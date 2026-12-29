"""Encrypt & mask sensitive AI Provider credentials at rest via shared `apps.common.secrets`."""
from __future__ import annotations

import logging
from typing import Any

from apps.common.secrets import decrypt_config_dict, encrypt_config_dict, mask_config_dict

logger = logging.getLogger(__name__)

BASE_SENSITIVE_KEYS = {
    "api_key",
    "secret",
    "token",
    "authorization",
    "password",
}


def _all_sensitive_keys() -> set[str]:
    keys = set(BASE_SENSITIVE_KEYS)
    try:
        from .plugins.registry import ai_provider_registry

        keys.update(ai_provider_registry.all_sensitive_keys())
    except Exception:
        logger.warning("Failed to load AI provider sensitive keys from registry", exc_info=True)
    return keys


def encrypt_provider_config(
    new_config: dict[str, Any],
    existing_config: dict[str, Any] | None = None,
    *,
    clear_keys: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    # Preserve existing ciphertext on empty/masked input per AGENTS.md Rule 8;
    # explicit clearing is supported via `clear_keys`.
    return encrypt_config_dict(
        new_config,
        sensitive_keys=_all_sensitive_keys(),
        existing_config=existing_config,
        preserve_empty=True,
        clear_keys=clear_keys,
    )


def decrypt_provider_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return decrypt_config_dict(stored_config)


def mask_provider_config(stored_config: dict[str, Any] | None) -> dict[str, Any]:
    return mask_config_dict(stored_config, sensitive_keys=_all_sensitive_keys())
