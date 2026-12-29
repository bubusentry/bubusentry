import re
import jmespath
from jmespath.exceptions import JMESPathError
from rest_framework import serializers

from apps.common.secrets import encrypt_config_dict, mask_config_dict

_ENRICHMENT_SENSITIVE_KEYS = {
    "api_key",
    "token",
    "api_token",
    "secret",
    "password",
    "authorization",
}

from .matchers import MatcherValidationError, validate_matchers
from .models import (
    EnrichmentSource,
    EnrichmentSourceType,
    StaticEnrichmentEntry,
    TagDefinition,
    TagRule,
)

_HEX_COLOR_RE = re.compile(r"^#([0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")


class EnrichmentSourceSerializer(serializers.ModelSerializer):
    entry_count = serializers.IntegerField(read_only=True)
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(max_length=128),
        required=False,
        write_only=True,
        default=list,
    )

    class Meta:
        model = EnrichmentSource
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "source_type",
            "match_label_key",
            "config",
            "clear_secret_keys",
            "priority",
            "is_active",
            "entry_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "entry_count", "created_at", "updated_at")

    def validate(self, attrs):
        source_type = attrs.get("source_type", getattr(self.instance, "source_type", None))
        config = attrs.get("config", getattr(self.instance, "config", {})) or {}
        if not isinstance(config, dict):
            raise serializers.ValidationError({"config": "config 必须是 JSON 对象。"})

        if source_type == EnrichmentSourceType.HTTP_API:
            url = config.get("url_template") or config.get("url")
            if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
                raise serializers.ValidationError(
                    {"config": "HTTP 富化源必须配置有效的 http(s):// url_template。"}
                )
            mappings = config.get("response_mappings") or {}
            if not isinstance(mappings, dict):
                raise serializers.ValidationError({"config": "response_mappings 必须是字典。"})
            for k, expr in mappings.items():
                try:
                    jmespath.compile(str(expr))
                except JMESPathError as exc:
                    raise serializers.ValidationError(
                        {"config": f"response_mappings.{k} 无效 JMESPath: {exc}"}
                    )
        return attrs

    def _prepare_config(self, config, existing_config=None, clear_keys=None):
        if not isinstance(config, dict):
            return config
        return encrypt_config_dict(
            config,
            sensitive_keys=_ENRICHMENT_SENSITIVE_KEYS,
            existing_config=existing_config if isinstance(existing_config, dict) else None,
            header_keys=("headers", "extra_headers", "custom_headers"),
            preserve_empty=True,
            clear_keys=clear_keys,
        )

    def create(self, validated_data):
        validated_data.pop("clear_secret_keys", None)
        if "config" in validated_data:
            validated_data["config"] = self._prepare_config(validated_data["config"])
        return super().create(validated_data)

    def update(self, instance, validated_data):
        clear_keys = validated_data.pop("clear_secret_keys", None) or []
        if "config" in validated_data or clear_keys:
            raw_cfg = validated_data.get("config", instance.config or {})
            validated_data["config"] = self._prepare_config(
                raw_cfg, instance.config, clear_keys=clear_keys
            )
        return super().update(instance, validated_data)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        cfg = data.get("config")
        if isinstance(cfg, dict):
            data["config"] = mask_config_dict(
                cfg,
                sensitive_keys=_ENRICHMENT_SENSITIVE_KEYS,
                header_keys=("headers", "extra_headers", "custom_headers"),
            )
        return data


class StaticEnrichmentEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = StaticEnrichmentEntry
        fields = ("id", "source", "lookup_key", "extra_labels", "updated_at")
        read_only_fields = ("id", "source", "updated_at")

    def validate_extra_labels(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("extra_labels 必须是键值对字典。")
        return {str(k).strip()[:64]: str(v).strip()[:255] for k, v in value.items() if str(k).strip()}


class TagRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = TagRule
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "priority",
            "matchers",
            "add_labels",
            "remove_keys",
            "overwrite",
            "stop_on_match",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "created_at", "updated_at")

    def validate_matchers(self, value):
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate_add_labels(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("add_labels 必须是键值对字典。")
        return {str(k).strip()[:64]: str(v).strip()[:255] for k, v in value.items() if str(k).strip()}

    def validate_remove_keys(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("remove_keys 必须是字符串列表。")
        return [str(k).strip()[:64] for k in value if str(k).strip()]

    def validate(self, attrs):
        add_labels = attrs.get("add_labels", getattr(self.instance, "add_labels", {})) or {}
        remove_keys = attrs.get("remove_keys", getattr(self.instance, "remove_keys", [])) or []
        if not add_labels and not remove_keys:
            raise serializers.ValidationError("add_labels 与 remove_keys 不能同时为空。")
        return attrs


class TagDefinitionSerializer(serializers.ModelSerializer):
    label = serializers.SerializerMethodField()

    class Meta:
        model = TagDefinition
        fields = (
            "id",
            "workspace",
            "label_key",
            "label_value",
            "label",
            "display_name",
            "color",
            "category",
            "description",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "label", "created_at", "updated_at")

    def get_label(self, obj: TagDefinition) -> str:
        return f"{obj.label_key}:{obj.label_value}" if obj.label_value else obj.label_key

    def validate_label_key(self, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise serializers.ValidationError("标签键不能为空。")
        return clean[:64]

    def validate_label_value(self, value: str) -> str:
        return (value or "").strip()[:255]

    def validate_color(self, value: str) -> str:
        clean = (value or "").strip()
        if clean and not _HEX_COLOR_RE.match(clean):
            raise serializers.ValidationError("颜色格式必须为 HEX（如 #4F46E5）。")
        return clean

    def validate(self, attrs):
        request = self.context.get("request")
        view = self.context.get("view")
        workspace_id = None
        if view and hasattr(view, "get_active_workspace_id"):
            workspace_id = view.get_active_workspace_id()
        elif self.instance:
            workspace_id = self.instance.workspace_id
        label_key = attrs.get("label_key", getattr(self.instance, "label_key", ""))
        label_value = attrs.get("label_value", getattr(self.instance, "label_value", ""))
        if workspace_id and label_key:
            dup_qs = TagDefinition.objects.filter(
                workspace_id=workspace_id,
                label_key=label_key,
                label_value=label_value,
            )
            if self.instance:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError("当前空间已存在相同的标签定义（Key + Value）。")
        return attrs


class TagRenameSerializer(serializers.Serializer):
    old_key = serializers.CharField(max_length=64)
    old_value = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    new_key = serializers.CharField(max_length=64)
    new_value = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    include_closed = serializers.BooleanField(default=False)
    update_definition = serializers.BooleanField(default=True)
    create_mapping_rule = serializers.BooleanField(default=False)
    mapping_rule_name = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    mapping_rule_priority = serializers.IntegerField(min_value=1, max_value=9999, required=False, default=50)
    mapping_rule_overwrite = serializers.BooleanField(required=False, default=True)
    mapping_rule_is_active = serializers.BooleanField(required=False, default=True)
    mapping_rule_stop_on_match = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        old_key = attrs["old_key"].strip()
        old_value = (attrs.get("old_value") or "").strip()
        new_key = attrs["new_key"].strip()
        new_value = (attrs.get("new_value") or "").strip()
        if not old_key or not new_key:
            raise serializers.ValidationError("old_key 与 new_key 均不能为空。")
        if old_value and not new_value:
            raise serializers.ValidationError("修改指定标签值时，new_value 不能为空。")
        if old_key == new_key and old_value == new_value:
            raise serializers.ValidationError("新旧标签完全相同，无需修改。")
        attrs["old_key"] = old_key
        attrs["old_value"] = old_value
        attrs["new_key"] = new_key
        attrs["new_value"] = new_value
        return attrs


class TagBindAlertsSerializer(serializers.Serializer):
    alert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1,
        max_length=500,
    )
    labels = serializers.DictField(child=serializers.CharField(max_length=255))
    ensure_definition = serializers.BooleanField(default=False)

    def validate_labels(self, value):
        clean = {str(k).strip()[:64]: str(v).strip()[:255] for k, v in (value or {}).items() if str(k).strip() and str(v).strip()}
        if not clean:
            raise serializers.ValidationError("labels 必须包含至少一个有效的 Key:Value 标签。")
        return clean


class TagUnbindAlertsSerializer(serializers.Serializer):
    label_key = serializers.CharField(max_length=64)
    label_value = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    alert_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        max_length=500,
    )
    apply_all_active = serializers.BooleanField(default=False)

    def validate(self, attrs):
        attrs["label_key"] = attrs["label_key"].strip()
        attrs["label_value"] = (attrs.get("label_value") or "").strip()
        if not attrs["label_key"]:
            raise serializers.ValidationError("label_key 不能为空。")
        if not attrs.get("alert_ids") and not attrs.get("apply_all_active"):
            raise serializers.ValidationError("请指定 alert_ids 或设置 apply_all_active=true。")
        return attrs
