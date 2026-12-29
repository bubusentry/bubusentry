from datetime import timedelta
import secrets
import uuid

from croniter import croniter
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.enrichments.matchers import MatcherValidationError, validate_matchers
from apps.integrations.crypto import (
    decrypt_secret,
    encrypt_secret,
    mask_secret,
    verify_token_constant_time,
)

from .recurrence import (
    get_safe_zoneinfo,
    is_recurring_window_active,
    parse_hhmm,
    preview_silence_windows,
)


class RawEventStatus(models.TextChoices):
    PENDING = "pending", "待处理"
    PROCESSING = "processing", "处理中"
    DONE = "done", "已完成"
    FAILED = "failed", "处理失败"


class AlertSeverity(models.TextChoices):
    P0 = "P0", "P0 - 灾难"
    P1 = "P1", "P1 - 严重"
    P2 = "P2", "P2 - 警告"
    P3 = "P3", "P3 - 提示"
    P4 = "P4", "P4 - 信息"


class AlertStatus(models.TextChoices):
    FIRING = "firing", "告警中"
    RESOLVED = "resolved", "已恢复"


class AlertHandlingStatus(models.TextChoices):
    UNHANDLED = "unhandled", "未处理"
    PROCESSING = "processing", "处理中"
    OBSERVING = "observing", "观察中"
    CLOSED = "closed", "已关闭"


class SilenceMode(models.TextChoices):
    ONCE = "once", "一次性时间窗"
    WEEKLY = "weekly", "每周周期窗口"
    MONTHLY = "monthly", "每月周期窗口"
    CRON = "cron", "周期性 Crontab"
    ETERNAL = "eternal", "永久静默"


