"""OpenPlatform models: Scoped Workspace API Keys (AK), Pluggable Outbound Connectors & Delivery Audit Logs."""
import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.workspace.models import WorkspaceRole

API_KEY_PREFIX = "bs_live_"
ACCEPTED_API_KEY_PREFIXES = ("bs_live_", "ah_live_")

API_KEY_SCOPES: list[dict[str, str]] = [
    {"code": "alerts:read", "label": "告警只读", "group": "告警与故障", "desc": "查询实时告警列表、标签统计与操作记录"},
    {"code": "alerts:write", "label": "告警处置", "group": "告警与故障", "desc": "处理/观察/忽略/关闭/加删标签（含只读）"},
    {"code": "incidents:read", "label": "故障只读", "group": "告警与故障", "desc": "查询故障单、时间线与关联告警"},
    {"code": "incidents:write", "label": "故障响应", "group": "告警与故障", "desc": "建单/认领/转派/暂停/解决/评论/合并（含只读）"},
    {"code": "changes:read", "label": "变更事件只读", "group": "告警与故障", "desc": "查询发版/配置/基础设施变更事件列表"},
    {"code": "changes:write", "label": "变更事件上报", "group": "告警与故障", "desc": "供 CI/CD 流水线上报发版与配置变更事件（含只读）"},
    {"code": "silences:read", "label": "静默只读", "group": "告警治理", "desc": "查看静默屏蔽规则"},
    {"code": "silences:write", "label": "静默管理", "group": "告警治理", "desc": "CI/CD 发版前自动创建/修改静默窗口（含只读）"},
    {"code": "oncall:read", "label": "值班只读", "group": "值班与度量", "desc": "查询当前值班人、排班日历与升级策略"},
    {"code": "oncall:write", "label": "值班排班管理", "group": "值班与度量", "desc": "创建/调整排班表、替班覆盖与服务日历（含只读）"},
    {"code": "statuspage:read", "label": "状态页只读", "group": "状态页与对外通报", "desc": "查询状态页、服务组件与对外通报记录"},
    {"code": "statuspage:write", "label": "状态页管理", "group": "状态页与对外通报", "desc": "发布/更新对外状态页通报与组件状态（含只读）"},
    {"code": "analytics:read", "label": "度量报表只读", "group": "值班与度量", "desc": "拉取降噪比、MTTA/MTTR、噪声 TopN 与绩效数据"},
    {"code": "integrations:read", "label": "接入源只读", "group": "配置治理", "desc": "查看空间接入源配置与调试记录"},
    {"code": "config:read", "label": "空间配置只读", "group": "配置治理", "desc": "查看路由/抑制/丢弃/富化/心跳/拓扑/通知/AI 等空间配置"},
    {"code": "config:write", "label": "空间配置管理（高危）", "group": "配置治理", "desc": "读写路由/抑制/丢弃/富化/心跳/拓扑/通知/状态页/出站集成等全部配置"},
]

VALID_API_KEY_SCOPE_CODES = {s["code"] for s in API_KEY_SCOPES}

OUTBOUND_EVENT_TYPES: list[dict[str, str]] = [
    {"code": "incident.created", "label": "故障创建", "group": "故障生命周期"},
    {"code": "incident.acknowledged", "label": "故障认领 (Ack)", "group": "故障生命周期"},
    {"code": "incident.unacked", "label": "取消认领", "group": "故障生命周期"},
    {"code": "incident.reassigned", "label": "故障转派", "group": "故障生命周期"},
    {"code": "incident.snoozed", "label": "暂停通知 (Snooze)", "group": "故障生命周期"},
    {"code": "incident.woken", "label": "恢复通知 (Wake)", "group": "故障生命周期"},
    {"code": "incident.commented", "label": "新增故障评论", "group": "故障生命周期"},
    {"code": "incident.merged", "label": "故障合并", "group": "故障生命周期"},
    {"code": "incident.resolved", "label": "故障解决", "group": "故障生命周期"},
    {"code": "incident.reopened", "label": "故障重开", "group": "故障生命周期"},
    {"code": "alert.created", "label": "新告警触发", "group": "告警生命周期"},
    {"code": "alert.handled", "label": "告警人工处置", "group": "告警生命周期"},
    {"code": "alert.closed", "label": "告警关闭", "group": "告警生命周期"},
    {"code": "alert.resolved", "label": "告警源自动恢复", "group": "告警生命周期"},
]

