"""Serializers for OpenPlatform: Scoped Workspace API Keys, Outbound Connectors & Delivery Audit Logs."""
from rest_framework import serializers

from apps.enrichments.matchers import MatcherValidationError, validate_matchers

from .crypto import encrypt_connector_config, mask_connector_config
from .models import (
    VALID_API_KEY_SCOPE_CODES,
    VALID_OUTBOUND_EVENT_CODES,
    ApiKeyAccessLog,
    OutboundConnector,
    OutboundDelivery,
    OutboundDeliveryStatus,
    WorkspaceApiKey,
    generate_api_key,
)
from .plugins.registry import outbound_plugin_registry


class WorkspaceApiKeySerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    is_expired = serializers.BooleanField(read_only=True)
    raw_key = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceApiKey
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "key_prefix",
            "scopes",
            "workspace_role",
            "is_active",
            "rate_limit_per_min",
            "burst_limit_per_sec",
            "expires_at",
            "is_expired",
            "created_by",
            "created_by_name",
            "last_used_at",
            "last_used_ip",
            "created_at",
            "updated_at",
            "raw_key",
        )
        read_only_fields = (
            "id",
            "workspace",
            "key_prefix",
            "is_expired",
            "created_by",
            "created_by_name",
            "last_used_at",
            "last_used_ip",
            "created_at",
            "updated_at",
            "raw_key",
        )

    def get_created_by_name(self, obj: WorkspaceApiKey) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def get_raw_key(self, obj: WorkspaceApiKey) -> str | None:
        return getattr(obj, "_plaintext_raw_key", None)

    def validate_scopes(self, value):
        if not isinstance(value, list) or len(value) == 0:
            raise serializers.ValidationError("请至少勾选一项权限范围 (scopes)。")
        cleaned = []
        for s in value:
            code = str(s).strip()
            if code == "*" or code in VALID_API_KEY_SCOPE_CODES:
                if code not in cleaned:
                    cleaned.append(code)
            else:
                raise serializers.ValidationError(f"无效的权限范围：{code}")
        return cleaned

    def create(self, validated_data):
        raw, prefix, digest = generate_api_key()
        validated_data["key_prefix"] = prefix
        validated_data["key_hash"] = digest
        instance = super().create(validated_data)
        instance._plaintext_raw_key = raw
        return instance


class ApiKeyAccessLogSerializer(serializers.ModelSerializer):
    """Lightweight list serializer omitting full `detail_json` (Rule 10)."""

    api_key_name = serializers.CharField(source="api_key.name", read_only=True, default="")
    api_key_prefix = serializers.CharField(source="api_key.key_prefix", read_only=True, default="")
    mcp_tool = serializers.SerializerMethodField()
    mcp_status = serializers.SerializerMethodField()
    has_detail = serializers.SerializerMethodField()

    class Meta:
        model = ApiKeyAccessLog
        fields = (
            "id",
            "workspace",
            "api_key",
            "api_key_name",
            "api_key_prefix",
            "method",
            "path",
            "status_code",
            "latency_ms",
            "client_ip",
            "request_id",
            "mcp_tool",
            "mcp_status",
            "has_detail",
            "created_at",
        )
        read_only_fields = fields

    def get_mcp_tool(self, obj: ApiKeyAccessLog) -> str:
        d = obj.detail_json if isinstance(obj.detail_json, dict) else {}
        return str(d.get("tool_name") or d.get("rpc_method") or "")

    def get_mcp_status(self, obj: ApiKeyAccessLog) -> str:
        d = obj.detail_json if isinstance(obj.detail_json, dict) else {}
        return str(d.get("status") or "")

    def get_has_detail(self, obj: ApiKeyAccessLog) -> bool:
        return bool(isinstance(obj.detail_json, dict) and obj.detail_json)


class ApiKeyAccessLogDetailSerializer(ApiKeyAccessLogSerializer):
    class Meta(ApiKeyAccessLogSerializer.Meta):
        fields = ApiKeyAccessLogSerializer.Meta.fields + ("detail_json",)
        read_only_fields = fields


