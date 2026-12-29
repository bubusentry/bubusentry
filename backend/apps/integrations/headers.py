"""
Unified sanitized, case-insensitive HTTP headers contract shared across
IngestWebhookView, Dry-Run Debugger, and Celery pipeline execution (IN-03 / IN-04a).
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from apps.integrations.crypto import is_sensitive_header_name

# Headers always scrubbed before persistence or passing to adapter `split_events`
BASE_SENSITIVE_HEADER_KEYS = frozenset(
    {
        "authorization",
        "x-bubusentry-token",
        "x-bubusentry-signature",
        "x-hub-signature-256",
        "cookie",
        "set-cookie",
    }
)


class CaseInsensitiveHeaders(dict):
    """
    A JSON-serializable `dict` subclass offering case-insensitive header lookups
    (`headers.get("x-region-id")` and `headers["X-Region-Id"]` return identical values),
    ensuring Dry-Run previews and async Celery processing behave identically.
    """

    def __init__(self, initial: Mapping[str, Any] | None = None):
        super().__init__()
        self._lower_map: dict[str, str] = {}
        if initial:
            for k, v in initial.items():
                self[str(k)] = v

    def __setitem__(self, key: str, value: Any) -> None:
        skey = str(key)
        lkey = skey.lower()
        existing = self._lower_map.get(lkey)
        if existing is not None and existing != skey:
            super().__delitem__(existing)
        self._lower_map[lkey] = skey
        super().__setitem__(skey, value)

    def __getitem__(self, key: str) -> Any:
        actual = self._lower_map.get(str(key).lower())
        if actual is None:
            raise KeyError(key)
        return super().__getitem__(actual)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        return key.lower() in self._lower_map

    def __delitem__(self, key: str) -> None:
        actual = self._lower_map.pop(str(key).lower(), None)
        if actual is None:
            raise KeyError(key)
        super().__delitem__(actual)

    def get(self, key: str, default: Any = None) -> Any:
        actual = self._lower_map.get(str(key).lower())
        if actual is None:
            return default
        return super().__getitem__(actual)

    def pop(self, key: str, *args: Any) -> Any:
        actual = self._lower_map.pop(str(key).lower(), None)
        if actual is None:
            if args:
                return args[0]
            raise KeyError(key)
        return super().pop(actual)

    def copy(self) -> "CaseInsensitiveHeaders":
        return CaseInsensitiveHeaders(self)


def sanitize_adapter_headers(
    headers: Mapping[str, Any] | None,
    *,
    extra_sensitive_names: Iterable[str] | None = None,
) -> dict[str, str]:
    """
    Scrub all platform and adapter-declared sensitive headers to `***` and clamp values
    so credentials are never persisted in `RawEvent.headers` or re-exposed to parsers.
    """
    extra = {str(n).strip().lower() for n in (extra_sensitive_names or ()) if str(n).strip()}
    sanitized: dict[str, str] = {}
    for k, v in (headers or {}).items():
        sk = str(k)
        lk = sk.lower()
        if lk in BASE_SENSITIVE_HEADER_KEYS or lk in extra or is_sensitive_header_name(sk):
            sanitized[sk] = "***"
        else:
            sanitized[sk] = str(v)[:512]
    return sanitized


def prepare_adapter_headers(
    headers: Mapping[str, Any] | None,
    *,
    extra_sensitive_names: Iterable[str] | None = None,
) -> CaseInsensitiveHeaders:
    """Return a sanitized, case-insensitive header mapping for `adapter.split_events()`."""
    return CaseInsensitiveHeaders(
        sanitize_adapter_headers(headers, extra_sensitive_names=extra_sensitive_names)
    )