class RawEvent(models.Model):
    """Append-only raw webhook payload log (decoupled from core CoreModel)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="raw_events",
        verbose_name="所属空间",
    )
    integration = models.ForeignKey(
        "integrations.Integration",
        on_delete=models.CASCADE,
        related_name="raw_events",
        verbose_name="接入源",
    )
    payload = models.JSONField(default=dict, verbose_name="原始报文")
    headers = models.JSONField(default=dict, blank=True, verbose_name="请求头")
    process_status = models.CharField(
        max_length=16,
        choices=RawEventStatus.choices,
        default=RawEventStatus.PENDING,
        db_index=True,
        verbose_name="处理状态",
    )
    event_count = models.IntegerField(default=0, verbose_name="拆包事件数")
    normalized_events = models.JSONField(default=list, blank=True, verbose_name="标准化事件结果")
    processed_sub_indices = models.JSONField(default=list, blank=True, verbose_name="已处理子事件序号")
    claimed_by = models.CharField(max_length=128, blank=True, default="", verbose_name="当前领取 Worker")
    claimed_at = models.DateTimeField(null=True, blank=True, verbose_name="领取时间")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="处理租约过期时间")
    attempt_count = models.PositiveIntegerField(default=0, verbose_name="累计尝试次数")
    last_attempt_at = models.DateTimeField(null=True, blank=True, verbose_name="最近尝试时间")
    error_msg = models.TextField(blank=True, default="", verbose_name="错误信息")
    received_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="接收时间")
    processed_at = models.DateTimeField(null=True, blank=True, verbose_name="处理完成时间")

    class Meta:
        db_table = "raw_events"
        verbose_name = "原始告警事件"
        verbose_name_plural = verbose_name
        ordering = ("-received_at",)
        indexes = [
            models.Index(fields=["workspace", "received_at"], name="idx_re_ws_received"),
            models.Index(fields=["integration", "received_at"], name="idx_re_int_received"),
            models.Index(fields=["process_status", "received_at"], name="idx_re_status_received"),
            models.Index(fields=["process_status", "lease_expires_at"], name="idx_re_status_lease"),
        ]

    def __str__(self) -> str:
        return f"RawEvent#{self.id} [{self.process_status}]"


class RawEventSubItemOutcome(models.TextChoices):
    PENDING = "pending", "待处理"
    DROPPED = "dropped", "已丢弃"
    INGESTED = "ingested", "已入库待路由"
    ROUTED = "routed", "已完成路由"


class RawEventSubItem(models.Model):
    """Per-sub-event idempotency & phase ledger committed atomically alongside Alert upsert."""

    raw_event = models.ForeignKey(
        RawEvent,
        on_delete=models.CASCADE,
        related_name="sub_items",
        verbose_name="所属原始事件",
    )
    sub_index = models.PositiveIntegerField(verbose_name="子事件序号")
    fingerprint = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="告警指纹")
    outcome = models.CharField(
        max_length=24,
        choices=RawEventSubItemOutcome.choices,
        default=RawEventSubItemOutcome.PENDING,
        db_index=True,
        verbose_name="处理阶段",
    )
    alert = models.ForeignKey(
        "alerts.Alert",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="raw_sub_items",
        verbose_name="关联告警",
    )
    incident_id = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="关联故障单 ID")
    ingested_at = models.DateTimeField(null=True, blank=True, verbose_name="入库完成时间")
    routed_at = models.DateTimeField(null=True, blank=True, verbose_name="路由完成时间")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "raw_event_sub_items"
        verbose_name = "原始事件子项台账"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(fields=["raw_event", "sub_index"], name="uq_raw_subitem_event_idx"),
        ]
        indexes = [
            models.Index(fields=["raw_event", "outcome"], name="idx_rsub_event_outcome"),
        ]


class SilenceRule(models.Model):
    """Alert silencing / suppression rule supporting once, cron (croniter), and eternal modes."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="silence_rules",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="静默规则名称")
    matchers = models.JSONField(default=list, verbose_name="匹配条件")
    mode = models.CharField(
        max_length=16,
        choices=SilenceMode.choices,
        default=SilenceMode.ONCE,
        db_index=True,
        verbose_name="静默模式",
    )
    starts_at = models.DateTimeField(null=True, blank=True, verbose_name="开始时间")
    ends_at = models.DateTimeField(null=True, blank=True, verbose_name="结束时间")
    cron_expr = models.CharField(max_length=128, blank=True, default="", verbose_name="Crontab 表达式")
    cron_duration_minutes = models.PositiveIntegerField(
        default=60,
        verbose_name="Crontab 每次静默持续分钟数",
    )
    is_maintenance = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="是否为计划维护窗口",
    )
    timezone_name = models.CharField(
        max_length=64,
        default="Asia/Shanghai",
        verbose_name="生效时区",
    )
    recurrence_days = models.JSONField(
        default=list,
        blank=True,
        verbose_name="周期重复日（每周1-7 / 每月1-31）",
    )
    window_start_time = models.CharField(
        max_length=8,
        blank=True,
        default="",
        verbose_name="周期窗口开始时刻 (HH:MM)",
    )
    window_end_time = models.CharField(
        max_length=8,
        blank=True,
        default="",
        verbose_name="周期窗口结束时刻 (HH:MM)",
    )
    reason = models.TextField(verbose_name="屏蔽理由")
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_silence_rules",
        verbose_name="创建人",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "silence_rules"
        verbose_name = "静默屏蔽规则"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "is_active", "mode"], name="idx_sr_ws_active_mode"),
        ]

    def clean(self):
        super().clean()
        try:
            validate_matchers(self.matchers)
        except MatcherValidationError as exc:
            raise ValidationError(exc.errors)

        if self.mode == SilenceMode.ONCE:
            if not self.starts_at or not self.ends_at or self.ends_at <= self.starts_at:
                raise ValidationError("一次性静默必须提供有效的起止时间（结束时间须晚于开始时间）。")
        elif self.mode == SilenceMode.CRON:
            if not self.cron_expr or not croniter.is_valid(self.cron_expr):
                raise ValidationError({"cron_expr": "无效的 5 段 Crontab 表达式。"})
            if self.cron_duration_minutes < 1:
                raise ValidationError({"cron_duration_minutes": "持续分钟数必须大于 0。"})
        elif self.mode in (SilenceMode.WEEKLY, SilenceMode.MONTHLY):
            if not isinstance(self.recurrence_days, list) or not self.recurrence_days:
                raise ValidationError({"recurrence_days": "周期窗口必须至少选择一个重复日期。"})
            if not parse_hhmm(self.window_start_time) or not parse_hhmm(self.window_end_time):
                raise ValidationError({"window_start_time": "请提供有效的 HH:MM 窗口起止时刻。"})

    def is_effective_at(self, at_time=None) -> bool:
        """Determine whether this silence rule is active at `at_time` (in configured timezone)."""
        if not self.is_active:
            return False
        now = at_time or timezone.now()
        if timezone.is_naive(now):
            now = timezone.make_aware(now, timezone.get_current_timezone())

        if self.mode == SilenceMode.ETERNAL:
            return True

        if self.mode == SilenceMode.ONCE:
            if not self.starts_at or not self.ends_at:
                return False
            return self.starts_at <= now <= self.ends_at

        if self.mode in (SilenceMode.WEEKLY, SilenceMode.MONTHLY):
            return is_recurring_window_active(
                mode=self.mode,
                recurrence_days=self.recurrence_days,
                window_start_time=self.window_start_time,
                window_end_time=self.window_end_time,
                timezone_name=self.timezone_name,
                starts_at=self.starts_at,
                ends_at=self.ends_at,
                at_time=now,
            )

        if self.mode == SilenceMode.CRON:
            if not self.cron_expr or not croniter.is_valid(self.cron_expr):
                return False
            if self.starts_at and now < self.starts_at:
                return False
            if self.ends_at and now > self.ends_at:
                return False
            tz = get_safe_zoneinfo(self.timezone_name)
            local_now = now.astimezone(tz)
            # Step 1s forward so exact trigger minute matches get_prev()
            itr = croniter(self.cron_expr, local_now + timedelta(seconds=1))
            prev_trigger = itr.get_prev(type(local_now))
            window_end = prev_trigger + timedelta(minutes=max(1, self.cron_duration_minutes))
            return prev_trigger <= local_now < window_end

        return False

    def preview_next_windows(self, count: int = 5, from_time=None) -> list[dict]:
        return preview_silence_windows(
            mode=self.mode,
            starts_at=self.starts_at,
            ends_at=self.ends_at,
            cron_expr=self.cron_expr,
            cron_duration_minutes=self.cron_duration_minutes,
            recurrence_days=self.recurrence_days,
            window_start_time=self.window_start_time,
            window_end_time=self.window_end_time,
            timezone_name=self.timezone_name,
            count=count,
            from_time=from_time,
        )

    def __str__(self) -> str:
        return f"{self.name} ({self.mode})"


