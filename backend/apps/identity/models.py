"""Database models for Enterprise Identity & Directory Sync (`apps/identity`)."""
from __future__ import annotations

from django.conf import settings
from django.db import models

from .crypto import decrypt_identity_config


class DepartedUserPolicy(models.TextChoices):
    KEEP = "keep", "仅标记离职（不自动停用账号）"
    DISABLE = "disable", "自动停用账号（保留历史审计）"


class IdentitySyncTriggerMode(models.TextChoices):
    MANUAL = "manual", "手动同步"
    DRY_RUN = "dry_run", "预览演练 (Dry-Run)"
    SCHEDULED = "scheduled", "定时自动同步"


class IdentitySyncStatus(models.TextChoices):
    RUNNING = "running", "同步中"
    SUCCEEDED = "succeeded", "成功"
    FAILED = "failed", "失败"


def default_match_priority() -> list[str]:
    return ["external_uid", "mobile", "email"]


class IdentityProvider(models.Model):
    """System-wide external organization & SSO identity provider (WeCom / Feishu / DingTalk / HTTP / LDAP)."""

    name = models.CharField(max_length=128, unique=True, verbose_name="身份源名称")
    plugin_type = models.CharField(max_length=64, db_index=True, verbose_name="插件类型")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    config_json = models.JSONField(default=dict, blank=True, verbose_name="插件加密配置")

    # Directory Sync Policy (100% user-configurable)
    sync_enabled = models.BooleanField(default=False, verbose_name="启用定时增量同步")
    sync_interval_minutes = models.PositiveIntegerField(default=60, verbose_name="定时同步间隔（分钟）")
    root_dept_name = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="挂载本地根部门名称（留空则直接挂在顶层）",
    )
    match_priority = models.JSONField(
        default=default_match_priority,
        blank=True,
        verbose_name="已有账号匹配优先级",
    )
    auto_create_users = models.BooleanField(default=True, verbose_name="同步时自动创建新用户")
    auto_update_users = models.BooleanField(default=True, verbose_name="同步时自动更新用户信息与部门")
    default_role_ids = models.JSONField(default=list, blank=True, verbose_name="新同步用户默认 RBAC 角色 ID")
    departed_user_policy = models.CharField(
        max_length=16,
        choices=DepartedUserPolicy.choices,
        default=DepartedUserPolicy.KEEP,
        verbose_name="员工离职处理策略",
    )

    # Login & SSO Policy (100% user-configurable)
    sso_enabled = models.BooleanField(default=False, db_index=True, verbose_name="登录页启用一键 SSO 扫码登录")
    sso_auto_create_user = models.BooleanField(default=False, verbose_name="SSO 首次登录自动建档 (JIT)")
    login_code_enabled = models.BooleanField(default=False, db_index=True, verbose_name="启用 IM 推送手机号登录验证码")

    # Runtime status
    last_sync_at = models.DateTimeField(null=True, blank=True, verbose_name="最近同步时间")
    last_sync_status = models.CharField(max_length=16, blank=True, default="", verbose_name="最近同步状态")
    last_sync_summary = models.JSONField(default=dict, blank=True, verbose_name="最近同步摘要")

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_identity_providers",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "identity_providers"
        verbose_name = "组织与身份源"
        verbose_name_plural = verbose_name
        ordering = ("-is_active", "id")

    def get_decrypted_config(self) -> dict:
        return decrypt_identity_config(self.config_json)

    def __str__(self) -> str:
        return f"{self.name} ({self.plugin_type})"


class ExternalDeptMapping(models.Model):
    """Stable mapping between external directory department IDs and local core.system.Dept."""

    provider = models.ForeignKey(
        IdentityProvider,
        on_delete=models.CASCADE,
        related_name="dept_mappings",
        verbose_name="所属身份源",
    )
    external_dept_id = models.CharField(max_length=255, verbose_name="外部部门 ID")
    external_parent_id = models.CharField(max_length=255, blank=True, default="", verbose_name="外部上级部门 ID")
    raw_name = models.CharField(max_length=128, blank=True, default="", verbose_name="外部部门名称")
    dept = models.ForeignKey(
        "system.Dept",
        on_delete=models.CASCADE,
        related_name="external_mappings",
        verbose_name="本地部门",
    )
    synced_at = models.DateTimeField(auto_now=True, verbose_name="最近同步时间")

    class Meta:
        db_table = "identity_dept_mappings"
        verbose_name = "外部部门映射"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "external_dept_id"],
                name="uniq_idp_ext_dept",
            )
        ]


