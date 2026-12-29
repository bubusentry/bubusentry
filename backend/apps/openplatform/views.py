"""REST API ViewSets for OpenPlatform: Plugin Catalog, Outbound Connectors, Delivery Audit/Replay & Scoped AKs."""
from datetime import timedelta

from django.db.models import Avg, Count, Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import (
    IsWorkspaceAdmin,
    IsWorkspaceMember,
    get_accessible_workspace_ids,
    has_workspace_role,
    resolve_workspace_id,
)

from .dispatcher import replay_outbound_delivery, test_outbound_connector, verify_outbound_delivery
from .models import (
    API_KEY_SCOPES,
    OUTBOUND_EVENT_TYPES,
    ApiKeyAccessLog,
    OutboundConnector,
    OutboundDelivery,
    OutboundDeliveryStatus,
    WorkspaceApiKey,
)
from .plugins.registry import outbound_plugin_registry
from .serializers import (
    ApiKeyAccessLogDetailSerializer,
    ApiKeyAccessLogSerializer,
    OutboundConnectorSerializer,
    OutboundDeliverySerializer,
    WorkspaceApiKeySerializer,
)


class OpenPlatformCatalogView(APIView):
    """Return registered Outbound Connector plugins (with dynamic schema), event types & AK scopes."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(summary="获取出站生态插件目录、事件类型列表与 OpenAPI 权限范围清单")
    def get(self, request):
        return Response(
            {
                "plugins": outbound_plugin_registry.list_metadata(),
                "event_types": OUTBOUND_EVENT_TYPES,
                "api_key_scopes": API_KEY_SCOPES,
            }
        )


class WorkspaceApiKeyViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + one-click key rotation for Workspace Scoped Access Keys (AK)."""

    queryset = WorkspaceApiKey.objects.select_related("created_by", "workspace").all()
    serializer_class = WorkspaceApiKeySerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.ADMIN
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("is_active", "workspace_role")
    search_fields = ("name", "description", "key_prefix")
    ordering_fields = ("created_at", "last_used_at", "name")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {"workspace_id": workspace_id, "created_by": self.request.user}

    @extend_schema(summary="一键轮换 OpenAPI 密钥（新明文仅本次返回）")
    @action(detail=True, methods=["post"], url_path="rotate")
    def rotate(self, request, pk=None):
        ak = self.get_object()
        raw = ak.rotate_key(save=True)
        ak._plaintext_raw_key = raw
        return Response(WorkspaceApiKeySerializer(ak).data)

    @extend_schema(summary="获取单把 OpenAPI 密钥的调用统计、高频端点、4xx/429 异常与近期调用日志")
    @action(detail=True, methods=["get"], url_path="stats")
    def stats(self, request, pk=None):
        ak = self.get_object()
        try:
            days = int(request.query_params.get("days", 7))
        except (TypeError, ValueError):
            days = 7
        days = max(1, min(days, 90))
        since_dt = timezone.now() - timedelta(days=days)
        qs = ApiKeyAccessLog.objects.filter(api_key=ak, created_at__gte=since_dt)

        agg = qs.aggregate(
            total_calls=Count("id"),
            error_4xx=Count("id", filter=Q(status_code__gte=400, status_code__lt=500)),
            throttled_429=Count("id", filter=Q(status_code=429)),
            error_5xx=Count("id", filter=Q(status_code__gte=500)),
            avg_latency_ms=Avg("latency_ms"),
        )
        top_endpoints = list(
            qs.values("method", "path")
            .annotate(
                count=Count("id"),
                error_count=Count("id", filter=Q(status_code__gte=400)),
                avg_latency_ms=Avg("latency_ms"),
            )
            .order_by("-count")[:10]
        )
        for row in top_endpoints:
            row["avg_latency_ms"] = int(round(row["avg_latency_ms"] or 0))
        recent_logs = ApiKeyAccessLogDetailSerializer(qs.order_by("-created_at", "-id")[:30], many=True).data
        return Response(
            {
                "api_key_id": ak.id,
                "api_key_name": ak.name,
                "days": days,
                "total_calls": agg["total_calls"] or 0,
                "error_4xx": agg["error_4xx"] or 0,
                "throttled_429": agg["throttled_429"] or 0,
                "error_5xx": agg["error_5xx"] or 0,
                "avg_latency_ms": int(round(agg["avg_latency_ms"] or 0)),
                "top_endpoints": top_endpoints,
                "recent_logs": recent_logs,
            }
        )


class ApiKeyAccessLogViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Read-only paginated audit log of Workspace API Key calls (list strips detail_json per Rule 10)."""

    queryset = ApiKeyAccessLog.objects.select_related("api_key", "workspace").all()
    serializer_class = ApiKeyAccessLogSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.ADMIN
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("api_key", "method", "status_code")
    search_fields = ("path", "client_ip", "request_id")
    ordering_fields = ("created_at", "latency_ms", "status_code")

    def get_serializer_class(self):
        if getattr(self, "action", None) == "retrieve":
            return ApiKeyAccessLogDetailSerializer
        return ApiKeyAccessLogSerializer


class OutboundConnectorViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """Full CRUD + live connectivity test for Pluggable Outbound Event Connectors."""

    queryset = OutboundConnector.objects.select_related("created_by", "workspace").annotate(
        delivery_total=Count("deliveries", distinct=True),
        delivery_failed=Count(
            "deliveries",
            filter=Q(deliveries__status=OutboundDeliveryStatus.FAILED),
            distinct=True,
        ),
    )
    serializer_class = OutboundConnectorSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("plugin_type", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("created_at", "name", "plugin_type")

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {"workspace_id": workspace_id, "created_by": self.request.user}

    @extend_schema(summary="向目标出站生态集成发送一次实时测试事件并查看响应结果")
    @action(detail=True, methods=["post"], url_path="test")
    def test_connector(self, request, pk=None):
        connector = self.get_object()
        delivery = test_outbound_connector(connector, actor=request.user)
        return Response(OutboundDeliverySerializer(delivery).data)


class OutboundDeliveryViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Read-only audit log of Outbound Connector deliveries + 1-click Replay."""

    queryset = OutboundDelivery.objects.select_related("connector", "workspace").all()
    serializer_class = OutboundDeliverySerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("connector", "status", "event_type", "resource_type")
    search_fields = ("event_id", "event_type", "external_ref", "target_url", "error_msg")
    ordering_fields = ("created_at", "http_status", "latency_ms")

    @extend_schema(summary="重发（Replay）一条出站事件投递记录")
    @action(detail=True, methods=["post"], url_path="replay")
    def replay(self, request, pk=None):
        source = self.get_object()
        if not source.connector.is_active:
            return Response(
                {"detail": "该出站连接器已停用，请先启用后再重放。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        force = str((request.data or {}).get("force", "")).lower() in ("1", "true", "yes")
        if source.status == OutboundDeliveryStatus.UNKNOWN and not force:
            return Response(
                {
                    "detail": "该出站投递结果未知（可能已由外部受理），请先人工核对确认未生效后再重放，或传 force=true 强制重放。"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if source.status == OutboundDeliveryStatus.ACCEPTED and not force:
            return Response(
                {
                    "detail": "该出站投递已由外部受理（accepted），请先人工核对确认未生效后再重放，或传 force=true 强制重放。"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        replayed = replay_outbound_delivery(source)
        return Response(OutboundDeliverySerializer(replayed).data)

    @extend_schema(summary="人工核对出站投递结果（确认送达或确认失败并可选重放，V11-01）")
    @action(detail=True, methods=["post"], url_path="verify")
    def verify(self, request, pk=None):
        source = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}
        outcome = str(data.get("outcome") or "").strip().lower()
        note = str(data.get("note") or "").strip()
        trigger_retry = str(data.get("trigger_retry", "")).lower() in ("1", "true", "yes")
        if outcome not in ("delivered", "success", "failed"):
            return Response(
                {"outcome": ["核对结论必须为 delivered（确认送达）或 failed（确认失败）。"]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            updated, replayed = verify_outbound_delivery(
                source,
                actor=request.user,
                outcome=outcome,
                note=note,
                trigger_retry=trigger_retry,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "delivery": OutboundDeliverySerializer(updated).data,
                "replayed_delivery": OutboundDeliverySerializer(replayed).data if replayed else None,
            }
        )


class UnifiedOutboundAuditView(APIView):
    """Unified outbound API audit combining Outbound Connectors & AI Model/Agent calls (human IM notifications stay in Notifications)."""

    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER

    def _scope_qs(self, qs, request):
        workspace_id = resolve_workspace_id(request, self)
        if workspace_id is not None:
            if not has_workspace_role(request.user, workspace_id, self.workspace_read_role):
                return qs.none()
            return qs.filter(workspace_id=workspace_id)
        from apps.workspace.permissions import is_effective_superuser

        if is_effective_superuser(request.user):
            return qs
        ws_ids = get_accessible_workspace_ids(request.user, self.workspace_read_role)
        return qs.filter(workspace_id__in=ws_ids)

    @staticmethod
    def _serialize_connector(d: OutboundDelivery) -> dict:
        if d.status == OutboundDeliveryStatus.SUCCESS:
            norm_status = "succeeded"
        elif d.status == OutboundDeliveryStatus.ACCEPTED:
            norm_status = "accepted"
        elif d.status == OutboundDeliveryStatus.FAILED:
            norm_status = "failed"
        elif d.status == OutboundDeliveryStatus.UNKNOWN:
            norm_status = "unknown"
        elif d.status == OutboundDeliveryStatus.SKIPPED:
            norm_status = "skipped"
        else:
            norm_status = "pending"
        return {
            "uid": f"connector:{d.id}",
            "category": "connector",
            "category_label": "生态连接器",
            "source_id": d.id,
            "target_name": d.connector.name if d.connector else "已删除连接器",
            "target_sub": d.target_url or (d.connector.plugin_type if d.connector else ""),
            "event_label": d.event_type,
            "status": norm_status,
            "raw_status": d.status,
            "status_label": d.get_status_display(),
            "http_status": d.http_status,
            "latency_ms": d.latency_ms,
            "attempt_count": d.attempt_count,
            "redacted_count": 0,
            "used_fallback": False,
            "total_tokens": None,
            "adopted": False,
            "alert_id": d.resource_id if d.resource_type == "alert" else None,
            "incident_id": d.resource_id if d.resource_type == "incident" else None,
            "incident_no": "",
            "external_ref": d.external_ref or "",
            "actor_name": "system",
            "error_msg": d.error_msg or "",
            "summary": d.external_ref or d.target_url or d.event_type,
            "detail": {
                "event_id": d.event_id,
                "event_type": d.event_type,
                "target_url": d.target_url,
                "http_status": d.http_status,
                "external_ref": d.external_ref,
                "external_url": d.external_url,
                "request_headers": d.request_headers,
                "request_body": d.request_body,
                "response_body": d.response_body,
                "error_msg": d.error_msg,
            },
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "_sort_ts": d.created_at,
        }

    @staticmethod
    def _serialize_ai_run(r) -> dict:
        norm_status = (
            "succeeded"
            if r.status == "succeeded"
            else "failed"
            if r.status == "failed"
            else "pending"
        )
        actor_name = (
            (getattr(r.created_by, "name", "") or r.created_by.username)
            if r.created_by_id and r.created_by
            else "自动策略"
        )
        inc_no = r.incident.incident_no if r.incident_id and r.incident else ""
        if not inc_no and r.alert_id and r.alert and r.alert.incident_id and r.alert.incident:
            inc_no = r.alert.incident.incident_no
        inc_id = r.incident_id or (r.alert.incident_id if r.alert_id and r.alert else None)
        event_label = r.get_scenario_display()
        if r.target_type == "alert" and r.alert_id:
            event_label = f"{event_label} · 告警 #{r.alert_id}"
        elif inc_no:
            event_label = f"{event_label} · {inc_no}"
        return {
            "uid": f"ai_model:{r.id}",
            "category": "ai_model",
            "category_label": "AI 模型外呼",
            "source_id": r.id,
            "target_name": r.provider_name or "AI 模型",
            "target_sub": f"{r.model_name or r.plugin_type}",
            "event_label": event_label,
            "status": norm_status,
            "raw_status": r.status,
            "status_label": r.get_status_display(),
            "http_status": None,
            "latency_ms": r.latency_ms,
            "attempt_count": 2 if r.used_fallback else 1,
            "redacted_count": r.redacted_count or 0,
            "used_fallback": bool(r.used_fallback),
            "total_tokens": (r.usage_json or {}).get("total_tokens"),
            "adopted": bool(r.adopted_at),
            "alert_id": r.alert_id,
            "incident_id": inc_id,
            "incident_no": inc_no,
            "external_ref": r.plugin_type or "",
            "actor_name": actor_name,
            "error_msg": r.error_msg or "",
            "summary": (r.output_markdown or r.error_msg or "").replace("\n", " ")[:140],
            "detail": {
                "target_type": r.target_type,
                "scenario": r.scenario,
                "provider_id": r.provider_id,
                "provider_name": r.provider_name,
                "plugin_type": r.plugin_type,
                "model_name": r.model_name,
                "used_fallback": r.used_fallback,
                "redacted_count": r.redacted_count,
                "usage_json": r.usage_json,
                "context_stats": r.context_stats,
                "context_snapshot": r.context_snapshot,
                "output_markdown": r.output_markdown,
                "error_msg": r.error_msg,
                "adopted_at": r.adopted_at.isoformat() if r.adopted_at else None,
                "feedback": r.feedback,
            },
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "_sort_ts": r.created_at,
        }

    @extend_schema(summary="统一出站投递与外部 API 调用审计（聚合生态连接器与 AI 模型 / Agent 外呼）")
    def get(self, request):
        from apps.aiops.models import AiDiagnosisRun

        params = request.query_params
        category = (params.get("category") or "").strip().lower()
        status_filter = (params.get("status") or "").strip().lower()
        search = (params.get("search") or "").strip()

        try:
            page = max(1, int(params.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = max(1, min(100, int(params.get("page_size") or 20)))
        except (TypeError, ValueError):
            page_size = 20

        conn_base = self._scope_qs(
            OutboundDelivery.objects.select_related("connector").all(), request
        )
        ai_base = self._scope_qs(
            AiDiagnosisRun.objects.select_related("created_by", "alert", "alert__incident", "incident").all(),
            request,
        )

        # Workspace-level category counts (unfiltered by category/status for KPI strip)
        c_conn = conn_base.count()
        c_ai = ai_base.count()
        f_conn = conn_base.filter(
            status__in=[OutboundDeliveryStatus.FAILED, OutboundDeliveryStatus.UNKNOWN]
        ).count()
        f_ai = ai_base.filter(status="failed").count()

        # Apply status & search filters
        conn_qs = conn_base
        ai_qs = ai_base

        if status_filter == "succeeded":
            conn_qs = conn_qs.filter(status=OutboundDeliveryStatus.SUCCESS)
            ai_qs = ai_qs.filter(status="succeeded")
        elif status_filter == "accepted":
            conn_qs = conn_qs.filter(status=OutboundDeliveryStatus.ACCEPTED)
            ai_qs = ai_qs.none()
        elif status_filter == "failed":
            conn_qs = conn_qs.filter(status=OutboundDeliveryStatus.FAILED)
            ai_qs = ai_qs.filter(status="failed")
        elif status_filter == "unknown":
            conn_qs = conn_qs.filter(status=OutboundDeliveryStatus.UNKNOWN)
            ai_qs = ai_qs.none()
        elif status_filter == "skipped":
            conn_qs = conn_qs.filter(status=OutboundDeliveryStatus.SKIPPED)
            ai_qs = ai_qs.none()
        elif status_filter == "pending":
            conn_qs = conn_qs.filter(
                status__in=[OutboundDeliveryStatus.PENDING, OutboundDeliveryStatus.SENDING]
            )
            ai_qs = ai_qs.filter(status__in=["pending", "running"])

        if search:
            conn_qs = conn_qs.filter(
                Q(connector__name__icontains=search)
                | Q(event_type__icontains=search)
                | Q(target_url__icontains=search)
                | Q(external_ref__icontains=search)
                | Q(error_msg__icontains=search)
            )
            ai_qs = ai_qs.filter(
                Q(provider_name__icontains=search)
                | Q(model_name__icontains=search)
                | Q(plugin_type__icontains=search)
                | Q(alert__title__icontains=search)
                | Q(incident__incident_no__icontains=search)
                | Q(incident__title__icontains=search)
                | Q(output_markdown__icontains=search)
                | Q(error_msg__icontains=search)
            )

        offset = (page - 1) * page_size
        limit_end = offset + page_size

        items: list[dict] = []
        if category == "connector":
            total_filtered = conn_qs.count()
            items = [
                self._serialize_connector(d)
                for d in conn_qs.order_by("-created_at")[offset:limit_end]
            ]
        elif category == "ai_model":
            total_filtered = ai_qs.count()
            items = [
                self._serialize_ai_run(r)
                for r in ai_qs.order_by("-created_at")[offset:limit_end]
            ]
        else:
            total_filtered = conn_qs.count() + ai_qs.count()
            merged = (
                [self._serialize_connector(d) for d in conn_qs.order_by("-created_at")[:limit_end]]
                + [self._serialize_ai_run(r) for r in ai_qs.order_by("-created_at")[:limit_end]]
            )
            merged.sort(key=lambda x: x["_sort_ts"] or "", reverse=True)
            items = merged[offset:limit_end]

        for it in items:
            it.pop("_sort_ts", None)

        return Response(
            {
                "count": total_filtered,
                "counts": {
                    "total": c_conn + c_ai,
                    "connector": c_conn,
                    "ai_model": c_ai,
                    "failed": f_conn + f_ai,
                },
                "results": items,
            }
        )