VALID_OUTBOUND_EVENT_CODES = {e["code"] for e in OUTBOUND_EVENT_TYPES}


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new Workspace AK -> (raw_key, display_prefix, sha256_hash)."""
    token = secrets.token_urlsafe(24)
    raw = f"{API_KEY_PREFIX}{token}"
    prefix = raw[:16]
    return raw, prefix, hash_api_key(raw)


class WorkspaceApiKey(models.Model):
    """Scoped long-lived Access Key (AK) for OpenAPI integrations, CI/CD & external ITSM."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="api_keys",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="密钥名称")
    description = models.TextField(blank=True, default="", verbose_name="用途说明")
    key_prefix = models.CharField(max_length=24, db_index=True, verbose_name="密钥前缀")
    key_hash = models.CharField(max_length=64, unique=True, db_index=True, verbose_name="密钥哈希(SHA-256)")
    scopes = models.JSONField(default=list, verbose_name="权限范围")
    workspace_role = models.CharField(
        max_length=16,
        choices=[
            (WorkspaceRole.VIEWER, "只读"),
            (WorkspaceRole.MEMBER, "成员"),
            (WorkspaceRole.ADMIN, "管理员"),
        ],
        default=WorkspaceRole.MEMBER,
        verbose_name="空间角色上限",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    rate_limit_per_min = models.PositiveIntegerField(
        default=0,
        verbose_name="每分钟限流配额（0 表示不限流）",
    )
    burst_limit_per_sec = models.PositiveIntegerField(
        default=0,
        verbose_name="每秒突发上限（0 表示不限流）",
    )
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="过期时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_api_keys",
        verbose_name="创建人",
    )
    last_used_at = models.DateTimeField(null=True, blank=True, verbose_name="最近调用时间")
    last_used_ip = models.CharField(max_length=64, blank=True, default="", verbose_name="最近调用 IP")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "workspace_api_keys"
        verbose_name = "空间 OpenAPI 密钥"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_ak_ws_active"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.key_prefix}...)"

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and self.expires_at <= timezone.now())

    def rotate_key(self, save: bool = True) -> str:
        raw, prefix, digest = generate_api_key()
        self.key_prefix = prefix
        self.key_hash = digest
        if save:
            self.save(update_fields=["key_prefix", "key_hash", "updated_at"])
        return raw


