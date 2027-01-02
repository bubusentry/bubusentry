"""DRF authentication class for Workspace-scoped Access Keys (X-BubuSentry-Api-Key / Bearer bs_live_... or legacy ah_live_...)."""
from __future__ import annotations

import time

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import authentication, exceptions, permissions

from .models import ACCEPTED_API_KEY_PREFIXES, WorkspaceApiKey, hash_api_key

User = get_user_model()


def _extract_raw_api_key(request) -> str | None:
    hdr = (request.META.get("HTTP_X_BUBUSENTRY_API_KEY") or "").strip()
    if hdr:
        return hdr
    auth_hdr = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
    if not auth_hdr:
        return None
    parts = auth_hdr.split(" ", 1)
    if len(parts) == 2:
        scheme, token = parts[0].strip().lower(), parts[1].strip()
        if scheme == "apikey":
            return token
        if scheme == "bearer" and token.startswith(ACCEPTED_API_KEY_PREFIXES):
            return token
    return None


def _required_scope_for_request(request) -> str | None:
    """Resolve required AK scope for `/api/v1/*` routes; fail-closed for unknown routes & forbid global admin routes."""
    path = request.path or ""
    is_read = request.method in permissions.SAFE_METHODS

    if path.startswith(("/api/system/", "/api/v1/identity/")):
        return "__forbidden__"
    if not path.startswith("/api/v1/"):
        return None
    if path.startswith(("/api/v1/ingest/", "/api/v1/callbacks/", "/api/v1/public/", "/api/v1/heartbeats/ping/", "/api/v1/openplatform/mcp/")):
        return None

    if path.startswith("/api/v1/alerts/"):
        return "alerts:read" if is_read else "alerts:write"
    if path.startswith("/api/v1/incidents/insight-config/"):
        return "config:read" if is_read else "config:write"
    if path.startswith("/api/v1/incidents/"):
        return "incidents:read" if is_read else "incidents:write"
    if path.startswith("/api/v1/postmortems/") or path.startswith("/api/v1/postmortem-actions/"):
        return "incidents:read" if is_read else "incidents:write"
    if path.startswith("/api/v1/aiops/runs/") or path.startswith("/api/v1/aiops/runbooks/"):
        return "incidents:read" if is_read else "incidents:write"
    if path.startswith("/api/v1/aiops/"):
        return "config:read" if is_read else "config:write"
    if path.startswith("/api/v1/changes/"):
        return "changes:read" if is_read else "changes:write"
    if path.startswith("/api/v1/silences/"):
        return "silences:read" if is_read else "silences:write"
    if path.startswith("/api/v1/oncall/"):
        return "oncall:read" if is_read else "oncall:write"
    if path.startswith("/api/v1/status-pages/"):
        return "statuspage:read" if is_read else "statuspage:write"
    if path.startswith("/api/v1/analytics/"):
        return "analytics:read" if is_read else "config:write"
    if path.startswith("/api/v1/integrations/"):
        return "integrations:read" if is_read else "config:write"
    if path.startswith("/api/v1/workspaces/my-permissions/"):
        return None
    if path.startswith(
        ("/api/v1/workspaces/available-users/", "/api/v1/workspaces/org-directory/", "/api/v1/workspaces/saved-views/")
    ):
        return "config:read" if is_read else "config:write"
    if path.startswith("/api/v1/workspaces/"):
        return None if is_read else "config:write"
    if path.startswith(
        (
            "/api/v1/inhibits/",
            "/api/v1/drop-rules/",
            "/api/v1/heartbeats/",
            "/api/v1/topology-graphs/",
            "/api/v1/topology-edges/",
            "/api/v1/enrichments/",
            "/api/v1/routing-rules/",
            "/api/v1/notifications/",
            "/api/v1/openplatform/",
            "/api/v1/workflows/",
        )
    ):
        return "config:read" if is_read else "config:write"
    # Fail-closed default for any future `/api/v1/*` route so new modules never bypass AK scope checks
    return "config:read" if is_read else "config:write"


def _scope_satisfied(granted_scopes: list[str], required: str | None) -> bool:
    if required is None:
        return True
    if required == "__forbidden__":
        return False
    granted = set(granted_scopes or [])
    if "*" in granted or required in granted:
        return True
    # Write scope implies corresponding read scope; config:write remains backward-compatible superset
    implied_by = {
        "alerts:read": {"alerts:write"},
        "incidents:read": {"incidents:write"},
        "changes:read": {"changes:write"},
        "silences:read": {"silences:write"},
        "oncall:read": {"oncall:write", "config:write"},
        "oncall:write": {"config:write"},
        "statuspage:read": {"statuspage:write", "config:write"},
        "statuspage:write": {"config:write"},
        "integrations:read": {"config:write"},
        "config:read": {"config:write"},
    }
    return bool(granted.intersection(implied_by.get(required, set())))