class ExternalUserMapping(models.Model):
    """Stable mapping between external directory user IDs and local core.system.Users."""

    provider = models.ForeignKey(
        IdentityProvider,
        on_delete=models.CASCADE,
        related_name="user_mappings",
        verbose_name="所属身份源",
    )
    external_user_id = models.CharField(max_length=255, verbose_name="外部用户 ID")
    union_id = models.CharField(max_length=255, blank=True, default="", db_index=True, verbose_name="UnionID")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="external_identities",
        verbose_name="本地系统用户",
    )
    is_departed = models.BooleanField(default=False, db_index=True, verbose_name="同步源已移出/离职")
    raw_meta = models.JSONField(default=dict, blank=True, verbose_name="外部扩展元数据")
    synced_at = models.DateTimeField(auto_now=True, verbose_name="最近同步时间")

    class Meta:
        db_table = "identity_user_mappings"
        verbose_name = "外部用户映射"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "external_user_id"],
                name="uniq_idp_ext_user",
            )
        ]


class IdentitySyncRun(models.Model):
    """Auditable directory sync / dry-run execution record."""

    provider = models.ForeignKey(
        IdentityProvider,
        on_delete=models.CASCADE,
        related_name="sync_runs",
        verbose_name="所属身份源",
    )
    trigger_mode = models.CharField(
        max_length=16,
        choices=IdentitySyncTriggerMode.choices,
        default=IdentitySyncTriggerMode.MANUAL,
        db_index=True,
        verbose_name="触发模式",
    )
    status = models.CharField(
        max_length=16,
        choices=IdentitySyncStatus.choices,
        default=IdentitySyncStatus.RUNNING,
        db_index=True,
        verbose_name="执行状态",
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_identity_sync_runs",
        verbose_name="触发人",
    )
    stats_json = models.JSONField(default=dict, blank=True, verbose_name="同步统计")
    diff_preview_json = models.JSONField(default=dict, blank=True, verbose_name="变更差异预览")
    warnings_json = models.JSONField(default=list, blank=True, verbose_name="告警提示")
    error_message = models.TextField(blank=True, default="", verbose_name="错误信息")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "identity_sync_runs"
        verbose_name = "组织同步记录"
        verbose_name_plural = verbose_name
        ordering = ("-started_at", "-id")


class SystemLoginPolicy(models.Model):
    """Singleton system-wide configurable login policy (password / mobile / email / IM SSO / login code)."""

    allow_password_login = models.BooleanField(default=True, verbose_name="允许账号密码登录")
    allow_mobile_password_login = models.BooleanField(default=True, verbose_name="允许手机号+密码登录")
    allow_email_password_login = models.BooleanField(default=True, verbose_name="允许邮箱+密码登录")
    allow_mobile_code_login = models.BooleanField(default=True, verbose_name="允许手机号+IM/短信验证码登录")
    login_code_ttl_seconds = models.PositiveIntegerField(default=300, verbose_name="验证码有效期（秒）")
    login_code_cooldown_seconds = models.PositiveIntegerField(default=60, verbose_name="发送冷却间隔（秒）")
    sso_default_redirect_path = models.CharField(
        max_length=128, default="/home", verbose_name="SSO 登录默认跳转路径"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "identity_login_policy"
        verbose_name = "系统登录策略"
        verbose_name_plural = verbose_name

    @classmethod
    def get_solo(cls) -> "SystemLoginPolicy":
        obj = cls.objects.order_by("id").first()
        if obj is None:
            obj = cls.objects.create()
        return obj
