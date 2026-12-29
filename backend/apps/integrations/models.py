import uuid

from django.core.exceptions import ValidationError
from django.db import models

from .crypto import (
    decrypt_secret,
    encrypt_secret,
    generate_integration_secret,
    hash_secret,
    mask_secret,
)
from .mapping import MappingValidationError, validate_mapping_config


class AdapterType(models.TextChoices):
    ZABBIX = "zabbix", "Zabbix"
    PROMETHEUS = "prometheus", "Prometheus Alertmanager"
    ALIYUN = "aliyun", "阿里云云监控 1.0 (CMS)"
    ALIYUN_SLS = "aliyun_sls", "阿里云日志服务 (SLS)"
    ALIYUN_ARMS = "aliyun_arms", "阿里云 ARMS (应用监控)"
    ALIYUN_CMS2 = "aliyun_cms2", "阿里云云监控 2.0 (统一告警中心)"
    TENCENT = "tencent", "腾讯云云监控"
    WEBHOOK = "webhook", "通用 Webhook"


class AuthMode(models.TextChoices):
    TOKEN_HEADER = "token_header", "Token Header (X-BubuSentry-Token)"
    TOKEN_QUERY = "token_query", "Token Query (?token=)"
    HMAC_SHA256 = "hmac_sha256", "HMAC-SHA256 (X-BubuSentry-Signature)"
    NONE = "none", "无鉴权 (仅限内网信任源)"


def _default_integration_key() -> str:
    return str(uuid.uuid4())


class Integration(models.Model):
    """Alert source integration instance scoped to a Workspace."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="integrations",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="接入源名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    adapter_type = models.CharField(
        max_length=64,
        default=AdapterType.WEBHOOK,
        db_index=True,
        verbose_name="适配器类型",
        help_text="支持内置及通过 entry_points / drop-in 目录挂载的扩展适配器标识",
    )
    integration_key = models.CharField(
        max_length=128,
        default=_default_integration_key,
        unique=True,
        db_index=True,
        verbose_name="接入路由唯一标识",
    )
    custom_webhook_url = models.CharField(
        max_length=512,
        blank=True,
        default="",
        verbose_name="自定义 Webhook 地址",
    )
    auth_mode = models.CharField(
        max_length=64,
        default=AuthMode.TOKEN_HEADER,
        verbose_name="鉴权模式",
        help_text="支持通用鉴权模式及适配器插件声明的自定义鉴权模式",
    )
    auth_config = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="插件鉴权与扩展配置",
        help_text="按适配器插件元数据声明保存的扩展配置（敏感字段自动 Fernet 加密）",
    )
    secret_hash = models.CharField(max_length=64, blank=True, default="", verbose_name="密钥哈希")
    secret_encrypted = models.TextField(blank=True, default="", verbose_name="加密存储密钥")
    secret_preview = models.CharField(max_length=32, blank=True, default="", verbose_name="密钥脱敏预览")
    mapping_config = models.JSONField(default=dict, blank=True, verbose_name="字段映射配置")
    auto_resolve_minutes = models.PositiveIntegerField(
        default=0,
        verbose_name="无恢复回调自动关闭时间(分钟)",
        help_text="0 表示不自动超时恢复",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    rate_limit_rpm = models.PositiveIntegerField(
        default=600,
        verbose_name="限流阈值(次/分钟)",
        help_text="0 表示不限流",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "integrations"
        verbose_name = "告警接入源"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "adapter_type"], name="idx_int_ws_adapter"),
            models.Index(fields=["workspace", "is_active"], name="idx_int_ws_active"),
        ]

    def __str__(self) -> str:
        return f"{self.name} [{self.adapter_type}]"

    def clean(self):
        super().clean()
        try:
            validate_mapping_config(self.mapping_config)
        except MappingValidationError as exc:
            raise ValidationError({"mapping_config": exc.errors})

    def set_secret(self, raw_secret: str, save: bool = True) -> str:
        """Store hash + Fernet ciphertext for a specific plaintext secret."""
        raw_secret = raw_secret.strip()
        self.secret_hash = hash_secret(raw_secret)
        self.secret_encrypted = encrypt_secret(raw_secret)
        self.secret_preview = mask_secret(raw_secret)
        if save:
            self.save(update_fields=["secret_hash", "secret_encrypted", "secret_preview", "updated_at"])
        return raw_secret

    def rotate_secret(self, custom_secret: str | None = None, save: bool = True) -> str:
        """Generate a new secret (or apply a custom one), store hash + Fernet ciphertext, and return plaintext."""
        raw_secret = (custom_secret or "").strip() or generate_integration_secret()
        return self.set_secret(raw_secret, save=save)

    def get_raw_secret(self) -> str:
        return decrypt_secret(self.secret_encrypted)

    def get_decrypted_auth_config(self) -> dict:
        from apps.common.secrets import decrypt_config_dict

        return decrypt_config_dict(self.auth_config)
