from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from apps.workspace.mixins import (
    resolve_serializer_workspace_id,
    validate_workspace_fk_fields,
    validate_workspace_id_list_fields,
)

from apps.notifications.models import NotificationChannel
from apps.workspace.org_resolver import get_dept_name_map, get_role_name_map
from apps.workspace.serializers import UserBriefSerializer

from .calendar_engine import _parse_hhmm, is_within_service_calendar
from .engine import resolve_oncall_user
from .models import (
    EscalationPolicy,
    EscalationStep,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    ServiceCalendar,
    ServiceCalendarException,
)

User = get_user_model()


class OnCallLayerSerializer(serializers.ModelSerializer):
    users_info = serializers.SerializerMethodField()

    class Meta:
        model = OnCallLayer
        fields = (
            "id",
            "schedule",
            "name",
            "priority",
            "rotation_type",
            "rotation_interval",
            "handoff_hour",
            "start_time",
            "end_time",
            "user_ids",
            "users_info",
            "created_at",
        )
        read_only_fields = ("id", "schedule", "users_info", "created_at")

    def get_users_info(self, obj: OnCallLayer):
        uids = [int(u) for u in (obj.user_ids or []) if str(u).isdigit()]
        if not uids:
            return []
        briefs_by_id = self.context.get("user_briefs_by_id")
        if briefs_by_id is not None:
            return [briefs_by_id[uid] for uid in uids if uid in briefs_by_id]
        users_by_id = self.context.get("users_by_id")
        if users_by_id is not None:
            return [UserBriefSerializer(users_by_id[uid]).data for uid in uids if uid in users_by_id]
        umap = {
            u.id: UserBriefSerializer(u).data
            for u in User.objects.select_related("dept").prefetch_related("role").filter(id__in=uids)
        }
        return [umap[uid] for uid in uids if uid in umap]


class OnCallOverrideSerializer(serializers.ModelSerializer):
    user_info = UserBriefSerializer(source="user", read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        source="user", queryset=User.objects.all(), write_only=True
    )

    class Meta:
        model = OnCallOverride
        fields = (
            "id",
            "schedule",
            "user_id",
            "user_info",
            "starts_at",
            "ends_at",
            "reason",
            "created_by",
            "created_at",
        )
        read_only_fields = ("id", "schedule", "created_by", "created_at")

    def validate(self, attrs):
        starts_at = attrs.get("starts_at", getattr(self.instance, "starts_at", None))
        ends_at = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        if starts_at and ends_at and ends_at <= starts_at:
            raise serializers.ValidationError({"ends_at": "换班结束时间必须晚于开始时间。"})
        return attrs


class OnCallScheduleSerializer(serializers.ModelSerializer):
    team_name = serializers.CharField(source="team.name", read_only=True, default="")
    layers = OnCallLayerSerializer(many=True, read_only=True)
    current_oncall = serializers.SerializerMethodField()
    notify_channels_info = serializers.SerializerMethodField()

    class Meta:
        model = OnCallSchedule
        fields = (
            "id",
            "workspace",
            "team",
            "team_name",
            "name",
            "description",
            "timezone_name",
            "notify_channel_ids",
            "notify_channels_info",
            "is_active",
            "layers",
            "current_oncall",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "notify_channels_info",
            "layers",
            "current_oncall",
            "created_at",
            "updated_at",
        )

    def validate_timezone_name(self, value):
        from apps.common.timezones import validate_timezone_name as _validate_tz

        try:
            return _validate_tz(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"team": "负责团队"})
        validate_workspace_id_list_fields(
            self,
            attrs,
            {"notify_channel_ids": (NotificationChannel, "通知渠道")},
        )
        return attrs

    def get_current_oncall(self, obj: OnCallSchedule):
        overrides_map = self.context.get("active_overrides_by_schedule")
        return resolve_oncall_user(
            obj.id,
            at_time=self.context.get("oncall_now"),
            schedule_obj=obj,
            active_overrides=overrides_map.get(obj.id, []) if overrides_map is not None else None,
            users_by_id=self.context.get("users_by_id"),
        )

    def get_notify_channels_info(self, obj: OnCallSchedule):
        cids = [int(c) for c in (obj.notify_channel_ids or []) if str(c).isdigit()]
        if not cids:
            return []
        channels_by_id = self.context.get("channels_by_id")
        if channels_by_id is not None:
            return [
                channels_by_id[(obj.workspace_id, cid)]
                for cid in cids
                if (obj.workspace_id, cid) in channels_by_id
            ]
        cmap = {
            c.id: {"id": c.id, "name": c.name, "channel_type": c.channel_type, "is_active": bool(c.is_active)}
            for c in NotificationChannel.objects.filter(workspace_id=obj.workspace_id, id__in=cids)
        }
        return [cmap[cid] for cid in cids if cid in cmap]


