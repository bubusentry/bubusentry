from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .matchers import MatcherValidationError, validate_matchers


class EnrichmentSourceType(models.TextChoices):
    STATIC_TABLE = "static_table", "静态字典映射表"
    HTTP_API = "http_api", "外部 HTTP CMDB 接口"


class EnrichmentSource(models.Model):
    """External asset enrichment source (static lookup table or generic HTTP CMDB API)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="enrichment_sources",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="富化源名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    source_type = models.CharField(
        max_length=24,
        choices=EnrichmentSourceType.choices,
        default=EnrichmentSourceType.STATIC_TABLE,
        db_index=True,
        verbose_name="富化源类型",
    )
    match_label_key = models.CharField(
        max_length=64,
        default="host",
        verbose_name="匹配键名",
        help_text="如 host、host_ip、instance_id",
    )
    config = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="富化配置",
        help_text="HTTP 类型配置：url_template, method, headers, timeout_connect, timeout_read, cache_ttl, response_mappings",
    )
    priority = models.IntegerField(default=100, db_index=True, verbose_name="执行优先级（越小越先）")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "enrichment_sources"
        verbose_name = "外部资产富化源"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_es_ws_active_prio"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.source_type})"


class StaticEnrichmentEntry(models.Model):
    """Key -> Extra Labels mapping row for a static_table EnrichmentSource."""

    source = models.ForeignKey(
        EnrichmentSource,
        on_delete=models.CASCADE,
        related_name="entries",
        verbose_name="所属富化源",
    )
    lookup_key = models.CharField(max_length=255, db_index=True, verbose_name="匹配值")
    extra_labels = models.JSONField(default=dict, verbose_name="追加标签")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "static_enrichment_entries"
        verbose_name = "静态字典富化条目"
        verbose_name_plural = verbose_name
        ordering = ("lookup_key",)
        constraints = [
            models.UniqueConstraint(
                fields=["source", "lookup_key"],
                name="uq_static_enrichment_source_key",
            )
        ]

    def __str__(self) -> str:
        return f"{self.source_id}:{self.lookup_key}"


class TagDefinition(models.Model):
    """Workspace-scoped tag catalog entry (key-level or key:value-level) for governance & UI styling."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="tag_definitions",
        verbose_name="所属空间",
    )
    label_key = models.CharField(max_length=64, db_index=True, verbose_name="标签键")
    label_value = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="标签值",
        help_text="留空表示仅定义键级规范与颜色；填写后表示具体 Key:Value 标签词条",
    )
    display_name = models.CharField(max_length=128, blank=True, default="", verbose_name="显示名称")
    color = models.CharField(
        max_length=24,
        blank=True,
        default="",
        verbose_name="标签颜色",
        help_text="HEX 颜色值，例如 #4F46E5，留空使用默认样式",
    )
    category = models.CharField(max_length=64, blank=True, default="", verbose_name="标签分类")
    description = models.TextField(blank=True, default="", verbose_name="标签说明")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "tag_definitions"
        verbose_name = "标签定义"
        verbose_name_plural = verbose_name
        ordering = ("label_key", "label_value", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "label_key", "label_value"],
                name="uq_tag_def_ws_kv",
            )
        ]
        indexes = [
            models.Index(fields=["workspace", "is_active", "label_key"], name="idx_td_ws_active_key"),
        ]

    def __str__(self) -> str:
        return f"{self.label_key}:{self.label_value}" if self.label_value else self.label_key


