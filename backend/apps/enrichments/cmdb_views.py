"""REST APIs for CMDB sync connectors, cached asset browser, Dry-Run diff & sync runs."""
from __future__ import annotations

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema
from rest_framework import filters, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.workspace.mixins import WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin

from .cmdb_crypto import decrypt_cmdb_config, encrypt_cmdb_config, mask_cmdb_config
from .cmdb_plugins.registry import cmdb_plugin_registry
from .cmdb_sync_engine import execute_cmdb_sync, recompute_source_asset_labels
from .models import CmdbAsset, CmdbSyncRun, CmdbSyncSource


class CmdbSyncSourceSerializer(serializers.ModelSerializer):
    asset_count = serializers.IntegerField(read_only=True, default=0)
    plugin_display_name = serializers.SerializerMethodField()
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = CmdbSyncSource
        fields = [
            "id",
            "workspace",
            "name",
            "description",
            "plugin_type",
            "plugin_display_name",
            "config",
            "clear_secret_keys",
            "match_label_keys",
            "field_mappings",
            "overwrite_existing_labels",
            "sync_enabled",
            "sync_interval_minutes",
            "missing_asset_policy",
            "priority",
            "is_active",
            "last_sync_at",
            "last_sync_status",
            "last_sync_summary",
            "asset_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = (
            "id",
            "workspace",
            "last_sync_at",
            "last_sync_status",
            "last_sync_summary",
            "created_at",
            "updated_at",
        )

    def get_plugin_display_name(self, obj: CmdbSyncSource) -> str:
        plugin = cmdb_plugin_registry.get(obj.plugin_type)
        return plugin.display_name if plugin else obj.plugin_type

    def to_representation(self, instance: CmdbSyncSource):
        data = super().to_representation(instance)
        data["config"] = mask_cmdb_config(instance.config, instance.plugin_type)
        return data

    def validate_plugin_type(self, value: str) -> str:
        if not cmdb_plugin_registry.get(value):
            raise serializers.ValidationError(f"不支持的 CMDB 插件类型：{value}")
        return value

    def create(self, validated_data):
        plugin_type = validated_data.get("plugin_type", "")
        clear_keys = validated_data.pop("clear_secret_keys", None)
        raw_cfg = validated_data.get("config") or {}
        validated_data["config"] = encrypt_cmdb_config(
            raw_cfg, None, plugin_type, clear_keys=clear_keys
        )
        request = self.context.get("request")
        if request and request.user and request.user.is_authenticated:
            validated_data["created_by"] = request.user
        return super().create(validated_data)

    def update(self, instance: CmdbSyncSource, validated_data):
        plugin_type = validated_data.get("plugin_type", instance.plugin_type)
        clear_keys = validated_data.pop("clear_secret_keys", None)
        mappings_changed = (
            "field_mappings" in validated_data
            and validated_data["field_mappings"] != instance.field_mappings
        )
        if "config" in validated_data or clear_keys:
            incoming_cfg = (
                validated_data.get("config")
                if "config" in validated_data
                else (instance.config or {})
            )
            validated_data["config"] = encrypt_cmdb_config(
                incoming_cfg or {},
                instance.config or {},
                plugin_type,
                clear_keys=clear_keys,
            )
        updated = super().update(instance, validated_data)
        if mappings_changed:
            recompute_source_asset_labels(updated)
        return updated


class CmdbAssetSerializer(serializers.ModelSerializer):
    source_name = serializers.CharField(source="source.name", read_only=True)
    plugin_type = serializers.CharField(source="source.plugin_type", read_only=True)

    class Meta:
        model = CmdbAsset
        fields = [
            "id",
            "workspace",
            "source",
            "source_name",
            "plugin_type",
            "external_id",
            "asset_type",
            "name",
            "primary_ip",
            "hostname",
            "lookup_keys",
            "attributes",
            "mapped_labels",
            "is_stale",
            "last_synced_at",
            "updated_at",
        ]
        read_only_fields = fields