class OutboundConnectorSerializer(serializers.ModelSerializer):
    plugin_display_name = serializers.SerializerMethodField()
    plugin_icon_key = serializers.SerializerMethodField()
    plugin_accent_color = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    delivery_total = serializers.IntegerField(read_only=True, default=0)
    delivery_failed = serializers.IntegerField(read_only=True, default=0)
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = OutboundConnector
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "plugin_type",
            "plugin_display_name",
            "plugin_icon_key",
            "plugin_accent_color",
            "config",
            "clear_secret_keys",
            "subscribed_events",
            "matchers",
            "timeout_seconds",
            "max_retries",
            "is_active",
            "created_by",
            "created_by_name",
            "delivery_total",
            "delivery_failed",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "plugin_display_name",
            "plugin_icon_key",
            "plugin_accent_color",
            "created_by",
            "created_by_name",
            "delivery_total",
            "delivery_failed",
            "created_at",
            "updated_at",
        )

    def _plugin(self, obj: OutboundConnector):
        return outbound_plugin_registry.get(obj.plugin_type)

    def get_plugin_display_name(self, obj: OutboundConnector) -> str:
        p = self._plugin(obj)
        return p.display_name if p else obj.plugin_type

    def get_plugin_icon_key(self, obj: OutboundConnector) -> str:
        p = self._plugin(obj)
        return p.icon_key if p else "webhook"

    def get_plugin_accent_color(self, obj: OutboundConnector) -> str:
        p = self._plugin(obj)
        return p.accent_color if p else "#4F46E5"

    def get_created_by_name(self, obj: OutboundConnector) -> str:
        if not obj.created_by:
            return ""
        return getattr(obj.created_by, "name", "") or obj.created_by.username

    def validate_plugin_type(self, value: str):
        p = outbound_plugin_registry.get(value)
        if not p:
            raise serializers.ValidationError(f"不支持的出站集成插件类型：{value}")
        return value

    def validate_subscribed_events(self, value):
        if not isinstance(value, list) or len(value) == 0:
            raise serializers.ValidationError("请至少订阅一个事件类型。")
        cleaned = []
        for ev in value:
            code = str(ev).strip()
            if code not in VALID_OUTBOUND_EVENT_CODES:
                raise serializers.ValidationError(f"不支持的事件类型：{code}")
            if code not in cleaned:
                cleaned.append(code)
        return cleaned

    def validate_matchers(self, value):
        if not value:
            return []
        try:
            return validate_matchers(value)
        except MatcherValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate_timeout_seconds(self, value: int):
        if value < 1 or value > 30:
            raise serializers.ValidationError("超时时间必须在 1~30 秒之间。")
        return value

    def validate_max_retries(self, value: int):
        if value < 0 or value > 5:
            raise serializers.ValidationError("最大重试次数必须在 0~5 次之间。")
        return value

    def validate(self, attrs):
        plugin_type = attrs.get("plugin_type") or (self.instance.plugin_type if self.instance else "")
        plugin = outbound_plugin_registry.get(plugin_type)
        clear_keys = attrs.pop("clear_secret_keys", None)
        if plugin and ("config" in attrs or clear_keys):
            existing_cfg = self.instance.config if self.instance else {}
            incoming_cfg = dict(attrs.get("config") if "config" in attrs else existing_cfg)
            # Merge preserved masked/blank secrets and apply explicit clears before plugin validation (S1)
            merged_for_validation = encrypt_connector_config(
                incoming_cfg,
                existing_config=existing_cfg,
                clear_keys=clear_keys,
            )
            try:
                plugin.validate_config(merged_for_validation)
            except ValueError as exc:
                raise serializers.ValidationError({"config": exc.args[0]})
            attrs["config"] = merged_for_validation
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["config"] = mask_connector_config(instance.config)
        return data


class OutboundDeliverySerializer(serializers.ModelSerializer):
    connector_name = serializers.CharField(source="connector.name", read_only=True)
    plugin_type = serializers.CharField(source="connector.plugin_type", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    can_verify = serializers.SerializerMethodField()

    class Meta:
        model = OutboundDelivery
        fields = (
            "id",
            "workspace",
            "connector",
            "connector_name",
            "plugin_type",
            "event_id",
            "event_type",
            "resource_type",
            "resource_id",
            "status",
            "status_label",
            "can_verify",
            "http_status",
            "target_url",
            "request_headers",
            "request_body",
            "response_body",
            "latency_ms",
            "attempt_count",
            "external_ref",
            "external_url",
            "error_msg",
            "created_at",
            "completed_at",
        )
        read_only_fields = fields

    def get_can_verify(self, obj: OutboundDelivery) -> bool:
        return obj.status in (
            OutboundDeliveryStatus.UNKNOWN,
            OutboundDeliveryStatus.ACCEPTED,
            OutboundDeliveryStatus.FAILED,
        )
