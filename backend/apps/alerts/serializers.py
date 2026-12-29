from croniter import croniter
from rest_framework import serializers

from apps.enrichments.matchers import MatcherValidationError, validate_matchers

from .models import (
    Alert,
    AlertActionLog,
    AlertHandlingStatus,
    DropRule,
    InhibitRule,
    SilenceMode,
    SilenceRule,
)
from .recurrence import parse_hhmm


class AlertSerializer(serializers.ModelSerializer):
    integration_name = serializers.SerializerMethodField()
    adapter_type = serializers.SerializerMethodField()
    incident_no = serializers.CharField(source="incident.incident_no", read_only=True, default="")
    handled_by_name = serializers.SerializerMethodField()
    silenced_by_rule_name = serializers.CharField(
        source="silenced_by_rule.name", read_only=True, default=""
    )
    inhibited_by_rule_name = serializers.CharField(
        source="inhibited_by_rule.name", read_only=True, default=""
    )
    inhibited_by_alert_title = serializers.CharField(
        source="inhibited_by_alert.title", read_only=True, default=""
    )
    inhibited_by_alert_last_fired_at = serializers.DateTimeField(
        source="inhibited_by_alert.last_fired_at", read_only=True, default=None
    )
    has_ai_diagnosis = serializers.SerializerMethodField()
    has_ai_adopted = serializers.SerializerMethodField()

    class Meta:
        model = Alert
        fields = (
            "id",
            "workspace",
            "integration",
            "integration_name",
            "adapter_type",
            "incident",
            "incident_no",
            "fingerprint",
            "title",
            "description",
            "severity",
            "host",
            "external_url",
            "status",
            "handling_status",
            "handled_by",
            "handled_by_name",
            "handled_at",
            "closed_at",
            "closed_reason",
            "is_silenced",
            "silenced_by_rule",
            "silenced_by_rule_name",
            "is_inhibited",
            "inhibited_by_rule",
            "inhibited_by_rule_name",
            "inhibited_by_alert",
            "inhibited_by_alert_title",
            "inhibited_by_alert_last_fired_at",
            "is_flapping",
            "flapping_since",
            "labels_json",
            "trigger_count",
            "first_fired_at",
            "last_fired_at",
            "resolved_at",
            "has_ai_diagnosis",
            "has_ai_adopted",
            "updated_at",
        )
        read_only_fields = fields

    def get_integration_name(self, obj: Alert) -> str:
        if obj.integration is not None:
            return obj.integration.name
        return "心跳监控"

    def get_adapter_type(self, obj: Alert) -> str:
        if obj.integration is not None:
            return obj.integration.adapter_type
        return "heartbeat"

    def get_handled_by_name(self, obj: Alert) -> str:
        if not obj.handled_by:
            return ""
        return getattr(obj.handled_by, "name", "") or obj.handled_by.username

    def get_has_ai_diagnosis(self, obj: Alert) -> bool:
        return bool(getattr(obj, "has_ai_diagnosis", False))

    def get_has_ai_adopted(self, obj: Alert) -> bool:
        return bool(getattr(obj, "has_ai_adopted", False))


class AlertActionLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AlertActionLog
        fields = (
            "id",
            "workspace",
            "alert",
            "actor",
            "actor_name",
            "action_type",
            "comment",
            "meta",
            "created_at",
        )
        read_only_fields = fields


class AlertHandleSerializer(serializers.Serializer):
    ACTION_CHOICES = (
        ("process", "开始处理"),
        ("observe", "转入观察"),
        ("ignore", "忽略关闭"),
        ("close", "手动关闭"),
        ("reopen", "重新打开"),
    )
    action = serializers.ChoiceField(choices=ACTION_CHOICES)
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)

    def validate(self, attrs):
        attrs["comment"] = (attrs.get("comment") or "").strip()
        return attrs