class ApiKeyAccessLog(models.Model):
    """Per-request audit log for Workspace API Key calls (powers stats, top endpoints & 4xx/429 tracking)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="api_key_access_logs",
        verbose_name="所属空间",
    )
    api_key = models.ForeignKey(
        WorkspaceApiKey,
        on_delete=models.CASCADE,
        related_name="access_logs",
        verbose_name="调用密钥",
    )
    method = models.CharField(max_length=12, verbose_name="HTTP 方法")
    path = models.CharField(max_length=255, db_index=True, verbose_name="请求路径")
    status_code = models.PositiveSmallIntegerField(db_index=True, verbose_name="响应状态码")
    latency_ms = models.PositiveIntegerField(default=0, verbose_name="耗时(ms)")
    client_ip = models.CharField(max_length=64, blank=True, default="", verbose_name="来源 IP")
    request_id = models.CharField(max_length=64, blank=True, default="", verbose_name="请求追踪 ID")
    detail_json = models.JSONField(default=dict, blank=True, verbose_name="调用上下文详情（脱敏）")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "workspace_api_key_access_logs"
        verbose_name = "OpenAPI 密钥调用日志"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=["api_key", "created_at"], name="idx_aklog_ak_created"),
            models.Index(fields=["workspace", "created_at"], name="idx_aklog_ws_created"),
        ]


class OutboundDeliveryStatus(models.TextChoices):
    PENDING = "pending", "待投递"
    SENDING = "sending", "投递中"
    ACCEPTED = "accepted", "外部已受理"
    SUCCESS = "success", "确认送达"
    FAILED = "failed", "失败"
    UNKNOWN = "unknown", "结果未知（待核对）"
    SKIPPED = "skipped", "已跳过"


class OutboundConnector(models.Model):
    """Pluggable outbound event integration instance (Generic Webhook, Jira, Jenkins, GitLab, external plugins)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="outbound_connectors",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="集成名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    plugin_type = models.CharField(max_length=64, db_index=True, verbose_name="插件类型")
    config = models.JSONField(default=dict, blank=True, verbose_name="插件配置（敏感字段加密）")
    subscribed_events = models.JSONField(default=list, verbose_name="订阅事件列表")
    matchers = models.JSONField(default=list, blank=True, verbose_name="可选过滤条件")
    timeout_seconds = models.PositiveSmallIntegerField(default=5, verbose_name="超时秒数")
    max_retries = models.PositiveSmallIntegerField(default=3, verbose_name="最大重试次数")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_outbound_connectors",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "outbound_connectors"
        verbose_name = "出站生态集成"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_outconn_ws_active"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.plugin_type})"


class OutboundDelivery(models.Model):
    """Auditable delivery record for outbound event connectors with 1-click replay & external issue linkage."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="outbound_deliveries",
        verbose_name="所属空间",
    )
    connector = models.ForeignKey(
        OutboundConnector,
        on_delete=models.CASCADE,
        related_name="deliveries",
        verbose_name="出站集成",
    )
    event_id = models.CharField(max_length=64, db_index=True, verbose_name="事件唯一 ID")
    event_type = models.CharField(max_length=64, db_index=True, verbose_name="事件类型")
    resource_type = models.CharField(max_length=32, default="system", verbose_name="资源类型")
    resource_id = models.BigIntegerField(null=True, blank=True, db_index=True, verbose_name="资源 ID")
    status = models.CharField(
        max_length=16,
        choices=OutboundDeliveryStatus.choices,
        default=OutboundDeliveryStatus.PENDING,
        db_index=True,
        verbose_name="投递状态",
    )
    http_status = models.IntegerField(null=True, blank=True, verbose_name="HTTP 状态码")
    target_url = models.CharField(max_length=1024, blank=True, default="", verbose_name="目标地址")
    request_headers = models.JSONField(default=dict, blank=True, verbose_name="请求头（脱敏）")
    request_body = models.TextField(blank=True, default="", verbose_name="请求体")
    response_body = models.TextField(blank=True, default="", verbose_name="响应内容")
    context_snapshot = models.JSONField(default=dict, blank=True, verbose_name="事件上下文快照（用于重放）")
    latency_ms = models.IntegerField(null=True, blank=True, verbose_name="耗时(ms)")
    attempt_count = models.PositiveSmallIntegerField(default=0, verbose_name="尝试次数")
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="下次可重试时间")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="当前投递租约令牌")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="投递租约过期时间")
    external_ref = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="外部单号")
    external_url = models.CharField(max_length=1024, blank=True, default="", verbose_name="外部链接")
    error_msg = models.TextField(blank=True, default="", verbose_name="错误信息")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "outbound_deliveries"
        verbose_name = "出站事件投递记录"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["connector", "event_id"],
                name="uq_outdel_conn_event_id",
            )
        ]
        indexes = [
            models.Index(fields=["workspace", "created_at"], name="idx_outdel_ws_created"),
            models.Index(fields=["connector", "resource_type", "resource_id"], name="idx_outdel_conn_res"),
            models.Index(fields=["status", "lease_expires_at"], name="idx_outdel_status_lease"),
            models.Index(fields=["status", "next_retry_at"], name="idx_outdel_status_retry"),
        ]

    def __str__(self) -> str:
        return f"Delivery#{self.id} {self.event_type} -> {self.status}"
