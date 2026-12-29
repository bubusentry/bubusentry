import re

from rest_framework import serializers

from application.url_utils import build_ingest_url, get_ingest_base_url
from apps.alerts.models import RawEvent
from apps.common.secrets import ENC_PREFIX, encrypt_config_dict, mask_config_dict

from .adapters import adapter_registry
from .adapters.base import BUILTIN_AUTH_MODES, AdapterConfigValidationError
from .mapping import MappingValidationError, merge_mapping_config, validate_mapping_config
from .models import Integration

_INTEGRATION_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{3,128}$")
_INGEST_URL_RE = re.compile(r"^(?P<base>https?://[^/]+)?/api/v1/ingest/(?P<key>[A-Za-z0-9._-]+)/?$")


def build_integration_webhook_url(obj: Integration, request=None) -> str:
    if obj.custom_webhook_url:
        return obj.custom_webhook_url
    return build_ingest_url(f"/api/v1/ingest/{obj.integration_key}/", request=request)


def mask_integration_auth_config(instance: Integration, adapter=None) -> dict:
    """Return an API-safe masked copy of `instance.auth_config` without ever exposing plaintext secrets."""
    stored = instance.auth_config if isinstance(instance.auth_config, dict) else {}
    if adapter is None:
        adapter = adapter_registry.get_or_none(instance.adapter_type)
    sensitive = set(adapter.sensitive_config_keys(instance.auth_mode)) if adapter else set()
    # Defense-in-depth: mask any stored `enc::` field even if the plugin is currently unloaded
    for k, v in stored.items():
        if isinstance(v, str) and v.startswith(ENC_PREFIX):
            sensitive.add(k)
    return mask_config_dict(stored, sensitive_keys=sensitive)


def _is_field_sensitive(field: dict) -> bool:
    return bool(field.get("sensitive") or str(field.get("field_type") or "").strip().lower() == "password")