class AlertBatchHandleSerializer(serializers.Serializer):
    alert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1,
        max_length=500,
        help_text="待批量处置的告警 ID 列表（最多 500 条）",
    )
    action = serializers.ChoiceField(choices=AlertHandleSerializer.ACTION_CHOICES)
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)

    def validate_alert_ids(self, value):
        unique_ids = list(dict.fromkeys(int(x) for x in value))
        if not unique_ids:
            raise serializers.ValidationError("请至少选择一条告警。")
        return unique_ids

    def validate(self, attrs):
        attrs["comment"] = (attrs.get("comment") or "").strip()
        return attrs


class AlertActionLogUpdateSerializer(serializers.Serializer):
    comment = serializers.CharField(required=True, allow_blank=False, max_length=2000)

    def validate_comment(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("备注内容不能为空。")
        return clean


class AlertBatchCloseSerializer(serializers.Serializer):
    alert_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )
    integration_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )
    host = serializers.CharField(required=False, allow_blank=True, default="")
    title = serializers.CharField(required=False, allow_blank=True, default="")
    severity = serializers.CharField(required=False, allow_blank=True, default="")
    labels = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
        help_text="多组 key:value 标签条件",
    )
    starts_from = serializers.DateTimeField(required=False, allow_null=True, default=None)
    ends_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    time_field = serializers.ChoiceField(
        choices=("last_fired_at", "first_fired_at"),
        required=False,
        default="last_fired_at",
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="批量关闭", max_length=1000)

    def validate(self, attrs):
        has_scope = any(
            [
                attrs.get("alert_ids"),
                attrs.get("integration_ids"),
                (attrs.get("host") or "").strip(),
                (attrs.get("title") or "").strip(),
                (attrs.get("severity") or "").strip(),
                attrs.get("labels"),
                attrs.get("starts_from"),
                attrs.get("ends_at"),
            ]
        )
        if not has_scope:
            raise serializers.ValidationError(
                "批量关闭必须至少提供一个筛选条件（alert_ids / integration_ids / host / title / severity / labels / 时间范围）。"
            )
        return attrs


class AlertAddLabelsSerializer(serializers.Serializer):
    labels = serializers.DictField(child=serializers.CharField(max_length=255))

    def validate_labels(self, value):
        if not value:
            raise serializers.ValidationError("labels 不能为空。")
        cleaned = {str(k).strip()[:64]: str(v).strip()[:255] for k, v in value.items() if str(k).strip()}
        if not cleaned:
            raise serializers.ValidationError("请提供有效的标签键和值。")
        return cleaned


