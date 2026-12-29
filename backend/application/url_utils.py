"""Unified external Web & Ingest URL resolution (Zero Hardcoded localhost/domains)."""
from __future__ import annotations

import logging
from urllib.parse import urlparse

from django.conf import settings

logger = logging.getLogger(__name__)


def _normalize_origin(raw: str | None) -> str:
    val = (raw or "").strip().rstrip("/")
    if not val:
        return ""
    parsed = urlparse(val)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def get_web_base_url(request=None) -> str:
    """Resolve the BubuSentry Web console base URL without hardcoding localhost in business code.

    Precedence:
      1. SystemConfig `base.web_base_url` (admin-configurable in console)
      2. Django settings `BUBUSENTRY_WEB_BASE_URL` (env var)
      3. Current HTTP request Origin / Referer / Host (when available)
      4. Empty string (callers should omit or render relative hash path cleanly)
    """
    try:
        from application import dispatch

        cfg_url = _normalize_origin(dispatch.get_system_config_values("base.web_base_url"))
        if cfg_url:
            return cfg_url
    except Exception as exc:
        logger.debug("Unable to read base.web_base_url from system config: %s", exc)

    env_url = _normalize_origin(getattr(settings, "BUBUSENTRY_WEB_BASE_URL", ""))
    if env_url:
        return env_url

    if request is not None:
        meta = getattr(request, "META", {}) or {}
        for header in ("HTTP_ORIGIN", "HTTP_REFERER"):
            origin = _normalize_origin(meta.get(header))
            if origin:
                return origin
        try:
            abs_root = _normalize_origin(request.build_absolute_uri("/"))
            if abs_root:
                return abs_root
        except Exception as exc:
            logger.debug("Unable to derive absolute request origin: %s", exc)

    return ""


def build_web_url(hash_path: str = "", request=None) -> str:
    """Build a console deep link (e.g. `https://alert.corp.com/#/bubusentry/incidents?incident_id=1`)."""
    base = get_web_base_url(request=request)
    clean_path = (hash_path or "").strip()
    if clean_path and not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    if not base:
        return f"#{clean_path}" if clean_path else ""
    if not clean_path:
        return f"{base}/"
    return f"{base}/#{clean_path}"


def get_ingest_base_url() -> str:
    """Resolve configured external ingest base URL (`BUBUSENTRY_INGEST_BASE_URL`, stripped, no trailing slash)."""
    return (getattr(settings, "BUBUSENTRY_INGEST_BASE_URL", "") or "").strip().rstrip("/")


def build_ingest_url(path: str, request=None) -> str:
    """Build an external ingest endpoint URL using `BUBUSENTRY_INGEST_BASE_URL` or request origin (AGENTS Rule 6)."""
    clean_path = (path or "").strip()
    if clean_path and not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    base = get_ingest_base_url()
    if base:
        return f"{base}{clean_path}"
    if request is not None:
        return request.build_absolute_uri(clean_path)
    return clean_path