def _cache_incr_window(key: str, ttl: int) -> int:
    """Atomic-safe counter increment compatible with both RedisCache and LocMemCache."""
    try:
        if cache.add(key, 1, timeout=ttl):
            return 1
        return int(cache.incr(key))
    except Exception:
        cur = int(cache.get(key) or 0) + 1
        cache.set(key, cur, timeout=ttl)
        return cur


def _enforce_api_key_rate_limit(api_key: WorkspaceApiKey) -> None:
    """Enforce per-AK configurable burst (per-sec) and sustained (per-min) rate limits."""
    now_ts = time.time()
    burst_limit = int(getattr(api_key, "burst_limit_per_sec", 0) or 0)
    if burst_limit > 0:
        sec_bucket = int(now_ts)
        cnt = _cache_incr_window(f"ah:ak:rl:s:{api_key.id}:{sec_bucket}", ttl=3)
        if cnt > burst_limit:
            raise exceptions.Throttled(
                wait=1,
                detail=f"超出当前 API 密钥每秒突发限流上限（{burst_limit} 次/秒），请稍后重试。",
            )

    min_limit = int(getattr(api_key, "rate_limit_per_min", 0) or 0)
    if min_limit > 0:
        min_bucket = int(now_ts // 60)
        cnt = _cache_incr_window(f"ah:ak:rl:m:{api_key.id}:{min_bucket}", ttl=65)
        if cnt > min_limit:
            wait_sec = max(1, 60 - int(now_ts % 60))
            raise exceptions.Throttled(
                wait=wait_sec,
                detail=f"超出当前 API 密钥每分钟限流配额（{min_limit} 次/分钟），请在 {wait_sec} 秒后重试。",
            )


def _client_ip(request) -> str:
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()[:64]
    return (request.META.get("REMOTE_ADDR") or "").strip()[:64]


class WorkspaceApiKeyAuthentication(authentication.BaseAuthentication):
    """
    Authenticate requests carrying `X-BubuSentry-Api-Key: bs_live_...` (or `Authorization: Bearer bs_live_...`, with backward compatibility for legacy `ah_live_...` keys).
    Enforces:
      - SHA-256 hash lookup + active/expiry validation
      - Strict workspace pinning (blocks cross-workspace header tampering with 403)
      - Granular scope enforcement per resource & HTTP method
    """

    keyword = "ApiKey"

    def authenticate(self, request):
        raw_key = _extract_raw_api_key(request)
        if not raw_key:
            return None

        digest = hash_api_key(raw_key)
        api_key = (
            WorkspaceApiKey.objects.select_related("workspace", "created_by")
            .filter(key_hash=digest)
            .first()
        )
        if not api_key or not api_key.is_active:
            raise exceptions.AuthenticationFailed("无效或已停用的 API 密钥。")
        if api_key.is_expired:
            raise exceptions.AuthenticationFailed("该 API 密钥已过期，请轮换或重新签发。")

        # Attach early onto raw Django HttpRequest so RequestIdMiddleware records 403/429 access logs too
        raw_django_req = getattr(request, "_request", request)
        raw_django_req._bubusentry_api_key = api_key
        request.api_key = api_key

        # Enforce per-AK configurable rate limits (HTTP 429 + Retry-After)
        _enforce_api_key_rate_limit(api_key)

        # Enforce strict workspace boundary
        explicit_ws = (
            request.META.get("HTTP_X_WORKSPACE_ID")
            or request.GET.get("workspace_id")
            or ""
        ).strip()
        if explicit_ws and str(explicit_ws) != str(api_key.workspace_id):
            raise exceptions.PermissionDenied("该 API 密钥仅限访问其所属协作空间。")
        request.META["HTTP_X_WORKSPACE_ID"] = str(api_key.workspace_id)

        # Enforce granular API scope
        required_scope = _required_scope_for_request(request)
        if required_scope == "__forbidden__":
            raise exceptions.PermissionDenied("协作空间 API 密钥无权访问系统管理接口。")
        if not _scope_satisfied(api_key.scopes or [], required_scope):
            raise exceptions.PermissionDenied(
                f"当前 API 密钥缺少所需权限范围（需要: {required_scope}）。"
            )

        # Resolve actor User instance (prefer creator, fallback to first active user) without mutating DB
        principal = api_key.created_by
        if principal is None:
            principal = User.objects.filter(is_active=True).order_by("id").first()
        if principal is None:
            raise exceptions.AuthenticationFailed("API 密钥关联的系统主体不存在。")

        # Attach in-memory AK context so grants.py / policy.py strictly cap workspace & role
        principal._bubusentry_api_key = api_key
        request.api_key = api_key

        # Update last_used_at (lightweight throttle: at most once per 60s)
        now = timezone.now()
        if not api_key.last_used_at or (now - api_key.last_used_at).total_seconds() >= 60:
            WorkspaceApiKey.objects.filter(pk=api_key.pk).update(
                last_used_at=now,
                last_used_ip=_client_ip(request),
            )

        return (principal, api_key)

    def authenticate_header(self, request):
        return 'ApiKey realm="BubuSentry OpenAPI"'
