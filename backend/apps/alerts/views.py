import logging

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.enrichments.matchers import evaluate_matchers
from apps.integrations.serializers import RawEventSerializer
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember
from apps.workspace.policy import resolve_user_alert_capabilities

logger = logging.getLogger(__name__)

from .broadcaster import publish_alert_event
from .commands import (  # noqa: F401 - sync_alert_labels re-exported for callers/tests
    AlertCommandError,
    add_alert_labels,
    batch_close_alerts,
    batch_handle_alerts,
    edit_alert_action_log,
    handle_alert as execute_handle_alert,
    remove_alert_labels,
    sync_alert_labels,
)
from .silence import apply_silence_rule_to_existing_alerts, reconcile_expired_silences
from .models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertHandlingStatus,
    AlertLabel,
    DropRule,
    InhibitRule,
    SilenceRule,
)
from .serializers import (
    AlertActionLogSerializer,
    AlertActionLogUpdateSerializer,
    AlertAddLabelsSerializer,
    AlertBatchCloseSerializer,
    AlertBatchHandleSerializer,
    AlertHandleSerializer,
    AlertSerializer,
    DropRuleSerializer,
    InhibitRuleSerializer,
    SilenceRuleSerializer,
)


def _actor_display(user) -> str:
    if not user or not user.is_authenticated:
        return "system"
    return getattr(user, "name", "") or user.username


def _parse_query_datetime(raw: str | None):
    if not raw:
        return None
    dt = parse_datetime(raw.strip())
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _apply_label_filters(qs, workspace_id: int | None, raw_labels: list[str]):
    """Apply multiple `label=k:v` filters using AlertLabel B-Tree index `(workspace_id, label_key, label_value)`."""
    for item in raw_labels:
        if ":" not in item:
            continue
        k, v = item.split(":", 1)
        k, v = k.strip(), v.strip()
        if not k:
            continue
        sub = AlertLabel.objects.filter(label_key=k, label_value=v)
        if workspace_id is not None:
            sub = sub.filter(workspace_id=workspace_id)
        qs = qs.filter(id__in=sub.values("alert_id"))
    return qs


class AlertViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    Real-time on-call Alert Console APIs:
      - Multi-label B-Tree filtering (MySQL 8.0 & PostgreSQL 15+)
      - Label facets for left sidebar tag counts
      - Manual on-call handling (process / observe / ignore / close / reopen)
      - Batch close by filters
      - Manual label addition
      - Raw event history & action logs
    """

    queryset = Alert.objects.select_related(
        "workspace",
        "integration",
        "incident",
        "handled_by",
        "silenced_by_rule",
        "inhibited_by_rule",
        "inhibited_by_alert",
    ).all()
    serializer_class = AlertSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    workspace_action_roles = {"decision_trace": WorkspaceRole.VIEWER}
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ("last_fired_at", "first_fired_at", "updated_at", "severity", "trigger_count")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        workspace_id = self.get_active_workspace_id()

        status_param = params.get("status")
        if status_param:
            qs = qs.filter(status__in=[s.strip() for s in status_param.split(",") if s.strip()])

        alert_id_param = (params.get("alert_id") or params.get("id") or "").strip()
        if alert_id_param:
            alert_ids = [int(x.strip()) for x in alert_id_param.split(",") if x.strip().isdigit()]
            if alert_ids:
                qs = qs.filter(id__in=alert_ids)

        incident_param = (params.get("incident") or params.get("incident_id") or "").strip()
        if incident_param.isdigit():
            qs = qs.filter(incident_id=int(incident_param))

        handling_param = params.get("handling_status")
        if handling_param:
            qs = qs.filter(
                handling_status__in=[s.strip() for s in handling_param.split(",") if s.strip()]
            )

        severity_param = params.get("severity")
        if severity_param:
            qs = qs.filter(
                severity__in=[s.strip().upper() for s in severity_param.split(",") if s.strip()]
            )

        silenced_param = params.get("is_silenced")
        if silenced_param is not None and silenced_param != "":
            val = silenced_param.lower() in ("true", "1", "yes")
            qs = qs.filter(is_silenced=val)

        flapping_param = params.get("is_flapping")
        if flapping_param is not None and flapping_param != "":
            f_val = flapping_param.lower() in ("true", "1", "yes")
            qs = qs.filter(is_flapping=f_val)

        silenced_rule_param = (params.get("silenced_by_rule") or "").strip()
        if silenced_rule_param.isdigit():
            qs = qs.filter(silenced_by_rule_id=int(silenced_rule_param))

        mine_param = (params.get("mine") or params.get("related_to_me") or "").strip().lower()
        if mine_param in ("true", "1", "yes"):
            qs = qs.filter(Q(handled_by=self.request.user) | Q(incident__assignee=self.request.user))

        host_param = (params.get("host") or "").strip()
        if host_param:
            label_host_ids = AlertLabel.objects.filter(
                label_key__in=("host", "instance", "ip", "host_ip"),
                label_value__icontains=host_param,
            )
            if workspace_id is not None:
                label_host_ids = label_host_ids.filter(workspace_id=workspace_id)
            qs = qs.filter(Q(host__icontains=host_param) | Q(id__in=label_host_ids.values("alert_id")))

        # Filter by alert source (Integration IDs and/or adapter_type)
        integration_param = (params.get("integration") or params.get("integration_id") or "").strip()
        if integration_param:
            integration_ids = [int(x.strip()) for x in integration_param.split(",") if x.strip().isdigit()]
            if integration_ids:
                qs = qs.filter(integration_id__in=integration_ids)

        adapter_param = (params.get("adapter_type") or "").strip()
        if adapter_param:
            adapter_types = [x.strip() for x in adapter_param.split(",") if x.strip()]
            if adapter_types:
                if "heartbeat" in adapter_types:
                    qs = qs.filter(Q(integration__adapter_type__in=adapter_types) | Q(integration__isnull=True))
                else:
                    qs = qs.filter(integration__adapter_type__in=adapter_types)

        time_field = (params.get("time_field") or "last_fired_at").strip()
        if time_field not in ("last_fired_at", "first_fired_at"):
            time_field = "last_fired_at"

        starts_from = _parse_query_datetime(params.get("starts_from"))
        if starts_from:
            qs = qs.filter(**{f"{time_field}__gte": starts_from})

        ends_at = _parse_query_datetime(params.get("ends_at"))
        if ends_at:
            qs = qs.filter(**{f"{time_field}__lte": ends_at})

        updated_after = _parse_query_datetime(params.get("updated_after"))
        if updated_after:
            qs = qs.filter(updated_at__gt=updated_after)

        raw_labels = params.getlist("label")
        if raw_labels:
            qs = _apply_label_filters(qs, workspace_id, raw_labels)

        search_param = (params.get("search") or "").strip()
        if search_param:
            text_q = (
                Q(title__icontains=search_param)
                | Q(description__icontains=search_param)
                | Q(host__icontains=search_param)
            )
            label_qs = AlertLabel.objects.all()
            if workspace_id is not None:
                label_qs = label_qs.filter(workspace_id=workspace_id)

            kv_sep = "=" if "=" in search_param else (":" if ":" in search_param else None)
            if kv_sep:
                k_part, v_part = search_param.split(kv_sep, 1)
                k_clean = k_part.strip()
                v_clean = v_part.strip()
                kv_filter = Q(label_key__icontains=search_param) | Q(label_value__icontains=search_param)
                if k_clean and v_clean:
                    kv_filter |= Q(label_key__iexact=k_clean, label_value__icontains=v_clean)
                elif k_clean:
                    kv_filter |= Q(label_key__iexact=k_clean)
                matched_label_ids = label_qs.filter(kv_filter).values("alert_id")
            else:
                matched_label_ids = label_qs.filter(
                    Q(label_key__icontains=search_param) | Q(label_value__icontains=search_param)
                ).values("alert_id")

            qs = qs.filter(text_q | Q(id__in=matched_label_ids))

        if getattr(self, "action", None) in ("list", "retrieve"):
            from apps.aiops.models import AiDiagnosisRun, AiRunStatus

            linked_runs = AiDiagnosisRun.objects.filter(
                Q(alert_id=OuterRef("pk"))
                | Q(incident_id__isnull=False, incident_id=OuterRef("incident_id")),
                status=AiRunStatus.SUCCEEDED,
            )
            qs = qs.annotate(
                has_ai_diagnosis=Exists(linked_runs),
                has_ai_adopted=Exists(linked_runs.filter(adopted_at__isnull=False)),
            )

        return qs

    def list(self, request, *args, **kwargs):
        ws_id = self.get_active_workspace_id()
        reconcile_expired_silences(workspace_id=ws_id)
        from .inhibit import reconcile_inhibited_alerts

        reconcile_inhibited_alerts(workspace_id=ws_id)
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        ws_id = self.get_active_workspace_id()
        reconcile_expired_silences(workspace_id=ws_id)
        from .inhibit import reconcile_inhibited_alerts

        reconcile_inhibited_alerts(workspace_id=ws_id)
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(summary="获取当前空间活跃告警的热门标签聚合计数（用于告警台左侧标签树）")
    @action(detail=False, methods=["get"], url_path="label-facets")
    def label_facets(self, request):
        from apps.enrichments.models import TagDefinition
        from .inhibit import reconcile_inhibited_alerts

        ws_id = self.get_active_workspace_id()
        reconcile_expired_silences(workspace_id=ws_id)
        reconcile_inhibited_alerts(workspace_id=ws_id)

        include_closed = request.query_params.get("include_closed", "false").lower() == "true"
        include_silenced = request.query_params.get("include_silenced", "false").lower() == "true"
        only_silenced = request.query_params.get("only_silenced", "false").lower() == "true"

        base_qs = self.get_queryset()
        if not include_closed:
            base_qs = base_qs.exclude(handling_status=AlertHandlingStatus.CLOSED)

        silenced_total = base_qs.filter(is_silenced=True).count()

        if only_silenced:
            alert_qs = base_qs.filter(is_silenced=True)
        elif not include_silenced:
            alert_qs = base_qs.filter(is_silenced=False)
        else:
            alert_qs = base_qs

        rows = list(
            AlertLabel.objects.filter(alert_id__in=alert_qs.values("id"))
            .values("label_key", "label_value")
            .annotate(count=Count("alert_id", distinct=True))
            .order_by("-count", "label_key", "label_value")[:100]
        )

        # Enrich with active TagDefinition metadata (exact key:value > key-level fallback)
        workspace_id = self.get_active_workspace_id()
        exact_defs: dict[tuple[str, str], TagDefinition] = {}
        key_defs: dict[str, TagDefinition] = {}
        tag_meta: dict[str, dict] = {}
        if workspace_id:
            for td in TagDefinition.objects.filter(workspace_id=workspace_id, is_active=True):
                meta_obj = {
                    "tag_id": td.id,
                    "managed": True,
                    "display_name": td.display_name,
                    "color": td.color,
                    "category": td.category,
                }
                if td.label_value == "":
                    key_defs[td.label_key] = td
                    tag_meta[td.label_key] = meta_obj
                else:
                    exact_defs[(td.label_key, td.label_value)] = td
                    tag_meta[f"{td.label_key}:{td.label_value}"] = meta_obj

        # Summary counters for console header
        summary = alert_qs.aggregate(
            total=Count("id"),
            p0=Count("id", filter=Q(severity="P0")),
            p1=Count("id", filter=Q(severity="P1")),
            unhandled=Count("id", filter=Q(handling_status=AlertHandlingStatus.UNHANDLED)),
        )
        summary["silenced"] = silenced_total

        facets = []
        for r in rows:
            lk = r["label_key"]
            lv = r["label_value"]
            exact_td = exact_defs.get((lk, lv))
            key_td = key_defs.get(lk)
            facets.append(
                {
                    "label_key": lk,
                    "label_value": lv,
                    "label": f"{lk}:{lv}",
                    "count": r["count"],
                    "tag_id": exact_td.id if exact_td else None,
                    "managed": exact_td is not None,
                    "display_name": exact_td.display_name if exact_td else "",
                    "color": (exact_td.color if exact_td and exact_td.color else (key_td.color if key_td else "")),
                    "category": (exact_td.category if exact_td and exact_td.category else (key_td.category if key_td else "")),
                }
            )

        return Response(
            {
                "summary": summary,
                "facets": facets,
                "tag_meta": tag_meta,
            }
        )

    @extend_schema(
        summary="人工值班处置告警（处理 / 观察 / 忽略 / 手动关闭 / 重新打开），并实时推送 SSE",
        request=AlertHandleSerializer,
    )
    @action(detail=True, methods=["post"], url_path="handle")
    def handle_alert(self, request, pk=None):
        alert = self.get_object()
        serializer = AlertHandleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            serialized = execute_handle_alert(
                alert,
                actor=request.user,
                action=serializer.validated_data["action"],
                comment=serializer.validated_data["comment"],
            )
        except AlertCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(serialized)

    @extend_schema(
        summary="批量人工处置告警（处理 / 观察 / 忽略 / 手动关闭 / 重新打开），并实时推送 SSE",
        request=AlertBatchHandleSerializer,
    )
    @action(detail=False, methods=["post"], url_path="batch-handle")
    def batch_handle(self, request):
        serializer = AlertBatchHandleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        target_alerts = list(self.get_queryset().filter(id__in=serializer.validated_data["alert_ids"]))
        try:
            result = batch_handle_alerts(
                target_alerts,
                actor=request.user,
                action=serializer.validated_data["action"],
                comment=serializer.validated_data["comment"],
            )
        except AlertCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(result)

    @extend_schema(summary="按筛选条件或 ID 列表批量关闭告警", request=AlertBatchCloseSerializer)
    @action(detail=False, methods=["post"], url_path="batch-close")
    def batch_close(self, request):
        serializer = AlertBatchCloseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        workspace_id = self.get_active_workspace_id()
        qs = self.get_queryset().exclude(handling_status=AlertHandlingStatus.CLOSED)
        if data.get("alert_ids"):
            qs = qs.filter(id__in=data["alert_ids"])
        if data.get("integration_ids"):
            qs = qs.filter(integration_id__in=data["integration_ids"])
        if data.get("host"):
            qs = qs.filter(host__icontains=data["host"].strip())
        if data.get("title"):
            qs = qs.filter(title__icontains=data["title"].strip())
        if data.get("severity"):
            qs = qs.filter(severity=data["severity"].strip().upper())
        if data.get("labels"):
            qs = _apply_label_filters(qs, workspace_id, data["labels"])
        batch_time_field = data.get("time_field") or "last_fired_at"
        if data.get("starts_from"):
            qs = qs.filter(**{f"{batch_time_field}__gte": data["starts_from"]})
        if data.get("ends_at"):
            qs = qs.filter(**{f"{batch_time_field}__lte": data["ends_at"]})

        target_alerts = list(qs[:500])
        try:
            result = batch_close_alerts(
                target_alerts,
                actor=request.user,
                comment=data.get("comment") or "",
                workspace_id=workspace_id,
            )
        except AlertCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(result)

    @extend_schema(summary="为告警手动追加或移除自定义标签并同步倒排索引", request=AlertAddLabelsSerializer)
    @action(detail=True, methods=["post", "delete"], url_path="labels")
    def add_labels(self, request, pk=None):
        alert = self.get_object()
        if request.method == "DELETE":
            keys: list[str] = []
            q_key = (request.query_params.get("key") or "").strip()
            if q_key:
                keys.append(q_key)
            body_keys = request.data.get("keys") if isinstance(request.data, dict) else None
            if isinstance(body_keys, list):
                keys.extend(str(k).strip() for k in body_keys if str(k).strip())
            try:
                serialized = remove_alert_labels(alert, keys=keys, actor=request.user)
            except AlertCommandError as exc:
                return Response(exc.payload, status=exc.status_code)
            return Response(serialized)

        serializer = AlertAddLabelsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serialized = add_alert_labels(alert, labels=serializer.validated_data["labels"], actor=request.user)
        return Response(serialized)

    @extend_schema(summary="查看告警关联的历史原始报文")
    @action(detail=True, methods=["get"], url_path="raw-events")
    def raw_events(self, request, pk=None):
        alert = self.get_object()
        qs = alert.raw_events.all().order_by("-received_at")
        paginator = BubuPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(RawEventSerializer(page, many=True).data)

    @extend_schema(summary="查看告警全链路决策追踪（标准化/富化/静默/抑制/去重/路由/通知证据，S15-01）")
    @action(detail=True, methods=["get"], url_path="decision-trace")
    def decision_trace(self, request, pk=None):
        from .decision_trace import build_alert_decision_trace

        alert = self.get_object()
        return Response(build_alert_decision_trace(alert))

    @extend_schema(summary="查看告警的人工处置与系统操作记录")
    @action(detail=True, methods=["get"], url_path="action-logs")
    def action_logs(self, request, pk=None):
        alert = self.get_object()
        qs = alert.action_logs.all().order_by("-created_at")
        paginator = BubuPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(AlertActionLogSerializer(page, many=True).data)

    @extend_schema(
        summary="修改历史操作记录的处理措施/关闭理由（需空间策略授权，自动保留审计修改历史）",
        request=AlertActionLogUpdateSerializer,
    )
    @action(detail=True, methods=["patch"], url_path=r"action-logs/(?P<log_id>\d+)")
    def edit_action_log(self, request, pk=None, log_id=None):
        alert = self.get_object()
        serializer = AlertActionLogUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            log = edit_alert_action_log(
                alert,
                int(log_id),
                new_comment=serializer.validated_data["comment"],
                actor=request.user,
            )
        except AlertCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(AlertActionLogSerializer(log).data)


class SilenceRuleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for SilenceRules (once / cron / eternal) with optional retroactive silencing."""

    queryset = SilenceRule.objects.select_related("creator").annotate(
        silenced_alert_count=Count(
            "silenced_alerts",
            filter=Q(silenced_alerts__is_silenced=True)
            & ~Q(silenced_alerts__handling_status=AlertHandlingStatus.CLOSED),
            distinct=True,
        )
    )
    serializer_class = SilenceRuleSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    workspace_action_roles = {"decision_trace": WorkspaceRole.VIEWER}
    filterset_fields = ("mode", "is_active", "is_maintenance")
    search_fields = ("name", "reason")
    ordering_fields = ("created_at", "mode", "name")

    @extend_schema(summary="预览静默/维护窗口未来 N 次生效时间段")
    @action(detail=False, methods=["post"], url_path="preview-windows")
    def preview_windows(self, request):
        from .recurrence import preview_silence_windows

        data = request.data if isinstance(request.data, dict) else {}
        mode = str(data.get("mode") or "once").strip()
        starts_at = _parse_query_datetime(data.get("starts_at"))
        ends_at = _parse_query_datetime(data.get("ends_at"))
        try:
            cron_dur = max(1, int(data.get("cron_duration_minutes") or 60))
        except (TypeError, ValueError):
            cron_dur = 60
        try:
            count = max(1, min(20, int(data.get("count") or 5)))
        except (TypeError, ValueError):
            count = 5

        raw_tz = str(data.get("timezone_name") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        from apps.common.timezones import validate_timezone_name

        try:
            validated_tz = validate_timezone_name(raw_tz)
        except ValueError as exc:
            return Response({"timezone_name": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        windows = preview_silence_windows(
            mode=mode,
            starts_at=starts_at,
            ends_at=ends_at,
            cron_expr=str(data.get("cron_expr") or ""),
            cron_duration_minutes=cron_dur,
            recurrence_days=data.get("recurrence_days") if isinstance(data.get("recurrence_days"), list) else [],
            window_start_time=str(data.get("window_start_time") or ""),
            window_end_time=str(data.get("window_end_time") or ""),
            timezone_name=validated_tz,
            count=count,
        )
        return Response({"windows": windows, "count": len(windows)})

    def list(self, request, *args, **kwargs):
        reconcile_expired_silences(workspace_id=self.get_active_workspace_id())
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        apply_existing = serializer.validated_data.pop("apply_existing", True)
        workspace_id = self.get_validated_write_workspace_id()
        rule = serializer.save(workspace_id=workspace_id, creator=self.request.user)
        if apply_existing:
            apply_silence_rule_to_existing_alerts(rule, actor=self.request.user)

    def perform_update(self, serializer):
        apply_existing = serializer.validated_data.pop("apply_existing", False)
        rule = serializer.save()
        reconcile_expired_silences(workspace_id=rule.workspace_id)
        if apply_existing:
            apply_silence_rule_to_existing_alerts(rule, actor=self.request.user)

    def perform_destroy(self, instance):
        ws_id = instance.workspace_id
        rule_name = instance.name
        affected_ids = list(
            instance.silenced_alerts.filter(is_silenced=True)
            .exclude(handling_status=AlertHandlingStatus.CLOSED)
            .values_list("id", flat=True)
        )
        instance.delete()
        if affected_ids:
            reconcile_expired_silences(
                workspace_id=ws_id,
                removed_rule_name=rule_name,
                alert_ids=affected_ids,
            )


class InhibitRuleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for alert inhibition rules (suppress target symptom alerts while matching source alert is firing)."""

    queryset = InhibitRule.objects.all()
    serializer_class = InhibitRuleSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("is_active",)
    search_fields = ("name", "description")
    ordering_fields = ("priority", "created_at", "name")

    def perform_update(self, serializer):
        rule = serializer.save()
        from .inhibit import reconcile_inhibited_alerts

        reconcile_inhibited_alerts(workspace_id=rule.workspace_id)

    def perform_destroy(self, instance):
        ws_id = instance.workspace_id
        rule_name = instance.name
        affected_ids = list(
            instance.inhibited_alerts.filter(is_inhibited=True)
            .exclude(handling_status=AlertHandlingStatus.CLOSED)
            .values_list("id", flat=True)
        )
        instance.delete()
        if affected_ids:
            from .inhibit import reconcile_inhibited_alerts

            reconcile_inhibited_alerts(
                workspace_id=ws_id,
                removed_rule_name=rule_name,
                alert_ids=affected_ids,
            )


class DropRuleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for pre-persistence alert drop/exclusion rules."""

    queryset = DropRule.objects.all()
    serializer_class = DropRuleSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    filterset_fields = ("is_active",)
    search_fields = ("name", "description")
    ordering_fields = ("priority", "dropped_count", "created_at", "name")
