"""
Unified Fernet secret encryption, masking, edit-preservation, and header sanitization (AGENTS.md Rule 8).
All plugin/connector config crypto modules delegate to these shared helpers while keeping their own
domain-specific sensitive key lists.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlsplit

from apps.integrations.crypto import (
    decrypt_headers_dict,
    decrypt_secret,
    encrypt_headers_dict,
    encrypt_secret,
    is_sensitive_header_name,
    mask_headers_dict,
    sign_hmac_sha256,
)

logger = logging.getLogger(__name__)
ENC_PREFIX = "enc::"
HEADER_DICT_KEYS = ("headers", "extra_headers", "custom_headers")


def encrypt_prefixed_secret(raw_secret: str) -> str:
    """Encrypt a standalone secret with `enc::` prefix (idempotent if already prefixed)."""
    if not raw_secret:
        return ""
    if raw_secret.startswith(ENC_PREFIX):
        return raw_secret
    return ENC_PREFIX + encrypt_secret(raw_secret)


def decrypt_prefixed_secret(stored_secret: str) -> str:
    """Decrypt a standalone secret stored with or without `enc::` prefix."""
    if not stored_secret:
        return ""
    if stored_secret.startswith(ENC_PREFIX):
        return decrypt_secret(stored_secret[len(ENC_PREFIX) :])
    return decrypt_secret(stored_secret)


def mask_secret_value(val: str) -> str:
    """Mask a secret string preserving at most 4 prefix/suffix chars when length > 8."""
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}****{val[-4:]}"


def encrypt_config_dict(
    new_config: dict[str, Any] | None,
    *,
    sensitive_keys: Iterable[str],
    header_keys: Iterable[str] | None = None,
    existing_config: dict[str, Any] | None = None,
    preserve_empty: bool = True,
    clear_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """
    Encrypt sensitive string fields with `enc::` prefix before saving to DB:
      - Omitted keys preserve existing ciphertext.
      - Masked placeholder strings (`****`) preserve existing ciphertext.
      - Empty strings preserve existing ciphertext when `preserve_empty=True` unless key is in `clear_keys`.
      - Nested header dicts (default + plugin-declared `header_keys`) are encrypted, preserved, and
        explicitly clearable via `clear_keys` (`"<hkey>"` or `"<hkey>.<HeaderName>"`).
    """
    result = dict(new_config or {})
    existing = existing_config or {}
    clear_set = set(clear_keys or ())
    effective_header_keys = set(HEADER_DICT_KEYS) | set(header_keys or ())

    for key in set(sensitive_keys):
        if key in clear_set:
            result[key] = ""
            continue
        if key not in result:
            if key in existing:
                result[key] = existing[key]
            continue
        val = result.get(key)
        if val == "":
            if preserve_empty and key in existing:
                result[key] = existing[key]
            else:
                result[key] = ""
            continue
        if not val or not isinstance(val, str):
            continue
        if val.startswith(ENC_PREFIX):
            continue
        if "****" in val and key in existing:
            result[key] = existing[key]
            continue
        result[key] = ENC_PREFIX + encrypt_secret(val)

    for hkey in effective_header_keys:
        if hkey in clear_set:
            result[hkey] = {}
            continue
        nested_clears = {
            ck.split(".", 1)[1]
            for ck in clear_set
            if ck.startswith(f"{hkey}.") and len(ck.split(".", 1)[1].strip()) > 0
        }
        if hkey not in result:
            if hkey in existing:
                if nested_clears and isinstance(existing[hkey], dict):
                    # Explicit nested clear takes precedence even when the caller omitted `hkey` (S1-A)
                    result[hkey] = encrypt_headers_dict(
                        existing[hkey],
                        existing[hkey],
                        clear_header_keys=nested_clears,
                    )
                else:
                    result[hkey] = existing[hkey]
            continue
        if isinstance(result[hkey], dict):
            result[hkey] = encrypt_headers_dict(
                result[hkey],
                existing.get(hkey),
                clear_header_keys=nested_clears or None,
            )
    return result


def decrypt_config_dict(
    stored_config: dict[str, Any] | None,
    *,
    header_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Decrypt all `enc::` string fields and nested header dicts in a stored config dict."""
    effective_header_keys = set(HEADER_DICT_KEYS) | set(header_keys or ())
    result = dict(stored_config or {})
    for key, val in list(result.items()):
        if isinstance(val, str) and val.startswith(ENC_PREFIX):
            result[key] = decrypt_secret(val[len(ENC_PREFIX) :])
        elif isinstance(val, dict) and (
            key in effective_header_keys
            or any(isinstance(v, str) and v.startswith(ENC_PREFIX) for v in val.values())
        ):
            result[key] = decrypt_headers_dict(val)
    return result