class EscalationStepSerializer(serializers.ModelSerializer):
    schedule_name = serializers.CharField(source="schedule.name", read_only=True, default="")
    target_team_name = serializers.CharField(source="target_team.name", read_only=True, default="")
    target_depts_info = serializers.SerializerMethodField()
    target_roles_info = serializers.SerializerMethodField()

    class Meta:
        model = EscalationStep
        fields = (
            "id",
            "step_order",
            "delay_minutes",
            "target_type",
            "schedule",
            "schedule_name",
            "target_team",
            "target_team_name",
            "target_dept_ids",
            "target_depts_info",
            "target_role_ids",
            "target_roles_info",
            "target_user_ids",
            "notify_channel_ids",
        )
        read_only_fields = (
            "id",
            "schedule_name",
            "target_team_name",
            "target_depts_info",
            "target_roles_info",
        )

    def get_target_depts_info(self, obj: EscalationStep):
        dmap = get_dept_name_map(obj.target_dept_ids or [])
        return [dmap[int(d)] for d in (obj.target_dept_ids or []) if str(d).isdigit() and int(d) in dmap]

    def get_target_roles_info(self, obj: EscalationStep):
        rmap = get_role_name_map(obj.target_role_ids or [])
        return [rmap[int(r)] for r in (obj.target_role_ids or []) if str(r).isdigit() and int(r) in rmap]


