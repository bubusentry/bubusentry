"""DRF Serializers for AI Ops: AiProvider, WorkspaceAiSettings, Runbook & AiDiagnosisRun."""
from __future__ import annotations

import re

from rest_framework import serializers

from apps.enrichments.matchers import MatcherValidationError, validate_matchers

from .crypto import encrypt_provider_config, mask_provider_config
from .models import (
    AgentToolSource,
    AiDiagnosisRun,
    AiFeedback,
    AiProvider,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    Runbook,
    WorkspaceAiSettings,
)
from .plugins.registry import ai_provider_registry


class AiProviderSerializer(serializers.ModelSerializer):
    plugin_display_name = serializers.SerializerMethodField()
    plugin_accent_color = serializers.SerializerMethodField()
    plugin_category = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    run_count = serializers.IntegerField(read_only=True, default=0)
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = AiProvider
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "plugin_type",
            "plugin_display_name",
            "plugin_accent_color",
            "plugin_category",
            "config",
            "clear_secret_keys",
            "enable_redaction",
            "timeout_seconds",
            "temperature",
            "max_tokens",
            "is_default",
            "is_active",
            "run_count",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "plugin_display_name",
            "plugin_accent_color",
            "plugin_category",
            "run_count",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )

    def get_plugin_display_name(self, obj: AiProvider) -> str:
        plugin = ai_provider_registry.get(obj.plugin_type)
        return plugin.display_name if plugin else obj.plugin_type

    def get_plugin_accent_color(self, obj: AiProvider) -> str:
        plugin = ai_provider_registry.get(obj.plugin_type)
        return plugin.accent_color if plugin else "#2563EB"

    def get_plugin_category(self, obj: AiProvider) -> str:
        plugin = ai_provider_registry.get(obj.plugin_type)
        return plugin.category if plugin else "custom"

    def get_created_by_name(self, obj: AiProvider) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def validate_plugin_type(self, value: str) -> str:
        if not ai_provider_registry.get(value):
            raise serializers.ValidationError(f"未知的 AI 提供方插件类型：{value}")
        return value

    def validate_timeout_seconds(self, value: int) -> int:
        if value < 5 or value > 180:
            raise serializers.ValidationError("超时时间须在 5 ~ 180 秒之间。")
        return value

    def validate_temperature(self, value: float) -> float:
        if value < 0.0 or value > 2.0:
            raise serializers.ValidationError("采样温度须在 0 ~ 2 之间。")
        return value

    def validate_max_tokens(self, value: int) -> int:
        if value < 64 or value > 32768:
            raise serializers.ValidationError("最大输出 Token 须在 64 ~ 32768 之间。")
        return value

    def validate(self, attrs):
        plugin_type = attrs.get("plugin_type") or (self.instance.plugin_type if self.instance else "")
        plugin = ai_provider_registry.get(plugin_type)
        clear_keys = attrs.pop("clear_secret_keys", None)
        if "config" in attrs or clear_keys:
            existing_cfg = self.instance.config if self.instance else {}
            incoming_cfg = dict(attrs.get("config") if "config" in attrs else (existing_cfg or {}))
            encrypted = encrypt_provider_config(
                incoming_cfg, existing_cfg, clear_keys=clear_keys
            )
            if plugin:
                try:
                    plugin.validate_config(encrypted)
                except ValueError as exc:
                    raise serializers.ValidationError({"config": str(exc)})
            attrs["config"] = encrypted
        return attrs

    def create(self, validated_data):
        raw_cfg = validated_data.get("config") or {}
        validated_data["config"] = encrypt_provider_config(raw_cfg, None)
        obj = super().create(validated_data)
        if obj.is_default:
            AiProvider.objects.filter(workspace_id=obj.workspace_id).exclude(pk=obj.pk).update(is_default=False)
        return obj

    def update(self, instance: AiProvider, validated_data):
        if "config" in validated_data:
            validated_data["config"] = encrypt_provider_config(
                validated_data["config"], instance.config
            )
        obj = super().update(instance, validated_data)
        if obj.is_default:
            AiProvider.objects.filter(workspace_id=obj.workspace_id).exclude(pk=obj.pk).update(is_default=False)
        return obj

    def to_representation(self, instance: AiProvider):
        rep = super().to_representation(instance)
        rep["config"] = mask_provider_config(instance.config)
        return rep