def mask_config_dict(
    stored_config: dict[str, Any] | None,
    *,
    sensitive_keys: Iterable[str],
    header_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Decrypt and return a safe API-display copy with all sensitive fields & auth headers masked."""
    effective_header_keys = set(HEADER_DICT_KEYS) | set(header_keys or ())
    decrypted = decrypt_config_dict(stored_config, header_keys=effective_header_keys)
    sensitive = set(sensitive_keys)
    masked: dict[str, Any] = {}
    for key, val in decrypted.items():
        if key in sensitive and isinstance(val, str) and val:
            masked[key] = mask_secret_value(val)
        elif key in effective_header_keys and isinstance(val, dict):
            masked[key] = mask_headers_dict(val)
        else:
            masked[key] = val
    return masked


def mask_request_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Mask sensitive HTTP request headers via canonical `is_sensitive_header_name` for logs (BE-P2-1)."""
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        if is_sensitive_header_name(str(k)):
            out[str(k)] = mask_secret_value(str(v))
        else:
            out[str(k)] = str(v)
    return out


def mask_sensitive_kv_dict(data: dict[str, Any] | None) -> dict[str, Any]:
    """Mask sensitive key-value pairs (form data / query params) via canonical sensitive-name detection."""
    out: dict[str, Any] = {}
    for k, v in (data or {}).items():
        if is_sensitive_header_name(str(k)):
            out[str(k)] = "****"
        else:
            out[str(k)] = v
    return out


_SECRET_TEXT_KEY_PATTERN = (
    r"access_token|refresh_token|corpsecret|corp_secret|app_secret|client_secret|"
    r"webhook_secret|signing_secret|encoding_aes_key|aes_key|api[_-]?key|webhook_key|"
    r"bot_token|response_code|secret|token|password|passwd|sig(?:nature)?|authorization"
)
_QUOTED_SECRET_KV_RE = re.compile(
    rf'(?i)(["\']?(?:{_SECRET_TEXT_KEY_PATTERN})["\']?\s*[:=]\s*)(["\'])([^"\'\r\n]+)(\2)'
)
_UNQUOTED_SECRET_KV_RE = re.compile(
    rf'(?i)((?:^|[?&;,\s{{(\[])["\']?(?:{_SECRET_TEXT_KEY_PATTERN})["\']?\s*[:=]\s*)([^\s&"\',;}}\]\)\r\n]+)'
)
_URL_QUERY_KEY_RE = re.compile(r'(?i)([?&](?:key|sign|sig|token|access_token|secret)=)([^\s&"\',;}\]\)\r\n]+)')
_URL_HOOK_PATH_RE = re.compile(
    r'(?i)(/(?:hook|hooks|webhook|webhooks)/)([^\s/?#&"\',;}\]\)\r\n]+)'
)
_URL_SLACK_SERVICES_RE = re.compile(
    r'(?i)(/services/[A-Za-z0-9]+/[A-Za-z0-9]+/)([^\s/?#&"\',;}\]\)\r\n]+)'
)
_URL_TELEGRAM_BOT_RE = re.compile(r'(?i)(/bot)(\d+:[^\s/?#&"\',;}\]\)\r\n]+)')
_XML_RESPONSE_CODE_RE = re.compile(r"(?i)(<ResponseCode>(?:<!\[CDATA\[)?)([^<\]]+)((?:\]\]>)?</ResponseCode>)")
_BEARER_SECRET_RE = re.compile(r'(?i)(Bearer\s+)([^\s"\',;}\]\)\r\n]+)')
_BUBU_KEY_PREFIX_RE = re.compile(r"\b(?:bs_live_|bs_sec_|ah_live_|ah_sec_)[A-Za-z0-9_\-]{8,}")
_SECRET_KEY_NAME_RE = re.compile(rf"(?i)^(?:{_SECRET_TEXT_KEY_PATTERN})$")
_SENSITIVE_KEY_SUBSTRING_RE = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|signing[_-]?key|aes[_-]?key|credential|auth_key|response_code)"
)


