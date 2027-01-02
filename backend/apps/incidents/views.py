from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.alerts.models import Alert
from apps.alerts.serializers import AlertSerializer
from apps.workspace.grants import _get_user_rbac_context
from apps.workspace.mixins import BubuPagination, WorkspaceScopedMixin
from apps.workspace.models import Team, TeamMember, WorkspaceRole
from apps.workspace.permissions import IsWorkspaceAdmin, IsWorkspaceMember, has_workspace_role

from .insights import (
    analyze_incident_with_ai,
    correlate_changes_for_incident,
    find_similar_incidents,
    generate_postmortem_draft,
    get_or_build_insight_config,
    test_ai_provider_connection,
)
from .models import (
    Incident,
    IncidentLabel,
    IncidentStatus,
    RoutingRule,
    WarRoomStatus,
    WorkspaceInsightConfig,
)
from .serializers import (
    IncidentAckSerializer,
    IncidentAttachAlertsSerializer,
    IncidentBatchActionSerializer,
    IncidentCommentSerializer,
    IncidentManualCreateSerializer,
    IncidentMergeSerializer,
    IncidentPostmortemSerializer,
    IncidentReassignSerializer,
    IncidentResolveSerializer,
    IncidentSerializer,
    IncidentSnoozeSerializer,
    IncidentTimelineSerializer,
    IncidentUpdateSerializer,
    PostmortemGenerateInputSerializer,
    RoutingRuleSerializer,
    WorkspaceInsightConfigSerializer,
)
from .commands import (
    IncidentCommandError,
    ack_incident,
    add_incident_comment,
    attach_alerts_to_incident,
    batch_execute_incident_action_detailed,
    create_manual_incident,
    edit_incident_timeline,
    merge_incidents,
    reassign_incident,
    reopen_incident,
    resolve_incident,
    snooze_incident,
    unack_incident,
    update_incident_details,
    wake_incident,
)


def _get_user_team_ids(user, workspace_id: int | None) -> set[int]:
    """Resolve all Team IDs that `user` belongs to (direct TeamMember + RBAC Dept/Role linkage)."""
    if not user or not getattr(user, "is_authenticated", False):
        return set()
    tm_qs = TeamMember.objects.filter(user=user)
    team_qs = Team.objects.all()
    if workspace_id is not None:
        tm_qs = tm_qs.filter(team__workspace_id=workspace_id)
        team_qs = team_qs.filter(workspace_id=workspace_id)

    team_ids = set(tm_qs.values_list("team_id", flat=True))
    role_ids, _, ancestor_dept_ids = _get_user_rbac_context(user)
    if role_ids or ancestor_dept_ids:
        for t in team_qs.only("id", "linked_dept_ids", "linked_role_ids"):
            if t.id in team_ids:
                continue
            if role_ids and any(int(r) in role_ids for r in (t.linked_role_ids or []) if str(r).isdigit()):
                team_ids.add(t.id)
                continue
            if ancestor_dept_ids and any(
                int(d) in ancestor_dept_ids for d in (t.linked_dept_ids or []) if str(d).isdigit()
            ):
                team_ids.add(t.id)
    return team_ids


