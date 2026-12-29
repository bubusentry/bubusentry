"""Management ViewSets for Enterprise Identity & Directory Sync (`apps/identity`)."""
from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.workspace.mixins import BubuPagination
from apps.workspace.permissions import IsPlatformSuperuser, is_effective_superuser

from .models import ExternalUserMapping, IdentityProvider, IdentitySyncRun, SystemLoginPolicy
from .plugins.registry import identity_plugin_registry
from .serializers import (
    ExternalUserMappingSerializer,
    IdentityProviderSerializer,
    IdentitySyncRunSerializer,
    SystemLoginPolicySerializer,
)
from .sync_engine import run_directory_sync


class IsSystemIdentityAdmin(IsPlatformSuperuser):
    """Strict platform superuser guard for org identity sources (excludes AK, is_staff, and org admin role; B1)."""

    message = "仅平台超级管理员可管理企业组织与身份源配置。"

    def has_permission(self, request, view):
        return is_effective_superuser(getattr(request, "user", None))


class IdentityProviderViewSet(viewsets.ModelViewSet):
    """Full CRUD + Plugin Catalog + Connection Test + Dry-Run Preview + Sync Execution."""

    queryset = IdentityProvider.objects.all()
    serializer_class = IdentityProviderSerializer
    pagination_class = BubuPagination
    permission_classes = [IsSystemIdentityAdmin]
    search_fields = ("name", "plugin_type", "description")
    filterset_fields = ("plugin_type", "is_active", "sync_enabled", "sso_enabled")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @extend_schema(summary="获取已注册的所有组织与身份源插件列表（含动态配置表单 Schema）")
    @action(detail=False, methods=["get"], url_path="plugins")
    def plugins(self, request):
        return Response({"results": identity_plugin_registry.list_plugins()})

    @extend_schema(summary="测试外部组织/身份源连通性与凭证有效性")
    @action(detail=True, methods=["post"], url_path="test-connection")
    def test_connection(self, request, pk=None):
        provider = self.get_object()
        try:
            plugin = identity_plugin_registry.get(provider.plugin_type)
        except KeyError:
            return Response(
                {"ok": False, "detail": f"未找到身份源插件：{provider.plugin_type}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        cfg = provider.get_decrypted_config()
        # Allow overriding fields from unsaved form payload
        override_cfg = request.data.get("config_json")
        if isinstance(override_cfg, dict) and override_cfg:
            from .crypto import decrypt_identity_config, encrypt_identity_config

            merged = encrypt_identity_config(override_cfg, provider.config_json)
            cfg = decrypt_identity_config(merged)
        try:
            res = plugin.test_connection(cfg)
        except Exception as exc:
            return Response({"ok": False, "detail": str(exc)}, status=status.HTTP_200_OK)
        return Response(res, status=status.HTTP_200_OK)

    @extend_schema(summary="预览演练组织架构同步 Diff（Dry-Run，不写入本地部门与用户）")
    @action(detail=True, methods=["post"], url_path="dry-run")
    def dry_run(self, request, pk=None):
        provider = self.get_object()
        run = run_directory_sync(provider, dry_run=True, triggered_by=request.user)
        return Response(IdentitySyncRunSerializer(run).data)

    @extend_schema(summary="立即执行组织架构与员工同步（自动回填 IM UserID）")
    @action(detail=True, methods=["post"], url_path="sync")
    def sync_now(self, request, pk=None):
        provider = self.get_object()
        if not provider.is_active:
            return Response(
                {"detail": "该企业身份源已停用，请先启用后再执行同步。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        run_async = bool(request.data.get("async", False))
        if run_async:
            from .tasks import sync_single_identity_provider

            sync_single_identity_provider.delay(provider.id, request.user.id)
            return Response({"queued": True, "provider_id": provider.id}, status=status.HTTP_202_ACCEPTED)
        run = run_directory_sync(provider, dry_run=False, triggered_by=request.user)
        return Response(IdentitySyncRunSerializer(run).data)

    @extend_schema(summary="查看该身份源已同步的员工映射列表")
    @action(detail=True, methods=["get"], url_path="user-mappings")
    def user_mappings(self, request, pk=None):
        provider = self.get_object()
        qs = ExternalUserMapping.objects.select_related("provider", "user", "user__dept").filter(
            provider=provider
        ).order_by("is_departed", "-synced_at")
        departed = request.query_params.get("is_departed")
        if departed in ("true", "1", "false", "0"):
            qs = qs.filter(is_departed=departed in ("true", "1"))
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(ExternalUserMappingSerializer(page, many=True).data)
        return Response({"results": ExternalUserMappingSerializer(qs, many=True).data})


class IdentitySyncRunViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Read-only audit log of all directory sync / dry-run executions."""

    queryset = IdentitySyncRun.objects.select_related("provider", "triggered_by").all()
    serializer_class = IdentitySyncRunSerializer
    pagination_class = BubuPagination
    permission_classes = [IsSystemIdentityAdmin]
    filterset_fields = ("provider", "trigger_mode", "status")


class SystemLoginPolicyView(APIView):
    """GET / PATCH system-wide login policy (password / mobile / email / IM SSO / login code)."""

    permission_classes = [IsSystemIdentityAdmin]

    @extend_schema(summary="获取系统登录方式策略配置")
    def get(self, request):
        policy = SystemLoginPolicy.get_solo()
        return Response(SystemLoginPolicySerializer(policy).data)

    @extend_schema(summary="更新系统登录方式策略配置", request=SystemLoginPolicySerializer)
    def patch(self, request):
        policy = SystemLoginPolicy.get_solo()
        serializer = SystemLoginPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