def is_sensitive_key_name(key: str | None) -> bool:
    """Unified check for whether a config/payload/header key represents a secret or credential."""
    ks = str(key or "").strip()
    if not ks:
        return False
    return bool(
        is_sensitive_header_name(ks)
        or _SECRET_KEY_NAME_RE.match(ks)
        or _SENSITIVE_KEY_SUBSTRING_RE.search(ks)
    )


def preserve_or_encrypt_secret(
    raw_value: Any,
    existing_value: Any = None,
    *,
    clear: bool = False,
) -> Any:
    """
    Encrypt a standalone sensitive config value while preserving existing ciphertext on blank/masked edits:
      - `clear=True` explicitly clears the value to `""`.
      - `None`, `""`, or masked placeholder containing `****` preserves `existing_value` (encrypting legacy
        plaintext if needed).
      - Already-encrypted `enc::` strings are preserved idempotently.
      - New non-empty plaintext strings are Fernet-encrypted with `enc::` prefix.
    """
    if clear:
        return ""
    existing_str = existing_value if isinstance(existing_value, str) else ""
    if raw_value is None or raw_value == "":
        if existing_str:
            return encrypt_prefixed_secret(existing_str)
        return raw_value
    if not isinstance(raw_value, str):
        return raw_value
    if raw_value.startswith(ENC_PREFIX):
        return raw_value
    if "****" in raw_value:
        if existing_str:
            return encrypt_prefixed_secret(existing_str)
        return ""
    return encrypt_prefixed_secret(raw_value)


def _parse_strict_bool(val: Any, field_name: str) -> bool:
    """Strictly validate boolean flags (reject string 'false'/'true' or numbers to avoid accidental clears)."""
    if val is None:
        return False
    if isinstance(val, bool):
        return val
    raise ValueError(f"字段 '{field_name}' 必须为布尔类型 (true/false)")


def _extract_stable_item_id(elem: Any) -> str | None:
    """Extract a stable item identifier (`key` or `id`) from a structured config list item."""
    if not isinstance(elem, dict):
        return None
    raw_key = elem.get("key")
    if isinstance(raw_key, str) and raw_key.strip():
        return f"key:{raw_key.strip()}"
    raw_id = elem.get("id")
    if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool) and str(raw_id).strip():
        return f"id:{str(raw_id).strip()}"
    return None


def _item_has_sensitive_fields(item: Any) -> bool:
    """Return True if a dict/list contains any sensitive key, sensitive KV entry, or `enc::` value."""
    if isinstance(item, dict):
        rec_key = item.get("key")
        if isinstance(rec_key, str) and is_sensitive_key_name(rec_key) and "value" in item:
            return True
        for k, v in item.items():
            if is_sensitive_key_name(str(k)):
                return True
            if isinstance(v, str) and v.startswith(ENC_PREFIX):
                return True
            if isinstance(v, (dict, list)) and _item_has_sensitive_fields(v):
                return True
        return False
    if isinstance(item, list):
        return any(_item_has_sensitive_fields(e) for e in item)
    return isinstance(item, str) and item.startswith(ENC_PREFIX)


