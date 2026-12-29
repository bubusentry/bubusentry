"""Business TopologyGraph & TopologyEdge CRUD, Graph Query & CMDB Sync APIs."""
from __future__ import annotations

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.workspace.mixins import WorkspaceScopedMixin, validate_workspace_fk_fields
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember, has_workspace_role

from .models import TopologyEdge, TopologyGraph
from .topology import (
    build_workspace_topology_graph,
    compute_graph_firing_counts,
    sync_topology_from_cmdb,
)


class TopologyGraphSerializer(serializers.ModelSerializer):
    owner_team_name = serializers.CharField(source="owner_team.name", read_only=True, default="")
    edge_count = serializers.SerializerMethodField()
    firing_alert_count = serializers.SerializerMethodField()

    class Meta:
        model = TopologyGraph
        fields = (
            "id",
            "workspace",
            "name",
            "business_domain",
            "description",
            "owner_team",
            "owner_team_name",
            "sort_order",
            "is_active",
            "edge_count",
            "firing_alert_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "owner_team_name",
            "edge_count",
            "firing_alert_count",
            "created_at",
            "updated_at",
        )

    def get_edge_count(self, obj: TopologyGraph) -> int:
        ann = getattr(obj, "active_edge_count", None)
        if ann is not None:
            return int(ann)
        return obj.edges.filter(is_active=True).count()

    def get_firing_alert_count(self, obj: TopologyGraph) -> int:
        counts = self.context.get("graph_firing_counts") or {}
        return int(counts.get(obj.id, 0))

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"owner_team": "负责团队"})
        return attrs


class TopologyGraphViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for named business-line TopologyGraphs (e.g. 收单核心链路 / 商户平台链路 / 清结算中台)."""

    queryset = TopologyGraph.objects.select_related("owner_team").annotate(
        active_edge_count=Count("edges", filter=Q(edges__is_active=True), distinct=True)
    )
    serializer_class = TopologyGraphSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("is_active", "business_domain")
    search_fields = ("name", "business_domain", "description")
    ordering_fields = ("sort_order", "name", "created_at")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if getattr(self, "action", None) in ("list", "retrieve"):
            ws_id = self.get_active_workspace_id()
            if ws_id is not None:
                ctx["graph_firing_counts"] = compute_graph_firing_counts(ws_id)
        return ctx


class TopologyEdgeSerializer(serializers.ModelSerializer):
    relation_label = serializers.CharField(source="get_relation_type_display", read_only=True)
    graph_name = serializers.CharField(source="graph.name", read_only=True, default="")
    graph = serializers.PrimaryKeyRelatedField(
        queryset=TopologyGraph.objects.all(),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = TopologyEdge
        validators = []
        fields = (
            "id",
            "workspace",
            "graph",
            "graph_name",
            "upstream_key",
            "upstream_value",
            "downstream_key",
            "downstream_value",
            "relation_type",
            "relation_label",
            "weight",
            "source",
            "description",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "graph_name", "relation_label", "created_at", "updated_at")

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"graph": "所属业务拓扑"})
        uk = str(attrs.get("upstream_key", getattr(self.instance, "upstream_key", "service"))).strip().lower()
        uv = str(attrs.get("upstream_value", getattr(self.instance, "upstream_value", ""))).strip()
        dk = str(attrs.get("downstream_key", getattr(self.instance, "downstream_key", "service"))).strip().lower()
        dv = str(attrs.get("downstream_value", getattr(self.instance, "downstream_value", ""))).strip()
        if not uk or not uv:
            raise serializers.ValidationError({"upstream_value": "请填写完整的上游节点键与值。"})
        if not dk or not dv:
            raise serializers.ValidationError({"downstream_value": "请填写完整的下游节点键与值。"})
        if (uk, uv) == (dk, dv):
            raise serializers.ValidationError("上游节点与下游节点不能完全相同（禁止自环）。")
        attrs["upstream_key"] = uk[:64]
        attrs["upstream_value"] = uv[:128]
        attrs["downstream_key"] = dk[:64]
        attrs["downstream_value"] = dv[:128]
        # Duplicate edge check within same workspace & graph
        view = self.context.get("view")
        ws_id = (
            self.instance.workspace_id
            if self.instance is not None
            else (view.get_active_workspace_id() if view and hasattr(view, "get_active_workspace_id") else None)
        )
        graph_obj = attrs.get("graph", getattr(self.instance, "graph", None))
        if ws_id is not None:
            dup_qs = TopologyEdge.objects.filter(
                workspace_id=ws_id,
                graph=graph_obj,
                upstream_key=attrs["upstream_key"],
                upstream_value=attrs["upstream_value"],
                downstream_key=attrs["downstream_key"],
                downstream_value=attrs["downstream_value"],
            )
            if self.instance is not None:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError("当前业务拓扑下已存在完全相同的依赖边。")
        return attrs


class TopologyEdgeViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD & visual graph / CMDB sync endpoints for workspace service dependency topology."""

    queryset = TopologyEdge.objects.select_related("graph").all()
    serializer_class = TopologyEdgeSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    filterset_fields = ("graph", "relation_type", "source", "is_active", "upstream_key", "downstream_key")
    search_fields = ("upstream_value", "downstream_value", "description")
    ordering_fields = ("created_at", "upstream_value", "downstream_value")

    @extend_schema(summary="获取指定业务拓扑或全局跨业务融合拓扑图（含实时告警与跨业务共享节点标注）")
    @action(detail=False, methods=["get"], url_path="graph")
    def graph(self, request):
        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"graph_id": None, "nodes": [], "edges": []})
        raw_gid = (request.query_params.get("graph") or request.query_params.get("graph_id") or "").strip()
        graph_id = int(raw_gid) if raw_gid.isdigit() else None
        return Response(build_workspace_topology_graph(ws_id, graph_id=graph_id))

    @extend_schema(summary="从当前空间本地 CMDB 资产一键推导/同步依赖拓扑边")
    @action(
        detail=False,
        methods=["post"],
        url_path="sync-from-cmdb",
        permission_classes=[IsWorkspaceAdmin],
    )
    def sync_from_cmdb(self, request):
        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response(
                {"detail": "必须指定 X-Workspace-Id 或 workspace_id。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
            return Response(
                {"detail": "仅空间管理员可执行 CMDB 拓扑推导同步。"},
                status=status.HTTP_403_FORBIDDEN,
            )
        data = request.data if isinstance(request.data, dict) else {}
        raw_sid = data.get("source_id")
        raw_gid = data.get("graph_id")
        source_id = int(raw_sid) if raw_sid is not None and str(raw_sid).isdigit() else None
        graph_id = int(raw_gid) if raw_gid is not None and str(raw_gid).isdigit() else None
        result = sync_topology_from_cmdb(ws_id, source_id=source_id, graph_id=graph_id)
        return Response({"ok": True, **result})
