"""Base abstract alert adapter definition and reusable built-in authentication modes."""
from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from typing import Any

from apps.integrations.crypto import sign_hmac_sha256, verify_hmac_sha256, verify_token_constant_time

BUILTIN_AUTH_MODES: dict[str, dict[str, Any]] = {
    "token_header": {
        "key": "token_header",
        "label": "Token Header (X-BubuSentry-Token)",
        "description": "通过请求头 X-BubuSentry-Token 或 Authorization: Bearer <token> 校验共享密钥。",
        "requires_secret": True,
        "builtin": True,
        "config_fields": [],
    },
    "token_query": {
        "key": "token_query",
        "label": "Token Query (?token=)",
        "description": "通过查询参数 ?token=<secret> 校验共享密钥。",
        "requires_secret": True,
        "builtin": True,
        "config_fields": [],
    },
    "hmac_sha256": {
        "key": "hmac_sha256",
        "label": "HMAC-SHA256 (X-BubuSentry-Signature)",
        "description": "通过 X-BubuSentry-Signature 或 X-Hub-Signature-256 校验请求体 HMAC-SHA256 签名。",
        "requires_secret": True,
        "builtin": True,
        "config_fields": [],
    },
    "none": {
        "key": "none",
        "label": "无鉴权 (仅限内网信任源)",
        "description": "跳过请求鉴权，仅适用于隔离内网且受信任的推送源。",
        "requires_secret": False,
        "builtin": True,
        "config_fields": [],
    },
}

DEFAULT_BUILTIN_AUTH_MODE_ORDER = ("token_header", "token_query", "hmac_sha256", "none")


def builtin_auth_mode_spec(mode_key: str) -> dict[str, Any]:
    """Return a fresh deep copy of a built-in auth mode metadata specification."""
    if mode_key not in BUILTIN_AUTH_MODES:
        raise ValueError(f"Unknown built-in auth mode: {mode_key}")
    return copy.deepcopy(BUILTIN_AUTH_MODES[mode_key])


class AdapterConfigValidationError(ValueError):
    """Structured field-keyed validation error for adapter `auth_config`."""

    def __init__(self, errors: dict[str, str]):
        self.errors = dict(errors)
        super().__init__("; ".join(f"{k}: {v}" for k, v in self.errors.items()))