class InhibitRule(models.Model):
    """Alert inhibition rule: when an active source alert matches, suppress target symptom alerts sharing equal_labels."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="inhibit_rules",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="抑制规则名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    priority = models.IntegerField(default=100, db_index=True, verbose_name="优先级（越小越先）")
    source_matchers = models.JSONField(default=list, verbose_name="源告警匹配条件（根因）")
    target_matchers = models.JSONField(default=list, verbose_name="目标告警匹配条件（被抑制）")
    equal_labels = models.JSONField(
        default=list,
        blank=True,
        verbose_name="需一致的关联标签键",
        help_text="例如 ['host'] 或 ['cluster', 'env']",
    )
    source_max_age_minutes = models.PositiveIntegerField(
        default=0,
        verbose_name="源告警有效时效(分钟)",
        help_text="0 表示不限制（源告警处于告警中即持续抑制）；大于 0 时仅匹配最近 N 分钟内有触发更新的源告警",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "inhibit_rules"
        verbose_name = "告警抑制规则"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_ir_ws_act_prio"),
        ]

    def __str__(self) -> str:
        return f"[{self.priority}] {self.name}"


class DropRule(models.Model):
    """Pre-persistence alert drop/exclusion rule to discard known noise before Alert/Incident creation."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="drop_rules",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="丢弃规则名称")
    description = models.TextField(blank=True, default="", verbose_name="说明 / 丢弃理由")
    priority = models.IntegerField(default=100, db_index=True, verbose_name="优先级（越小越先）")
    matchers = models.JSONField(default=list, verbose_name="匹配条件")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    dropped_count = models.PositiveIntegerField(default=0, verbose_name="累计丢弃条数")
    last_dropped_at = models.DateTimeField(null=True, blank=True, verbose_name="最近命中丢弃时间")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "drop_rules"
        verbose_name = "告警丢弃规则"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_dr_ws_act_prio"),
        ]

    def __str__(self) -> str:
        return f"[{self.priority}] {self.name}"