class CmdbSyncRunSerializer(serializers.ModelSerializer):
    source_name = serializers.CharField(source="source.name", read_only=True)
    triggered_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CmdbSyncRun
        fields = [
            "id",
            "workspace",
            "source",
            "source_name",
            "mode",
            "trigger_mode",
            "status",
            "stats_json",
            "diff_preview_json",
            "warnings_json",
            "error_message",
            "triggered_by_name",
            "started_at",
            "completed_at",
            "duration_ms",
        ]
        read_only_fields = fields

    def get_triggered_by_name(self, obj: CmdbSyncRun) -> str:
        u = obj.triggered_by
        if not u:
            return "定时任务" if obj.trigger_mode == "scheduled" else "系统"
        return getattr(u, "name", "") or getattr(u, "username", "")


class CmdbPluginCatalogView(APIView):
    """List installed CMDB sync plugins (builtin + entry_points + local dir)."""

    permission_classes = [IsAuthenticated]

    @extend_schema(summary="获取已注册的外部 CMDB 同步插件目录")
    def get(self, request):
        return Response({"plugins": cmdb_plugin_registry.list_metadata()})


class CmdbSyncSourceViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + test-connection + Dry-Run diff + manual sync for CMDB connectors."""

    queryset = CmdbSyncSource.objects.annotate(
        asset_count=Count("assets", filter=Q(assets__is_stale=False))
    ).all()
    serializer_class = CmdbSyncSourceSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("plugin_type", "is_active", "sync_enabled")
    search_fields = ("name", "description", "plugin_type")
    ordering_fields = ("priority", "created_at", "last_sync_at")

    @extend_schema(summary="测试外部 CMDB 连通性")
    @action(detail=True, methods=["post"], url_path="test-connection")
    def test_connection(self, request, pk=None):
        source = self.get_object()
        plugin = cmdb_plugin_registry.get(source.plugin_type)
        if not plugin:
            return Response({"ok": False, "detail": f"未找到插件：{source.plugin_type}"}, status=400)
        try:
            ok, detail = plugin.test_connection(decrypt_cmdb_config(source.config or {}))
        except Exception as exc:
            return Response({"ok": False, "detail": str(exc)})
        return Response({"ok": ok, "detail": detail})

    @extend_schema(summary="CMDB 同步差异预览 (Dry-Run)")
    @action(detail=True, methods=["post"], url_path="dry-run")
    def dry_run(self, request, pk=None):
        source = self.get_object()
        try:
            run = execute_cmdb_sync(source, dry_run=True, trigger_mode="manual", triggered_by=request.user)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response(CmdbSyncRunSerializer(run).data)

    @extend_schema(summary="立即执行 CMDB 资产全量/增量同步")
    @action(detail=True, methods=["post"], url_path="sync-now")
    def sync_now(self, request, pk=None):
        source = self.get_object()
        if not source.is_active:
            return Response(
                {"detail": "该 CMDB 同步源已停用，请先启用后再执行同步。"},
                status=400,
            )
        try:
            run = execute_cmdb_sync(source, dry_run=False, trigger_mode="manual", triggered_by=request.user)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response(CmdbSyncRunSerializer(run).data)


class CmdbAssetViewSet(WorkspaceScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Read-only browser of locally synced CMDB assets (supports search by IP/hostname/name/mapped labels)."""

    queryset = CmdbAsset.objects.select_related("source").all()
    serializer_class = CmdbAssetSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("source", "asset_type", "is_stale")
    search_fields = ("name", "primary_ip", "hostname", "external_id")
    ordering_fields = ("last_synced_at", "name", "primary_ip")


class CmdbSyncRunViewSet(WorkspaceScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Audit log of CMDB sync & dry-run executions."""

    queryset = CmdbSyncRun.objects.select_related("source", "triggered_by").all()
    serializer_class = CmdbSyncRunSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("source", "mode", "status")
    ordering_fields = ("started_at",)
