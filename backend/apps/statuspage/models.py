"""Commercial Status Page models: public/password/authenticated pages, business components, isolated notices & subscribers."""
from __future__ import annotations

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone

from apps.integrations.crypto import decrypt_secret, encrypt_secret, mask_short_secret


class StatusPageAccessMode(models.TextChoices):
    PUBLIC = "public", "公开免登录（对外状态页）"
    PASSWORD = "password", "访问密码保护（大客户/合作伙伴）"
    AUTHENTICATED = "authenticated", "仅系统登录用户可见（内部业务/客服）"


class ComponentStatus(models.TextChoices):
    OPERATIONAL = "operational", "正常运行"
    DEGRADED = "degraded", "性能降级"
    PARTIAL_OUTAGE = "partial_outage", "部分中断"
    MAJOR_OUTAGE = "major_outage", "严重故障"
    MAINTENANCE = "maintenance", "计划维护"


class NoticeStatus(models.TextChoices):
    INVESTIGATING = "investigating", "调查中"
    IDENTIFIED = "identified", "已定位"
    MONITORING = "monitoring", "观察中"
    RESOLVED = "resolved", "已恢复"
    SCHEDULED = "scheduled", "计划维护预告"


class NoticeImpact(models.TextChoices):
    NONE = "none", "无业务影响"
    MINOR = "minor", "轻微降级"
    MAJOR = "major", "部分中断"
    CRITICAL = "critical", "严重中断"
    MAINTENANCE = "maintenance", "计划维护"


class SubscriberChannelType(models.TextChoices):
    WEBHOOK = "webhook", "Webhook 回调"
    EMAIL = "email", "电子邮箱"


class StatusPage(models.Model):
    """Workspace-scoped commercial Status Page supporting public, password-protected, or authenticated access."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="status_pages",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="状态页名称")
    slug = models.SlugField(
        max_length=64,
        unique=True,
        db_index=True,
        verbose_name="公开访问路径标识 (/status/<slug>)",
    )
    title = models.CharField(max_length=160, verbose_name="页面主标题")
    subtitle = models.CharField(max_length=255, blank=True, default="", verbose_name="副标题/服务简介")
    logo_url = models.CharField(max_length=512, blank=True, default="", verbose_name="品牌 Logo URL")
    theme_color = models.CharField(max_length=24, blank=True, default="#2563EB", verbose_name="主题色")
    footer_text = models.CharField(max_length=255, blank=True, default="", verbose_name="页脚说明")
    access_mode = models.CharField(
        max_length=24,
        choices=StatusPageAccessMode.choices,
        default=StatusPageAccessMode.PUBLIC,
        db_index=True,
        verbose_name="访问权限模式",
    )
    password_hash = models.CharField(max_length=256, blank=True, default="", verbose_name="访问密码哈希")
    auto_show_maintenance = models.BooleanField(
        default=True,
        verbose_name="自动联动展示空间计划维护窗口",
    )
    email_channel = models.ForeignKey(
        "notifications.NotificationChannel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_pages",
        verbose_name="邮件订阅发信通道（复用通知中心 SMTP）",
    )
    rss_enabled = models.BooleanField(default=True, verbose_name="启用 RSS 订阅源")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_status_pages",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "status_pages"
        verbose_name = "商业状态页"
        verbose_name_plural = verbose_name
        ordering = ("-updated_at", "id")

    def set_access_password(self, raw_password: str) -> None:
        raw = (raw_password or "").strip()
        if raw:
            self.password_hash = make_password(raw)

    def clear_access_password(self) -> None:
        self.password_hash = ""

    def verify_access_password(self, raw_password: str) -> bool:
        if not self.password_hash:
            return False
        return check_password((raw_password or "").strip(), self.password_hash)

    def __str__(self) -> str:
        return f"{self.name} (/status/{self.slug})"


class StatusComponent(models.Model):
    """Customer-facing service component displayed on a StatusPage with 90-day uptime bars."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="status_components",
        verbose_name="所属空间",
    )
    status_page = models.ForeignKey(
        StatusPage,
        on_delete=models.CASCADE,
        related_name="components",
        verbose_name="所属状态页",
    )
    group_name = models.CharField(max_length=64, blank=True, default="核心服务", verbose_name="组件分组")
    name = models.CharField(max_length=128, verbose_name="对外组件名称")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="组件说明")
    status = models.CharField(
        max_length=24,
        choices=ComponentStatus.choices,
        default=ComponentStatus.OPERATIONAL,
        db_index=True,
        verbose_name="当前运行状态",
    )
    sort_order = models.IntegerField(default=100, verbose_name="排序权重")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否展示")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "status_components"
        verbose_name = "状态页业务组件"
        verbose_name_plural = verbose_name
        ordering = ("sort_order", "group_name", "name", "id")
        indexes = [
            models.Index(fields=["status_page", "is_active", "sort_order"], name="idx_sc_page_act_sort"),
        ]

    def __str__(self) -> str:
        return f"[{self.group_name}] {self.name} ({self.status})"