def _encrypt_structured_config_item(
    item: Any,
    existing_item: Any = None,
    *,
    clear: bool = False,
) -> Any:
    """Encrypt sensitive fields inside a dict/list SystemConfig value (e.g. array config form_item_type=11)."""
    if isinstance(item, dict):
        existing_dict = existing_item if isinstance(existing_item, dict) else {}
        clear_val_flag = _parse_strict_bool(item.get("clear_value"), "clear_value") if "clear_value" in item else False
        clear_sec_flag = _parse_strict_bool(item.get("clear_secret"), "clear_secret") if "clear_secret" in item else False
        item_clear = bool(clear or clear_val_flag or clear_sec_flag)
        rec_key = item.get("key")
        rec_is_sensitive = isinstance(rec_key, str) and is_sensitive_key_name(rec_key)
        # Never inherit existing value across different keys/ids
        new_sid = _extract_stable_item_id(item)
        old_sid = _extract_stable_item_id(existing_dict)
        if new_sid is not None and old_sid != new_sid:
            existing_dict = {}
        out: dict[str, Any] = {}
        for k, v in item.items():
            if k in ("clear_value", "clear_secret"):
                continue
            ks = str(k)
            if (rec_is_sensitive and ks == "value") or is_sensitive_key_name(ks):
                if v is not None and not isinstance(v, str):
                    raise ValueError(f"敏感配置项 '{rec_key or ks}' 仅支持字符串值")
                if not item_clear and isinstance(v, str) and "****" in v and not existing_dict.get(k):
                    raise ValueError(f"敏感配置项 '{rec_key or ks}' 无法匹配原有凭证，拒绝以脱敏占位覆盖")
                out[k] = preserve_or_encrypt_secret(v, existing_dict.get(k), clear=item_clear)
            elif isinstance(v, (dict, list)):
                out[k] = _encrypt_structured_config_item(v, existing_dict.get(k), clear=item_clear)
            else:
                out[k] = v
        return out
    if isinstance(item, list):
        existing_list = existing_item if isinstance(existing_item, list) else []
        existing_by_id: dict[str, dict] = {}
        ambiguous_existing_ids: set[str] = set()
        for ex in existing_list:
            ex_sid = _extract_stable_item_id(ex)
            if ex_sid is None:
                continue
            if ex_sid in existing_by_id:
                ambiguous_existing_ids.add(ex_sid)
            else:
                existing_by_id[ex_sid] = ex

        seen_new_ids: set[str] = set()
        result_list = []
        for elem in item:
            sid = _extract_stable_item_id(elem)
            has_sens = _item_has_sensitive_fields(elem)
            if sid is not None:
                if sid in seen_new_ids:
                    label = elem.get("key") or elem.get("id")
                    raise ValueError(f"数组配置中存在重复的标识 '{label}'，请确保每个配置项的 key/id 唯一")
                seen_new_ids.add(sid)
            elif has_sens:
                raise ValueError("包含敏感字段的数组配置项必须提供唯一且非空的 key 或 id 标识，无法安全匹配原凭证")

            if sid is not None and sid in ambiguous_existing_ids and has_sens:
                # Allow admin repair if providing fresh non-masked plaintext or explicit clear;
                # reject any attempt to inherit via blank or masked placeholder when existing key is ambiguous.
                needs_inherit = False
                if isinstance(elem, dict):
                    el_clear = bool(clear or elem.get("clear_value") or elem.get("clear_secret"))
                    el_rk = elem.get("key")
                    el_rs = isinstance(el_rk, str) and is_sensitive_key_name(el_rk)
                    if not el_clear:
                        for fk, fv in elem.items():
                            if (el_rs and fk == "value") or is_sensitive_key_name(str(fk)):
                                if fv in (None, "") or (isinstance(fv, str) and "****" in fv):
                                    needs_inherit = True
                                    break
                if needs_inherit:
                    raise ValueError("原有数组配置存在重复标识，无法安全匹配原凭证，请提供唯一 key 与完整凭证值")
                ex_elem = None
            else:
                ex_elem = existing_by_id.get(sid) if sid is not None else None
            result_list.append(_encrypt_structured_config_item(elem, ex_elem, clear=clear))
        return result_list
    return item


def encrypt_system_config_value(
    key: str | None,
    parent_id: Any,
    raw_value: Any,
    existing_value: Any = None,
    *,
    form_item_type: int | None = None,
    clear: bool = False,
) -> Any:
    """
    Unified SystemConfig value encryption & type validation across scalar, array (form_item_type=11), and dict items.
    Raises ValueError when an unsupported structured value is supplied for a scalar sensitive key.
    """
    is_array_type = form_item_type == 11
    is_scalar_sensitive = (
        parent_id is not None
        and is_sensitive_key_name(key)
        and not is_array_type
    )

    if is_scalar_sensitive:
        if clear:
            return ""
        if isinstance(raw_value, (dict, list)):
            raise ValueError(f"敏感配置项 '{key}' 仅支持字符串值，不支持对象或数组")
        if raw_value is not None and not isinstance(raw_value, str):
            raise ValueError(f"敏感配置项 '{key}' 仅支持字符串值")
        return preserve_or_encrypt_secret(raw_value, existing_value, clear=False)

    if isinstance(raw_value, (list, dict)):
        return _encrypt_structured_config_item(raw_value, existing_value, clear=clear)

    # Preserve protection if existing value was already encrypted even if key was not matched
    if isinstance(existing_value, str) and existing_value.startswith(ENC_PREFIX):
        if isinstance(raw_value, (dict, list)):
            raise ValueError(f"敏感配置项 '{key}' 仅支持字符串值")
        return preserve_or_encrypt_secret(raw_value, existing_value, clear=clear)

    return raw_value


