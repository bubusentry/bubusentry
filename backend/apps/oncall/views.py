from datetime import datetime, time

from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.notifications.models import NotificationChannel
from apps.workspace.mixins import BubuPagination, NestedWorkspaceScopedMixin, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember, has_workspace_role
from apps.workspace.serializers import UserBriefSerializer

from .calendar_engine import aggregate_user_shifts, build_shifts_ics, is_within_service_calendar
from .engine import generate_schedule_calendar, resolve_oncall_user
from .models import (
    EscalationPolicy,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    ServiceCalendar,
    ServiceCalendarException,
)
from .serializers import (
    EscalationPolicySerializer,
    OnCallLayerSerializer,
    OnCallOverrideSerializer,
    OnCallScheduleSerializer,
    ServiceCalendarExceptionSerializer,
    ServiceCalendarSerializer,
)


class OnCallScheduleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for On-Call Schedules + current responder + 30-day calendar preview."""

    queryset = OnCallSchedule.objects.select_related("team").prefetch_related("layers").all()
    serializer_class = OnCallScheduleSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("team", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("name", "created_at")

    def _build_batch_serializer_context(self, schedules: list[OnCallSchedule]) -> dict:
        ctx = self.get_serializer_context()
        now = timezone.now()
        schedule_ids = [s.id for s in schedules]
        ws_ids = {s.workspace_id for s in schedules}

        all_user_ids: set[int] = set()
        all_channel_ids: set[int] = set()
        for s in schedules:
            for cid in s.notify_channel_ids or []:
                if str(cid).isdigit():
                    all_channel_ids.add(int(cid))
            for layer in s.layers.all():
                for uid in layer.user_ids or []:
                    if str(uid).isdigit():
                        all_user_ids.add(int(uid))

        active_overrides_by_schedule: dict[int, list[OnCallOverride]] = {sid: [] for sid in schedule_ids}
        if schedule_ids:
            overrides = list(
                OnCallOverride.objects.select_related("user")
                .filter(schedule_id__in=schedule_ids, starts_at__lte=now, ends_at__gt=now)
                .order_by("-created_at")
            )
            for ov in overrides:
                active_overrides_by_schedule.setdefault(ov.schedule_id, []).append(ov)
                all_user_ids.add(ov.user_id)

        User = get_user_model()
        users_by_id: dict[int, object] = {}
        user_briefs_by_id: dict[int, dict] = {}
        if all_user_ids:
            for u in User.objects.select_related("dept").prefetch_related("role").filter(id__in=all_user_ids):
                users_by_id[u.id] = u
                user_briefs_by_id[u.id] = UserBriefSerializer(u).data

        channels_by_id: dict[tuple[int, int], dict] = {}
        if all_channel_ids and ws_ids:
            for c in NotificationChannel.objects.filter(workspace_id__in=ws_ids, id__in=all_channel_ids):
                channels_by_id[(c.workspace_id, c.id)] = {
                    "id": c.id,
                    "name": c.name,
                    "channel_type": c.channel_type,
                    "is_active": bool(c.is_active),
                }

        ctx.update(
            {
                "oncall_now": now,
                "active_overrides_by_schedule": active_overrides_by_schedule,
                "users_by_id": users_by_id,
                "user_briefs_by_id": user_briefs_by_id,
                "channels_by_id": channels_by_id,
            }
        )
        return ctx

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        ctx = self._build_batch_serializer_context(items)
        serializer = self.get_serializer_class()(items, many=True, context=ctx)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        ctx = self._build_batch_serializer_context([instance])
        serializer = self.get_serializer_class()(instance, context=ctx)
        return Response(serializer.data)

    @extend_schema(summary="查询排班表当前实时值班人")
    @action(detail=True, methods=["get"], url_path="current")
    def current(self, request, pk=None):
        schedule = self.get_object()
        at_raw = request.query_params.get("at")
        at_dt = parse_datetime(at_raw) if at_raw else None
        return Response(
            {
                "schedule_id": schedule.id,
                "schedule_name": schedule.name,
                "current": resolve_oncall_user(schedule.id, at_time=at_dt),
            }
        )

    @extend_schema(summary="预览排班表任意起始日期与天数的日历（支持按年月月历查询）")
    @action(detail=True, methods=["get"], url_path="calendar")
    def calendar(self, request, pk=None):
        schedule = self.get_object()
        start_raw = (request.query_params.get("start") or "").strip()
        start_dt = None
        if start_raw:
            start_dt = parse_datetime(start_raw)
            if start_dt is None:
                parsed_d = parse_date(start_raw)
                if parsed_d is not None:
                    start_dt = timezone.make_aware(
                        datetime.combine(parsed_d, time(0, 0)),
                        timezone.get_current_timezone(),
                    )
        try:
            days = int(request.query_params.get("days", 42))
        except ValueError:
            days = 42
        return Response(
            {
                "schedule_id": schedule.id,
                "schedule_name": schedule.name,
                "timezone": schedule.timezone_name,
                "days": generate_schedule_calendar(schedule.id, start_dt=start_dt, days=days),
            }
        )

    @extend_schema(summary="聚合当前用户在当前空间跨排班表的实时值班状态与未来 N 天班次清单（我的值班）")
    @action(detail=False, methods=["get"], url_path="my-shifts")
    def my_shifts(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return Response({"active_now": [], "shifts": [], "summary": {"active_schedule_count": 0, "upcoming_shift_count": 0, "primary_days": 0, "backup_days": 0}})
        start_raw = (request.query_params.get("start") or "").strip()
        start_dt = None
        if start_raw:
            start_dt = parse_datetime(start_raw)
            if start_dt is None:
                parsed_d = parse_date(start_raw)
                if parsed_d is not None:
                    start_dt = timezone.make_aware(
                        datetime.combine(parsed_d, time(0, 0)),
                        timezone.get_current_timezone(),
                    )
        try:
            days = int(request.query_params.get("days", 30))
        except ValueError:
            days = 30
        target_user_id = request.user.id
        if request.query_params.get("user_id") and str(request.query_params.get("user_id")).isdigit():
            target_user_id = int(request.query_params.get("user_id"))
        return Response(aggregate_user_shifts(workspace_id, target_user_id, start_dt=start_dt, days=days))

    @extend_schema(summary="导出当前用户未来 N 天值班日历为标准 .ics 文件（支持导入手机/企微/飞书日历）")
    @action(detail=False, methods=["get"], url_path="my-shifts-ics")
    def my_shifts_ics(self, request):
        workspace_id = self.get_active_workspace_id()
        if not workspace_id:
            return HttpResponse("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n", content_type="text/calendar; charset=utf-8")
        try:
            days = int(request.query_params.get("days", 60))
        except ValueError:
            days = 60
        data = aggregate_user_shifts(workspace_id, request.user.id, days=days)
        user_label = getattr(request.user, "name", "") or request.user.username
        ics_body = build_shifts_ics(
            shifts=data["shifts"],
            calendar_title=f"BubuSentry 我的值班 ({user_label})",
        )
        resp = HttpResponse(ics_body, content_type="text/calendar; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="bubusentry-my-oncall-{request.user.username}.ics"'
        return resp


class OnCallLayerViewSet(NestedWorkspaceScopedMixin, viewsets.ModelViewSet):
    """Manage rotation layers inside an OnCallSchedule."""

    queryset = OnCallLayer.objects.all().order_by("priority", "id")
    serializer_class = OnCallLayerSerializer
    parent_model = OnCallSchedule
    parent_url_kwarg = "schedule_id"
    parent_field_name = "schedule"
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ("priority", "id")

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        all_uids = {int(uid) for layer in items for uid in (layer.user_ids or []) if str(uid).isdigit()}
        User = get_user_model()
        user_briefs_by_id = (
            {
                u.id: UserBriefSerializer(u).data
                for u in User.objects.select_related("dept").prefetch_related("role").filter(id__in=all_uids)
            }
            if all_uids
            else {}
        )
        ctx = self.get_serializer_context()
        ctx["user_briefs_by_id"] = user_briefs_by_id
        serializer = self.get_serializer_class()(items, many=True, context=ctx)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)


class OnCallOverrideViewSet(NestedWorkspaceScopedMixin, viewsets.ModelViewSet):
    """Manage temporary shift overrides inside an OnCallSchedule (members can swap shifts)."""

    queryset = OnCallOverride.objects.select_related("user").all().order_by("-starts_at")
    serializer_class = OnCallOverrideSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_write_role = WorkspaceRole.MEMBER
    parent_model = OnCallSchedule
    parent_url_kwarg = "schedule_id"
    parent_field_name = "schedule"
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ("starts_at", "created_at")

    def get_nested_create_kwargs(self, parent) -> dict:
        return {"schedule": parent, "created_by": self.request.user}


class EscalationPolicyViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for multi-level EscalationPolicies with nested steps."""

    queryset = EscalationPolicy.objects.select_related("team").prefetch_related(
        "steps", "steps__schedule", "steps__target_team"
    ).all()
    serializer_class = EscalationPolicySerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_action_roles = {"simulate": WorkspaceRole.VIEWER}
    filterset_fields = ("team", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("name", "created_at")

    @extend_schema(summary="按固定时间点模拟评估升级策略（排班/替班/日历/免打扰/渠道，S17-01）")
    @action(detail=True, methods=["post"], url_path="simulate")
    def simulate(self, request, pk=None):
        from .engine import simulate_escalation_policy_at_time

        policy = self.get_object()
        data = request.data if isinstance(request.data, dict) else {}

        at_raw = str(data.get("at_time") or "").strip()
        at_dt = None
        if at_raw:
            at_dt = parse_datetime(at_raw)
            if at_dt is None:
                parsed_d = parse_date(at_raw)
                if parsed_d is not None:
                    at_dt = timezone.make_aware(
                        datetime.combine(parsed_d, time(9, 0)),
                        timezone.get_current_timezone(),
                    )
            if at_dt is None:
                return Response(
                    {"at_time": ["无效的时间格式，请使用 ISO-8601 格式（如 2026-12-20T02:30:00+08:00）。"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        severity = str(data.get("severity") or "P1").strip().upper()
        if severity not in ("P0", "P1", "P2", "P3", "P4"):
            return Response({"severity": ["级别必须为 P0~P4。"]}, status=status.HTTP_400_BAD_REQUEST)

        calendar = None
        cal_id = data.get("calendar_id")
        if cal_id not in (None, ""):
            if not str(cal_id).isdigit():
                return Response({"calendar_id": ["服务日历 ID 必须为整数。"]}, status=status.HTTP_400_BAD_REQUEST)
            calendar = ServiceCalendar.objects.filter(
                workspace_id=policy.workspace_id, pk=int(cal_id)
            ).first()
            if calendar is None:
                return Response(
                    {"calendar_id": ["所选服务日历不属于当前协作空间或不存在。"]},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        cal_mode = str(data.get("calendar_match_mode") or "always").strip()
        if cal_mode not in ("always", "in_hours", "off_hours"):
            cal_mode = "always"

        extra_cids = [int(c) for c in (data.get("extra_channel_ids") or []) if str(c).isdigit()]
        result = simulate_escalation_policy_at_time(
            policy,
            at_time=at_dt,
            severity=severity,
            calendar=calendar,
            calendar_match_mode=cal_mode,
            extra_channel_ids=extra_cids,
        )
        return Response(result)


class ServiceCalendarViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for ServiceCalendars (working hours & holiday/workday exceptions) + Dry-Run check."""

    queryset = ServiceCalendar.objects.prefetch_related("exceptions").all()
    serializer_class = ServiceCalendarSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("is_active",)
    search_fields = ("name", "description")
    ordering_fields = ("name", "created_at")

    @extend_schema(summary="测试任意时间点是否命中该服务日历的工作时段（Dry-Run 预览）")
    @action(detail=True, methods=["get"], url_path="check")
    def check_time(self, request, pk=None):
        calendar = self.get_object()
        at_raw = (request.query_params.get("at") or "").strip()
        at_dt = parse_datetime(at_raw) if at_raw else None
        result = is_within_service_calendar(calendar, at_time=at_dt)
        return Response(
            {
                "calendar_id": calendar.id,
                "calendar_name": calendar.name,
                **result,
            }
        )


class ServiceCalendarExceptionViewSet(NestedWorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for holiday/workday exception dates inside a ServiceCalendar."""

    queryset = ServiceCalendarException.objects.all().order_by("date")
    serializer_class = ServiceCalendarExceptionSerializer
    parent_model = ServiceCalendar
    parent_url_kwarg = "calendar_id"
    parent_field_name = "calendar"
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ("exception_type",)
    ordering_fields = ("date", "created_at")