class Alert(models.Model):
    """Deduplicated normalized alert with orthogonal source status & manual on-call handling status."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="alerts",
        verbose_name="所属空间",
    )
    integration = models.ForeignKey(
        "integrations.Integration",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="alerts",
        verbose_name="接入源",
    )
    incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="alerts",
        verbose_name="关联故障单",
    )
    fingerprint = models.CharField(max_length=64, db_index=True, verbose_name="去重指纹")
    title = models.CharField(max_length=512, verbose_name="告警标题")
    description = models.TextField(blank=True, default="", verbose_name="告警详情")
    severity = models.CharField(
        max_length=8,
        choices=AlertSeverity.choices,
        default=AlertSeverity.P2,
        db_index=True,
        verbose_name="告警级别",
    )
    host = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="主机/实例")
    external_url = models.CharField(max_length=512, blank=True, default="", verbose_name="原始链接")
    status = models.CharField(
        max_length=16,
        choices=AlertStatus.choices,
        default=AlertStatus.FIRING,
        db_index=True,
        verbose_name="监控源状态",
    )
    handling_status = models.CharField(
        max_length=16,
        choices=AlertHandlingStatus.choices,
        default=AlertHandlingStatus.UNHANDLED,
        db_index=True,
        verbose_name="值班处置状态",
    )
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="handled_alerts",
        verbose_name="最近处置人",
    )
    handled_at = models.DateTimeField(null=True, blank=True, verbose_name="处置时间")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="关闭时间")
    closed_reason = models.TextField(blank=True, default="", verbose_name="关闭/忽略原因")

    is_silenced = models.BooleanField(default=False, db_index=True, verbose_name="是否静默屏蔽")
    silenced_by_rule = models.ForeignKey(
        SilenceRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="silenced_alerts",
        verbose_name="命中静默规则",
    )
    is_inhibited = models.BooleanField(default=False, db_index=True, verbose_name="是否被抑制")
    inhibited_by_rule = models.ForeignKey(
        InhibitRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inhibited_alerts",
        verbose_name="命中抑制规则",
    )
    inhibited_by_alert = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="suppressed_alerts",
        verbose_name="抑制源告警",
    )
    is_flapping = models.BooleanField(default=False, db_index=True, verbose_name="是否抖动中")
    flapping_since = models.DateTimeField(null=True, blank=True, verbose_name="进入抖动保护时间")
    state_transitions_json = models.JSONField(
        default=list,
        blank=True,
        verbose_name="近期状态翻转时间序列",
    )
    labels_json = models.JSONField(default=dict, blank=True, verbose_name="冗余标签 JSON")
    trigger_count = models.PositiveIntegerField(default=1, verbose_name="累计触发次数")
    first_fired_at = models.DateTimeField(db_index=True, verbose_name="首次触发时间")
    last_fired_at = models.DateTimeField(db_index=True, verbose_name="最近触发时间")
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name="监控源恢复时间")
    updated_at = models.DateTimeField(auto_now=True, db_index=True, verbose_name="更新时间")

    raw_events = models.ManyToManyField(
        RawEvent,
        blank=True,
        related_name="produced_alerts",
        verbose_name="关联原始事件",
    )

    class Meta:
        db_table = "alerts"
        verbose_name = "标准化告警"
        verbose_name_plural = verbose_name
        ordering = ("-last_fired_at",)
        indexes = [
            models.Index(
                fields=["workspace", "fingerprint", "handling_status"],
                name="idx_alert_ws_fp_handle",
            ),
            models.Index(
                fields=["workspace", "status", "last_fired_at"],
                name="idx_alert_ws_status_last",
            ),
            models.Index(
                fields=["workspace", "handling_status", "last_fired_at"],
                name="idx_alert_ws_handle_last",
            ),
            models.Index(
                fields=["workspace", "is_silenced", "last_fired_at"],
                name="idx_alert_ws_silenced_last",
            ),
            models.Index(
                fields=["workspace", "is_flapping", "last_fired_at"],
                name="idx_alert_ws_flapping_last",
            ),
        ]

    def __str__(self) -> str:
        return f"[{self.severity}] {self.title[:60]} ({self.status}/{self.handling_status})"


class AlertLabel(models.Model):
    """Dual-DB (MySQL 8.0 & PostgreSQL 15+) relational inverted index for fast multi-label filtering."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="alert_labels",
        verbose_name="所属空间",
    )
    alert = models.ForeignKey(
        Alert,
        on_delete=models.CASCADE,
        related_name="label_entries",
        verbose_name="所属告警",
    )
    label_key = models.CharField(max_length=64, verbose_name="标签键")
    label_value = models.CharField(max_length=255, verbose_name="标签值")

    class Meta:
        db_table = "alert_labels"
        verbose_name = "告警标签索引"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(
                fields=["workspace", "label_key", "label_value"],
                name="idx_al_ws_kv",
            ),
            models.Index(fields=["alert", "label_key"], name="idx_al_alert_key"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["alert", "label_key"],
                name="uq_alert_label_key",
            )
        ]

    def __str__(self) -> str:
        return f"{self.alert_id}:{self.label_key}={self.label_value}"