def decrypt_system_config_value(stored_value: Any) -> Any:
    """Recursively decrypt `enc::` strings inside a SystemConfig scalar, list, or dict value."""
    if isinstance(stored_value, str):
        if stored_value.startswith(ENC_PREFIX):
            return decrypt_prefixed_secret(stored_value)
        return stored_value
    if isinstance(stored_value, list):
        return [decrypt_system_config_value(item) for item in stored_value]
    if isinstance(stored_value, dict):
        return {k: decrypt_system_config_value(v) for k, v in stored_value.items()}
    return stored_value


def _mask_structured_config_item(item: Any) -> tuple[Any, bool]:
    """Recursively mask sensitive fields inside list/dict SystemConfig values. Returns (masked, contains_sensitive)."""
    if isinstance(item, dict):
        rec_key = item.get("key")
        rec_is_sensitive = isinstance(rec_key, str) and is_sensitive_key_name(rec_key)
        contains_sens = rec_is_sensitive
        out: dict[str, Any] = {}
        for k, v in item.items():
            ks = str(k)
            is_enc = isinstance(v, str) and v.startswith(ENC_PREFIX)
            if (rec_is_sensitive and ks == "value") or is_sensitive_key_name(ks) or is_enc:
                contains_sens = True
                if v in (None, ""):
                    out[k] = ""
                elif isinstance(v, str):
                    plain = decrypt_prefixed_secret(v) if is_enc else v
                    out[k] = mask_secret_value(plain) if plain else ""
                else:
                    out[k] = "****"
            elif isinstance(v, (dict, list)):
                masked_sub, sub_sens = _mask_structured_config_item(v)
                out[k] = masked_sub
                contains_sens = contains_sens or sub_sens
            else:
                out[k] = v
        return out, contains_sens
    if isinstance(item, list):
        masked_list = []
        any_sens = False
        for elem in item:
            m_elem, s_elem = _mask_structured_config_item(elem)
            masked_list.append(m_elem)
            any_sens = any_sens or s_elem
        return masked_list, any_sens
    if isinstance(item, str) and item.startswith(ENC_PREFIX):
        plain = decrypt_prefixed_secret(item)
        return (mask_secret_value(plain) if plain else ""), True
    return item, False


def mask_system_config_value(
    key: str | None,
    parent_id: Any,
    stored_value: Any,
    *,
    form_item_type: int | None = None,
) -> tuple[Any, bool, bool]:
    """
    Return `(masked_value, is_sensitive, has_value)` for safe admin API serialization.
    Handles scalar sensitive keys, legacy non-string values written to sensitive keys,
    and structured array/dict configs containing nested sensitive entries.
    """
    is_array_type = form_item_type == 11
    scalar_sensitive = (
        (parent_id is not None and is_sensitive_key_name(key) and not is_array_type)
        or (isinstance(stored_value, str) and stored_value.startswith(ENC_PREFIX))
    )
    if scalar_sensitive:
        if stored_value in (None, ""):
            return "", True, False
        if isinstance(stored_value, str):
            plain = decrypt_prefixed_secret(stored_value) if stored_value.startswith(ENC_PREFIX) else stored_value
            return (mask_secret_value(plain) if plain else ""), True, bool(plain)
        # Defense-in-depth for legacy non-string values stored under a sensitive key
        return "****", True, bool(stored_value)

    if isinstance(stored_value, (list, dict)):
        masked, contains_sens = _mask_structured_config_item(stored_value)
        return masked, contains_sens, bool(stored_value)

    return stored_value, False, bool(stored_value)


