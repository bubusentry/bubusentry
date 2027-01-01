import logging

from django.db import transaction
from django.http import QueryDict
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import RawEvent, RawEventStatus
from apps.pipeline.locks import sqlite_write_lock
from apps.pipeline.rate_limit import check_ingest_rate_limit
from apps.pipeline.tasks import process_raw_event
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, has_workspace_role

from .adapters import adapter_registry, list_adapters_metadata
from .headers import sanitize_adapter_headers
from .models import Integration
from .serializers import (
    DryRunRequestSerializer,
    IntegrationSerializer,
    RawEventSerializer,
    build_integration_webhook_url,
    mask_integration_auth_config,
)
from .services import run_mapping_pipeline

logger = logging.getLogger(__name__)


class IntegrationViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Manage multi-source alert Integrations + Dry-Run Debugger + Secret Rotation."""

    queryset = Integration.objects.select_related("workspace").all()
    serializer_class = IntegrationSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("adapter_type", "auth_mode", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("created_at", "name", "adapter_type")

    @extend_schema(summary="列出全部内置告警源适配器及默认映射模板与测试样本")
    @action(
        detail=False,
        methods=["get"],
        url_path="adapters",
        permission_classes=[permissions.IsAuthenticated],
    )
    def adapters(self, request):
        return Response({"adapters": list_adapters_metadata()})

    @extend_schema(summary="轮换或自定义接入源密钥与 Webhook 地址（仅本次响应返回明文密钥）")
    @action(detail=True, methods=["post"], url_path="rotate-secret")
    def rotate_secret(self, request, pk=None):
        integration = self.get_object()
        custom_secret = (request.data.get("secret") or "").strip() if isinstance(request.data, dict) else ""
        patch_data = {}
        if isinstance(request.data, dict):
            if "webhook_url" in request.data and request.data.get("webhook_url") is not None:
                patch_data["webhook_url"] = request.data.get("webhook_url")
            if "integration_key" in request.data and request.data.get("integration_key") is not None:
                patch_data["integration_key"] = request.data.get("integration_key")
        if patch_data:
            serializer = self.get_serializer(integration, data=patch_data, partial=True)
            serializer.is_valid(raise_exception=True)
            integration = serializer.save()

        raw_secret = integration.rotate_secret(custom_secret=custom_secret or None, save=True)
        return Response(
            {
                "id": integration.id,
                "integration_key": str(integration.integration_key),
                "webhook_url": build_integration_webhook_url(integration, request),
                "secret_preview": integration.secret_preview,
                "plain_secret": raw_secret,
            }
        )

    @extend_schema(summary="获取接入源当前明文凭证（仅空间管理员可见，用于编辑）")
    @action(detail=True, methods=["get"], url_path="reveal-secret")
    def reveal_secret(self, request, pk=None):
        integration = self.get_object()
        if not has_workspace_role(request.user, integration.workspace_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅空间管理员可查看接入源明文密钥。"}, status=status.HTTP_403_FORBIDDEN)
        return Response(
            {
                "id": integration.id,
                "integration_key": str(integration.integration_key),
                "webhook_url": build_integration_webhook_url(integration, request),
                "auth_mode": integration.auth_mode,
                "auth_config": mask_integration_auth_config(integration),
                "secret_preview": integration.secret_preview,
                "plain_secret": integration.get_raw_secret(),
            }
        )

    @extend_schema(
        summary="在线映射试跑调试器（不落库、不发通知，实时返回每步拆包与字段映射结果）",
        request=DryRunRequestSerializer,
    )
    @action(detail=True, methods=["post"], url_path="dry-run")
    def dry_run(self, request, pk=None):
        integration = self.get_object()
        adapter = adapter_registry.get_or_none(integration.adapter_type)
        if adapter is None:
            return Response(
                {"detail": f"适配器插件 '{integration.adapter_type}' 未加载，无法执行在线试跑。"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if not adapter.has_capability("dry_run"):
            return Response(
                {"detail": f"适配器 '{integration.adapter_type}' 未声明 dry_run 能力，不支持在线试跑。"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = DryRunRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        trace = run_mapping_pipeline(
            integration=integration,
            payload=serializer.validated_data["payload"],
            headers=serializer.validated_data.get("headers") or {},
            mapping_config_override=serializer.validated_data.get("mapping_config_override"),
            read_only_enrichment=True,
        )
        return Response(
            {
                "dry_run": True,
                "persisted": False,
                "integration_id": integration.id,
                "integration_name": integration.name,
                **trace,
            }
        )

    @extend_schema(summary="查看接入源最近接收的原始事件流水")
    @action(detail=True, methods=["get"], url_path="raw-events")
    def raw_events(self, request, pk=None):
        integration = self.get_object()
        qs = RawEvent.objects.filter(
            workspace_id=integration.workspace_id,
            integration=integration,
        ).order_by("-received_at")
        paginator = BubuPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = RawEventSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class IngestWebhookView(APIView):
    """
    Lightweight high-throughput webhook ingest gateway.
    - Bypasses bubusentry JWT/RBAC and ApiLoggingMiddleware.
    - Authenticates via Integration Token / HMAC-SHA256.
    - Enforces Redis RPM rate limit.
    - Persists RawEvent and enqueues Celery task via transaction.on_commit.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    @extend_schema(summary="多源告警 Webhook 轻量接入网关")
    def post(self, request, integration_key):
        try:
            integration = Integration.objects.select_related("workspace").get(
                integration_key=integration_key
            )
        except Integration.DoesNotExist:
            return Response(
                {"detail": "Integration not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not integration.is_active or integration.workspace.status != "active":
            return Response(
                {"detail": "Integration or workspace is disabled."},
                status=status.HTTP_403_FORBIDDEN,
            )

        adapter = adapter_registry.get_or_none(integration.adapter_type)
        if adapter is None:
            return Response(
                {"detail": f"Adapter plugin '{integration.adapter_type}' is not loaded."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if not adapter.has_capability("webhook_ingest"):
            return Response(
                {
                    "detail": (
                        f"Adapter '{integration.adapter_type}' does not declare "
                        "'webhook_ingest' capability."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if adapter.get_auth_mode_spec(integration.auth_mode) is None:
            return Response(
                {
                    "detail": (
                        f"Authentication mode '{integration.auth_mode}' is not supported "
                        f"by adapter '{integration.adapter_type}'."
                    )
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )

        raw_secret = integration.get_raw_secret()
        if not adapter.verify_signature(request, integration, raw_secret):
            return Response(
                {"detail": "Invalid integration credentials or signature."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        rl = check_ingest_rate_limit(str(integration.integration_key), integration.rate_limit_rpm)
        rl_headers = {}
        if rl.limit > 0:
            rl_headers = {
                "X-RateLimit-Limit": str(rl.limit),
                "X-RateLimit-Remaining": str(rl.remaining),
                "X-RateLimit-Reset": str(rl.reset_seconds),
            }
        if not rl.allowed:
            rl_headers["Retry-After"] = str(rl.reset_seconds)
            return Response(
                {"detail": "Rate limit exceeded for this integration."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
                headers=rl_headers,
            )

        payload = request.data
        if isinstance(payload, QueryDict):
            payload = {k: (v[0] if len(v) == 1 else v) for k, v in payload.lists()}
        if not isinstance(payload, (dict, list)):
            return Response(
                {"detail": "Request body must be a JSON object, JSON array, or form payload."},
                status=status.HTTP_400_BAD_REQUEST,
                headers=rl_headers,
            )

        sanitized_headers = sanitize_adapter_headers(
            request.headers,
            extra_sensitive_names=adapter.sensitive_header_names(),
        )
        with sqlite_write_lock():
            with transaction.atomic():
                raw_event = RawEvent.objects.create(
                    workspace_id=integration.workspace_id,
                    integration=integration,
                    payload=payload,
                    headers=sanitized_headers,
                    process_status=RawEventStatus.PENDING,
                )

                from apps.common.reliability import schedule_after_commit

                schedule_after_commit(process_raw_event.delay, raw_event.id)

        return Response(
            {
                "event_id": raw_event.id,
                "integration_id": integration.id,
                "workspace_id": integration.workspace_id,
                "status": "accepted",
            },
            status=status.HTTP_202_ACCEPTED,
            headers=rl_headers,
        )
