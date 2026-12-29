"""DRF ViewSets for enrichment sources, static entries, tag rules, and tag asset governance."""
from __future__ import annotations

from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.workspace.mixins import NestedWorkspaceScopedMixin, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember

from .models import EnrichmentSource, EnrichmentSourceType, StaticEnrichmentEntry, TagDefinition, TagRule
from .serializers import (
    EnrichmentSourceSerializer,
    StaticEnrichmentEntrySerializer,
    TagBindAlertsSerializer,
    TagDefinitionSerializer,
    TagRenameSerializer,
    TagRuleSerializer,
    TagUnbindAlertsSerializer,
)
from .services import (
    bind_tag_to_alerts,
    build_tag_catalog,
    create_tag_rule_for_workspace,
    import_static_enrichment_csv,
    rename_tag_assets,
    sync_static_entry_to_active_alerts,
    sync_tag_rule_to_active_alerts,
    unbind_tag_from_alerts,
)


class EnrichmentSourceViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for external asset enrichment sources + CSV bulk import for static tables."""

    queryset = EnrichmentSource.objects.annotate(entry_count=Count("entries")).all()
    serializer_class = EnrichmentSourceSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("source_type", "is_active")
    search_fields = ("name", "description", "match_label_key")
    ordering_fields = ("priority", "created_at", "name")

    @extend_schema(summary="批量导入静态字典富化条目（支持 CSV 文本或文件，首列或 lookup_key 列为匹配键）")
    @action(detail=True, methods=["post"], url_path="import-csv")
    def import_csv(self, request, pk=None):
        source = self.get_object()
        if source.source_type != EnrichmentSourceType.STATIC_TABLE:
            return Response(
                {"detail": "仅静态字典映射表支持 CSV 批量导入。"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        csv_text = ""
        if "file" in request.FILES:
            raw_bytes = request.FILES["file"].read()
            try:
                csv_text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                try:
                    csv_text = raw_bytes.decode("gb18030")
                except UnicodeDecodeError:
                    return Response(
                        {"detail": "CSV 文件编码不受支持，请保存为 UTF-8 或 GB18030 编码后重试。"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
        elif isinstance(request.data.get("csv_text"), str):
            csv_text = request.data["csv_text"]
        else:
            return Response(
                {"detail": "请上传 CSV 文件 (file) 或传入 csv_text 字段。"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = import_static_enrichment_csv(source, csv_text)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class StaticEnrichmentEntryViewSet(NestedWorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for lookup entries inside a static EnrichmentSource."""

    queryset = StaticEnrichmentEntry.objects.all().order_by("lookup_key")
    serializer_class = StaticEnrichmentEntrySerializer
    parent_model = EnrichmentSource
    parent_url_kwarg = "source_id"
    parent_field_name = "source"
    nested_permission_denied_message = "无权限修改该富化源条目。"
    search_fields = ("lookup_key",)
    ordering_fields = ("lookup_key", "updated_at")

    def perform_create(self, serializer):
        entry = super().perform_create(serializer)
        sync_static_entry_to_active_alerts(entry.source, entry)

    def perform_update(self, serializer):
        entry = super().perform_update(serializer)
        sync_static_entry_to_active_alerts(entry.source, entry)


class TagRuleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for dynamic Key:Value tag enrichment & mapping rules."""

    queryset = TagRule.objects.all()
    serializer_class = TagRuleSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("is_active", "stop_on_match")
    search_fields = ("name", "description")
    ordering_fields = ("priority", "created_at", "name")

    def perform_create(self, serializer):
        workspace_id = self.get_validated_write_workspace_id()
        serializer.instance = create_tag_rule_for_workspace(
            workspace_id=workspace_id,
            actor=self.request.user,
            rule_data=dict(serializer.validated_data),
            sync_active_alerts=True,
        )

    def perform_update(self, serializer):
        rule = serializer.save()
        sync_tag_rule_to_active_alerts(rule)


class TagDefinitionViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Tag asset governance: CRUD definitions, merged live catalog, batch rename/map, and manual alert binding."""

    queryset = TagDefinition.objects.all()
    serializer_class = TagDefinitionSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("is_active", "category", "label_key")
    search_fields = ("label_key", "label_value", "display_name", "category", "description")
    ordering_fields = ("label_key", "label_value", "updated_at")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        purge_alerts = str(request.query_params.get("purge_alerts", "false")).lower() == "true"
        purged_count = 0
        if purge_alerts:
            purged_count, _ = unbind_tag_from_alerts(
                workspace_id=instance.workspace_id,
                label_key=instance.label_key,
                label_value=instance.label_value,
                alert_ids=[],
                apply_all_active=False,
                include_closed=True,
                actor=request.user,
            )
        instance.delete()
        return Response({"deleted": True, "purged_alert_count": purged_count})

    @extend_schema(summary="融合已定义标签与实时告警倒排索引中的存量标签，返回统一标签资产目录")
    @action(detail=False, methods=["get"], url_path="catalog")
    def catalog(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return Response({"results": [], "categories": [], "summary": {"total": 0, "managed": 0, "discovered": 0}})

        payload = build_tag_catalog(
            workspace_id,
            search=(request.query_params.get("search") or "").strip().lower(),
            category_filter=(request.query_params.get("category") or "").strip(),
            source_filter=(request.query_params.get("source") or "all").strip().lower(),
            page_param=request.query_params.get("page"),
            page_size_param=request.query_params.get("page_size"),
        )
        return Response(payload)

    @extend_schema(summary="批量重命名或合并标签，并可选沉淀为自动生效的动态标签映射规则", request=TagRenameSerializer)
    @action(detail=False, methods=["post"], url_path="rename")
    def rename_tag(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return Response({"detail": "请先选择工作空间。"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = TagRenameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            result = rename_tag_assets(
                workspace_id=workspace_id,
                old_key=data["old_key"],
                old_value=data["old_value"],
                new_key=data["new_key"],
                new_value=data["new_value"],
                include_closed=data["include_closed"],
                update_definition=data["update_definition"],
                create_mapping_rule=data["create_mapping_rule"],
                mapping_rule_name=(data.get("mapping_rule_name") or "").strip(),
                mapping_rule_priority=data["mapping_rule_priority"],
                mapping_rule_overwrite=data["mapping_rule_overwrite"],
                mapping_rule_is_active=data["mapping_rule_is_active"],
                mapping_rule_stop_on_match=data["mapping_rule_stop_on_match"],
                actor=request.user,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @extend_schema(summary="手动将指定标签批量关联到所选告警", request=TagBindAlertsSerializer)
    @action(detail=False, methods=["post"], url_path="bind-alerts")
    def bind_alerts(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return Response({"detail": "请先选择工作空间。"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = TagBindAlertsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = bind_tag_to_alerts(
            workspace_id=workspace_id,
            alert_ids=serializer.validated_data["alert_ids"],
            new_labels=serializer.validated_data["labels"],
            ensure_definition=serializer.validated_data["ensure_definition"],
            actor=request.user,
        )
        return Response(result)

    @extend_schema(summary="手动将标签从所选告警（或当前空间所有活跃告警）中解绑移除", request=TagUnbindAlertsSerializer)
    @action(detail=False, methods=["post"], url_path="unbind-alerts")
    def unbind_alerts(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return Response({"detail": "请先选择工作空间。"}, status=status.HTTP_400_BAD_REQUEST)

        serializer = TagUnbindAlertsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        count, updated_ids = unbind_tag_from_alerts(
            workspace_id=workspace_id,
            label_key=data["label_key"],
            label_value=data["label_value"],
            alert_ids=data.get("alert_ids") or [],
            apply_all_active=data.get("apply_all_active", False),
            include_closed=False,
            actor=request.user,
        )
        return Response({"updated_count": count, "alert_ids": updated_ids})