def extract_secret_tokens_from_config(
    config: dict[str, Any] | None,
    sensitive_keys: Iterable[str],
) -> list[str]:
    """
    Extract exact sensitive string values and embedded URL query/path secret tokens from a decrypted
    channel/connector config so common scrubbing can redact them regardless of vendor URL format (WR-05).
    """
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        clean = val.strip()
        if len(clean) >= 4 and clean not in seen:
            seen.add(clean)
            tokens.append(clean)

    cfg = config or {}
    sens = set(sensitive_keys or ())
    for k, raw in cfg.items():
        if isinstance(raw, dict) and (k in HEADER_DICT_KEYS or is_sensitive_header_name(str(k))):
            for hk, hv in raw.items():
                if isinstance(hv, str) and (is_sensitive_header_name(str(hk)) or k in sens):
                    _add(hv)
                    if hv.lower().startswith("bearer "):
                        _add(hv.split(None, 1)[1])
            continue
        if k not in sens and not is_sensitive_header_name(str(k)):
            continue
        if not isinstance(raw, str) or not raw.strip():
            continue
        val = raw.strip()
        _add(val)
        if val.lower().startswith("bearer "):
            _add(val.split(None, 1)[1])
        if "://" in val:
            try:
                parsed = urlsplit(val)
                if parsed.query:
                    _add(parsed.query)
                    for _qk, qv in parse_qsl(parsed.query, keep_blank_values=False):
                        _add(qv)
                if parsed.path:
                    path_lower = parsed.path.lower()
                    if any(
                        seg in path_lower
                        for seg in ("/hook/", "/hooks/", "/webhook/", "/webhooks/", "/services/", "/bot")
                    ):
                        last_seg = parsed.path.rstrip("/").rsplit("/", 1)[-1]
                        if last_seg:
                            _add(last_seg)
                        if "/bot" in path_lower:
                            for seg in parsed.path.split("/"):
                                if seg.lower().startswith("bot") and ":" in seg:
                                    _add(seg[3:])
            except Exception:
                logger.debug("Skipping malformed URL while extracting secret tokens", exc_info=True)

    tokens.sort(key=len, reverse=True)
    return tokens


def sanitize_secret_text(
    value: Any,
    *,
    max_len: int | None = None,
    extra_secrets: Iterable[str] | None = None,
) -> str:
    """
    Scrub credentials from arbitrary error strings, HTTP responses, URL query/path tokens,
    headers, JSON payloads, and Python dict representations before DB persistence or API output (WR-05).
    """
    if isinstance(value, dict):
        value = sanitize_secret_obj(value, extra_secrets=extra_secrets)
    raw = str(value or "").strip()
    if not raw:
        return ""
    scrubbed = raw
    if extra_secrets:
        ordered = sorted(
            {str(s).strip() for s in extra_secrets if s and len(str(s).strip()) >= 4},
            key=len,
            reverse=True,
        )
        for tok in ordered:
            if tok in scrubbed:
                scrubbed = scrubbed.replace(tok, "****")
    scrubbed = _BEARER_SECRET_RE.sub(r"\1****", scrubbed)
    scrubbed = _BUBU_KEY_PREFIX_RE.sub("****", scrubbed)
    scrubbed = _URL_QUERY_KEY_RE.sub(r"\1****", scrubbed)
    scrubbed = _URL_HOOK_PATH_RE.sub(r"\1****", scrubbed)
    scrubbed = _URL_SLACK_SERVICES_RE.sub(r"\1****", scrubbed)
    scrubbed = _URL_TELEGRAM_BOT_RE.sub(r"\1****", scrubbed)
    scrubbed = _QUOTED_SECRET_KV_RE.sub(r"\1\2****\4", scrubbed)
    scrubbed = _UNQUOTED_SECRET_KV_RE.sub(r"\1****", scrubbed)
    scrubbed = _XML_RESPONSE_CODE_RE.sub(r"\1****\3", scrubbed)
    if max_len is not None and max_len > 0:
        return scrubbed[:max_len]
    return scrubbed


def sanitize_secret_obj(obj: Any, *, extra_secrets: Iterable[str] | None = None) -> Any:
    """Recursively scrub sensitive values inside dicts/lists/strings before persisting or exposing logs."""
    if isinstance(obj, dict):
        # Detect key-value config record shape: {"key": "default_password", "value": "<secret>"}
        record_key = obj.get("key")
        record_is_sensitive = isinstance(record_key, str) and is_sensitive_key_name(record_key)
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if is_sensitive_key_name(ks) or (record_is_sensitive and ks == "value"):
                cleaned[ks] = "****" if v not in (None, "") else v
            else:
                cleaned[ks] = sanitize_secret_obj(v, extra_secrets=extra_secrets)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_secret_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, str):
        if obj.startswith(ENC_PREFIX):
            return "****"
        return sanitize_secret_text(obj, extra_secrets=extra_secrets)
    return obj