class WorkspaceAiSettingsSerializer(serializers.ModelSerializer):
    active_provider_count = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceAiSettings
        fields = (
            "workspace",
            "alert_primary_provider",
            "alert_fallback_provider",
            "alert_system_prompt",
            "incident_primary_provider",
            "incident_fallback_provider",
            "incident_system_prompt",
            "postmortem_primary_provider",
            "postmortem_fallback_provider",
            "postmortem_system_prompt",
            "incident_title_style",
            "auto_apply_suggested_title",
            "include_raw_events",
            "max_raw_event_chars",
            "include_related_alerts",
            "related_alerts_window_minutes",
            "related_alerts_limit",
            "related_alerts_match_keys",
            "include_correlated_changes",
            "correlated_changes_limit",
            "include_similar_incidents",
            "similar_incidents_limit",
            "include_runbooks",
            "max_runbook_chars",
            "redaction_rules",
            "auto_alert_enabled",
            "auto_alert_matchers",
            "auto_incident_enabled",
            "auto_incident_matchers",
            "auto_cooldown_minutes",
            "auto_daily_quota",
            "agent_mode_enabled",
            "agent_max_steps",
            "agent_max_duration_seconds",
            "agent_token_budget",
            "agent_enabled_builtin_tools",
            "active_provider_count",
            "updated_at",
        )
        read_only_fields = ("workspace", "active_provider_count", "updated_at")

    def get_active_provider_count(self, obj: WorkspaceAiSettings) -> int:
        if not obj.workspace_id:
            return 0
        return AiProvider.objects.filter(workspace_id=obj.workspace_id, is_active=True).count()

    def validate_redaction_rules(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("redaction_rules 必须是规则列表。")
        cleaned = []
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                raise serializers.ValidationError(f"第 {idx + 1} 条脱敏规则格式无效。")
            pattern = str(item.get("pattern") or "").strip()
            if not pattern:
                raise serializers.ValidationError(f"第 {idx + 1} 条脱敏规则的正则表达式不能为空。")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise serializers.ValidationError(f"第 {idx + 1} 条脱敏规则正则语法错误：{exc}")
            cleaned.append(
                {
                    "name": str(item.get("name") or f"规则 #{idx + 1}").strip()[:64],
                    "pattern": pattern,
                    "replacement": str(item.get("replacement") or "[REDACTED]")[:128],
                    "is_active": bool(item.get("is_active", True)),
                }
            )
        return cleaned

    def validate_auto_alert_matchers(self, value):
        try:
            validate_matchers(value or [], allow_empty=True)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)
        return value or []

    def validate_auto_incident_matchers(self, value):
        try:
            validate_matchers(value or [], allow_empty=True)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)
        return value or []

    def validate(self, attrs):
        from apps.workspace.mixins import validate_workspace_fk_fields

        validate_workspace_fk_fields(
            self,
            attrs,
            {
                "alert_primary_provider": "告警主 AI 提供方",
                "alert_fallback_provider": "告警备用 AI 提供方",
                "incident_primary_provider": "故障主 AI 提供方",
                "incident_fallback_provider": "故障备用 AI 提供方",
                "postmortem_primary_provider": "复盘主 AI 提供方",
                "postmortem_fallback_provider": "复盘备用 AI 提供方",
            },
        )
        return attrs


class RunbookSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    updated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Runbook
        fields = (
            "id",
            "workspace",
            "title",
            "description",
            "category",
            "matchers",
            "content_markdown",
            "external_url",
            "priority",
            "is_active",
            "created_by",
            "created_by_name",
            "updated_by",
            "updated_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "created_by",
            "created_by_name",
            "updated_by",
            "updated_by_name",
            "created_at",
            "updated_at",
        )

    def get_created_by_name(self, obj: Runbook) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def get_updated_by_name(self, obj: Runbook) -> str:
        if not obj.updated_by:
            return ""
        return getattr(obj.updated_by, "name", "") or obj.updated_by.username

    def validate_matchers(self, value):
        try:
            validate_matchers(value or [], allow_empty=True)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)
        return value or []


