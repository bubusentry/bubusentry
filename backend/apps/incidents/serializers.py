from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers

from apps.alerts.models import AlertSeverity
from apps.enrichments.matchers import MatcherValidationError, validate_matchers
from apps.notifications.models import NotificationChannel
from apps.workspace.mixins import validate_workspace_fk_fields, validate_workspace_id_list_fields
from apps.workspace.models import Team
from apps.workspace.org_resolver import get_dept_name_map, get_role_name_map

from .insights import encrypt_ai_api_key, mask_ai_api_key
from .models import (
    ActionItemStatus,
    ChangeEvent,
    Incident,
    IncidentPostmortem,
    IncidentTimeline,
    PostmortemActionItem,
    RoutingRule,
    WorkspaceInsightConfig,
)

User = get_user_model()


class RoutingRuleSerializer(serializers.ModelSerializer):
    escalation_policy_name = serializers.CharField(
        source="escalation_policy.name", read_only=True, default=""
    )
    target_schedule_name = serializers.CharField(
        source="target_schedule.name", read_only=True, default=""
    )
    service_calendar_name = serializers.CharField(
        source="service_calendar.name", read_only=True, default=""
    )
    topology_graph_name = serializers.CharField(
        source="topology_graph.name", read_only=True, default=""
    )
    topology_cross_team_policy_label = serializers.CharField(
        source="get_topology_cross_team_policy_display", read_only=True
    )
    auto_warroom_channel_name = serializers.CharField(
        source="auto_warroom_channel.name", read_only=True, default=""
    )
    target_team_name = serializers.CharField(source="target_team.name", read_only=True, default="")
    target_depts_info = serializers.SerializerMethodField()
    target_roles_info = serializers.SerializerMethodField()
    notify_channels_info = serializers.SerializerMethodField()
    effective_channel_count = serializers.SerializerMethodField()

    class Meta:
        model = RoutingRule
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "priority",
            "matchers",
            "group_by_keys",
            "group_wait_seconds",
            "group_interval_seconds",
            "topology_correlate_enabled",
            "topology_max_hops",
            "topology_window_minutes",
            "topology_graph",
            "topology_graph_name",
            "topology_cross_team_policy",
            "topology_cross_team_policy_label",
            "auto_warroom_enabled",
            "auto_warroom_severities",
            "auto_warroom_channel",
            "auto_warroom_channel_name",
            "target_type",
            "escalation_policy",
            "escalation_policy_name",
            "target_schedule",
            "target_schedule_name",
            "target_team",
            "target_team_name",
            "target_dept_ids",
            "target_depts_info",
            "target_role_ids",
            "target_roles_info",
            "target_user_ids",
            "notify_channel_ids",
            "notify_channels_info",
            "effective_channel_count",
            "auto_resolve_on_alerts_resolved",
            "notify_on_ack",
            "notify_on_resolve",
            "reopen_window_minutes",
            "service_calendar",
            "service_calendar_name",
            "calendar_match_mode",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "escalation_policy_name",
            "target_schedule_name",
            "service_calendar_name",
            "topology_graph_name",
            "topology_cross_team_policy_label",
            "auto_warroom_channel_name",
            "target_team_name",
            "target_depts_info",
            "target_roles_info",
            "notify_channels_info",
            "effective_channel_count",
            "created_at",
            "updated_at",
        )

    def get_effective_channel_count(self, obj: RoutingRule) -> int:
        from .routing_decision import resolve_escalation_step_channel_ids
        from .service import resolve_routing_rule_targets

        _, _, _, cids = resolve_routing_rule_targets(obj)
        if obj.target_type == "escalation_policy" and obj.escalation_policy and obj.escalation_policy.is_active:
            for st in obj.escalation_policy.steps.select_related("schedule").all():
                for cid in resolve_escalation_step_channel_ids(st, routing_rule=obj):
                    if cid not in cids:
                        cids.append(cid)
        if not cids:
            return 0
        return NotificationChannel.objects.filter(
            workspace_id=obj.workspace_id, id__in=set(cids), is_active=True
        ).count()

    def get_target_depts_info(self, obj: RoutingRule):
        dmap = get_dept_name_map(obj.target_dept_ids or [])
        return [dmap[int(d)] for d in (obj.target_dept_ids or []) if str(d).isdigit() and int(d) in dmap]

    def get_target_roles_info(self, obj: RoutingRule):
        rmap = get_role_name_map(obj.target_role_ids or [])
        return [rmap[int(r)] for r in (obj.target_role_ids or []) if str(r).isdigit() and int(r) in rmap]

    def get_notify_channels_info(self, obj: RoutingRule):
        cids = [int(c) for c in (obj.notify_channel_ids or []) if str(c).isdigit()]
        if not cids:
            return []
        cmap = {
            c.id: {"id": c.id, "name": c.name, "channel_type": c.channel_type, "is_active": bool(c.is_active)}
            for c in NotificationChannel.objects.filter(workspace_id=obj.workspace_id, id__in=cids)
        }
        return [cmap[cid] for cid in cids if cid in cmap]

    def validate(self, attrs):
        is_default = attrs.get("is_default", getattr(self.instance, "is_default", False))
        matchers = attrs.get("matchers", getattr(self.instance, "matchers", []))
        try:
            validate_matchers(matchers, allow_empty=is_default)
        except MatcherValidationError as exc:
            raise serializers.ValidationError({"matchers": exc.errors})
        validate_workspace_fk_fields(
            self,
            attrs,
            {
                "escalation_policy": "升级策略",
                "target_schedule": "值班排班",
                "target_team": "负责团队",
                "service_calendar": "服务日历",
                "topology_graph": "限定业务拓扑",
                "auto_warroom_channel": "作战室 IM 渠道",
            },
        )
        validate_workspace_id_list_fields(
            self,
            attrs,
            {"notify_channel_ids": (NotificationChannel, "附加抄送通知渠道")},
        )
        if "topology_max_hops" in attrs:
            attrs["topology_max_hops"] = max(1, min(3, int(attrs["topology_max_hops"] or 2)))
        if "topology_window_minutes" in attrs:
            attrs["topology_window_minutes"] = max(1, min(1440, int(attrs["topology_window_minutes"] or 15)))
        return attrs


