"""Heartbeat / Dead Man's Switch CRUD API & Public Ping Endpoint."""
from __future__ import annotations

from datetime import timedelta

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.workspace.mixins import WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember, has_workspace_role

from .heartbeat_service import (
    build_heartbeat_ping_url,
    evaluate_missed_heartbeats,
    record_heartbeat_ping,
)
from .models import HeartbeatMonitor, HeartbeatStatus


class HeartbeatMonitorSerializer(serializers.ModelSerializer):
    ping_url = serializers.SerializerMethodField()
    next_deadline_at = serializers.SerializerMethodField()
    active_alert_title = serializers.CharField(
        source="active_alert.title", read_only=True, default=""
    )
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = HeartbeatMonitor
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "heartbeat_key",
            "require_token",
            "token_preview",
            "ping_url",
            "interval_seconds",
            "grace_seconds",
            "alert_on_never_pinged",
            "alert_title",
            "alert_severity",
            "labels_json",
            "status",
            "is_active",
            "last_ping_at",
            "last_ping_ip",
            "last_ping_payload",
            "ping_count",
            "next_deadline_at",
            "active_alert",
            "active_alert_title",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "heartbeat_key",
            "token_preview",
            "ping_url",
            "status",
            "last_ping_at",
            "last_ping_ip",
            "last_ping_payload",
            "ping_count",
            "next_deadline_at",
            "active_alert",
            "active_alert_title",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )

    def get_ping_url(self, obj: HeartbeatMonitor) -> str:
        return build_heartbeat_ping_url(obj, request=self.context.get("request"))

    def get_next_deadline_at(self, obj: HeartbeatMonitor) -> str | None:
        if not obj.is_active:
            return None
        ref = obj.last_ping_at or (obj.created_at if obj.alert_on_never_pinged else None)
        if not ref:
            return None
        return (ref + timedelta(seconds=obj.interval_seconds + obj.grace_seconds)).isoformat()

    def get_created_by_name(self, obj: HeartbeatMonitor) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def validate_interval_seconds(self, value: int) -> int:
        if value < 10 or value > 86400 * 30:
            raise serializers.ValidationError("心跳间隔必须在 10 秒 ~ 30 天之间。")
        return value

    def validate_grace_seconds(self, value: int) -> int:
        if value < 0 or value > 86400 * 7:
            raise serializers.ValidationError("超时宽限期必须在 0 秒 ~ 7 天之间。")
        return value

    def validate_labels_json(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("labels_json 必须为键值对字典。")
        return {
            str(k).strip()[:64]: str(v).strip()[:255]
            for k, v in value.items()
            if str(k).strip() and v is not None
        }


class HeartbeatMonitorViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD & lifecycle management for Dead Man's Switch / Heartbeat Monitors."""

    queryset = HeartbeatMonitor.objects.select_related("active_alert", "created_by").all()
    serializer_class = HeartbeatMonitorSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("status", "is_active", "alert_severity")
    search_fields = ("name", "description", "alert_title", "heartbeat_key")
    ordering_fields = ("created_at", "last_ping_at", "name", "status")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            return Response(
                {"detail": "必须指定 X-Workspace-Id 或 workspace_id。"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hb: HeartbeatMonitor = serializer.save(
            workspace_id=workspace_id,
            created_by=request.user if request.user.is_authenticated else None,
        )
        raw_token = hb.rotate_token(save=True)
        if not hb.is_active:
            hb.status = HeartbeatStatus.PAUSED
            hb.save(update_fields=["status", "updated_at"])
        data = self.get_serializer(hb).data
        data["initial_token"] = raw_token
        return Response(data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        hb: HeartbeatMonitor = serializer.save()
        if not hb.is_active and hb.status != HeartbeatStatus.PAUSED:
            hb.status = HeartbeatStatus.PAUSED
            hb.save(update_fields=["status", "updated_at"])
        elif hb.is_active and hb.status == HeartbeatStatus.PAUSED:
            hb.status = HeartbeatStatus.ALIVE if hb.last_ping_at else HeartbeatStatus.PENDING
            hb.save(update_fields=["status", "updated_at"])

    @extend_schema(summary="查看心跳 Token 明文（仅空间管理员）")
    @action(
        detail=True,
        methods=["get"],
        url_path="reveal-token",
        permission_classes=[IsWorkspaceAdmin],
    )
    def reveal_token(self, request, pk=None):
        hb = self.get_object()
        if not has_workspace_role(request.user, hb.workspace_id, WorkspaceRole.ADMIN):
            return Response(
                {"detail": "仅空间管理员可查看心跳 Token 明文。"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(
            {
                "heartbeat_id": hb.id,
                "token": hb.get_raw_token(),
                "token_preview": hb.token_preview,
            }
        )

    @extend_schema(summary="轮换心跳鉴权 Token")
    @action(
        detail=True,
        methods=["post"],
        url_path="rotate-token",
        permission_classes=[IsWorkspaceAdmin],
    )
    def rotate_token(self, request, pk=None):
        hb = self.get_object()
        raw = hb.rotate_token(save=True)
        return Response(
            {
                "heartbeat_id": hb.id,
                "token": raw,
                "token_preview": hb.token_preview,
            }
        )

    @extend_schema(summary="手动发送一次模拟心跳上报（验证连通与恢复）")
    @action(
        detail=True,
        methods=["post"],
        url_path="ping-test",
        permission_classes=[IsWorkspaceMember],
    )
    def ping_test(self, request, pk=None):
        hb = self.get_object()
        ip = (
            (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
            or request.META.get("REMOTE_ADDR", "")
        )
        result = record_heartbeat_ping(
            hb,
            client_ip=ip,
            payload={"manual_test": True, "triggered_by": getattr(request.user, "username", "")},
        )
        return Response({"ok": True, **result})

    @extend_schema(summary="立即执行当前空间心跳超时巡检")
    @action(
        detail=False,
        methods=["post"],
        url_path="check-now",
        permission_classes=[IsWorkspaceAdmin],
    )
    def check_now(self, request):
        ws_id = self.get_active_workspace_id()
        result = evaluate_missed_heartbeats(workspace_id=ws_id)
        return Response({"ok": True, **result})


class HeartbeatPingView(APIView):
    """Public Dead Man's Switch Ping Endpoint (GET / POST /api/v1/ingest/heartbeat/<heartbeat_key>/)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def _extract_token(self, request) -> str:
        header_token = (request.headers.get("X-BubuSentry-Token") or "").strip()
        if header_token:
            return header_token
        auth = (request.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return (request.query_params.get("token") or "").strip()

    def _handle_ping(self, request, heartbeat_key: str):
        hb = HeartbeatMonitor.objects.filter(heartbeat_key=heartbeat_key).first()
        if hb is None:
            return Response({"ok": False, "detail": "Heartbeat monitor not found."}, status=status.HTTP_404_NOT_FOUND)

        if hb.require_token:
            provided = self._extract_token(request)
            if not hb.verify_token(provided):
                return Response(
                    {"ok": False, "detail": "Invalid or missing heartbeat token."},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if not hb.is_active:
            return Response(
                {
                    "ok": True,
                    "paused": True,
                    "heartbeat_id": hb.id,
                    "status": hb.status,
                    "detail": "Heartbeat monitor is paused.",
                },
                status=status.HTTP_200_OK,
            )

        ip = (
            (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
            or request.META.get("REMOTE_ADDR", "")
        )
        payload = request.data if request.method == "POST" and request.data else None
        result = record_heartbeat_ping(hb, client_ip=ip, payload=payload)
        return Response({"ok": True, **result}, status=status.HTTP_200_OK)

    @extend_schema(summary="心跳保活上报 (GET)")
    def get(self, request, heartbeat_key: str):
        return self._handle_ping(request, heartbeat_key)

    @extend_schema(summary="心跳保活上报 (POST)")
    def post(self, request, heartbeat_key: str):
        return self._handle_ping(request, heartbeat_key)
