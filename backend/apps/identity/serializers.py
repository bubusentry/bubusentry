"""DRF Serializers for Enterprise Identity & Directory Sync (`apps/identity`)."""
from __future__ import annotations

from rest_framework import serializers

from .crypto import encrypt_identity_config, mask_identity_config
from .models import (
    ExternalUserMapping,
    IdentityProvider,
    IdentitySyncRun,
    SystemLoginPolicy,
)
from .plugins.registry import identity_plugin_registry


class IdentityProviderSerializer(serializers.ModelSerializer):
    plugin_display_name = serializers.SerializerMethodField()
    supports_sso = serializers.SerializerMethodField()
    supports_login_code = serializers.SerializerMethodField()
    im_profile_field = serializers.SerializerMethodField()
    synced_dept_count = serializers.SerializerMethodField()
    synced_user_count = serializers.SerializerMethodField()
    departed_user_count = serializers.SerializerMethodField()
    clear_secret_keys = serializers.ListField(
        child=serializers.CharField(max_length=128),
        required=False,
        write_only=True,
        default=list,
    )

    class Meta:
        model = IdentityProvider
        fields = (
            "id",
            "name",
            "plugin_type",
            "plugin_display_name",
            "description",
            "is_active",
            "config_json",
            "clear_secret_keys",
            "sync_enabled",
            "sync_interval_minutes",
            "root_dept_name",
            "match_priority",
            "auto_create_users",
            "auto_update_users",
            "default_role_ids",
            "departed_user_policy",
            "sso_enabled",
            "sso_auto_create_user",
            "login_code_enabled",
            "supports_sso",
            "supports_login_code",
            "im_profile_field",
            "synced_dept_count",
            "synced_user_count",
            "departed_user_count",
            "last_sync_at",
            "last_sync_status",
            "last_sync_summary",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "last_sync_at",
            "last_sync_status",
            "last_sync_summary",
            "created_by",
            "created_at",
            "updated_at",
        )

    def _get_plugin(self, obj: IdentityProvider):
        try:
            return identity_plugin_registry.get(obj.plugin_type)
        except KeyError:
            return None

    def get_plugin_display_name(self, obj: IdentityProvider) -> str:
        p = self._get_plugin(obj)
        return p.display_name if p else obj.plugin_type

    def get_supports_sso(self, obj: IdentityProvider) -> bool:
        p = self._get_plugin(obj)
        return bool(p and p.supports_sso)

    def get_supports_login_code(self, obj: IdentityProvider) -> bool:
        p = self._get_plugin(obj)
        return bool(p and p.supports_login_code)

    def get_im_profile_field(self, obj: IdentityProvider) -> str:
        p = self._get_plugin(obj)
        if not p:
            return ""
        cfg = obj.get_decrypted_config()
        return str(cfg.get("im_profile_field_override") or p.im_profile_field or "")

    def get_synced_dept_count(self, obj: IdentityProvider) -> int:
        return obj.dept_mappings.count()

    def get_synced_user_count(self, obj: IdentityProvider) -> int:
        return obj.user_mappings.filter(is_departed=False).count()

    def get_departed_user_count(self, obj: IdentityProvider) -> int:
        return obj.user_mappings.filter(is_departed=True).count()

    def validate_plugin_type(self, value: str) -> str:
        val = (value or "").strip()
        try:
            identity_plugin_registry.get(val)
        except KeyError:
            raise serializers.ValidationError(f"不支持的身份源插件类型：{val}")
        return val

    def validate_sync_interval_minutes(self, value: int) -> int:
        if value < 5 or value > 10080:
            raise serializers.ValidationError("定时同步间隔须在 5 ~ 10080 分钟之间。")
        return value

    def to_representation(self, instance: IdentityProvider):
        rep = super().to_representation(instance)
        rep["config_json"] = mask_identity_config(instance.config_json)
        return rep

    def create(self, validated_data):
        raw_cfg = validated_data.pop("config_json", {}) or {}
        validated_data.pop("clear_secret_keys", None)
        validated_data["config_json"] = encrypt_identity_config(raw_cfg)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        clear_keys = validated_data.pop("clear_secret_keys", None) or []
        if "config_json" in validated_data or clear_keys:
            raw_cfg = validated_data.pop("config_json", instance.config_json or {}) or {}
            validated_data["config_json"] = encrypt_identity_config(
                raw_cfg, instance.config_json, clear_keys=clear_keys
            )
        return super().update(instance, validated_data)


class IdentitySyncRunSerializer(serializers.ModelSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    plugin_type = serializers.CharField(source="provider.plugin_type", read_only=True)
    triggered_by_name = serializers.SerializerMethodField()

    class Meta:
        model = IdentitySyncRun
        fields = (
            "id",
            "provider",
            "provider_name",
            "plugin_type",
            "trigger_mode",
            "status",
            "triggered_by",
            "triggered_by_name",
            "stats_json",
            "diff_preview_json",
            "warnings_json",
            "error_message",
            "started_at",
            "finished_at",
        )
        read_only_fields = fields

    def get_triggered_by_name(self, obj: IdentitySyncRun) -> str:
        if not obj.triggered_by:
            return "system"
        return getattr(obj.triggered_by, "name", "") or obj.triggered_by.username


class ExternalUserMappingSerializer(serializers.ModelSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    plugin_type = serializers.CharField(source="provider.plugin_type", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    user_name = serializers.CharField(source="user.name", read_only=True)
    mobile = serializers.CharField(source="user.mobile", read_only=True)
    email = serializers.CharField(source="user.email", read_only=True)
    is_active = serializers.BooleanField(source="user.is_active", read_only=True)
    dept_name = serializers.CharField(source="user.dept.name", read_only=True, default="")

    class Meta:
        model = ExternalUserMapping
        fields = (
            "id",
            "provider",
            "provider_name",
            "plugin_type",
            "external_user_id",
            "union_id",
            "user",
            "username",
            "user_name",
            "mobile",
            "email",
            "dept_name",
            "is_active",
            "is_departed",
            "synced_at",
        )


class SystemLoginPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = SystemLoginPolicy
        fields = (
            "allow_password_login",
            "allow_mobile_password_login",
            "allow_email_password_login",
            "allow_mobile_code_login",
            "login_code_ttl_seconds",
            "login_code_cooldown_seconds",
            "sso_default_redirect_path",
            "updated_at",
        )
        read_only_fields = ("updated_at",)

    def validate_login_code_ttl_seconds(self, value: int) -> int:
        if value < 60 or value > 1800:
            raise serializers.ValidationError("验证码有效期须在 60 ~ 1800 秒之间。")
        return value

    def validate_login_code_cooldown_seconds(self, value: int) -> int:
        if value < 15 or value > 600:
            raise serializers.ValidationError("发送冷却间隔须在 15 ~ 600 秒之间。")
        return value