class BaseAlertAdapter(ABC):
    """Unified interface for all multi-source alert adapters (builtin & external plugins)."""

    adapter_type: str = ""
    display_name: str = ""
    description: str = ""
    category: str = "监控插件"
    icon_key: str = "webhook"
    accent_color: str = "#3B82F6"
    version: str = "1.0.0"
    source: str = "builtin"
    capabilities: tuple[str, ...] = ("webhook_ingest", "dry_run")
    default_auth_mode: str = "token_header"

    def supported_auth_modes(self) -> list[dict[str, Any]]:
        """
        Return auth mode specs supported by this adapter.

        By default exposes the 4 reusable platform built-in modes. Subclasses may:
          - restrict the built-in subset (e.g. disable `none`),
          - append vendor-specific custom auth modes with `config_fields`,
          - or declare exclusively custom auth mode(s).
        """
        return [builtin_auth_mode_spec(k) for k in DEFAULT_BUILTIN_AUTH_MODE_ORDER]

    def config_schema(self) -> list[dict[str, Any]]:
        """Optional adapter-level config fields rendered dynamically by the UI and validated by API."""
        return []

    def sample_headers(self) -> dict[str, str]:
        """Optional sample request headers pre-filled in Dry-Run Debugger and contract tests."""
        return {}

    def sensitive_header_names(self) -> set[str]:
        """Additional lower-cased header names that must be scrubbed before persisting RawEvent.headers."""
        return set()

    def has_capability(self, capability: str) -> bool:
        """Return True if this adapter explicitly declares `capability` in `self.capabilities`."""
        cap = str(capability or "").strip()
        return bool(cap) and cap in set(self.capabilities or ())

    def sample_auth_config(self, auth_mode: str) -> dict[str, Any]:
        """
        Return minimal valid `auth_config` sample for public contract tests given `auth_mode`.
        Plugins with custom required fields may override to supply deterministic test fixtures.
        """
        cfg: dict[str, Any] = {}
        for field in self.get_active_config_fields(auth_mode):
            fkey = str(field.get("key") or "").strip()
            if not fkey:
                continue
            ftype = str(field.get("field_type") or "text").strip().lower()
            if "default" in field and field.get("default") not in (None, ""):
                cfg[fkey] = field["default"]
            elif ftype in ("switch", "boolean"):
                cfg[fkey] = False
            elif ftype == "number":
                if field.get("required"):
                    cfg[fkey] = field.get("min") if field.get("min") is not None else 60
            elif ftype == "select":
                opts = field.get("options") or []
                if opts:
                    first = opts[0]
                    cfg[fkey] = first.get("value") if isinstance(first, dict) else str(first)
            elif field.get("required"):
                cfg[fkey] = f"contract-{fkey}-sample"
        return cfg

    def build_contract_ingest_request(
        self,
        *,
        auth_mode: str,
        payload: Any,
        body_bytes: bytes,
        raw_secret: str,
        auth_config: dict[str, Any],
        valid: bool,
    ) -> dict[str, Any] | None:
        """
        Construct positive (`valid=True`) or negative (`valid=False`) auth transport parameters
        (`{"query_params": {...}, "headers": {...}}`) for public contract testing.
        Returns `None` when `valid=False` and the auth mode intentionally performs no auth check (`none`).
        Subclasses declaring custom auth modes should override this for contract participation.
        """
        if auth_mode == "none":
            return {} if valid else None
        if auth_mode == "token_header":
            return {"headers": {"X-BubuSentry-Token": raw_secret if valid else "invalid-contract-token"}}
        if auth_mode == "token_query":
            return {"query_params": {"token": raw_secret if valid else "invalid-contract-token"}}
        if auth_mode == "hmac_sha256":
            sig = sign_hmac_sha256(body_bytes, raw_secret) if valid else "sha256=deadbeef"
            return {"headers": {"X-BubuSentry-Signature": sig}}
        raise NotImplementedError(
            f"Adapter '{self.adapter_type}' declares custom auth_mode '{auth_mode}' "
            "without implementing build_contract_ingest_request()."
        )

    def get_auth_mode_spec(self, auth_mode: str) -> dict[str, Any] | None:
        key = str(auth_mode or "").strip()
        if not key:
            return None
        for spec in self.supported_auth_modes():
            if str(spec.get("key") or "").strip() == key:
                return spec
        return None

    def get_active_config_fields(self, auth_mode: str) -> list[dict[str, Any]]:
        """Return merged adapter-level + auth-mode-specific config field definitions."""
        by_key: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        mode_spec = self.get_auth_mode_spec(auth_mode)
        sources = list(self.config_schema() or []) + list((mode_spec or {}).get("config_fields") or [])
        for raw_field in sources:
            if not isinstance(raw_field, dict):
                continue
            fkey = str(raw_field.get("key") or "").strip()
            if not fkey:
                continue
            if fkey not in by_key:
                order.append(fkey)
            by_key[fkey] = dict(raw_field)
        return [by_key[k] for k in order]

    def sensitive_config_keys(self, auth_mode: str | None = None) -> set[str]:
        """
        Collect sensitive/password field keys.
        When `auth_mode` is provided, strictly inspects only the active fields for that auth mode
        so two auth modes reusing the same key name with different sensitivity do not bleed into each other.
        """
        keys: set[str] = set()
        if auth_mode is not None:
            for raw_field in self.get_active_config_fields(auth_mode):
                if isinstance(raw_field, dict):
                    fkey = str(raw_field.get("key") or "").strip()
                    if fkey and (raw_field.get("sensitive") or raw_field.get("field_type") == "password"):
                        keys.add(fkey)
            return keys
        for raw_field in self.config_schema() or []:
            if isinstance(raw_field, dict):
                fkey = str(raw_field.get("key") or "").strip()
                if fkey and (raw_field.get("sensitive") or raw_field.get("field_type") == "password"):
                    keys.add(fkey)
        for mode in self.supported_auth_modes() or []:
            if not isinstance(mode, dict):
                continue
            for raw_field in mode.get("config_fields") or []:
                if isinstance(raw_field, dict):
                    fkey = str(raw_field.get("key") or "").strip()
                    if fkey and (raw_field.get("sensitive") or raw_field.get("field_type") == "password"):
                        keys.add(fkey)
        return keys

    def validate_custom_config(self, auth_mode: str, config: dict[str, Any]) -> dict[str, Any]:
        """Optional hook for plugin-specific cross-field validation. Raise ValueError on invalid config."""
        return config

    def validate_auth_and_config(self, auth_mode: str, auth_config: dict[str, Any] | None) -> dict[str, Any]:
        """
        Validate `auth_mode` and `auth_config` strictly against plugin metadata.
        Rejects unknown/unsupported auth modes, unknown config keys, invalid types/options, and missing required fields.
        """
        mode_key = str(auth_mode or "").strip()
        mode_spec = self.get_auth_mode_spec(mode_key)
        if mode_spec is None:
            supported = ", ".join(str(m.get("key") or "") for m in self.supported_auth_modes())
            raise ValueError(
                f"适配器 '{self.adapter_type}' 不支持鉴权方式 '{mode_key}'，允许的方式: {supported}"
            )

        if auth_config is None:
            raw_cfg: dict[str, Any] = {}
        elif isinstance(auth_config, dict):
            raw_cfg = dict(auth_config)
        else:
            raise AdapterConfigValidationError({"_schema": "auth_config 必须是 JSON 对象。"})

        active_fields = self.get_active_config_fields(mode_key)
        active_keys = {str(f["key"]).strip() for f in active_fields}
        errors: dict[str, str] = {}
        unknown_keys = sorted(k for k in raw_cfg.keys() if k not in active_keys)
        for uk in unknown_keys:
            errors[uk] = f"未声明的配置字段: {uk}"

        cleaned: dict[str, Any] = {}
        for field in active_fields:
            fkey = str(field["key"]).strip()
            label = str(field.get("label") or fkey)
            ftype = str(field.get("field_type") or "text").strip().lower()
            required = bool(field.get("required", False))
            has_default = "default" in field and field.get("default") is not None
            raw_val = raw_cfg.get(fkey, field.get("default") if has_default else "")

            if ftype in ("switch", "boolean"):
                if isinstance(raw_val, str):
                    val = raw_val.strip().lower() in ("1", "true", "yes", "on")
                else:
                    val = bool(raw_val)
                cleaned[fkey] = val
                continue

            if ftype == "number":
                if raw_val == "" or raw_val is None:
                    if required:
                        errors[fkey] = f"配置项「{label}」({fkey}) 不能为空。"
                    continue
                if isinstance(raw_val, bool):
                    errors[fkey] = f"配置项「{label}」({fkey}) 必须为数字。"
                    continue
                try:
                    num = int(raw_val) if str(raw_val).strip().lstrip("-").isdigit() else float(raw_val)
                except (TypeError, ValueError):
                    errors[fkey] = f"配置项「{label}」({fkey}) 必须为数字。"
                    continue
                if field.get("min") is not None and num < field["min"]:
                    errors[fkey] = f"配置项「{label}」({fkey}) 不能小于 {field['min']}。"
                    continue
                if field.get("max") is not None and num > field["max"]:
                    errors[fkey] = f"配置项「{label}」({fkey}) 不能大于 {field['max']}。"
                    continue
                cleaned[fkey] = num
                continue

            text_val = "" if raw_val is None else str(raw_val).strip()
            if required and not text_val:
                errors[fkey] = f"配置项「{label}」({fkey}) 不能为空。"
                continue

            if ftype == "select" and text_val:
                options = field.get("options") or []
                allowed_vals = {
                    str(opt.get("value") if isinstance(opt, dict) else opt)
                    for opt in options
                }
                if allowed_vals and text_val not in allowed_vals:
                    errors[fkey] = (
                        f"配置项「{label}」({fkey}) 不支持取值 '{text_val}'，可选值: {', '.join(sorted(allowed_vals))}"
                    )
                    continue

            cleaned[fkey] = text_val

        if errors:
            raise AdapterConfigValidationError(errors)

        return self.validate_custom_config(mode_key, cleaned)

    def get_metadata(self) -> dict[str, Any]:
        """Self-describing metadata used by the API, contract tests, and frontend catalog/forms."""
        auth_modes = self.supported_auth_modes()
        default_auth = self.default_auth_mode
        if not any(str(m.get("key") or "") == default_auth for m in auth_modes) and auth_modes:
            default_auth = str(auth_modes[0].get("key") or "token_header")
        return {
            "adapter_type": self.adapter_type,
            "display_name": self.display_name or self.adapter_type,
            "description": self.description,
            "category": self.category,
            "icon_key": self.icon_key,
            "accent_color": self.accent_color,
            "version": self.version,
            "source": self.source,
            "capabilities": list(self.capabilities),
            "default_auth_mode": default_auth,
            "auth_modes": auth_modes,
            "config_schema": self.config_schema(),
            "sample_headers": self.sample_headers(),
            "default_mapping": self.default_mapping(),
            "sample_payload": self.sample_payload(),
        }

    @abstractmethod
    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """Split a raw webhook payload into a list of single-event dictionaries."""

    @abstractmethod
    def default_mapping(self) -> dict[str, Any]:
        """Return out-of-the-box JMESPath & severity/status mapping config."""

    @abstractmethod
    def sample_payload(self) -> dict[str, Any]:
        """Return a realistic sample webhook payload for the online Dry-Run Debugger."""

    def verify_builtin_signature(self, request, integration, raw_secret: str) -> bool:
        """Reusable verification for the 4 platform built-in auth modes."""
        auth_mode = integration.auth_mode
        if auth_mode == "none":
            return True

        if auth_mode == "token_header":
            token = request.headers.get("X-BubuSentry-Token") or ""
            if not token:
                auth_header = request.headers.get("Authorization", "")
                if auth_header.lower().startswith("bearer "):
                    token = auth_header[7:].strip()
            return verify_token_constant_time(token, raw_secret)

        if auth_mode == "token_query":
            token = request.query_params.get("token") or request.GET.get("token") or ""
            return verify_token_constant_time(token, raw_secret)

        if auth_mode == "hmac_sha256":
            sig = (
                request.headers.get("X-BubuSentry-Signature")
                or request.headers.get("X-Hub-Signature-256")
                or ""
            )
            return verify_hmac_sha256(request.body, raw_secret, sig)

        return False

    def verify_custom_auth(
        self,
        request,
        integration,
        raw_secret: str,
        auth_config: dict[str, Any],
    ) -> bool:
        """
        Override in subclasses declaring custom auth mode(s) in `supported_auth_modes()`.
        Fail-closed by default so unimplemented custom modes never silently downgrade.
        """
        return False

    def verify_signature(self, request, integration, raw_secret: str) -> bool:
        """
        Verify incoming webhook request authenticity according to `integration.auth_mode`.
        Strictly rejects any auth_mode not declared in `supported_auth_modes()` (fail-closed).
        """
        if self.get_auth_mode_spec(integration.auth_mode) is None:
            return False

        if integration.auth_mode in BUILTIN_AUTH_MODES:
            return self.verify_builtin_signature(request, integration, raw_secret)

        decrypted_cfg = (
            integration.get_decrypted_auth_config()
            if hasattr(integration, "get_decrypted_auth_config")
            else dict(getattr(integration, "auth_config", None) or {})
        )
        return self.verify_custom_auth(request, integration, raw_secret, decrypted_cfg)