class EscalationPolicySerializer(serializers.ModelSerializer):
    team_name = serializers.CharField(source="team.name", read_only=True, default="")
    steps = EscalationStepSerializer(many=True, required=False)

    class Meta:
        model = EscalationPolicy
        fields = (
            "id",
            "workspace",
            "team",
            "team_name",
            "name",
            "description",
            "repeat_times",
            "repeat_interval_minutes",
            "is_active",
            "steps",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "created_at", "updated_at")

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"team": "负责团队"})
        ws_id = resolve_serializer_workspace_id(self)
        steps = attrs.get("steps")
        if ws_id is not None and steps:
            all_step_cids: set[int] = set()
            for idx, step in enumerate(steps, start=1):
                sched = step.get("schedule")
                if sched is not None and int(sched.workspace_id) != int(ws_id):
                    raise serializers.ValidationError(
                        {"steps": f"第 {idx} 级升级步骤所选值班排班不属于当前协作空间。"}
                    )
                t_team = step.get("target_team")
                if t_team is not None and int(t_team.workspace_id) != int(ws_id):
                    raise serializers.ValidationError(
                        {"steps": f"第 {idx} 级升级步骤所选目标团队不属于当前协作空间。"}
                    )
                for cid in step.get("notify_channel_ids") or []:
                    try:
                        all_step_cids.add(int(cid))
                    except (TypeError, ValueError):
                        raise serializers.ValidationError(
                            {"steps": f"第 {idx} 级升级步骤包含无效的通知渠道 ID：{cid}。"}
                        )
            if all_step_cids:
                owned_cids = set(
                    NotificationChannel.objects.filter(
                        workspace_id=ws_id, id__in=all_step_cids
                    ).values_list("id", flat=True)
                )
                foreign_cids = sorted(all_step_cids - owned_cids)
                if foreign_cids:
                    raise serializers.ValidationError(
                        {"steps": f"升级步骤所选通知渠道包含不存在或不属于当前协作空间的项：{foreign_cids}。"}
                    )
        return attrs

    def _sync_steps(self, policy: EscalationPolicy, steps_data):
        if steps_data is None:
            return
        policy.steps.all().delete()
        for idx, item in enumerate(steps_data, start=1):
            EscalationStep.objects.create(
                policy=policy,
                step_order=item.get("step_order", idx),
                delay_minutes=item.get("delay_minutes", 0),
                target_type=item.get("target_type", "schedule"),
                schedule=item.get("schedule"),
                target_team=item.get("target_team"),
                target_dept_ids=item.get("target_dept_ids") or [],
                target_role_ids=item.get("target_role_ids") or [],
                target_user_ids=item.get("target_user_ids") or [],
                notify_channel_ids=item.get("notify_channel_ids") or [],
            )

    @transaction.atomic
    def create(self, validated_data):
        steps_data = validated_data.pop("steps", [])
        policy = EscalationPolicy.objects.create(**validated_data)
        self._sync_steps(policy, steps_data)
        return policy

    @transaction.atomic
    def update(self, instance, validated_data):
        steps_data = validated_data.pop("steps", None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        if steps_data is not None:
            self._sync_steps(instance, steps_data)
        return instance


def _validate_time_windows(windows):
    if windows is None:
        return []
    if not isinstance(windows, list):
        raise serializers.ValidationError("time_windows 必须是时段数组，如 [{'start': '09:00', 'end': '18:00'}]。")
    cleaned = []
    for idx, item in enumerate(windows):
        if not isinstance(item, dict):
            raise serializers.ValidationError(f"第 {idx + 1} 个时段必须是包含 start/end 的对象。")
        start = str(item.get("start") or "").strip()
        end = str(item.get("end") or "").strip()
        if _parse_hhmm(start) is None or _parse_hhmm(end) is None:
            raise serializers.ValidationError(f"第 {idx + 1} 个时段格式无效（应为 HH:MM，如 09:00 - 18:00）。")
        if start == "00:00" and end == "00:00":
            end = "24:00"
        elif start == end:
            raise serializers.ValidationError(
                f"第 {idx + 1} 个时段开始与结束时间不能相同（全天 24 小时请填写 00:00 至 24:00 或 00:00 至 00:00）。"
            )
        cleaned.append({"start": start, "end": end})
    return cleaned


class ServiceCalendarExceptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceCalendarException
        fields = (
            "id",
            "calendar",
            "date",
            "exception_type",
            "name",
            "custom_time_windows",
            "created_at",
        )
        read_only_fields = ("id", "calendar", "created_at")

    def validate_custom_time_windows(self, value):
        return _validate_time_windows(value)


class ServiceCalendarSerializer(serializers.ModelSerializer):
    exceptions = ServiceCalendarExceptionSerializer(many=True, read_only=True)
    exception_count = serializers.SerializerMethodField()
    current_status = serializers.SerializerMethodField()

    class Meta:
        model = ServiceCalendar
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "timezone_name",
            "work_days",
            "time_windows",
            "is_active",
            "exception_count",
            "current_status",
            "exceptions",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "exception_count",
            "current_status",
            "exceptions",
            "created_at",
            "updated_at",
        )

    def validate_timezone_name(self, value):
        from apps.common.timezones import validate_timezone_name as _validate_tz

        try:
            return _validate_tz(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def get_exception_count(self, obj: ServiceCalendar) -> int:
        return len(obj.exceptions.all())

    def get_current_status(self, obj: ServiceCalendar) -> dict:
        return is_within_service_calendar(obj)

    def validate_work_days(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("work_days 必须是 1~7 的整数数组。")
        cleaned = []
        for d in value:
            try:
                iv = int(d)
            except (TypeError, ValueError):
                raise serializers.ValidationError("work_days 元素必须为 1~7 的整数。")
            if iv < 1 or iv > 7:
                raise serializers.ValidationError("work_days 元素范围必须为 1(周一) 到 7(周日)。")
            if iv not in cleaned:
                cleaned.append(iv)
        return sorted(cleaned)

    def validate_time_windows(self, value):
        return _validate_time_windows(value)