class AlertActionType(models.TextChoices):
    CREATED = "created", "新建告警"
    DEDUPED = "deduped", "指纹收敛"
    SILENCED = "silenced", "静默命中"
    UNSILENCED = "unsilenced", "解除静默"
    INHIBITED = "inhibited", "抑制命中"
    UNINHIBITED = "uninhibited", "解除抑制"
    PROCESS = "process", "开始处理"
    OBSERVE = "observe", "转入观察"
    IGNORE = "ignore", "忽略关闭"
    CLOSE = "close", "手动关闭"
    BATCH_CLOSE = "batch_close", "批量关闭"
    REOPEN = "reopen", "重新打开"
    AUTO_RESOLVED = "auto_resolved", "自动恢复"
    FLAPPING_DETECTED = "flapping_detected", "进入抖动保护"
    FLAPPING_CLEARED = "flapping_cleared", "解除抖动保护"
    LABEL_ADDED = "label_added", "追加标签"
    LABEL_UPDATED = "label_updated", "变更标签"
    LABEL_REMOVED = "label_removed", "移除标签"


class AlertActionLog(models.Model):
    """Audit trail of system & manual on-call operations on an Alert."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="alert_action_logs",
        verbose_name="所属空间",
    )
    alert = models.ForeignKey(
        Alert,
        on_delete=models.CASCADE,
        related_name="action_logs",
        verbose_name="所属告警",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="alert_actions",
        verbose_name="操作人",
    )
    actor_name = models.CharField(max_length=128, default="system", verbose_name="操作人名称")
    action_type = models.CharField(
        max_length=24,
        choices=AlertActionType.choices,
        db_index=True,
        verbose_name="操作类型",
    )
    comment = models.TextField(blank=True, default="", verbose_name="备注/处理措施")
    meta = models.JSONField(default=dict, blank=True, verbose_name="扩展数据")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="操作时间")

    class Meta:
        db_table = "alert_action_logs"
        verbose_name = "告警操作记录"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["alert", "created_at"], name="idx_aal_alert_created"),
        ]

    def __str__(self) -> str:
        return f"Alert#{self.alert_id} {self.action_type} by {self.actor_name}"


class HeartbeatStatus(models.TextChoices):
    PENDING = "pending", "待首次上报"
    ALIVE = "alive", "正常"
    FIRING = "firing", "失联告警"
    PAUSED = "paused", "已停用"


def _default_heartbeat_key() -> str:
    return f"hb_{uuid.uuid4().hex[:20]}"


class HeartbeatMonitor(models.Model):
    """Dead Man's Switch / Heartbeat monitor that synthesizes standard alerts on missed pings."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="heartbeat_monitors",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="心跳名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    heartbeat_key = models.CharField(
        max_length=64,
        default=_default_heartbeat_key,
        unique=True,
        db_index=True,
        verbose_name="心跳路由唯一标识",
    )
    require_token = models.BooleanField(default=True, verbose_name="是否校验 Token")
    token_encrypted = models.TextField(blank=True, default="", verbose_name="加密存储心跳 Token")
    token_preview = models.CharField(max_length=32, blank=True, default="", verbose_name="Token 脱敏预览")
    interval_seconds = models.PositiveIntegerField(
        default=300,
        verbose_name="预期心跳间隔(秒)",
    )
    grace_seconds = models.PositiveIntegerField(
        default=60,
        verbose_name="超时宽限期(秒)",
    )
    alert_on_never_pinged = models.BooleanField(
        default=False,
        verbose_name="从未上报也触发超时告警",
    )
    alert_title = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="自定义告警标题",
    )
    alert_severity = models.CharField(
        max_length=8,
        choices=AlertSeverity.choices,
        default=AlertSeverity.P1,
        verbose_name="失联告警级别",
    )
    labels_json = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="附加告警标签",
    )
    status = models.CharField(
        max_length=16,
        choices=HeartbeatStatus.choices,
        default=HeartbeatStatus.PENDING,
        db_index=True,
        verbose_name="当前状态",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    last_ping_at = models.DateTimeField(null=True, blank=True, verbose_name="最近心跳时间")
    last_ping_ip = models.CharField(max_length=64, blank=True, default="", verbose_name="最近上报 IP")
    last_ping_payload = models.JSONField(default=dict, blank=True, verbose_name="最近上报附带信息")
    ping_count = models.PositiveIntegerField(default=0, verbose_name="累计上报次数")
    active_alert = models.ForeignKey(
        Alert,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="heartbeat_monitors",
        verbose_name="当前关联失联告警",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_heartbeat_monitors",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "heartbeat_monitors"
        verbose_name = "心跳监控"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "is_active", "status"], name="idx_hb_ws_act_status"),
        ]

    def rotate_token(self, save: bool = True) -> str:
        raw = f"ah_hb_{secrets.token_urlsafe(24)}"
        self.token_encrypted = f"enc::{encrypt_secret(raw)}"
        self.token_preview = mask_secret(raw)
        if save and self.pk:
            self.save(update_fields=["token_encrypted", "token_preview", "updated_at"])
        return raw

    def get_raw_token(self) -> str:
        stored = self.token_encrypted or ""
        if not stored:
            return ""
        if stored.startswith("enc::"):
            return decrypt_secret(stored[5:])
        return decrypt_secret(stored)

    def verify_token(self, provided: str) -> bool:
        if not self.require_token:
            return True
        raw = self.get_raw_token()
        return verify_token_constant_time(provided, raw)

    def __str__(self) -> str:
        return f"Heartbeat<{self.name}> ({self.status})"


class WorkspaceStreamState(models.Model):
    """
    Cross-process shared SSE cursor & publisher health ledger per workspace (#12):
      - `event_seq` increments monotonically on every `publish_alert_event` across all Web & Celery workers.
      - `publish_failed_count` aggregates Redis publish failures across all worker processes so
        `/metrics` reports cluster-wide failures even after a worker exits.
    """

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="stream_state",
        verbose_name="所属空间",
    )
    event_seq = models.PositiveBigIntegerField(default=0, verbose_name="空间实时事件递增序号")
    publish_failed_count = models.PositiveBigIntegerField(default=0, verbose_name="跨进程 Redis 发布失败累计次数")
    last_publish_error = models.CharField(max_length=255, blank=True, default="", verbose_name="最近发布失败原因")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "workspace_stream_states"
        verbose_name = "空间实时流共享状态"
        verbose_name_plural = verbose_name