class IncidentTimelineSerializer(serializers.ModelSerializer):
    class Meta:
        model = IncidentTimeline
        fields = (
            "id",
            "incident",
            "actor_type",
            "actor",
            "actor_name",
            "event_type",
            "content",
            "meta",
            "created_at",
        )
        read_only_fields = fields


class IncidentSerializer(serializers.ModelSerializer):
    team_name = serializers.CharField(source="team.name", read_only=True, default="")
    assignee_name = serializers.SerializerMethodField()
    escalation_policy_name = serializers.CharField(
        source="escalation_policy.name", read_only=True, default=""
    )
    routing_rule_name = serializers.CharField(source="routing_rule.name", read_only=True, default="")
    is_snoozed = serializers.SerializerMethodField()
    postmortem_id = serializers.SerializerMethodField()
    postmortem_status = serializers.SerializerMethodField()
    has_ai_diagnosis = serializers.SerializerMethodField()
    has_ai_adopted = serializers.SerializerMethodField()
    warroom_status = serializers.SerializerMethodField()
    warroom_chat_name = serializers.SerializerMethodField()

    class Meta:
        model = Incident
        fields = (
            "id",
            "workspace",
            "incident_no",
            "group_key",
            "routing_rule",
            "routing_rule_name",
            "title",
            "description",
            "severity",
            "status",
            "team",
            "team_name",
            "assignee",
            "assignee_name",
            "escalation_policy",
            "escalation_policy_name",
            "current_escalation_level",
            "escalation_repeat_count",
            "labels_json",
            "alert_count",
            "triggered_at",
            "acknowledged_at",
            "resolved_at",
            "last_notified_at",
            "snoozed_until",
            "is_snoozed",
            "pending_group_alerts",
            "mtta_seconds",
            "mttr_seconds",
            "postmortem_id",
            "postmortem_status",
            "has_ai_diagnosis",
            "has_ai_adopted",
            "warroom_status",
            "warroom_chat_name",
            "updated_at",
        )
        read_only_fields = fields

    def get_assignee_name(self, obj: Incident) -> str:
        if not obj.assignee:
            return ""
        return getattr(obj.assignee, "name", "") or obj.assignee.username

    def get_is_snoozed(self, obj: Incident) -> bool:
        return bool(obj.snoozed_until and obj.snoozed_until > timezone.now())

    def get_postmortem_id(self, obj: Incident) -> int | None:
        pm = getattr(obj, "postmortem", None)
        return pm.id if pm else None

    def get_postmortem_status(self, obj: Incident) -> str:
        pm = getattr(obj, "postmortem", None)
        return pm.status if pm else ""

    def get_has_ai_diagnosis(self, obj: Incident) -> bool:
        return bool(getattr(obj, "has_ai_diagnosis", False))

    def get_warroom_status(self, obj: Incident) -> str:
        wr = getattr(obj, "war_room", None)
        return wr.status if wr else ""

    def get_warroom_chat_name(self, obj: Incident) -> str:
        wr = getattr(obj, "war_room", None)
        return wr.chat_name if wr else ""

    def get_has_ai_adopted(self, obj: Incident) -> bool:
        return bool(getattr(obj, "has_ai_adopted", False))


class IncidentAckSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


def _validate_reassign_targets(serializer, attrs: dict) -> None:
    """Shared strict validation for single & batch incident reassignment targets (Rule 7)."""
    if not attrs.get("assignee") and not attrs.get("team"):
        raise serializers.ValidationError("必须指定新的负责人 (assignee_id) 或团队 (team_id)。")
    validate_workspace_fk_fields(serializer, attrs, {"team": "负责团队"})
    assignee = attrs.get("assignee")
    ws_id = serializer.context.get("workspace_id")
    if assignee is not None and ws_id is not None:
        from apps.workspace.models import WorkspaceRole
        from apps.workspace.permissions import has_workspace_role

        if not getattr(assignee, "is_active", False) or not has_workspace_role(
            assignee, int(ws_id), WorkspaceRole.MEMBER
        ):
            raise serializers.ValidationError(
                {"assignee_id": "目标负责人必须已启用且在当前协作空间具备 MEMBER 及以上处置权限。"}
            )


class IncidentReassignSerializer(serializers.Serializer):
    assignee_id = serializers.PrimaryKeyRelatedField(
        source="assignee", queryset=User.objects.all(), required=False, allow_null=True
    )
    team_id = serializers.PrimaryKeyRelatedField(
        source="team", queryset=Team.objects.all(), required=False, allow_null=True
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)

    def validate(self, attrs):
        _validate_reassign_targets(self, attrs)
        return attrs


class IncidentResolveSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    sync_close_alerts = serializers.BooleanField(required=False, default=True)


class IncidentCommentSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=4000)

    def validate_content(self, value):
        if not value.strip():
            raise serializers.ValidationError("备注内容不能为空。")
        return value.strip()


class IncidentUpdateSerializer(serializers.Serializer):
    title = serializers.CharField(required=False, allow_blank=False, max_length=255)
    description = serializers.CharField(required=False, allow_blank=True, max_length=8000)
    severity = serializers.ChoiceField(required=False, choices=AlertSeverity.choices)

    def validate_title(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("故障标题不能为空。")
        return clean


class IncidentBatchActionSerializer(serializers.Serializer):
    incident_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=2147483647),
        min_length=1,
        max_length=200,
    )
    action = serializers.ChoiceField(
        choices=(
            ("ack", "认领"),
            ("resolve", "解决"),
            ("snooze", "暂缓通知"),
            ("reassign", "转派"),
        )
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    sync_close_alerts = serializers.BooleanField(required=False, default=True)
    minutes = serializers.IntegerField(min_value=1, max_value=10080, required=False, allow_null=True)
    assignee_id = serializers.PrimaryKeyRelatedField(
        source="assignee", queryset=User.objects.all(), required=False, allow_null=True
    )
    team_id = serializers.PrimaryKeyRelatedField(
        source="team", queryset=Team.objects.all(), required=False, allow_null=True
    )

    def validate(self, attrs):
        action = attrs.get("action")
        if action == "snooze":
            if attrs.get("minutes") is None:
                attrs["minutes"] = 120
        elif action == "reassign":
            _validate_reassign_targets(self, attrs)
        return attrs


class IncidentManualCreateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=512)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    severity = serializers.ChoiceField(choices=AlertSeverity.choices, default=AlertSeverity.P2)
    team_id = serializers.PrimaryKeyRelatedField(
        source="team", queryset=Team.objects.all(), required=False, allow_null=True
    )
    assignee_id = serializers.PrimaryKeyRelatedField(
        source="assignee", queryset=User.objects.all(), required=False, allow_null=True
    )
    labels = serializers.DictField(child=serializers.CharField(), required=False, default=dict)
    alert_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"team": "负责团队"})
        return attrs


