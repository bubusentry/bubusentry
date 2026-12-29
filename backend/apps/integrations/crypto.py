"""Secret generation, at-rest encryption (Fernet), and constant-time verification."""
import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _get_fernet() -> Fernet:
    raw_key = getattr(settings, "BUBUSENTRY_SECRET_ENCRYPTION_KEY", "") or settings.SECRET_KEY
    digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


INTEGRATION_SECRET_PREFIX = "bs_sec_"
ACCEPTED_INTEGRATION_SECRET_PREFIXES = ("bs_sec_", "ah_sec_")


def generate_integration_secret() -> str:
    return f"{INTEGRATION_SECRET_PREFIX}{secrets.token_urlsafe(24)}"


def hash_secret(raw_secret: str) -> str:
    return hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()


def encrypt_secret(raw_secret: str) -> str:
    return _get_fernet().encrypt(raw_secret.encode("utf-8")).decode("utf-8")


def decrypt_secret(encrypted_secret: str) -> str:
    if not encrypted_secret:
        return ""
    try:
        return _get_fernet().decrypt(encrypted_secret.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def mask_secret(raw_secret: str) -> str:
    if len(raw_secret) <= 12:
        return "****"
    return f"{raw_secret[:10]}...{raw_secret[-4:]}"


def sign_hmac_sha256(body_bytes: bytes, raw_secret: str) -> str:
    """Compute canonical `sha256=<hex>` HMAC-SHA256 signature for outbound webhooks (BE-P2-5)."""
    digest = hmac.new(
        raw_secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_hmac_sha256(body_bytes: bytes, raw_secret: str, signature_header: str) -> bool:
    """Verify HMAC-SHA256 signature (`sha256=<hex>` or raw `<hex>`)."""
    if not raw_secret or not signature_header:
        return False
    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:].strip()
    expected = hmac.new(
        raw_secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected.lower(), provided.lower())


def verify_token_constant_time(provided_token: str, raw_secret: str) -> bool:
    if not provided_token or not raw_secret:
        return False
    return hmac.compare_digest(provided_token.strip(), raw_secret)


_ENC_PREFIX = "enc::"
_SENSITIVE_HEADER_TOKENS = (
    "authorization",
    "token",
    "secret",
    "api-key",
    "apikey",
    "x-api-key",
    "cookie",
    "password",
    "credential",
)


def is_sensitive_header_name(header_name: str) -> bool:
    lk = str(header_name or "").strip().lower()
    return any(tok in lk for tok in _SENSITIVE_HEADER_TOKENS)


def mask_short_secret(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}****{val[-4:]}"


def encrypt_headers_dict(new_headers, existing_headers=None, *, clear_header_keys=None):
    """Encrypt sensitive values inside a headers dict, preserving masked/blank secrets on edit unless explicitly cleared."""
    if not isinstance(new_headers, dict):
        return new_headers
    existing = existing_headers if isinstance(existing_headers, dict) else {}
    clear_lower = {str(ck).strip().lower() for ck in (clear_header_keys or ()) if str(ck).strip()}
    out = {}
    for k, v in new_headers.items():
        if str(k).strip().lower() in clear_lower:
            continue
        if not is_sensitive_header_name(k):
            out[k] = v
            continue
        if not isinstance(v, str):
            out[k] = v
            continue
        if v.startswith(_ENC_PREFIX):
            out[k] = v
            continue
        if (v == "" or "****" in v) and k in existing:
            out[k] = existing[k]
            continue
        out[k] = (_ENC_PREFIX + encrypt_secret(v)) if v else ""
    return out


def decrypt_headers_dict(stored_headers):
    """Decrypt any `enc::` header values inside a `headers` / `extra_headers` dict."""
    if not isinstance(stored_headers, dict):
        return stored_headers
    out = {}
    for k, v in stored_headers.items():
        if isinstance(v, str) and v.startswith(_ENC_PREFIX):
            out[k] = decrypt_secret(v[len(_ENC_PREFIX) :])
        else:
            out[k] = v
    return out


def mask_headers_dict(stored_headers):
    """Decrypt then mask sensitive header values for safe API serialization."""
    decrypted = decrypt_headers_dict(stored_headers)
    if not isinstance(decrypted, dict):
        return decrypted
    out = {}
    for k, v in decrypted.items():
        if is_sensitive_header_name(k) and isinstance(v, str) and v:
            out[k] = mask_short_secret(v)
        else:
            out[k] = v
    return out