class StatusNotice(models.Model):
    """Strictly isolated external announcement stream (never exposes internal Incident payloads directly)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="status_notices",
        verbose_name="所属空间",
    )
    status_page = models.ForeignKey(
        StatusPage,
        on_delete=models.CASCADE,
        related_name="notices",
        verbose_name="所属状态页",
    )
    linked_incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_notices",
        verbose_name="关联内部故障单（对外不可见）",
    )
    title = models.CharField(max_length=255, verbose_name="对外通报标题")
    status = models.CharField(
        max_length=24,
        choices=NoticeStatus.choices,
        default=NoticeStatus.INVESTIGATING,
        db_index=True,
        verbose_name="通报阶段",
    )
    impact = models.CharField(
        max_length=24,
        choices=NoticeImpact.choices,
        default=NoticeImpact.MINOR,
        verbose_name="影响等级",
    )
    affected_components = models.ManyToManyField(
        StatusComponent,
        blank=True,
        related_name="notices",
        verbose_name="受影响对外组件",
    )
    is_published = models.BooleanField(default=True, db_index=True, verbose_name="是否公开展示")
    revision = models.PositiveIntegerField(default=1, verbose_name="乐观锁修订号")
    publish_version = models.PositiveIntegerField(default=0, verbose_name="公开推送版本号")
    min_valid_publish_version = models.PositiveIntegerField(
        default=0,
        verbose_name="最低有效推送版本号（撤回时抬高以作废旧版投递）",
    )
    source_idempotency_key = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="自动化创建来源幂等键",
    )
    started_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="影响开始时间")
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name="恢复时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_status_notices",
        verbose_name="发布人",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "status_notices"
        verbose_name = "状态页对外通报"
        verbose_name_plural = verbose_name
        ordering = ("-started_at", "-id")
        indexes = [
            models.Index(fields=["status_page", "is_published", "started_at"], name="idx_sn_page_pub_start"),
        ]

    def __str__(self) -> str:
        return f"[{self.status}] {self.title}"


class StatusNoticeUpdate(models.Model):
    """Rolling timeline update entry under a StatusNotice."""

    notice = models.ForeignKey(
        StatusNotice,
        on_delete=models.CASCADE,
        related_name="updates",
        verbose_name="所属通报",
    )
    status = models.CharField(
        max_length=24,
        choices=NoticeStatus.choices,
        default=NoticeStatus.INVESTIGATING,
        verbose_name="阶段状态",
    )
    message = models.TextField(verbose_name="对外通报正文（已脱敏）")
    is_public = models.BooleanField(default=True, db_index=True, verbose_name="是否对外公开")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_notice_updates",
        verbose_name="发布人",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="发布时间")

    class Meta:
        db_table = "status_notice_updates"
        verbose_name = "状态页通报进展"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")


class StatusSubscriber(models.Model):
    """Webhook or Email subscriber for StatusPage updates."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="status_subscribers",
        verbose_name="所属空间",
    )
    status_page = models.ForeignKey(
        StatusPage,
        on_delete=models.CASCADE,
        related_name="subscribers",
        verbose_name="所属状态页",
    )
    channel_type = models.CharField(
        max_length=16,
        choices=SubscriberChannelType.choices,
        default=SubscriberChannelType.WEBHOOK,
        verbose_name="订阅方式",
    )
    target = models.CharField(max_length=512, verbose_name="接收目标（Webhook URL 或邮箱）")
    secret_encrypted = models.TextField(blank=True, default="", verbose_name="加密 Webhook 签名密钥")
    secret_preview = models.CharField(max_length=32, blank=True, default="", verbose_name="密钥脱敏预览")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="订阅时间")

    class Meta:
        db_table = "status_subscribers"
        verbose_name = "状态页订阅者"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=["status_page", "channel_type", "target"],
                name="uq_status_sub_page_type_target",
            )
        ]

    def set_secret(self, raw_secret: str) -> None:
        clean = (raw_secret or "").strip()
        if not clean:
            return
        self.secret_encrypted = f"enc::{encrypt_secret(clean)}"
        self.secret_preview = mask_short_secret(clean)

    def get_secret(self) -> str:
        raw = self.secret_encrypted or ""
        if not raw:
            return ""
        return decrypt_secret(raw[5:] if raw.startswith("enc::") else raw)


