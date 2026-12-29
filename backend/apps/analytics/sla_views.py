"""DRF views & serializers for SLA config, SLA metrics, CSV export & Governance Report subscriptions."""
from __future__ import annotations

from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.timezones import validate_timezone_name
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin, validate_workspace_fk_fields
from apps.workspace.models import Workspace, WorkspaceRole
from apps.workspace.permissions import (
    IsWorkspaceAdmin,
    IsWorkspaceViewer,
    has_workspace_role,
    resolve_workspace_id,
)

from .models import (
    GovernanceReportRun,
    GovernanceReportSubscription,
    ReportPeriod,
    WorkspaceSlaConfig,
)
from .sla import (
    SEVERITIES,
    build_governance_report_markdown,
    compute_sla_metrics,
    render_sla_csv,
    send_governance_report,
)


class WorkspaceSlaConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkspaceSlaConfig
        fields = ("id", "workspace", "enabled", "targets_json", "updated_at")
        read_only_fields = ("id", "workspace", "updated_at")

    def validate_targets_json(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("targets_json 必须是字典结构。")
        cleaned = {}
        for sev in SEVERITIES:
            raw = value.get(sev)
            if not isinstance(raw, dict):
                continue
            item = {}
            for k in ("mtta_seconds", "mttr_seconds"):
                v = raw.get(k)
                if v in (None, "", 0):
                    item[k] = None
                else:
                    try:
                        iv = int(v)
                    except (TypeError, ValueError):
                        raise serializers.ValidationError(f"{sev}.{k} 必须是正整数秒数。")
                    if iv < 0 or iv > 86400 * 30:
                        raise serializers.ValidationError(f"{sev}.{k} 超出合理范围。")
                    item[k] = iv
            cleaned[sev] = item
        return cleaned


class GovernanceReportSubscriptionSerializer(serializers.ModelSerializer):
    channel_name = serializers.CharField(source="channel.name", read_only=True, default="")
    channel_type = serializers.CharField(source="channel.channel_type", read_only=True, default="")

    class Meta:
        model = GovernanceReportSubscription
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "period",
            "schedule_day",
            "schedule_hour",
            "timezone_name",
            "retry_grace_hours",
            "channel",
            "channel_name",
            "channel_type",
            "include_sla",
            "include_noise_top",
            "include_open_postmortem_actions",
            "is_active",
            "last_sent_at",
            "last_status",
            "last_error",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "last_sent_at", "last_status", "last_error", "created_at", "updated_at")

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"channel": "推送通知渠道"})
        channel = attrs.get("channel")
        if channel is not None and not channel.is_active:
            raise serializers.ValidationError({"channel": "所选推送通知渠道已停用，请先启用或选择其他渠道。"})
        period = attrs.get("period", self.instance.period if self.instance else ReportPeriod.WEEKLY)
        day = attrs.get("schedule_day", self.instance.schedule_day if self.instance else 1)
        hour = attrs.get("schedule_hour", self.instance.schedule_hour if self.instance else 9)
        if period == ReportPeriod.WEEKLY and not (1 <= int(day) <= 7):
            raise serializers.ValidationError({"schedule_day": "周报推送日期必须在 1（周一）~ 7（周日）之间。"})
        if period == ReportPeriod.MONTHLY and not (1 <= int(day) <= 28):
            raise serializers.ValidationError({"schedule_day": "月报推送日期必须在 1 ~ 28 号之间。"})
        if not (0 <= int(hour) <= 23):
            raise serializers.ValidationError({"schedule_hour": "推送小时必须在 0 ~ 23 之间。"})
        tz_name = attrs.get("timezone_name", self.instance.timezone_name if self.instance else "Asia/Shanghai")
        try:
            attrs["timezone_name"] = validate_timezone_name(tz_name)
        except ValueError as exc:
            raise serializers.ValidationError({"timezone_name": str(exc)})
        return attrs


class GovernanceReportRunListSerializer(serializers.ModelSerializer):
    """Lightweight list serializer stripping full `markdown_body` (Rule 10)."""

    triggered_by_name = serializers.SerializerMethodField()

    class Meta:
        model = GovernanceReportRun
        fields = (
            "id",
            "workspace",
            "subscription",
            "subscription_name",
            "period",
            "days",
            "channel_name",
            "status",
            "error_msg",
            "summary_json",
            "triggered_by",
            "triggered_by_name",
            "created_at",
        )
        read_only_fields = fields

    def get_triggered_by_name(self, obj: GovernanceReportRun) -> str:
        u = obj.triggered_by
        return (getattr(u, "name", "") or u.username) if u else "Celery 定时任务"


class GovernanceReportRunDetailSerializer(GovernanceReportRunListSerializer):
    class Meta(GovernanceReportRunListSerializer.Meta):
        fields = GovernanceReportRunListSerializer.Meta.fields + ("markdown_body",)
        read_only_fields = fields