class RoutingRuleViewSet(WorkspaceScopedMixin, viewsets.ModelViewSet):
    """CRUD for alert grouping & routing rules."""

    queryset = RoutingRule.objects.select_related(
        "escalation_policy",
        "target_team",
        "target_schedule",
        "service_calendar",
        "topology_graph",
        "auto_warroom_channel",
    ).all()
    serializer_class = RoutingRuleSerializer
    permission_classes = [IsWorkspaceAdmin]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.ADMIN
    workspace_action_roles = {"preview": WorkspaceRole.VIEWER, "replay": WorkspaceRole.VIEWER}
    filterset_fields = ("target_type", "is_default", "is_active")
    search_fields = ("name", "description")
    ordering_fields = ("priority", "created_at", "name")

    @extend_schema(summary="只读预览样本事件的路由命中、拓扑归并与实际预计负责人 (S14-04)")
    @action(detail=False, methods=["post"], url_path="preview")
    def preview(self, request):
        from .service import preview_routing_decision

        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=status.HTTP_400_BAD_REQUEST)
        data = request.data if isinstance(request.data, dict) else {}
        normalized_event = {
            "title": str(data.get("title") or ""),
            "description": str(data.get("description") or ""),
            "severity": str(data.get("severity") or "P2"),
            "status": str(data.get("status") or "firing"),
            "host": str(data.get("host") or ""),
            "fingerprint": str(data.get("fingerprint") or ""),
            "labels": dict(data.get("labels") or {}) if isinstance(data.get("labels"), dict) else {},
        }
        decision = preview_routing_decision(ws_id, normalized_event)
        if decision is None:
            return Response(
                {
                    "matched": False,
                    "routing_preview": None,
                    "reason": "未命中任何启用中的路由规则，告警将停留在实时告警台，不会自动创建故障单。",
                }
            )
        return Response({"matched": True, "routing_preview": decision, "reason": ""})

    @extend_schema(summary="基于历史告警样本无副作用回放对比路由规则变更影响 (S15-03)")
    @action(detail=False, methods=["post"], url_path="replay")
    def replay(self, request):
        from apps.enrichments.matchers import MatcherValidationError, validate_matchers
        from apps.notifications.models import NotificationChannel
        from apps.oncall.models import EscalationPolicy, OnCallSchedule, ServiceCalendar
        from apps.workspace.models import Team

        from .models import TopologyGraph
        from .replay import replay_routing_rules_on_history

        ws_id = self.get_active_workspace_id()
        if ws_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=status.HTTP_400_BAD_REQUEST)

        data = request.data if isinstance(request.data, dict) else {}
        draft_rule = data.get("draft_rule")
        if draft_rule is not None:
            if not isinstance(draft_rule, dict):
                return Response({"draft_rule": ["必须为 JSON 对象"]}, status=status.HTTP_400_BAD_REQUEST)
            is_default = bool(draft_rule.get("is_default", False))
            matchers = draft_rule.get("matchers") if "matchers" in draft_rule else []
            try:
                validate_matchers(matchers, allow_empty=is_default)
            except MatcherValidationError as exc:
                return Response({"matchers": exc.errors}, status=status.HTTP_400_BAD_REQUEST)

            # Enforce strict workspace boundary on any referenced FK in draft_rule
            fk_checks = (
                ("escalation_policy", EscalationPolicy, "升级策略"),
                ("target_schedule", OnCallSchedule, "值班排班"),
                ("target_team", Team, "负责团队"),
                ("service_calendar", ServiceCalendar, "服务日历"),
                ("topology_graph", TopologyGraph, "限定业务拓扑"),
            )
            for field_name, model_cls, label in fk_checks:
                raw_val = draft_rule.get(field_name)
                if raw_val not in (None, ""):
                    if not str(raw_val).isdigit() or not model_cls.objects.filter(
                        workspace_id=ws_id, pk=int(raw_val)
                    ).exists():
                        return Response(
                            {field_name: [f"所选{label}不属于当前协作空间或不存在。"]},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
            ch_ids = [int(c) for c in (draft_rule.get("notify_channel_ids") or []) if str(c).isdigit()]
            if ch_ids:
                valid_ch = set(
                    NotificationChannel.objects.filter(workspace_id=ws_id, id__in=ch_ids).values_list("id", flat=True)
                )
                if set(ch_ids) - valid_ch:
                    return Response(
                        {"notify_channel_ids": ["包含不属于当前协作空间的通知渠道。"]},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

        try:
            window_hours = int(data.get("window_hours", 24))
            limit = int(data.get("limit", 200))
        except (TypeError, ValueError):
            return Response({"detail": "window_hours 与 limit 必须为整数。"}, status=status.HTTP_400_BAD_REQUEST)

        alert_ids = data.get("alert_ids")
        if alert_ids is not None and not isinstance(alert_ids, list):
            return Response({"alert_ids": ["必须为告警 ID 列表"]}, status=status.HTTP_400_BAD_REQUEST)
        disabled_rule_ids = data.get("disabled_rule_ids")
        if disabled_rule_ids is not None and not isinstance(disabled_rule_ids, list):
            return Response({"disabled_rule_ids": ["必须为规则 ID 列表"]}, status=status.HTTP_400_BAD_REQUEST)

        result = replay_routing_rules_on_history(
            ws_id,
            window_hours=window_hours,
            limit=limit,
            alert_ids=alert_ids,
            draft_rule=draft_rule,
            disabled_rule_ids=disabled_rule_ids,
        )
        return Response(result)


class IncidentViewSet(
    WorkspaceScopedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Human-facing Incident workbench APIs (ack / reassign / resolve / comments / batch-action / alerts / timeline)."""

    queryset = Incident.objects.select_related(
        "team", "assignee", "escalation_policy", "routing_rule", "postmortem", "war_room"
    ).all()
    serializer_class = IncidentSerializer
    permission_classes = [IsWorkspaceMember]
    workspace_read_role = WorkspaceRole.VIEWER
    workspace_write_role = WorkspaceRole.MEMBER
    search_fields = ("incident_no", "title", "description")
    ordering_fields = ("triggered_at", "updated_at", "severity", "alert_count")

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        workspace_id = self.get_active_workspace_id()

        status_param = params.get("status")
        if status_param:
            qs = qs.filter(status__in=[s.strip() for s in status_param.split(",") if s.strip()])

        severity_param = params.get("severity")
        if severity_param:
            qs = qs.filter(
                severity__in=[s.strip().upper() for s in severity_param.split(",") if s.strip()]
            )

        scope = (params.get("scope") or "").strip().lower()
        if scope == "mine":
            qs = qs.filter(assignee=self.request.user)
        elif scope == "my_teams":
            team_ids = _get_user_team_ids(self.request.user, workspace_id)
            if team_ids:
                qs = qs.filter(Q(team_id__in=team_ids) | Q(assignee=self.request.user))
            else:
                qs = qs.filter(assignee=self.request.user)
        elif scope == "unclaimed":
            qs = qs.filter(status=IncidentStatus.TRIGGERED)

        assignee_param = params.get("assignee")
        if assignee_param == "me":
            qs = qs.filter(assignee=self.request.user)
        elif assignee_param and assignee_param.isdigit():
            qs = qs.filter(assignee_id=int(assignee_param))

        team_param = params.get("team")
        if team_param and team_param.isdigit():
            qs = qs.filter(team_id=int(team_param))

        has_warroom = (params.get("has_warroom") or "").strip().lower()
        if has_warroom == "active":
            qs = qs.filter(war_room__status=WarRoomStatus.ACTIVE)
        elif has_warroom == "archived":
            qs = qs.filter(war_room__status=WarRoomStatus.ARCHIVED)
        elif has_warroom in ("1", "true", "yes"):
            qs = qs.filter(war_room__isnull=False)

        for item in params.getlist("label"):
            if ":" not in item:
                continue
            k, v = item.split(":", 1)
            if k.strip():
                sub = IncidentLabel.objects.filter(label_key=k.strip(), label_value=v.strip())
                if workspace_id is not None:
                    sub = sub.filter(workspace_id=workspace_id)
                qs = qs.filter(id__in=sub.values("incident_id"))

        if getattr(self, "action", None) in ("list", "retrieve"):
            from apps.aiops.models import AiDiagnosisRun, AiRunStatus

            linked_runs = AiDiagnosisRun.objects.filter(
                Q(incident_id=OuterRef("pk")) | Q(alert__incident_id=OuterRef("pk")),
                status=AiRunStatus.SUCCEEDED,
            )
            qs = qs.annotate(
                has_ai_diagnosis=Exists(linked_runs),
                has_ai_adopted=Exists(linked_runs.filter(adopted_at__isnull=False)),
            )

        return qs

    @extend_schema(summary="获取当前用户的故障视角汇总（指派给我 / 我所在团队 / 待认领 / 活跃待办列表）")
    @action(detail=False, methods=["get"], url_path="my-summary")
    def my_summary(self, request):
        workspace_id = self.get_active_workspace_id()
        base_qs = WorkspaceScopedMixin.get_queryset(self)
        open_qs = base_qs.filter(status__in=[IncidentStatus.TRIGGERED, IncidentStatus.ACKNOWLEDGED])
        mine_open_qs = open_qs.filter(assignee=request.user)
        team_ids = _get_user_team_ids(request.user, workspace_id)
        if team_ids:
            my_teams_open_qs = open_qs.filter(Q(team_id__in=team_ids) | Q(assignee=request.user))
        else:
            my_teams_open_qs = mine_open_qs

        unclaimed_qs = open_qs.filter(status=IncidentStatus.TRIGGERED)
        mine_agg = mine_open_qs.aggregate(total_alerts=Sum("alert_count"))

        top_my = [
            {
                "id": inc.id,
                "incident_no": inc.incident_no,
                "title": inc.title,
                "severity": inc.severity,
                "status": inc.status,
                "alert_count": inc.alert_count,
                "triggered_at": inc.triggered_at,
            }
            for inc in mine_open_qs.order_by("severity", "-triggered_at")[:5]
        ]

        return Response(
            {
                "mine_open": mine_open_qs.count(),
                "mine_triggered": mine_open_qs.filter(status=IncidentStatus.TRIGGERED).count(),
                "mine_alert_count": int(mine_agg["total_alerts"] or 0),
                "my_teams_open": my_teams_open_qs.count(),
                "unclaimed_open": unclaimed_qs.count(),
                "all_open": open_qs.count(),
                "top_my_incidents": top_my,
            }
        )

    @extend_schema(summary="手动创建故障单", request=IncidentManualCreateSerializer)
    def create(self, request, *args, **kwargs):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        ser = IncidentManualCreateSerializer(
            data=request.data,
            context={"request": request, "workspace_id": workspace_id},
        )
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        inc = create_manual_incident(
            workspace_id=workspace_id,
            actor=request.user,
            title=data["title"],
            severity=data["severity"],
            description=data["description"],
            team=data.get("team"),
            assignee=data.get("assignee"),
            labels=data.get("labels") or {},
            alert_ids=data.get("alert_ids") or [],
        )
        return Response(IncidentSerializer(inc).data, status=201)

    @extend_schema(summary="手动修改故障单标题、描述或级别（写入审计时间线）", request=IncidentUpdateSerializer)
    def partial_update(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentUpdateSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        updated = update_incident_details(
            incident,
            actor=request.user,
            title=data.get("title"),
            description=data.get("description") if "description" in data else None,
            severity=data.get("severity"),
            source_label="manual_edit",
        )
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="认领故障单（记录 MTTA 并停止后续升级）", request=IncidentAckSerializer)
    @action(detail=True, methods=["post"], url_path="ack")
    def ack(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentAckSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = ack_incident(incident, actor=request.user, comment=ser.validated_data["comment"])
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="取消认领（退回待认领状态）", request=IncidentAckSerializer)
    @action(detail=True, methods=["post"], url_path="unack")
    def unack(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentAckSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = unack_incident(incident, actor=request.user, comment=ser.validated_data["comment"])
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="暂停故障单升级与摘要通知（Snooze）", request=IncidentSnoozeSerializer)
    @action(detail=True, methods=["post"], url_path="snooze")
    def snooze(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentSnoozeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = snooze_incident(
            incident,
            actor=request.user,
            minutes=ser.validated_data["minutes"],
            comment=ser.validated_data["comment"],
        )
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="提前恢复故障单通知（Wake）", request=IncidentAckSerializer)
    @action(detail=True, methods=["post"], url_path="wake")
    def wake(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentAckSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = wake_incident(incident, actor=request.user, comment=ser.validated_data["comment"])
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="重新打开已解决的故障单（Reopen）", request=IncidentAckSerializer)
    @action(detail=True, methods=["post"], url_path="reopen")
    def reopen(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentAckSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = reopen_incident(incident, actor=request.user, comment=ser.validated_data["comment"])
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="手动将多条告警并入当前故障单", request=IncidentAttachAlertsSerializer)
    @action(detail=True, methods=["post"], url_path="attach-alerts")
    def attach_alerts(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentAttachAlertsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        from .commands import IncidentMergeConflictError

        try:
            updated = attach_alerts_to_incident(
                incident, alert_ids=ser.validated_data["alert_ids"], actor=request.user
            )
        except IncidentMergeConflictError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="合并多个故障单至目标主故障单", request=IncidentMergeSerializer)
    @action(detail=False, methods=["post"], url_path="merge")
    def merge(self, request):
        ser = IncidentMergeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        qs = self.get_queryset()
        target = qs.filter(pk=data["target_incident_id"]).first()
        if not target:
            return Response({"detail": "目标主故障单不存在或无权访问。"}, status=404)
        sources = list(qs.filter(pk__in=data["source_incident_ids"]))
        if not sources:
            return Response({"detail": "待合并故障单不存在或无权访问。"}, status=404)
        from .commands import IncidentMergeConflictError

        try:
            updated = merge_incidents(target, sources, actor=request.user, comment=data["comment"])
        except IncidentMergeConflictError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="转派故障单给其他值班人或团队", request=IncidentReassignSerializer)
    @action(detail=True, methods=["post"], url_path="reassign")
    def reassign(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentReassignSerializer(
            data=request.data,
            context={"request": request, "workspace_id": incident.workspace_id},
        )
        ser.is_valid(raise_exception=True)
        updated = reassign_incident(
            incident,
            actor=request.user,
            assignee=ser.validated_data.get("assignee"),
            team=ser.validated_data.get("team"),
            comment=ser.validated_data["comment"],
        )
        return Response(IncidentSerializer(updated).data)

    @extend_schema(
        summary="标记解决故障单（记录 MTTR，默认同步关闭关联告警）",
        request=IncidentResolveSerializer,
    )
    @action(detail=True, methods=["post"], url_path="resolve")
    def resolve(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentResolveSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = resolve_incident(
            incident,
            actor=request.user,
            comment=ser.validated_data["comment"],
            sync_close_alerts=ser.validated_data["sync_close_alerts"],
        )
        return Response(IncidentSerializer(updated).data)

    @extend_schema(summary="补充故障单处理备注", request=IncidentCommentSerializer)
    @action(detail=True, methods=["post"], url_path="comments")
    def comments(self, request, pk=None):
        incident = self.get_object()
        ser = IncidentCommentSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        entry = add_incident_comment(incident, actor=request.user, content=ser.validated_data["content"])
        return Response(IncidentTimelineSerializer(entry).data, status=201)

    @extend_schema(summary="查看故障单全过程审计时间线")
    @action(detail=True, methods=["get"], url_path="timelines")
    def timelines(self, request, pk=None):
        incident = self.get_object()
        qs = incident.timelines.all().order_by("-created_at")
        paginator = BubuPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(IncidentTimelineSerializer(page, many=True).data)

    @extend_schema(
        summary="修改故障单审计时间线内容（需空间策略授权，自动保留完整修订历史）",
        request=IncidentCommentSerializer,
    )
    @action(detail=True, methods=["patch"], url_path=r"timelines/(?P<timeline_id>\d+)")
    def edit_timeline(self, request, pk=None, timeline_id=None):
        incident = self.get_object()
        ser = IncidentCommentSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            entry = edit_incident_timeline(
                incident,
                int(timeline_id),
                new_content=ser.validated_data["content"],
                actor=request.user,
            )
        except IncidentCommandError as exc:
            return Response(exc.payload, status=exc.status_code)
        return Response(IncidentTimelineSerializer(entry).data)

    @extend_schema(summary="查看故障单聚合关联的全部告警")
    @action(detail=True, methods=["get"], url_path="alerts")
    def linked_alerts(self, request, pk=None):
        incident = self.get_object()
        qs = Alert.objects.select_related("integration", "handled_by", "silenced_by_rule").filter(
            incident=incident
        )
        paginator = BubuPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(AlertSerializer(page, many=True).data)

    @extend_schema(summary="批量认领、解决、暂缓或转派故障单", request=IncidentBatchActionSerializer)
    @action(detail=False, methods=["post"], url_path="batch-action")
    def batch_action(self, request):
        workspace_id = self.get_active_workspace_id()
        ser = IncidentBatchActionSerializer(
            data=request.data,
            context={"request": request, "workspace_id": workspace_id},
        )
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        incidents = list(self.get_queryset().filter(id__in=data["incident_ids"]))
        result = batch_execute_incident_action_detailed(
            incidents,
            actor=request.user,
            action=data["action"],
            comment=data["comment"],
            sync_close_alerts=data["sync_close_alerts"],
            minutes=data.get("minutes") or 120,
            assignee=data.get("assignee"),
            team=data.get("team"),
        )
        return Response(result)

    @extend_schema(summary="查询当前故障单关联的依赖拓扑子图与疑似根因上游节点")
    @action(detail=True, methods=["get"], url_path="topology")
    def topology(self, request, pk=None):
        from .topology import build_incident_topology_summary

        incident = self.get_object()
        return Response(build_incident_topology_summary(incident))

    @extend_schema(summary="查看或拉起故障专属作战室 (War Room / ChatOps)")
    @action(detail=True, methods=["get", "post"], url_path="warroom")
    def warroom(self, request, pk=None):
        from apps.notifications.card_sync import serialize_incident_card_receipts
        from apps.notifications.models import ChannelGatewayState, NotificationChannel
        from apps.notifications.plugins import channel_plugin_registry

        from .models import IncidentWarRoom
        from .warroom import create_incident_warroom

        long_conn_types = set(channel_plugin_registry.long_connection_types())

        def _serialize_warroom(wr_obj):
            gw_required = bool(wr_obj.channel and wr_obj.channel.channel_type in long_conn_types)
            gw_online = False
            if gw_required and wr_obj.channel_id:
                st = ChannelGatewayState.objects.filter(channel_id=wr_obj.channel_id).first()
                gw_online = bool(st and st.is_online())
            return {
                "id": wr_obj.id,
                "incident": wr_obj.incident_id,
                "channel": wr_obj.channel_id,
                "channel_name": wr_obj.channel.name if wr_obj.channel else "",
                "platform": wr_obj.platform,
                "chat_id": wr_obj.chat_id,
                "chat_name": wr_obj.chat_name,
                "join_url": wr_obj.join_url,
                "status": wr_obj.status,
                "member_user_ids": wr_obj.member_user_ids,
                "meta": wr_obj.meta,
                "gateway_required": gw_required,
                "gateway_online": gw_online,
                "scheduled_archive_at": wr_obj.scheduled_archive_at,
                "created_at": wr_obj.created_at,
                "archived_at": wr_obj.archived_at,
            }

        incident = self.get_object()
        if request.method == "GET":
            receipts = serialize_incident_card_receipts(incident.id, workspace_id=incident.workspace_id)
            wr = IncidentWarRoom.objects.select_related("channel").filter(incident=incident).first()
            if not wr:
                return Response({"exists": False, "warroom": None, "card_receipts": receipts})
            return Response({"exists": True, "warroom": _serialize_warroom(wr), "card_receipts": receipts})

        data = request.data if isinstance(request.data, dict) else {}
        channel = None
        ch_id = data.get("channel_id")
        if ch_id is not None and str(ch_id).isdigit():
            channel = NotificationChannel.objects.filter(
                pk=int(ch_id), workspace_id=incident.workspace_id, is_active=True
            ).first()
            if not channel:
                return Response(
                    {"detail": "所选通知渠道不存在、已停用或不属于当前空间。"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            raw_fb = data.get("fallback_to_bound_chat", False)
            fallback_to_bound = raw_fb is True or str(raw_fb).strip().lower() in ("1", "true", "yes")
            raw_retry_grp = data.get("retry_create_group", False)
            retry_create_grp = raw_retry_grp is True or str(raw_retry_grp).strip().lower() in ("1", "true", "yes")
            wr, created = create_incident_warroom(
                incident,
                channel=channel,
                actor=request.user,
                custom_chat_id=str(data.get("chat_id") or ""),
                custom_join_url=str(data.get("join_url") or ""),
                chat_name=str(data.get("chat_name") or ""),
                request=request,
                fallback_to_bound_chat=fallback_to_bound,
                retry_create_group=retry_create_grp,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "exists": True,
                "created": created,
                "warroom": _serialize_warroom(wr),
                "card_receipts": serialize_incident_card_receipts(incident.id, workspace_id=incident.workspace_id),
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(summary="手动刷新当前故障单所有活跃 IM 交互卡片状态 (S19-07)")
    @action(detail=True, methods=["post"], url_path="warroom/sync-cards")
    def warroom_sync_cards(self, request, pk=None):
        from apps.notifications.card_sync import (
            serialize_incident_card_receipts,
            sync_incident_cards_impl,
        )

        incident = self.get_object()
        summary = sync_incident_cards_impl(incident.id, workspace_id=incident.workspace_id)
        receipts = serialize_incident_card_receipts(incident.id, workspace_id=incident.workspace_id)
        return Response({"ok": True, "summary": summary, "card_receipts": receipts}, status=status.HTTP_200_OK)

    @extend_schema(summary="重新推送作战室启动卡片至已绑定的 IM 群聊")
    @action(detail=True, methods=["post"], url_path="warroom/notify")
    def warroom_notify(self, request, pk=None):
        from .models import IncidentWarRoom
        from .warroom import notify_warroom_im

        incident = self.get_object()
        wr = IncidentWarRoom.objects.select_related("channel", "incident").filter(incident=incident).first()
        if not wr:
            return Response({"detail": "当前故障单尚未创建作战室。"}, status=status.HTTP_404_NOT_FOUND)
        ok, err = notify_warroom_im(wr, actor=request.user, request=request)
        return Response({"ok": ok, "error": err, "meta": wr.meta}, status=status.HTTP_200_OK)

    @extend_schema(summary="归档故障专属作战室并推送复盘入口")
    @action(detail=True, methods=["post"], url_path="warroom/archive")
    def warroom_archive(self, request, pk=None):
        from .warroom import archive_incident_warroom

        incident = self.get_object()
        wr = archive_incident_warroom(incident, actor=request.user, request=request)
        if not wr:
            return Response({"detail": "当前故障单尚未创建作战室。"}, status=status.HTTP_404_NOT_FOUND)
        meta = dict(wr.meta or {})
        return Response(
            {
                "ok": True,
                "status": wr.status,
                "archived_at": wr.archived_at,
                "archive_push_ok": meta.get("archive_push_ok"),
                "archive_push_status": meta.get("archive_push_status", ""),
                "archive_push_error": meta.get("archive_push_error", ""),
                "meta": meta,
            }
        )

    @extend_schema(summary="在故障作战室执行 ChatOps @机器人快捷指令 (/ack /resolve /note /status /postmortem)")
    @action(detail=True, methods=["post"], url_path="warroom/command")
    def warroom_command(self, request, pk=None):
        from .warroom import handle_warroom_chatops_command

        incident = self.get_object()
        text = str((request.data or {}).get("text") or "").strip()
        if not text:
            return Response({"detail": "请输入指令文本。"}, status=status.HTTP_400_BAD_REQUEST)
        res = handle_warroom_chatops_command(
            incident_id=incident.id,
            text=text,
            actor=request.user,
            platform="web_chatops",
        )
        return Response(res)

    @extend_schema(summary="查询与当前故障单在配置时间窗内关联的变更事件（B1）")
    @action(detail=True, methods=["get"], url_path="correlated-changes")
    def correlated_changes(self, request, pk=None):
        incident = self.get_object()
        params = request.query_params
        wb = params.get("window_before")
        wa = params.get("window_after")
        limit = params.get("limit")
        data = correlate_changes_for_incident(
            incident,
            window_before_minutes=int(wb) if wb and wb.isdigit() else None,
            window_after_minutes=int(wa) if wa and wa.isdigit() else None,
            limit=int(limit) if limit and limit.isdigit() else 20,
        )
        return Response(data)

    @extend_schema(summary="本地多维相似度推荐历史相似故障与关联复盘结论（B3）")
    @action(detail=True, methods=["get"], url_path="similar")
    def similar(self, request, pk=None):
        incident = self.get_object()
        params = request.query_params
        days = params.get("lookback_days")
        limit = params.get("limit")
        min_score = params.get("min_score")
        parsed_min = None
        if min_score is not None:
            try:
                parsed_min = float(min_score)
            except ValueError:
                parsed_min = None
        data = find_similar_incidents(
            incident,
            lookback_days=int(days) if days and days.isdigit() else None,
            min_score=parsed_min,
            limit=int(limit) if limit and limit.isdigit() else None,
        )
        return Response(data)

    @extend_schema(summary="调用用户自配的多模型或 OpenAI 兼容模型执行故障 AI 研判或复盘草稿生成（持久化留痕）")
    @action(detail=True, methods=["post"], url_path="ai-analyze")
    def ai_analyze(self, request, pk=None):
        incident = self.get_object()
        mode = (request.data.get("mode") or "triage").strip()
        if mode not in ("triage", "postmortem_draft"):
            mode = "triage"

        # Prefer Sprint 7 pluggable multi-provider AI Ops engine when active AiProviders exist
        from apps.aiops.engine import create_and_run_diagnosis
        from apps.aiops.models import AiProvider, AiRunStatus, AiScenario, AiTargetType

        if AiProvider.objects.filter(workspace_id=incident.workspace_id, is_active=True).exists():
            scenario = AiScenario.POSTMORTEM_DRAFT if mode == "postmortem_draft" else AiScenario.INCIDENT_TRIAGE
            provider_id = request.data.get("provider_id")
            try:
                run = create_and_run_diagnosis(
                    workspace_id=incident.workspace_id,
                    target_type=AiTargetType.INCIDENT,
                    incident=incident,
                    scenario=scenario,
                    provider_id=int(provider_id) if provider_id and str(provider_id).isdigit() else None,
                    actor=request.user,
                )
            except ValueError as exc:
                return Response({"detail": str(exc), "ai_configured": False}, status=400)
            if run.status != AiRunStatus.SUCCEEDED:
                return Response({"detail": f"AI 模型调用失败：{run.error_msg}", "run_id": run.id}, status=502)
            return Response(
                {
                    "run_id": run.id,
                    "mode": mode,
                    "model": run.model_name,
                    "provider_name": run.provider_name,
                    "used_fallback": run.used_fallback,
                    "redacted_count": run.redacted_count,
                    "latency_ms": run.latency_ms,
                    "usage": run.usage_json,
                    "content": run.output_markdown,
                    "context_stats": run.context_stats,
                }
            )

        try:
            result = analyze_incident_with_ai(incident, mode=mode)
            return Response(result)
        except ValueError as exc:
            return Response({"detail": str(exc), "ai_configured": False}, status=400)
        except Exception as exc:
            return Response({"detail": f"AI 模型调用失败：{exc}"}, status=502)

    @extend_schema(summary="为当前故障单一键生成或刷新结构化故障复盘草稿（B2）", request=PostmortemGenerateInputSerializer)
    @action(detail=True, methods=["post"], url_path="postmortem/generate")
    def generate_postmortem(self, request, pk=None):
        incident = self.get_object()
        input_ser = PostmortemGenerateInputSerializer(data=request.data, require_incident=False)
        input_ser.is_valid(raise_exception=True)
        pm, created = generate_postmortem_draft(
            incident,
            actor=request.user,
            refresh=input_ser.validated_data["refresh"],
            expected_postmortem_id=input_ser.validated_data["postmortem_id"],
        )
        return Response(IncidentPostmortemSerializer(pm).data, status=201 if created else 200)

    @extend_schema(summary="查看或更新当前协作空间的变更关联、相似推荐与可选 AI 模型配置")
    @action(detail=False, methods=["get", "put", "patch"], url_path="insight-config")
    def insight_config(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)

        if request.method == "GET":
            cfg = get_or_build_insight_config(workspace_id)
            return Response(WorkspaceInsightConfigSerializer(cfg).data)

        if not has_workspace_role(request.user, workspace_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅协作空间管理员可修改智能关联与 AI 模型配置。"}, status=403)

        existing = WorkspaceInsightConfig.objects.filter(workspace_id=workspace_id).first()
        ctx = {"request": request, "workspace_id": workspace_id}
        if existing:
            ser = WorkspaceInsightConfigSerializer(
                existing, data=request.data, partial=(request.method == "PATCH"), context=ctx
            )
            ser.is_valid(raise_exception=True)
            obj = ser.save(updated_by=request.user)
        else:
            ser = WorkspaceInsightConfigSerializer(
                data=request.data, partial=(request.method == "PATCH"), context=ctx
            )
            ser.is_valid(raise_exception=True)
            obj = ser.save(workspace_id=workspace_id, updated_by=request.user)
        return Response(WorkspaceInsightConfigSerializer(obj).data)

    @extend_schema(summary="实时测试用户配置的 OpenAI 兼容 AI 模型连通性")
    @action(detail=False, methods=["post"], url_path="insight-config/test-ai")
    def test_ai(self, request):
        workspace_id = self.get_active_workspace_id()
        if workspace_id is None:
            return Response({"detail": "必须指定 X-Workspace-Id 或 workspace_id。"}, status=400)
        if not has_workspace_role(request.user, workspace_id, WorkspaceRole.ADMIN):
            return Response({"detail": "仅协作空间管理员可测试 AI 模型配置。"}, status=403)

        existing = WorkspaceInsightConfig.objects.filter(workspace_id=workspace_id).first()
        base_url = (request.data.get("ai_base_url") or (existing.ai_base_url if existing else "")).strip()
        model = (request.data.get("ai_model") or (existing.ai_model if existing else "")).strip()
        raw_key = request.data.get("ai_api_key")
        try:
            timeout = int(request.data.get("ai_timeout_seconds") or (existing.ai_timeout_seconds if existing else 15))
        except (TypeError, ValueError):
            return Response({"detail": "请求超时时间必须为有效整数。"}, status=400)
        timeout = max(5, min(timeout, 120))
        res = test_ai_provider_connection(
            base_url=base_url,
            model=model,
            raw_api_key=raw_key,
            existing_config=existing,
            timeout_seconds=timeout,
        )
        return Response(res, status=200 if res["ok"] else 400)
