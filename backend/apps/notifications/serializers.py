from django.contrib.auth import get_user_model
from rest_framework import serializers

from apps.common.secrets import sanitize_secret_obj, sanitize_secret_text
from apps.workspace.mixins import validate_workspace_fk_fields

from apps.workspace.serializers import UserBriefSerializer

from .crypto_config import encrypt_channel_config, mask_channel_config
from .models import (
    ExternalIdentityConflictError,
    LEGACY_COLUMN_TO_PROVIDER,
    LEGACY_IDENTITY_COLUMN_MAP,
    NotificationChannel,
    NotificationLog,
    NotificationLogStatus,
    NotificationTemplate,
    UserNotificationProfile,
    get_user_external_identities_map,
    normalize_identity_provider,
    sync_user_external_identities,
    validate_external_identity_updates,
)
from .plugins import channel_plugin_registry

User = get_user_model()


class NotificationTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationTemplate
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "event_type",
            "channel_type",
            "content",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "created_at", "updated_at")

    def validate_content(self, value: str) -> str:
        if not value or not value.strip():
            raise serializers.ValidationError("模板内容不能为空。")
        from .notifiers.base import _jinja_env

        try:
            _jinja_env.from_string(value)
        except Exception as exc:
            raise serializers.ValidationError(f"Jinja2 模板语法错误：{exc}")
        return value


class NotificationChannelSerializer(serializers.ModelSerializer):
    masked_config = serializers.SerializerMethodField()
    plugin_mode = serializers.SerializerMethodField()
    plugin_platform = serializers.SerializerMethodField()
    plugin_capabilities = serializers.SerializerMethodField()
    callback_url_template = serializers.SerializerMethodField()
    callback_label = serializers.SerializerMethodField()
    gateway_state = serializers.SerializerMethodField()
    template_name = serializers.CharField(source="template.name", read_only=True, default="")
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(max_length=128),
        required=False,
        write_only=True,
        default=list,
    )

    class Meta:
        model = NotificationChannel
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "channel_type",
            "plugin_mode",
            "plugin_platform",
            "plugin_capabilities",
            "callback_url_template",
            "callback_label",
            "config",
            "clear_secret_keys",
            "masked_config",
            "gateway_state",
            "template",
            "template_name",
            "template_override",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "plugin_mode",
            "plugin_platform",
            "plugin_capabilities",
            "callback_url_template",
            "callback_label",
            "masked_config",
            "gateway_state",
            "template_name",
            "created_at",
            "updated_at",
        )
        extra_kwargs = {"config": {"write_only": True}}

    def validate_channel_type(self, value: str) -> str:
        if not channel_plugin_registry.get_or_none(value):
            supported = ", ".join(p.manifest.channel_type for p in channel_plugin_registry.all_plugins())
            raise serializers.ValidationError(f"不支持的渠道插件类型 '{value}'，已注册：{supported}")
        return value

    def get_plugin_mode(self, obj: NotificationChannel) -> str:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        return plugin.manifest.mode if plugin else "stateless"

    def get_plugin_platform(self, obj: NotificationChannel) -> str:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        return plugin.platform_key() if plugin else obj.channel_type

    def get_plugin_capabilities(self, obj: NotificationChannel) -> list[str]:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        return list(plugin.manifest.capabilities) if plugin else []

    def get_callback_url_template(self, obj: NotificationChannel) -> str:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        return plugin.manifest.callback_url_template if plugin else ""

    def get_callback_label(self, obj: NotificationChannel) -> str:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        return plugin.manifest.callback_label if plugin else ""

    def get_masked_config(self, obj: NotificationChannel) -> dict:
        return mask_channel_config(obj.config)

    def get_gateway_state(self, obj: NotificationChannel) -> dict | None:
        plugin = channel_plugin_registry.get_or_none(obj.channel_type)
        if not plugin or plugin.manifest.mode != "long_connection":
            return None
        state = getattr(obj, "gateway_state", None)
        if not state:
            return {
                "status": "offline",
                "online": False,
                "last_heartbeat_at": None,
                "last_error": "",
                "discovered_sessions": [],
            }
        online = state.is_online()
        return {
            "status": state.status if online or state.status != "connected" else "offline",
            "online": online,
            "last_heartbeat_at": state.last_heartbeat_at.isoformat() if state.last_heartbeat_at else None,
            "last_error": state.last_error,
            "discovered_sessions": state.discovered_sessions or [],
        }

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"template": "通知模板"})
        if (
            self.instance is not None
            and "channel_type" in attrs
            and attrs["channel_type"] != self.instance.channel_type
        ):
            raise serializers.ValidationError(
                {"channel_type": ["已创建的通知渠道不支持修改插件类型，请新建目标类型渠道。"]}
            )
        eff_ctype = attrs.get("channel_type") or (self.instance.channel_type if self.instance else "")
        plugin = channel_plugin_registry.get_or_none(eff_ctype) if eff_ctype else None
        if plugin is not None and ("config" in attrs or self.instance is None):
            merged_cfg = dict(self.instance.get_decrypted_config()) if self.instance else {}
            if isinstance(attrs.get("config"), dict):
                merged_cfg.update(attrs["config"])
            try:
                plugin.validate_config(merged_cfg)
            except ValueError as exc:
                raise serializers.ValidationError({"config": [str(exc)]})
        return attrs

    def create(self, validated_data):
        raw_cfg = validated_data.pop("config", {})
        validated_data.pop("clear_secret_keys", None)
        validated_data["config"] = encrypt_channel_config(raw_cfg)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        clear_keys = validated_data.pop("clear_secret_keys", None) or []
        if "config" in validated_data or clear_keys:
            raw_cfg = validated_data.get("config", instance.config or {})
            validated_data["config"] = encrypt_channel_config(
                raw_cfg, existing_config=instance.config, clear_keys=clear_keys
            )
        return super().update(instance, validated_data)


class NotificationLogListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for log list pagination (omits heavy payload JSON)."""

    channel_name = serializers.CharField(source="channel.name", read_only=True, default="")
    incident_no = serializers.CharField(source="incident.incident_no", read_only=True, default="")
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    verified_by_name = serializers.SerializerMethodField()
    can_verify = serializers.SerializerMethodField()
    response_body = serializers.SerializerMethodField()

    class Meta:
        model = NotificationLog
        fields = (
            "id",
            "workspace",
            "incident",
            "incident_no",
            "channel",
            "channel_name",
            "channel_type",
            "recipient",
            "status",
            "status_label",
            "external_message_id",
            "delivery_evidence_json",
            "verified_by_name",
            "verified_at",
            "verification_note",
            "can_verify",
            "response_body",
            "retry_count",
            "next_retry_at",
            "created_at",
        )
        read_only_fields = fields

    def get_verified_by_name(self, obj: NotificationLog) -> str:
        if not obj.verified_by:
            return ""
        return getattr(obj.verified_by, "name", "") or obj.verified_by.username

    def get_can_verify(self, obj: NotificationLog) -> bool:
        return obj.status in (
            NotificationLogStatus.UNKNOWN,
            NotificationLogStatus.ACCEPTED,
            NotificationLogStatus.FAILED,
        )

    def get_response_body(self, obj: NotificationLog) -> str:
        text = sanitize_secret_text(obj.response_body or "")
        return text if len(text) <= 300 else text[:300] + "..."


class NotificationLogSerializer(serializers.ModelSerializer):
    channel_name = serializers.CharField(source="channel.name", read_only=True, default="")
    incident_no = serializers.CharField(source="incident.incident_no", read_only=True, default="")
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    verified_by_name = serializers.SerializerMethodField()
    can_verify = serializers.SerializerMethodField()
    response_body = serializers.SerializerMethodField()
    payload = serializers.SerializerMethodField()
    delivery_evidence_json = serializers.SerializerMethodField()

    class Meta:
        model = NotificationLog
        fields = (
            "id",
            "workspace",
            "incident",
            "incident_no",
            "channel",
            "channel_name",
            "channel_type",
            "recipient",
            "status",
            "status_label",
            "external_message_id",
            "delivery_evidence_json",
            "verified_by_name",
            "verified_at",
            "verification_note",
            "can_verify",
            "payload",
            "response_body",
            "retry_count",
            "next_retry_at",
            "created_at",
        )
        read_only_fields = fields

    def get_verified_by_name(self, obj: NotificationLog) -> str:
        if not obj.verified_by:
            return ""
        return getattr(obj.verified_by, "name", "") or obj.verified_by.username

    def get_can_verify(self, obj: NotificationLog) -> bool:
        return obj.status in (
            NotificationLogStatus.UNKNOWN,
            NotificationLogStatus.ACCEPTED,
            NotificationLogStatus.FAILED,
        )

    def get_response_body(self, obj: NotificationLog) -> str:
        return sanitize_secret_text(obj.response_body or "")

    def get_payload(self, obj: NotificationLog) -> dict:
        return sanitize_secret_obj(obj.payload or {})

    def get_delivery_evidence_json(self, obj: NotificationLog) -> dict:
        return sanitize_secret_obj(obj.delivery_evidence_json or {})


class UserNotificationProfileSerializer(serializers.ModelSerializer):
    user_info = UserBriefSerializer(source="user", read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        source="user", queryset=User.objects.all(), write_only=True, required=False
    )
    external_identities = serializers.JSONField(required=False)
    preferences_json = serializers.JSONField(required=False)

    class Meta:
        model = UserNotificationProfile
        fields = (
            "id",
            "user_id",
            "user_info",
            "wecom_userid",
            "dingtalk_userid",
            "feishu_userid",
            "external_identities",
            "preferences_json",
            "updated_at",
        )
        read_only_fields = ("id", "user_info", "updated_at")

    def to_representation(self, instance):
        from .preferences import normalize_user_notification_prefs

        data = super().to_representation(instance)
        ident_map = get_user_external_identities_map(instance.user, profile=instance)
        data["external_identities"] = ident_map
        for prov, col in LEGACY_IDENTITY_COLUMN_MAP.items():
            data[col] = ident_map.get(prov, "")
        data["preferences_json"] = normalize_user_notification_prefs(instance.preferences_json)
        return data

    def validate_external_identities(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("external_identities 必须是键值对字典。")
        cleaned: dict[str, str] = {}
        for k, v in value.items():
            prov = normalize_identity_provider(str(k or ""))
            uid = str(v or "").strip()[:128]
            if prov:
                cleaned[prov] = uid
        return cleaned

    def validate_preferences_json(self, value):
        from .preferences import normalize_user_notification_prefs

        try:
            return normalize_user_notification_prefs(value, strict=True)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate(self, attrs):
        request = self.context.get("request")
        req_user = getattr(request, "user", None)
        is_su = False
        if req_user and getattr(req_user, "is_authenticated", False):
            from apps.workspace.permissions import is_effective_superuser

            is_su = is_effective_superuser(req_user)

        if self.instance is not None:
            target_user = attrs.get("user") if is_su else self.instance.user
            target_user = target_user or self.instance.user
        else:
            target_user = attrs.get("user") if is_su else req_user
            target_user = target_user or req_user

        updates: dict[str, str] = {}
        raw_ext = attrs.get("external_identities")
        if isinstance(raw_ext, dict):
            for prov, uid in raw_ext.items():
                updates[prov] = str(uid or "").strip()[:128]

        for col, prov in LEGACY_COLUMN_TO_PROVIDER.items():
            if col in attrs:
                clean_val = str(attrs[col] or "").strip()[:128]
                attrs[col] = clean_val
                if prov in updates and updates[prov] and clean_val and updates[prov] != clean_val:
                    raise serializers.ValidationError(
                        {col: [f"字段 {col} 与 external_identities.{prov} 的值不一致。"]}
                    )
                updates[prov] = clean_val

        attrs["_identity_updates"] = updates

        # Pre-validate uniqueness against authoritative bindings before write
        errors = validate_external_identity_updates(
            user_id=getattr(target_user, "id", None),
            updates=updates,
        )
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def create(self, validated_data):
        updates = validated_data.pop("_identity_updates", {})
        user = validated_data.pop("user", None)
        prefs = validated_data.pop("preferences_json", None)
        try:
            return sync_user_external_identities(
                user,
                updates=updates,
                preferences_json=prefs,
            )
        except ExternalIdentityConflictError as exc:
            raise serializers.ValidationError(exc.errors)

    def update(self, instance, validated_data):
        updates = validated_data.pop("_identity_updates", {})
        user = validated_data.pop("user", None) or instance.user
        prefs = validated_data.pop("preferences_json", None)
        try:
            return sync_user_external_identities(
                user,
                updates=updates,
                preferences_json=prefs,
            )
        except ExternalIdentityConflictError as exc:
            raise serializers.ValidationError(exc.errors)
