"""ASGI Server-Sent Events (SSE) endpoint for real-time alert console streaming."""
from asgiref.sync import sync_to_async
from django.http import JsonResponse, StreamingHttpResponse
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import has_workspace_role

from .broadcaster import subscribe_workspace_events


def _authenticate_sse_request(request):
    """
    Authenticate SSE request using Authorization header (`JWT <token>` / `Bearer <token>`)
    or optional `?token=` fallback, and verify workspace membership.
    """
    jwt_auth = JWTAuthentication()
    auth_header = request.headers.get("Authorization", "")
    raw_token = None
    if auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() in ("jwt", "bearer"):
            raw_token = parts[1]
    if not raw_token:
        raw_token = request.GET.get("token", "").strip()
    if not raw_token:
        return None, None, ("Authentication credentials were not provided.", 401)

    try:
        validated = jwt_auth.get_validated_token(raw_token)
        user = jwt_auth.get_user(validated)
    except (InvalidToken, TokenError, Exception):
        return None, None, ("Invalid or expired JWT token.", 401)

    ws_raw = request.headers.get("X-Workspace-Id") or request.GET.get("workspace_id")
    if not ws_raw:
        return user, None, ("X-Workspace-Id header or workspace_id query parameter is required.", 400)
    try:
        workspace_id = int(ws_raw)
    except (TypeError, ValueError):
        return user, None, ("Invalid workspace_id.", 400)

    if not has_workspace_role(user, workspace_id, WorkspaceRole.VIEWER):
        return user, None, ("You do not have permission to subscribe to this workspace.", 403)

    return user, workspace_id, None


async def alert_sse_stream_view(request):
    """
    GET /api/v1/alerts/stream/
    Streams real-time alert events (alert.created / alert.updated / alert.resolved / alerts.batch_closed)
    scoped strictly to the authenticated user's active workspace.
    """
    if request.method != "GET":
        return JsonResponse({"detail": "Method not allowed."}, status=405)

    _, workspace_id, error = await sync_to_async(_authenticate_sse_request)(request)
    if error is not None:
        msg, code = error
        return JsonResponse({"detail": msg}, status=code)

    response = StreamingHttpResponse(
        subscribe_workspace_events(workspace_id),
        content_type="text/event-stream; charset=utf-8",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