class WorkspaceSlaConfigView(APIView):
    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="获取当前空间的 P0~P4 MTTA/MTTR SLA 目标阈值配置")
    def get(self, request):
        ws_id = resolve_workspace_id(request)
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        cfg = WorkspaceSlaConfig.objects.filter(workspace_id=ws_id).first()
        if not cfg:
            return Response({"id": None, "workspace": ws_id, "enabled": False, "targets_json": {}, "updated_at": None})
        return Response(WorkspaceSlaConfigSerializer(cfg).data)

    @extend_schema(summary="更新当前空间的 P0~P4 MTTA/MTTR SLA 目标阈值配置")
    def put(self, request):
        return self._save(request, partial=False)

    @extend_schema(summary="部分更新当前空间的 SLA 目标阈值配置")
    def patch(self, request):
        return self._save(request, partial=True)

    def _save(self, request, *, partial: bool):
        ws_id = resolve_workspace_id(request)
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        if not has_workspace_role(request.user, ws_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅协作空间管理员可修改 SLA 目标配置。"}, status=403)
        cfg = WorkspaceSlaConfig.objects.filter(workspace_id=ws_id).first()
        if cfg:
            ser = WorkspaceSlaConfigSerializer(cfg, data=request.data, partial=partial)
            ser.is_valid(raise_exception=True)
            obj = ser.save(updated_by=request.user)
        else:
            ser = WorkspaceSlaConfigSerializer(data=request.data, partial=partial)
            ser.is_valid(raise_exception=True)
            obj = ser.save(workspace_id=ws_id, updated_by=request.user)
        return Response(WorkspaceSlaConfigSerializer(obj).data)


class AnalyticsSlaMetricsView(APIView):
    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="查询当前空间的 SLA 达标率、违约数与按团队/服务维度排行")
    def get(self, request):
        ws_id = resolve_workspace_id(request)
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        try:
            days = int(request.query_params.get("days", 30))
        except (TypeError, ValueError):
            days = 30
        return Response(compute_sla_metrics(ws_id, days=days))


class AnalyticsSlaExportView(APIView):
    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="导出当前空间 SLA 达标度量报表（Excel 兼容 UTF-8 CSV）")
    def get(self, request):
        ws_id = resolve_workspace_id(request)
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        try:
            days = int(request.query_params.get("days", 30))
        except (TypeError, ValueError):
            days = 30
        metrics = compute_sla_metrics(ws_id, days=days)
        csv_text = render_sla_csv(metrics)
        resp = HttpResponse(csv_text, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="bubusentry_sla_{ws_id}_{days}d.csv"'
        return resp


class GovernanceReportSubscriptionViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    queryset = GovernanceReportSubscription.objects.select_related("channel", "workspace", "created_by").all()
    serializer_class = GovernanceReportSubscriptionSerializer
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_action_roles = {"preview": WorkspaceRole.VIEWER}
    filterset_fields = ("period", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("created_at", "last_sent_at", "name")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["workspace_id"] = self.get_active_workspace_id()
        return ctx

    def get_create_save_kwargs(self, serializer, workspace_id: int) -> dict:
        return {"workspace_id": workspace_id, "created_by": self.request.user}

    @extend_schema(summary="在线预览当前订阅生成的治理报告 Markdown 内容")
    @action(detail=True, methods=["post"], url_path="preview")
    def preview(self, request, pk=None):
        sub = self.get_object()
        days = 30 if sub.period == ReportPeriod.MONTHLY else 7
        md, summary = build_governance_report_markdown(
            sub.workspace,
            days=days,
            period=sub.period,
            include_sla=sub.include_sla,
            include_noise_top=sub.include_noise_top,
            include_open_postmortem_actions=sub.include_open_postmortem_actions,
        )
        return Response({"markdown": md, "summary": summary, "days": days})

    @extend_schema(summary="立即生成并发送一次治理报告到绑定的通知渠道")
    @action(detail=True, methods=["post"], url_path="send-now")
    def send_now(self, request, pk=None):
        sub = self.get_object()
        run = send_governance_report(sub, actor=request.user)
        return Response(GovernanceReportRunDetailSerializer(run).data, status=status.HTTP_200_OK)

    @extend_schema(summary="无需建订阅，直接预览当前空间即时治理报告")
    @action(detail=False, methods=["get"], url_path="instant-preview")
    def instant_preview(self, request):
        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        ws = Workspace.objects.filter(pk=ws_id).first()
        if not ws:
            return Response({"detail": "协作空间不存在。"}, status=404)
        period = str(request.query_params.get("period") or ReportPeriod.WEEKLY)
        days = 30 if period == ReportPeriod.MONTHLY else 7
        md, summary = build_governance_report_markdown(ws, days=days, period=period)
        return Response({"markdown": md, "summary": summary, "days": days})


class GovernanceReportRunViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    queryset = GovernanceReportRun.objects.select_related("subscription", "triggered_by", "workspace").all()
    pagination_class = BubuPagination
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("subscription", "period", "status")
    search_fields = ("subscription_name", "channel_name")
    ordering_fields = ("created_at",)

    def get_serializer_class(self):
        if getattr(self, "action", None) == "retrieve":
            return GovernanceReportRunDetailSerializer
        return GovernanceReportRunListSerializer
