"""DRF thin view for Workspace Configuration Health Check (S20-02)."""
from __future__ import annotations

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.workspace.models import Workspace, WorkspaceRole
from apps.workspace.permissions import WorkspaceRolePermission, resolve_workspace_id

from .config_health import HEALTH_DOMAINS, evaluate_workspace_config_health


class PipelineConfigHealthView(APIView):
    """
    Pure read-only workspace configuration health check (`GET /api/v1/pipeline/config-health/`).
    Accessible to all workspace members (`VIEWER+`) with strict tenant boundary enforcement,
    zero side effects, and zero secret/external-ID exposure.
    """

    permission_classes = [permissions.IsAuthenticated, WorkspaceRolePermission]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.VIEWER
    api_key_read_scopes = ("config:read",)
    api_key_write_scopes = ("config:read",)

    @extend_schema(
        summary="协作空间配置健康体检（6 项确定性检查，纯只读无副作用）",
        parameters=[
            OpenApiParameter(
                name="domain",
                type=str,
                required=False,
                description="按业务域过滤（可选：routing / oncall / notifications / integrations）",
            ),
        ],
    )
    def get(self, request):
        ws_id = resolve_workspace_id(request, self)
        if not ws_id:
            return Response({"detail": "缺少 workspace_id 参数或请求头。"}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.filter(pk=ws_id).first()
        if workspace is None:
            return Response({"detail": "目标协作空间不存在。"}, status=status.HTTP_404_NOT_FOUND)

        raw_domain = str(request.query_params.get("domain") or "").strip().lower()
        domain: str | None = None
        if raw_domain:
            if raw_domain not in HEALTH_DOMAINS:
                return Response(
                    {"domain": [f"不支持的体检域「{raw_domain}」，可选值：{', '.join(HEALTH_DOMAINS)}。"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            domain = raw_domain

        is_api_key = getattr(request.user, "_bubusentry_api_key", None) is not None
        current_uid = None if is_api_key else getattr(request.user, "id", None)
        result = evaluate_workspace_config_health(workspace, domain=domain, current_user_id=current_uid)
        return Response(result, status=status.HTTP_200_OK)
