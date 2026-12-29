"""Full-lifecycle X-Request-Id tracing & Workspace API Key access audit middleware."""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)
import uuid


class RequestIdMiddleware:
    """Propagate incoming X-Request-Id, generate req_<hex>, and record Workspace API Key access logs."""

    HEADER_NAME = "X-Request-Id"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        t0 = time.monotonic()
        incoming = (request.META.get("HTTP_X_REQUEST_ID") or "").strip()[:64]
        req_id = incoming or f"req_{uuid.uuid4().hex[:16]}"
        request.request_id = req_id
        response = self.get_response(request)
        response[self.HEADER_NAME] = req_id

        api_key = getattr(request, "_bubusentry_api_key", None)
        if api_key is not None:
            try:
                from .authentication import _client_ip
                from .models import ApiKeyAccessLog

                latency_ms = int((time.monotonic() - t0) * 1000)
                audit_path = getattr(request, "_bubusentry_audit_path", None) or request.path or ""
                audit_detail = getattr(request, "_bubusentry_audit_detail", None)
                if not isinstance(audit_detail, dict):
                    audit_detail = {}
                ApiKeyAccessLog.objects.create(
                    workspace_id=api_key.workspace_id,
                    api_key_id=api_key.id,
                    method=str(request.method or "GET")[:12],
                    path=str(audit_path)[:255],
                    status_code=int(getattr(response, "status_code", 200)),
                    latency_ms=latency_ms,
                    client_ip=_client_ip(request),
                    request_id=req_id,
                    detail_json=audit_detail,
                )
            except Exception as exc:
                logger.warning("Failed to write ApiKeyAccessLog for path %s: %s", request.path, exc)
        return response