class SubscriberDeliveryStatus(models.TextChoices):
    PENDING = "pending", "待投递"
    SENDING = "sending", "投递中"
    SUCCESS = "success", "已送达"
    FAILED = "failed", "投递失败"
    SKIPPED = "skipped", "已跳过"
    UNKNOWN = "unknown", "结果未知(待核对)"


class StatusSubscriberDelivery(models.Model):
    """Per-(notice, publish_version, subscriber) durable delivery ledger with immutable publish snapshot (#08)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="status_subscriber_deliveries",
        verbose_name="所属空间",
    )
    status_page = models.ForeignKey(
        StatusPage,
        on_delete=models.CASCADE,
        related_name="subscriber_deliveries",
        verbose_name="所属状态页",
    )
    notice = models.ForeignKey(
        StatusNotice,
        on_delete=models.CASCADE,
        related_name="subscriber_deliveries",
        verbose_name="所属通报",
    )
    publish_version = models.PositiveIntegerField(default=1, db_index=True, verbose_name="发布版本号")
    subscriber = models.ForeignKey(
        StatusSubscriber,
        on_delete=models.CASCADE,
        related_name="deliveries",
        verbose_name="目标订阅者",
    )
    snapshot_title = models.CharField(max_length=255, blank=True, default="", verbose_name="发布标题快照")
    snapshot_status = models.CharField(max_length=24, blank=True, default="", verbose_name="发布阶段快照")
    snapshot_status_label = models.CharField(max_length=64, blank=True, default="", verbose_name="发布阶段名称快照")
    snapshot_impact = models.CharField(max_length=24, blank=True, default="", verbose_name="影响等级快照")
    snapshot_components_json = models.JSONField(default=list, blank=True, verbose_name="受影响组件快照")
    message = models.TextField(blank=True, default="", verbose_name="本次投递正文快照")
    status = models.CharField(
        max_length=16,
        choices=SubscriberDeliveryStatus.choices,
        default=SubscriberDeliveryStatus.PENDING,
        db_index=True,
        verbose_name="投递状态",
    )
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="投递租约过期时间")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="当前投递租约令牌")
    revision = models.PositiveIntegerField(default=1, verbose_name="投递记录修订号")
    auto_retry_disabled = models.BooleanField(default=False, db_index=True, verbose_name="是否已人工终止自动重试")
    attempt_count = models.PositiveIntegerField(default=0, verbose_name="尝试次数")
    error_msg = models.TextField(blank=True, default="", verbose_name="失败原因")
    attempted_at = models.DateTimeField(null=True, blank=True, verbose_name="最近尝试时间")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "status_subscriber_deliveries"
        verbose_name = "状态页订阅投递台账"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["notice", "publish_version", "subscriber"],
                name="uq_sp_sub_delivery_ver",
            )
        ]
        indexes = [
            models.Index(fields=["notice", "publish_version", "status"], name="idx_spsd_n_v_s"),
            models.Index(fields=["status", "lease_expires_at"], name="idx_spsd_st_lease"),
        ]