class SilenceRuleSerializer(serializers.ModelSerializer):
    creator_name = serializers.SerializerMethodField()
    is_currently_effective = serializers.SerializerMethodField()
    silenced_alert_count = serializers.SerializerMethodField()
    next_windows = serializers.SerializerMethodField()
    apply_existing = serializers.BooleanField(write_only=True, required=False, default=True)

    class Meta:
        model = SilenceRule
        fields = (
            "id",
            "workspace",
            "name",
            "matchers",
            "mode",
            "is_maintenance",
            "timezone_name",
            "starts_at",
            "ends_at",
            "cron_expr",
            "cron_duration_minutes",
            "recurrence_days",
            "window_start_time",
            "window_end_time",
            "reason",
            "creator",
            "creator_name",
            "is_active",
            "is_currently_effective",
            "silenced_alert_count",
            "next_windows",
            "apply_existing",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "creator",
            "creator_name",
            "is_currently_effective",
            "silenced_alert_count",
            "next_windows",
            "created_at",
            "updated_at",
        )

    def get_creator_name(self, obj: SilenceRule) -> str:
        if not obj.creator:
            return ""
        return getattr(obj.creator, "name", "") or obj.creator.username

    def get_is_currently_effective(self, obj: SilenceRule) -> bool:
        return obj.is_effective_at()

    def get_silenced_alert_count(self, obj: SilenceRule) -> int:
        annotated = getattr(obj, "silenced_alert_count", None)
        if annotated is not None:
            return int(annotated)
        return obj.silenced_alerts.filter(is_silenced=True).exclude(
            handling_status=AlertHandlingStatus.CLOSED
        ).count()

    def get_next_windows(self, obj: SilenceRule) -> list[dict]:
        return obj.preview_next_windows(count=3)

    def validate_timezone_name(self, value):
        from apps.common.timezones import validate_timezone_name as _validate_tz

        try:
            return _validate_tz(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate_matchers(self, value):
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate_reason(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("请填写屏蔽理由。")
        return value.strip()

    def validate(self, attrs):
        mode = attrs.get("mode", getattr(self.instance, "mode", SilenceMode.ONCE))
        starts_at = attrs.get("starts_at", getattr(self.instance, "starts_at", None))
        ends_at = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        cron_expr = attrs.get("cron_expr", getattr(self.instance, "cron_expr", ""))
        cron_dur = attrs.get("cron_duration_minutes", getattr(self.instance, "cron_duration_minutes", 60))
        rec_days = attrs.get("recurrence_days", getattr(self.instance, "recurrence_days", []))
        win_start = attrs.get("window_start_time", getattr(self.instance, "window_start_time", ""))
        win_end = attrs.get("window_end_time", getattr(self.instance, "window_end_time", ""))

        if mode == SilenceMode.ONCE:
            if not starts_at or not ends_at:
                raise serializers.ValidationError({"starts_at": "一次性静默必须提供 starts_at 与 ends_at。"})
            if ends_at <= starts_at:
                raise serializers.ValidationError({"ends_at": "结束时间必须晚于开始时间。"})
        elif mode == SilenceMode.CRON:
            if not cron_expr or not croniter.is_valid(cron_expr):
                raise serializers.ValidationError({"cron_expr": "无效的 5 段 Crontab 表达式（如 0 2 * * 0）。"})
            if not cron_dur or cron_dur < 1:
                raise serializers.ValidationError({"cron_duration_minutes": "持续分钟数必须大于 0。"})
        elif mode in (SilenceMode.WEEKLY, SilenceMode.MONTHLY):
            max_day = 7 if mode == SilenceMode.WEEKLY else 31
            if not isinstance(rec_days, list) or not rec_days:
                raise serializers.ValidationError({"recurrence_days": "周期窗口请至少选择一个重复日期。"})
            cleaned_days = []
            for d in rec_days:
                try:
                    iv = int(d)
                except (TypeError, ValueError):
                    raise serializers.ValidationError({"recurrence_days": f"非法日期值: {d}"})
                if not (1 <= iv <= max_day):
                    raise serializers.ValidationError(
                        {"recurrence_days": f"日期必须在 1~{max_day} 范围内。"}
                    )
                if iv not in cleaned_days:
                    cleaned_days.append(iv)
            attrs["recurrence_days"] = sorted(cleaned_days)
            if not parse_hhmm(win_start):
                raise serializers.ValidationError({"window_start_time": "请填写有效的开始时刻（HH:MM）。"})
            if not parse_hhmm(win_end):
                raise serializers.ValidationError({"window_end_time": "请填写有效的结束时刻（HH:MM）。"})
            if win_start.strip() == win_end.strip():
                raise serializers.ValidationError({"window_end_time": "开始与结束时刻不能相同。"})
            if starts_at and ends_at and ends_at <= starts_at:
                raise serializers.ValidationError({"ends_at": "总有效期结束时间必须晚于开始时间。"})
        return attrs


class InhibitRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = InhibitRule
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "priority",
            "source_matchers",
            "target_matchers",
            "equal_labels",
            "source_max_age_minutes",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "created_at", "updated_at")

    def validate_source_matchers(self, value):
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate_target_matchers(self, value):
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate_equal_labels(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("equal_labels 必须为标签键列表。")
        return [str(v).strip() for v in value if str(v).strip()]


class DropRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = DropRule
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "priority",
            "matchers",
            "is_active",
            "dropped_count",
            "last_dropped_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "dropped_count",
            "last_dropped_at",
            "created_at",
            "updated_at",
        )

    def validate_matchers(self, value):
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)