class TagRule(models.Model):
    """Dynamic Key:Value tag enrichment & mapping rule evaluated in priority order."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="tag_rules",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="规则名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    priority = models.IntegerField(default=100, db_index=True, verbose_name="优先级（越小越先）")
    matchers = models.JSONField(default=list, verbose_name="匹配条件")
    add_labels = models.JSONField(default=dict, verbose_name="追加/映射标签")
    remove_keys = models.JSONField(
        default=list,
        blank=True,
        verbose_name="移除旧标签键",
        help_text="命中后从事件标签中移除的旧键列表，用于标签重命名/归一化",
    )
    overwrite = models.BooleanField(
        default=True,
        verbose_name="覆盖已有同名标签",
        help_text="关闭时若事件已存在该键的非空值则保留原值",
    )
    stop_on_match = models.BooleanField(default=False, verbose_name="命中后停止后续规则")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "tag_rules"
        verbose_name = "动态标签规则"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_tr_ws_active_prio"),
        ]

    def clean(self):
        super().clean()
        try:
            validate_matchers(self.matchers)
        except MatcherValidationError as exc:
            raise ValidationError(exc.errors)

    def __str__(self) -> str:
        return f"[{self.priority}] {self.name}"


def default_cmdb_match_keys() -> list[str]:
    return ["host", "host_ip", "ip", "instance", "hostname"]


class CmdbMissingAssetPolicy(models.TextChoices):
    MARK_STALE = "mark_stale", "仅标记已下线（保留资产记录）"
    DELETE = "delete", "同步移除本地缓存记录"


class CmdbSyncMode(models.TextChoices):
    DRY_RUN = "dry_run", "差异预览 (Dry-Run)"
    SYNC = "sync", "正式同步"


class CmdbSyncStatus(models.TextChoices):
    RUNNING = "running", "同步中"
    SUCCEEDED = "succeeded", "成功"
    FAILED = "failed", "失败"


class CmdbSyncSource(models.Model):
    """Pluggable external CMDB connector synced asynchronously to local CmdbAsset cache."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="cmdb_sync_sources",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="CMDB 同步源名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    plugin_type = models.CharField(max_length=64, db_index=True, verbose_name="CMDB 插件类型")
    config = models.JSONField(default=dict, blank=True, verbose_name="连接配置（密钥加密存储）")
    match_label_keys = models.JSONField(
        default=default_cmdb_match_keys,
        blank=True,
        verbose_name="告警匹配主键顺序",
        help_text="按顺序读取告警标签或字段，匹配本地 CMDB 资产的 IP/主机名/名称",
    )
    field_mappings = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="CMDB 字段映射规则",
        help_text="目标告警标签键 -> CMDB 资产属性 JMESPath 路径，如 {'cmdb_app': 'app', 'cmdb_rack': 'rack.name'}",
    )
    overwrite_existing_labels = models.BooleanField(
        default=False,
        verbose_name="覆盖告警已有同名标签",
    )
    sync_enabled = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="开启定时增量同步",
    )
    sync_interval_minutes = models.PositiveIntegerField(default=60, verbose_name="同步周期(分钟)")
    missing_asset_policy = models.CharField(
        max_length=24,
        choices=CmdbMissingAssetPolicy.choices,
        default=CmdbMissingAssetPolicy.MARK_STALE,
        verbose_name="远端消失资产处理策略",
    )
    priority = models.IntegerField(default=100, db_index=True, verbose_name="富化优先级（越小越先）")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    last_sync_at = models.DateTimeField(null=True, blank=True, verbose_name="最近同步时间")
    last_sync_status = models.CharField(max_length=24, blank=True, default="", verbose_name="最近同步状态")
    last_sync_summary = models.JSONField(default=dict, blank=True, verbose_name="最近同步统计")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_cmdb_sources",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cmdb_sync_sources"
        verbose_name = "外部 CMDB 资产同步源"
        verbose_name_plural = verbose_name
        ordering = ("priority", "-is_active", "-id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_cmdbsrc_ws_act_prio"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.plugin_type})"


class CmdbAsset(models.Model):
    """Locally cached CMDB asset synced from CmdbSyncSource for zero-latency alert enrichment & AI lookup."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="cmdb_assets",
        verbose_name="所属空间",
    )
    source = models.ForeignKey(
        CmdbSyncSource,
        on_delete=models.CASCADE,
        related_name="assets",
        verbose_name="所属 CMDB 同步源",
    )
    external_id = models.CharField(max_length=128, verbose_name="远端唯一标识")
    asset_type = models.CharField(max_length=32, default="host", db_index=True, verbose_name="资产类型")
    name = models.CharField(max_length=128, db_index=True, verbose_name="资产名称")
    primary_ip = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="主 IP")
    hostname = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="主机名")
    lookup_keys = models.JSONField(default=list, blank=True, verbose_name="索引匹配键集合")
    attributes = models.JSONField(default=dict, blank=True, verbose_name="原始 CMDB 属性")
    mapped_labels = models.JSONField(default=dict, blank=True, verbose_name="预计算富化标签")
    is_stale = models.BooleanField(default=False, db_index=True, verbose_name="远端已下线")
    last_synced_at = models.DateTimeField(null=True, blank=True, verbose_name="最近同步时间")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "cmdb_assets"
        verbose_name = "本地 CMDB 资产缓存"
        verbose_name_plural = verbose_name
        ordering = ("is_stale", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"],
                name="uq_cmdb_asset_source_ext",
            )
        ]
        indexes = [
            models.Index(fields=["workspace", "is_stale", "primary_ip"], name="idx_cmdbasset_ws_ip"),
            models.Index(fields=["workspace", "is_stale", "hostname"], name="idx_cmdbasset_ws_host"),
            models.Index(fields=["workspace", "is_stale", "name"], name="idx_cmdbasset_ws_name"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.primary_ip or self.external_id})"


class CmdbSyncRun(models.Model):
    """Audit trail for every CMDB Dry-Run or full sync execution."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="cmdb_sync_runs",
        verbose_name="所属空间",
    )
    source = models.ForeignKey(
        CmdbSyncSource,
        on_delete=models.CASCADE,
        related_name="sync_runs",
        verbose_name="CMDB 同步源",
    )
    mode = models.CharField(max_length=16, choices=CmdbSyncMode.choices, default=CmdbSyncMode.SYNC)
    trigger_mode = models.CharField(max_length=16, default="manual", verbose_name="触发方式")
    status = models.CharField(max_length=16, choices=CmdbSyncStatus.choices, default=CmdbSyncStatus.RUNNING)
    stats_json = models.JSONField(default=dict, blank=True, verbose_name="同步统计")
    diff_preview_json = models.JSONField(default=dict, blank=True, verbose_name="差异预览")
    warnings_json = models.JSONField(default=list, blank=True, verbose_name="告警提示")
    error_message = models.TextField(blank=True, default="", verbose_name="错误信息")
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_cmdb_syncs",
        verbose_name="触发人",
    )
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "cmdb_sync_runs"
        verbose_name = "CMDB 同步审计记录"
        verbose_name_plural = verbose_name
        ordering = ("-started_at", "-id")