class AiDiagnosisRunSerializer(serializers.ModelSerializer):
    target_type_label = serializers.CharField(source="get_target_type_display", read_only=True)
    scenario_label = serializers.CharField(source="get_scenario_display", read_only=True)
    trigger_mode_label = serializers.CharField(source="get_trigger_mode_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    edited_by_name = serializers.SerializerMethodField()
    alert_title = serializers.CharField(source="alert.title", read_only=True, default="")
    incident_no = serializers.CharField(source="incident.incident_no", read_only=True, default="")
    incident_title = serializers.CharField(source="incident.title", read_only=True, default="")
    evidence_report = serializers.SerializerMethodField()
    degradation_info = serializers.SerializerMethodField()

    class Meta:
        model = AiDiagnosisRun
        fields = (
            "id",
            "workspace",
            "target_type",
            "target_type_label",
            "alert",
            "alert_title",
            "incident",
            "incident_no",
            "incident_title",
            "scenario",
            "scenario_label",
            "trigger_mode",
            "trigger_mode_label",
            "trigger_source",
            "trigger_rule_id",
            "trigger_rule_name",
            "skip_reason",
            "status",
            "status_label",
            "provider",
            "provider_name",
            "plugin_type",
            "model_name",
            "used_fallback",
            "redacted_count",
            "context_snapshot",
            "context_stats",
            "suggested_title",
            "output_markdown",
            "evidence_report",
            "degradation_info",
            "edited_by",
            "edited_by_name",
            "edited_at",
            "usage_json",
            "agent_mode",
            "tool_trace_json",
            "tool_steps_count",
            "latency_ms",
            "error_msg",
            "feedback",
            "feedback_note",
            "adopted_at",
            "created_by",
            "created_by_name",
            "created_at",
            "completed_at",
        )
        read_only_fields = fields

    def get_created_by_name(self, obj: AiDiagnosisRun) -> str:
        if not obj.created_by:
            if obj.trigger_mode == AiTriggerMode.AUTOMATION:
                return f"响应自动化 · {obj.trigger_rule_name}" if obj.trigger_rule_name else "响应自动化"
            return obj.trigger_rule_name or "自动策略"
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def get_edited_by_name(self, obj: AiDiagnosisRun) -> str:
        if not obj.edited_by:
            return ""
        return getattr(obj.edited_by, "name", "") or obj.edited_by.username

    def get_evidence_report(self, obj: AiDiagnosisRun) -> dict | None:
        snap = obj.context_snapshot if isinstance(obj.context_snapshot, dict) else {}
        rep = snap.get("evidence_report")
        return rep if isinstance(rep, dict) else None

    def get_degradation_info(self, obj: AiDiagnosisRun) -> dict | None:
        from .evidence import build_run_degradation_info

        snap = obj.context_snapshot if isinstance(obj.context_snapshot, dict) else {}
        stored = snap.get("degradation_info")
        if isinstance(stored, dict):
            return stored
        rep = snap.get("evidence_report") if isinstance(snap.get("evidence_report"), dict) else None
        return build_run_degradation_info(obj, evidence_report=rep)


class AiRunUpdateSerializer(serializers.Serializer):
    output_markdown = serializers.CharField(required=False, allow_blank=False, max_length=50000)
    suggested_title = serializers.CharField(required=False, allow_blank=True, max_length=255)

    def validate_output_markdown(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("研判内容不能为空。")
        return clean

    def validate_suggested_title(self, value: str) -> str:
        return (value or "").strip()[:255]


class AiRunApplyTitleSerializer(serializers.Serializer):
    title = serializers.CharField(required=False, allow_blank=True, max_length=255)


class AiRunTriggerSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(choices=AiTargetType.choices)
    target_id = serializers.IntegerField(min_value=1)
    scenario = serializers.ChoiceField(choices=AiScenario.choices, required=False, allow_null=True)
    provider_id = serializers.IntegerField(required=False, allow_null=True)
    async_mode = serializers.BooleanField(required=False, default=False)
    agent_mode = serializers.BooleanField(required=False, allow_null=True, default=None)


class AiRunFeedbackSerializer(serializers.Serializer):
    feedback = serializers.ChoiceField(choices=AiFeedback.choices)
    feedback_note = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)


class AgentToolSourceSerializer(serializers.ModelSerializer):
    source_type_label = serializers.CharField(source="get_source_type_display", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = AgentToolSource
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "source_type",
            "source_type_label",
            "endpoint_url",
            "config",
            "clear_secret_keys",
            "discovered_tools",
            "allowed_tool_names",
            "timeout_seconds",
            "is_active",
            "last_discovered_at",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "discovered_tools",
            "last_discovered_at",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
        )

    def get_created_by_name(self, obj: AgentToolSource) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def create(self, validated_data):
        clear_keys = validated_data.pop("clear_secret_keys", None)
        raw_cfg = validated_data.get("config") or {}
        validated_data["config"] = encrypt_provider_config(
            raw_cfg, None, clear_keys=clear_keys
        )
        return super().create(validated_data)

    def update(self, instance: AgentToolSource, validated_data):
        clear_keys = validated_data.pop("clear_secret_keys", None)
        if "config" in validated_data or clear_keys:
            incoming_cfg = (
                validated_data.get("config")
                if "config" in validated_data
                else (instance.config or {})
            )
            validated_data["config"] = encrypt_provider_config(
                incoming_cfg or {}, instance.config or {}, clear_keys=clear_keys
            )
        return super().update(instance, validated_data)

    def to_representation(self, instance: AgentToolSource):
        rep = super().to_representation(instance)
        rep["config"] = mask_provider_config(instance.config)
        return rep