class IntegrationSerializer(serializers.ModelSerializer):
    adapter_type = serializers.CharField(required=True, allow_blank=False, max_length=64)
    integration_key = serializers.CharField(required=False, max_length=128)
    webhook_url = serializers.CharField(required=False, allow_blank=True, max_length=512)
    auth_mode = serializers.CharField(required=False, max_length=64)
    auth_config = serializers.JSONField(required=False, default=dict)
    clear_auth_config_keys = serializers.ListField(
        child=serializers.CharField(),
        write_only=True,
        required=False,
        default=list,
    )
    secret = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=256)
    effective_mapping = serializers.SerializerMethodField()
    adapter_display_name = serializers.SerializerMethodField()
    adapter_accent_color = serializers.SerializerMethodField()
    adapter_icon_key = serializers.SerializerMethodField()
    adapter_capabilities = serializers.SerializerMethodField()
    auth_mode_label = serializers.SerializerMethodField()
    plain_secret = serializers.CharField(read_only=True, required=False)

    class Meta:
        model = Integration
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "adapter_type",
            "adapter_display_name",
            "adapter_accent_color",
            "adapter_icon_key",
            "adapter_capabilities",
            "integration_key",
            "custom_webhook_url",
            "webhook_url",
            "auth_mode",
            "auth_mode_label",
            "auth_config",
            "clear_auth_config_keys",
            "secret",
            "secret_preview",
            "plain_secret",
            "mapping_config",
            "effective_mapping",
            "auto_resolve_minutes",
            "is_active",
            "rate_limit_rpm",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "adapter_display_name",
            "adapter_accent_color",
            "adapter_icon_key",
            "adapter_capabilities",
            "auth_mode_label",
            "secret_preview",
            "plain_secret",
            "effective_mapping",
            "created_at",
            "updated_at",
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["webhook_url"] = build_integration_webhook_url(instance, self.context.get("request"))
        data["auth_config"] = mask_integration_auth_config(instance)
        return data

    def get_adapter_display_name(self, obj: Integration) -> str:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        return adapter.display_name if adapter else obj.adapter_type

    def get_adapter_accent_color(self, obj: Integration) -> str:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        return adapter.accent_color if adapter else "#3B82F6"

    def get_adapter_icon_key(self, obj: Integration) -> str:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        return adapter.icon_key if adapter else "webhook"

    def get_adapter_capabilities(self, obj: Integration) -> list[str]:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        return list(adapter.capabilities) if adapter else []

    def get_auth_mode_label(self, obj: Integration) -> str:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        if adapter is not None:
            spec = adapter.get_auth_mode_spec(obj.auth_mode)
            if spec and spec.get("label"):
                return str(spec["label"])
        builtin = BUILTIN_AUTH_MODES.get(obj.auth_mode)
        if builtin:
            return str(builtin["label"])
        return obj.auth_mode

    def get_effective_mapping(self, obj: Integration) -> dict:
        adapter = adapter_registry.get_or_none(obj.adapter_type)
        if adapter is None:
            return dict(obj.mapping_config or {})
        return merge_mapping_config(adapter.default_mapping(), obj.mapping_config)

    def validate_adapter_type(self, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned or adapter_registry.get_or_none(cleaned) is None:
            available = ", ".join(m["adapter_type"] for m in adapter_registry.list_metadata())
            raise serializers.ValidationError(
                f"未注册的告警接入源适配器 '{cleaned}'，当前已加载适配器: {available}"
            )
        return cleaned

    def validate_integration_key(self, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise serializers.ValidationError("接入路由标识不能为空。")
        if not _INTEGRATION_KEY_RE.match(cleaned):
            raise serializers.ValidationError("接入路由标识仅支持 3~128 位字母、数字、点、下划线或连字符。")
        qs = Integration.objects.filter(integration_key=cleaned)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("该接入路由标识已被其他接入源占用。")
        return cleaned

    def validate_webhook_url(self, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            return ""
        if not (cleaned.startswith("http://") or cleaned.startswith("https://") or cleaned.startswith("/")):
            raise serializers.ValidationError("Webhook URL 必须以 http://、https:// 或 / 开头。")
        return cleaned

    def validate_mapping_config(self, value):
        try:
            return validate_mapping_config(value)
        except MappingValidationError as exc:
            raise serializers.ValidationError(exc.errors)

    def validate(self, attrs):
        attrs = super().validate(attrs)

        if self.instance is None and "adapter_type" not in attrs:
            raise serializers.ValidationError({"adapter_type": "必须显式选择告警接入源适配器。"})

        adapter_type = attrs.get(
            "adapter_type",
            self.instance.adapter_type if self.instance is not None else "",
        )
        adapter = adapter_registry.get_or_none(adapter_type)

        # IN-01b: Missing/unloaded adapter handling on existing integrations
        if adapter is None:
            if self.instance is not None and "adapter_type" not in attrs:
                target_active = attrs.get("is_active", self.instance.is_active)
                mutating_plugin_fields = any(
                    k in attrs
                    for k in ("auth_mode", "auth_config", "clear_auth_config_keys", "mapping_config", "secret")
                )
                if target_active is False and not mutating_plugin_fields:
                    # Allow safely disabling (or editing name/description while disabled) an unloaded integration
                    attrs["_missing_adapter_safe_update"] = True
                    return attrs
                raise serializers.ValidationError(
                    {
                        "adapter_type": (
                            f"适配器插件 '{adapter_type}' 当前未加载，无法启用或修改鉴权/映射配置；"
                            "请先恢复插件或仅将其停用。"
                        )
                    }
                )
            raise serializers.ValidationError(
                {"adapter_type": f"未注册的告警接入源适配器 '{adapter_type}'。"}
            )

        adapter_changed = self.instance is not None and adapter_type != self.instance.adapter_type

        if "auth_mode" in attrs:
            auth_mode = str(attrs.get("auth_mode") or "").strip()
        elif self.instance is not None and not adapter_changed:
            auth_mode = str(self.instance.auth_mode or "").strip()
        else:
            auth_modes = adapter.supported_auth_modes()
            auth_mode = adapter.default_auth_mode
            if not any(str(m.get("key") or "") == auth_mode for m in auth_modes) and auth_modes:
                auth_mode = str(auth_modes[0].get("key") or "")

        mode_spec = adapter.get_auth_mode_spec(auth_mode)
        if mode_spec is None:
            supported = ", ".join(str(m.get("key") or "") for m in adapter.supported_auth_modes())
            raise serializers.ValidationError(
                {
                    "auth_mode": (
                        f"适配器 '{adapter.adapter_type}' 不支持鉴权方式 '{auth_mode}'，"
                        f"支持的方式: {supported}"
                    )
                }
            )
        attrs["auth_mode"] = auth_mode

        auth_mode_changed = self.instance is not None and not adapter_changed and auth_mode != self.instance.auth_mode

        clear_keys = [
            str(k).strip()
            for k in (attrs.pop("clear_auth_config_keys", None) or [])
            if str(k).strip()
        ]
        clear_set = set(clear_keys)

        incoming_cfg = attrs.get("auth_config")
        if incoming_cfg is not None and not isinstance(incoming_cfg, dict):
            raise serializers.ValidationError({"auth_config": "auth_config 必须是 JSON 对象。"})

        active_fields = adapter.get_active_config_fields(auth_mode)
        active_field_map = {str(f["key"]).strip(): f for f in active_fields}
        active_keys = set(active_field_map.keys())
        sensitive_keys = adapter.sensitive_config_keys(auth_mode)

        # IN-02a (P1): Strict adapter & auth_mode config isolation!
        # - Changing `adapter_type`: NEVER inherit any config/credentials from the previous adapter.
        # - Changing `auth_mode` on the SAME adapter: ONLY preserve adapter-level `config_schema()`
        #   fields that are NOT overridden by EITHER the old mode or the new mode, have identical
        #   effective sensitivity across old & new modes, and never decrypt an `enc::` stored secret
        #   into a non-sensitive target field.
        # - Normal edit (same adapter + same auth_mode): preserve omitted, "", or "****" sensitive fields.
        existing_decrypted: dict = {}
        existing_stored_for_encrypt: dict = {}
        if self.instance is not None and not adapter_changed:
            raw_existing_dec = self.instance.get_decrypted_auth_config()
            raw_existing_stored = (
                dict(self.instance.auth_config) if isinstance(self.instance.auth_config, dict) else {}
            )
            if auth_mode_changed:
                old_mode = str(self.instance.auth_mode or "").strip()
                old_mode_spec = adapter.get_auth_mode_spec(old_mode) or {}
                new_mode_spec = mode_spec or {}
                old_mode_keys = {
                    str(f.get("key") or "").strip()
                    for f in (old_mode_spec.get("config_fields") or [])
                    if isinstance(f, dict) and str(f.get("key") or "").strip()
                }
                new_mode_keys = {
                    str(f.get("key") or "").strip()
                    for f in (new_mode_spec.get("config_fields") or [])
                    if isinstance(f, dict) and str(f.get("key") or "").strip()
                }
                old_active_map = {
                    str(f["key"]).strip(): f
                    for f in adapter.get_active_config_fields(old_mode)
                }
                adapter_level_map = {
                    str(f["key"]).strip(): f
                    for f in (adapter.config_schema() or [])
                    if isinstance(f, dict) and str(f.get("key") or "").strip()
                }
                for k, base_def in adapter_level_map.items():
                    if k not in active_field_map or k not in old_active_map:
                        continue
                    # Reject inheritance whenever either old or new auth_mode overrides this public key
                    if k in old_mode_keys or k in new_mode_keys:
                        continue
                    old_def = old_active_map[k]
                    new_def = active_field_map[k]
                    if (
                        _is_field_sensitive(old_def) != _is_field_sensitive(new_def)
                        or _is_field_sensitive(base_def) != _is_field_sensitive(new_def)
                    ):
                        continue
                    stored_val = raw_existing_stored.get(k)
                    stored_is_encrypted = isinstance(stored_val, str) and stored_val.startswith(ENC_PREFIX)
                    if stored_is_encrypted and not _is_field_sensitive(new_def):
                        continue
                    if k in raw_existing_dec:
                        existing_decrypted[k] = raw_existing_dec[k]
                    if k in raw_existing_stored:
                        existing_stored_for_encrypt[k] = raw_existing_stored[k]
            else:
                # Same adapter & same auth_mode: keep only active keys whose sensitivity matches stored form
                for k, field_def in active_field_map.items():
                    stored_val = raw_existing_stored.get(k)
                    stored_is_encrypted = isinstance(stored_val, str) and stored_val.startswith(ENC_PREFIX)
                    if stored_is_encrypted and not _is_field_sensitive(field_def):
                        # Defense-in-depth: never silently decrypt an encrypted credential into a non-sensitive field
                        continue
                    if k in raw_existing_dec:
                        existing_decrypted[k] = raw_existing_dec[k]
                    if k in raw_existing_stored:
                        existing_stored_for_encrypt[k] = raw_existing_stored[k]

        merged = dict(existing_decrypted)

        if incoming_cfg is not None:
            for k, v in incoming_cfg.items():
                if k in sensitive_keys and k not in clear_set:
                    if v == "" or (isinstance(v, str) and "****" in v):
                        # Preserve existing secret ONLY when eligible (same adapter/scope)
                        if k in existing_decrypted:
                            merged[k] = existing_decrypted[k]
                        else:
                            merged[k] = ""
                        continue
                merged[k] = v

        for ck in clear_set:
            if ck in active_keys:
                merged[ck] = ""

        try:
            cleaned_cfg = adapter.validate_auth_and_config(auth_mode, merged)
        except AdapterConfigValidationError as exc:
            raise serializers.ValidationError({"auth_config": exc.errors})
        except ValueError as exc:
            raise serializers.ValidationError({"auth_config": {"detail": str(exc)}})

        attrs["_resolved_adapter"] = adapter
        attrs["_resolved_mode_spec"] = mode_spec
        attrs["_validated_auth_config"] = cleaned_cfg
        attrs["_existing_stored_for_encrypt"] = existing_stored_for_encrypt
        attrs["_clear_auth_config_keys"] = clear_keys
        return attrs

    def _apply_webhook_url_input(self, validated_data: dict, instance: Integration | None = None):
        """Parse editable webhook_url into integration_key and custom_webhook_url."""
        if "webhook_url" not in validated_data:
            if instance is not None and "integration_key" in validated_data and instance.custom_webhook_url:
                match = _INGEST_URL_RE.match(instance.custom_webhook_url)
                if match:
                    base = (match.group("base") or "").rstrip("/")
                    new_key = validated_data["integration_key"]
                    validated_data["custom_webhook_url"] = f"{base}/api/v1/ingest/{new_key}/"
            return

        raw_url = validated_data.pop("webhook_url")
        if raw_url == "":
            validated_data["custom_webhook_url"] = ""
            return

        match = _INGEST_URL_RE.match(raw_url)
        if match:
            extracted_key = self.validate_integration_key(match.group("key"))
            if "integration_key" not in validated_data:
                validated_data["integration_key"] = extracted_key
            base = (match.group("base") or "").rstrip("/")
            default_base = get_ingest_base_url()
            if not base or base == default_base:
                validated_data["custom_webhook_url"] = ""
            else:
                validated_data["custom_webhook_url"] = raw_url
        else:
            validated_data["custom_webhook_url"] = raw_url

    def create(self, validated_data):
        adapter = validated_data.pop("_resolved_adapter")
        mode_spec = validated_data.pop("_resolved_mode_spec")
        cleaned_cfg = validated_data.pop("_validated_auth_config")
        validated_data.pop("_existing_stored_for_encrypt", None)
        validated_data.pop("_clear_auth_config_keys", None)
        validated_data.pop("auth_config", None)

        custom_secret = (validated_data.pop("secret", "") or "").strip()
        self._apply_webhook_url_input(validated_data)

        validated_data["auth_config"] = encrypt_config_dict(
            cleaned_cfg,
            sensitive_keys=adapter.sensitive_config_keys(validated_data.get("auth_mode")),
            preserve_empty=False,
        )
        instance = Integration(**validated_data)
        if custom_secret or mode_spec.get("requires_secret", True):
            raw_secret = instance.rotate_secret(custom_secret=custom_secret or None, save=False)
            instance.plain_secret = raw_secret
        else:
            instance.plain_secret = ""
        instance.save()
        return instance

    def update(self, instance, validated_data):
        if validated_data.pop("_missing_adapter_safe_update", False):
            validated_data.pop("auth_config", None)
            validated_data.pop("clear_auth_config_keys", None)
            validated_data.pop("secret", None)
            self._apply_webhook_url_input(validated_data, instance=instance)
            for attr, val in validated_data.items():
                setattr(instance, attr, val)
            instance.save()
            return instance

        adapter = validated_data.pop("_resolved_adapter")
        mode_spec = validated_data.pop("_resolved_mode_spec")
        cleaned_cfg = validated_data.pop("_validated_auth_config")
        existing_stored = validated_data.pop("_existing_stored_for_encrypt", {})
        clear_keys = validated_data.pop("_clear_auth_config_keys", [])
        validated_data.pop("auth_config", None)

        custom_secret = validated_data.pop("secret", None)
        self._apply_webhook_url_input(validated_data, instance=instance)

        target_auth_mode = validated_data.get("auth_mode", instance.auth_mode)
        instance.auth_config = encrypt_config_dict(
            cleaned_cfg,
            sensitive_keys=adapter.sensitive_config_keys(target_auth_mode),
            existing_config=existing_stored,
            preserve_empty=bool(existing_stored),
            clear_keys=clear_keys,
        )

        for attr, val in validated_data.items():
            setattr(instance, attr, val)

        if custom_secret is not None:
            cleaned_sec = custom_secret.strip()
            if cleaned_sec and "****" not in cleaned_sec:
                raw_secret = instance.set_secret(cleaned_sec, save=False)
                instance.plain_secret = raw_secret
        if mode_spec.get("requires_secret", True) and not instance.secret_encrypted:
            raw_secret = instance.rotate_secret(save=False)
            instance.plain_secret = raw_secret

        instance.save()
        return instance


class DryRunRequestSerializer(serializers.Serializer):
    payload = serializers.JSONField(help_text="待调试的原始告警 JSON（对象或数组）")
    headers = serializers.DictField(
        child=serializers.CharField(),
        required=False,
        default=dict,
        help_text="可选模拟请求头",
    )
    mapping_config_override = serializers.JSONField(
        required=False,
        allow_null=True,
        help_text="可选临时映射配置，不落库仅用于本次在线试跑验证",
    )

    def validate_mapping_config_override(self, value):
        if value is None:
            return None
        try:
            return validate_mapping_config(value)
        except MappingValidationError as exc:
            raise serializers.ValidationError(exc.errors)


class RawEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = RawEvent
        fields = (
            "id",
            "workspace",
            "integration",
            "payload",
            "headers",
            "process_status",
            "event_count",
            "normalized_events",
            "error_msg",
            "received_at",
            "processed_at",
        )
        read_only_fields = fields