class IncidentSnoozeSerializer(serializers.Serializer):
    minutes = serializers.IntegerField(min_value=1, max_value=10080, default=120)
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class IncidentMergeSerializer(serializers.Serializer):
    target_incident_id = serializers.IntegerField()
    source_incident_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1)
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)

    def validate(self, attrs):
        target_id = attrs["target_incident_id"]
        sources = [sid for sid in attrs["source_incident_ids"] if sid != target_id]
        if not sources:
            raise serializers.ValidationError("至少需要选择一个与目标故障单不同的待合并故障单。")
        attrs["source_incident_ids"] = sources
        return attrs


class IncidentAttachAlertsSerializer(serializers.Serializer):
    alert_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1)


class ChangeEventSerializer(serializers.ModelSerializer):
    change_type_label = serializers.CharField(source="get_change_type_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    upsert = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = ChangeEvent
        fields = (
            "id",
            "workspace",
            "external_id",
            "title",
            "summary",
            "change_type",
            "change_type_label",
            "status",
            "status_label",
            "source",
            "service",
            "env",
            "version",
            "commit_sha",
            "operator",
            "external_url",
            "labels_json",
            "occurred_at",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
            "upsert",
        )
        read_only_fields = (
            "id",
            "workspace",
            "change_type_label",
            "status_label",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )

    def get_created_by_name(self, obj: ChangeEvent) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def validate_labels_json(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("labels_json 必须是键值对象 (dict)。")
        return {str(k).strip(): str(v).strip() for k, v in value.items() if str(k).strip()}


class PostmortemActionItemSerializer(serializers.ModelSerializer):
    assignee_name = serializers.SerializerMethodField()
    assignee_team_name = serializers.CharField(source="assignee_team.name", read_only=True, default="")
    assignee_dept_name = serializers.CharField(source="assignee_dept.name", read_only=True, default="")
    assignee_display = serializers.SerializerMethodField()
    escalation_chain_users = serializers.SerializerMethodField()
    effective_escalation_chain_users = serializers.SerializerMethodField()
    postmortem_title = serializers.CharField(source="postmortem.title", read_only=True, default="")
    incident_id = serializers.IntegerField(source="postmortem.incident_id", read_only=True)
    incident_no = serializers.CharField(source="postmortem.incident.incident_no", read_only=True, default="")
    priority_label = serializers.CharField(source="get_priority_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    is_overdue = serializers.SerializerMethodField()

    class Meta:
        model = PostmortemActionItem
        fields = (
            "id",
            "workspace",
            "postmortem",
            "postmortem_title",
            "incident_id",
            "incident_no",
            "title",
            "description",
            "category",
            "priority",
            "priority_label",
            "status",
            "status_label",
            "assignee",
            "assignee_name",
            "assignee_team",
            "assignee_team_name",
            "assignee_dept",
            "assignee_dept_name",
            "assignee_display",
            "due_date",
            "is_overdue",
            "escalation_chain",
            "escalation_chain_users",
            "effective_escalation_chain_users",
            "last_reminded_at",
            "remind_count",
            "current_escalation_level",
            "external_url",
            "completed_at",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "postmortem_title",
            "incident_id",
            "incident_no",
            "assignee_name",
            "assignee_team_name",
            "assignee_dept_name",
            "assignee_display",
            "escalation_chain_users",
            "effective_escalation_chain_users",
            "last_reminded_at",
            "remind_count",
            "current_escalation_level",
            "priority_label",
            "status_label",
            "is_overdue",
            "completed_at",
            "created_by",
            "created_at",
            "updated_at",
        )

    def _serialize_user_ids(self, raw_ids: list) -> list[dict]:
        clean_ids = [int(x) for x in (raw_ids or []) if str(x).isdigit()]
        if not clean_ids:
            return []
        umap = {u.id: u for u in User.objects.filter(id__in=clean_ids)}
        return [
            {
                "id": umap[uid].id,
                "username": umap[uid].username,
                "name": getattr(umap[uid], "name", "") or umap[uid].username,
            }
            for uid in clean_ids
            if uid in umap
        ]

    def get_escalation_chain_users(self, obj: PostmortemActionItem) -> list[dict]:
        return self._serialize_user_ids(obj.escalation_chain or [])

    def get_effective_escalation_chain_users(self, obj: PostmortemActionItem) -> list[dict]:
        from .postmortem_service import resolve_effective_escalation_chain

        return self._serialize_user_ids(resolve_effective_escalation_chain(obj))

    def validate_escalation_chain(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("escalation_chain 必须为用户 ID 数组。")
        return list(dict.fromkeys(int(x) for x in value if str(x).isdigit()))

    def get_assignee_name(self, obj: PostmortemActionItem) -> str:
        if not obj.assignee:
            return ""
        return getattr(obj.assignee, "name", "") or obj.assignee.username

    def get_assignee_display(self, obj: PostmortemActionItem) -> str:
        parts: list[str] = []
        if obj.assignee:
            parts.append(getattr(obj.assignee, "name", "") or obj.assignee.username)
        if obj.assignee_team:
            parts.append(f"团队:{obj.assignee_team.name}")
        if obj.assignee_dept:
            parts.append(f"部门:{obj.assignee_dept.name}")
        return " · ".join(parts)

    def get_is_overdue(self, obj: PostmortemActionItem) -> bool:
        if not obj.due_date or obj.status in (ActionItemStatus.DONE, ActionItemStatus.WONT_FIX):
            return False
        return obj.due_date < timezone.localdate()

    def validate(self, attrs):
        validate_workspace_fk_fields(
            self,
            attrs,
            {
                "postmortem": "复盘报告",
                "assignee_team": "负责团队",
            },
        )
        return attrs

    def update(self, instance: PostmortemActionItem, validated_data):
        old_status = instance.status
        new_status = validated_data.get("status", old_status)
        obj = super().update(instance, validated_data)
        if new_status == ActionItemStatus.DONE and not obj.completed_at:
            obj.completed_at = timezone.now()
            obj.save(update_fields=["completed_at"])
        elif new_status != ActionItemStatus.DONE and obj.completed_at:
            obj.completed_at = None
            obj.save(update_fields=["completed_at"])
        return obj


class IncidentPostmortemSerializer(serializers.ModelSerializer):
    incident_no = serializers.CharField(source="incident.incident_no", read_only=True, default="")
    incident_title = serializers.CharField(source="incident.title", read_only=True, default="")
    incident_status = serializers.CharField(source="incident.status", read_only=True, default="")
    incident_triggered_at = serializers.DateTimeField(source="incident.triggered_at", read_only=True)
    incident_resolved_at = serializers.DateTimeField(source="incident.resolved_at", read_only=True)
    incident_mtta_seconds = serializers.IntegerField(source="incident.mtta_seconds", read_only=True)
    incident_mttr_seconds = serializers.IntegerField(source="incident.mttr_seconds", read_only=True)
    incident_alert_count = serializers.IntegerField(source="incident.alert_count", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    owner_name = serializers.SerializerMethodField()
    action_items_summary = serializers.SerializerMethodField()
    related_changes = serializers.SerializerMethodField()

    class Meta:
        model = IncidentPostmortem
        fields = (
            "id",
            "workspace",
            "incident",
            "incident_no",
            "incident_title",
            "incident_status",
            "incident_triggered_at",
            "incident_resolved_at",
            "incident_mtta_seconds",
            "incident_mttr_seconds",
            "incident_alert_count",
            "title",
            "status",
            "status_label",
            "severity",
            "root_cause_category",
            "impact_summary",
            "trigger_and_detection",
            "root_cause",
            "resolution_steps",
            "lessons_learned",
            "timeline_snapshot",
            "related_change_ids",
            "related_changes",
            "owner",
            "owner_name",
            "action_items_summary",
            "published_at",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "incident_no",
            "incident_title",
            "incident_status",
            "incident_triggered_at",
            "incident_resolved_at",
            "incident_mtta_seconds",
            "incident_mttr_seconds",
            "incident_alert_count",
            "status_label",
            "owner_name",
            "action_items_summary",
            "related_changes",
            "published_at",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
        )

    def get_owner_name(self, obj: IncidentPostmortem) -> str:
        if not obj.owner:
            return ""
        return getattr(obj.owner, "name", "") or obj.owner.username

    def get_action_items_summary(self, obj: IncidentPostmortem) -> dict[str, int]:
        items = list(obj.action_items.all())
        today = timezone.localdate()
        total = len(items)
        done = sum(1 for i in items if i.status == ActionItemStatus.DONE)
        open_cnt = sum(1 for i in items if i.status in (ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS))
        overdue = sum(
            1
            for i in items
            if i.due_date
            and i.due_date < today
            and i.status in (ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS)
        )
        return {"total": total, "done": done, "open": open_cnt, "overdue": overdue}

    def get_related_changes(self, obj: IncidentPostmortem) -> list[dict]:
        ids = [int(x) for x in (obj.related_change_ids or []) if str(x).isdigit()]
        if not ids:
            return []
        changes = ChangeEvent.objects.filter(workspace_id=obj.workspace_id, id__in=ids).order_by("-occurred_at")
        return [
            {
                "id": c.id,
                "title": c.title,
                "change_type": c.change_type,
                "change_type_label": c.get_change_type_display(),
                "service": c.service,
                "env": c.env,
                "version": c.version,
                "operator": c.operator,
                "occurred_at": c.occurred_at,
            }
            for c in changes
        ]

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"incident": "关联故障单"})
        validate_workspace_id_list_fields(
            self,
            attrs,
            {"related_change_ids": (ChangeEvent, "关联变更事件")},
        )
        return attrs


class WorkspaceInsightConfigSerializer(serializers.ModelSerializer):
    ai_api_key = serializers.CharField(
        write_only=True, required=False, allow_blank=True, default=None
    )
    clear_ai_api_key = serializers.BooleanField(write_only=True, required=False, default=False)
    ai_api_key_masked = serializers.SerializerMethodField()
    has_ai_api_key = serializers.SerializerMethodField()
    ai_configured = serializers.SerializerMethodField()
    action_reminder_channel_name = serializers.CharField(
        source="action_reminder_channel.name", read_only=True, default=""
    )
    action_reminder_template_name = serializers.CharField(
        source="action_reminder_template.name", read_only=True, default=""
    )

    class Meta:
        model = WorkspaceInsightConfig
        fields = (
            "workspace",
            "change_window_before_minutes",
            "change_window_after_minutes",
            "change_match_keys",
            "similar_lookback_days",
            "similar_match_keys",
            "similar_min_score",
            "similar_max_results",
            "ai_enabled",
            "ai_provider_name",
            "ai_base_url",
            "ai_model",
            "ai_api_key",
            "clear_ai_api_key",
            "ai_api_key_masked",
            "has_ai_api_key",
            "ai_configured",
            "ai_timeout_seconds",
            "ai_temperature",
            "ai_system_prompt",
            "action_reminder_enabled",
            "action_reminder_channel",
            "action_reminder_channel_name",
            "action_reminder_template",
            "action_reminder_template_name",
            "action_default_escalation_chain",
            "action_notify_on_assign",
            "action_remind_before_days",
            "action_overdue_policy",
            "updated_at",
        )
        read_only_fields = (
            "workspace",
            "ai_api_key_masked",
            "has_ai_api_key",
            "ai_configured",
            "action_reminder_channel_name",
            "action_reminder_template_name",
            "updated_at",
        )

    def get_ai_api_key_masked(self, obj: WorkspaceInsightConfig) -> str:
        return mask_ai_api_key(obj.ai_api_key_encrypted)

    def get_has_ai_api_key(self, obj: WorkspaceInsightConfig) -> bool:
        return bool(obj.ai_api_key_encrypted)

    def get_ai_configured(self, obj: WorkspaceInsightConfig) -> bool:
        if obj.ai_enabled and (obj.ai_base_url or "").strip() and (obj.ai_model or "").strip():
            return True
        if obj.workspace_id:
            from apps.aiops.models import AiProvider

            return AiProvider.objects.filter(workspace_id=obj.workspace_id, is_active=True).exists()
        return False

    def validate_change_window_before_minutes(self, value):
        if value < 1 or value > 1440:
            raise serializers.ValidationError("故障前变更回溯窗口须在 1 ~ 1440 分钟之间。")
        return value

    def validate_change_window_after_minutes(self, value):
        if value < 0 or value > 720:
            raise serializers.ValidationError("故障后变更追踪窗口须在 0 ~ 720 分钟之间。")
        return value

    def validate_similar_lookback_days(self, value):
        if value < 1 or value > 365:
            raise serializers.ValidationError("历史相似故障回溯天数须在 1 ~ 365 天之间。")
        return value

    def validate_similar_min_score(self, value):
        if value < 0.0 or value > 1.0:
            raise serializers.ValidationError("最低相似度阈值须在 0 ~ 1 之间。")
        return value

    def validate_similar_max_results(self, value):
        if value < 1 or value > 20:
            raise serializers.ValidationError("最多推荐相似故障数须在 1 ~ 20 之间。")
        return value

    def validate_ai_temperature(self, value):
        if value < 0.0 or value > 2.0:
            raise serializers.ValidationError("采样温度须在 0 ~ 2 之间。")
        return value

    def validate_ai_timeout_seconds(self, value):
        if value < 5 or value > 120:
            raise serializers.ValidationError("请求超时须在 5 ~ 120 秒之间。")
        return value

    def validate(self, attrs):
        validate_workspace_fk_fields(
            self,
            attrs,
            {
                "action_reminder_channel": "改进项催办通知渠道",
                "action_reminder_template": "改进项催办通知模板",
            },
        )
        return attrs

    def _apply_api_key(self, validated_data, instance=None):
        raw_key = validated_data.pop("ai_api_key", None)
        clear_key = validated_data.pop("clear_ai_api_key", False)
        if clear_key:
            validated_data["ai_api_key_encrypted"] = ""
        elif raw_key is not None and raw_key.strip() and "****" not in raw_key:
            validated_data["ai_api_key_encrypted"] = encrypt_ai_api_key(raw_key)
        elif instance is not None:
            validated_data.setdefault("ai_api_key_encrypted", instance.ai_api_key_encrypted)
        return validated_data

    def create(self, validated_data):
        validated_data = self._apply_api_key(validated_data)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data = self._apply_api_key(validated_data, instance=instance)
        return super().update(instance, validated_data)


class StrictPositiveIntField(serializers.IntegerField):
    """Strict positive DB BigAutoField integer rejecting bools, floats (1.5 / 1.0), blank strings, and out-of-range values."""

    def __init__(self, **kwargs):
        kwargs.setdefault("min_value", 1)
        kwargs.setdefault("max_value", 9_223_372_036_854_775_807)
        super().__init__(**kwargs)

    def run_validation(self, data=serializers.empty):
        # Prevent DRF HTML/multipart parsing from silently converting blank "" into None
        if isinstance(data, str) and not data.strip():
            self.fail("invalid")
        return super().run_validation(data)

    def to_internal_value(self, data):
        if isinstance(data, (bool, float)):
            self.fail("invalid")
        if isinstance(data, str):
            stripped = data.strip()
            if not stripped or not stripped.isdigit():
                self.fail("invalid")
        return super().to_internal_value(data)


class PostmortemGenerateInputSerializer(serializers.Serializer):
    """Shared input contract for both `/postmortems/generate/` and `/incidents/<pk>/postmortem/generate/`."""

    incident_id = StrictPositiveIntField(required=False, allow_null=True)
    incident = StrictPositiveIntField(required=False, allow_null=True)
    refresh = serializers.BooleanField(required=False, default=False)
    postmortem_id = StrictPositiveIntField(required=False, allow_null=True, default=None)

    def __init__(self, *args, require_incident: bool = False, **kwargs):
        self._require_incident = require_incident
        super().__init__(*args, **kwargs)

    def validate(self, attrs):
        inc_id = attrs.get("incident_id")
        inc_alias = attrs.get("incident")
        if inc_id is not None and inc_alias is not None and inc_id != inc_alias:
            raise serializers.ValidationError({"incident_id": "incident_id 与 incident 参数不一致。"})
        resolved_inc = inc_id if inc_id is not None else inc_alias
        if self._require_incident and resolved_inc is None:
            raise serializers.ValidationError({"incident_id": "必须指定 incident_id。"})
        if attrs.get("refresh") and attrs.get("postmortem_id") is None:
            raise serializers.ValidationError(
                {"postmortem_id": "刷新已有复盘草稿时必须指定有效的 postmortem_id。"}
            )
        attrs["resolved_incident_id"] = resolved_inc
        return attrs
