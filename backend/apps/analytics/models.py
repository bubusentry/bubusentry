"""Analytics models: Workspace SLA Targets, Governance Report Subscriptions & Delivery Runs."""
from __future__ import annotations

from django.conf import settings
from django.db import models


class ReportPeriod(models.TextChoices):
    WEEKLY = "weekly", "每周周报"
    MONTHLY = "monthly", "每月月报"


class WorkspaceSlaConfig(models.Model):
    """Per-workspace user-configurable MTTA/MTTR SLA target thresholds for P0..P4."""

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="sla_config",
        verbose_name="所属空间",
    )
    enabled = models.BooleanField(default=False, verbose_name="是否启用 SLA 达标度量")
    # Example: {"P0": {"mtta_seconds": 300, "mttr_seconds": 1800}, "P1": {...}}
    targets_json = models.JSONField(default=dict, blank=True, verbose_name="各级别 MTTA/MTTR 目标阈值(秒)")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_sla_configs",
        verbose_name="最后修改人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "workspace_sla_configs"
        verbose_name = "空间 SLA 目标配置"
        verbose_name_plural = verbose_name


class GovernanceReportSubscription(models.Model):
    """Scheduled weekly/monthly governance report pushed to IM group or Email via NotificationChannel."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="governance_report_subscriptions",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="订阅名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    period = models.CharField(
        max_length=16,
        choices=ReportPeriod.choices,
        default=ReportPeriod.WEEKLY,
        db_index=True,
        verbose_name="报告周期",
    )
    schedule_day = models.PositiveSmallIntegerField(
        default=1,
        verbose_name="推送日期（周报 1=周一..7=周日；月报 1..28 号）",
    )
    schedule_hour = models.PositiveSmallIntegerField(default=9, verbose_name="推送小时（0..23）")
    timezone_name = models.CharField(max_length=64, default="Asia/Shanghai", verbose_name="时区")
    retry_grace_hours = models.PositiveSmallIntegerField(
        default=24,
        verbose_name="失败/中断补发宽限时长（小时，0=不跨小时补发）",
    )
    channel = models.ForeignKey(
        "notifications.NotificationChannel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="governance_report_subscriptions",
        verbose_name="推送通知渠道",
    )
    include_sla = models.BooleanField(default=True, verbose_name="包含 SLA 达标度量")
    include_noise_top = models.BooleanField(default=True, verbose_name="包含 Top 噪声源分析")
    include_open_postmortem_actions = models.BooleanField(default=True, verbose_name="包含未闭环复盘改进项")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    last_sent_at = models.DateTimeField(null=True, blank=True, verbose_name="最近推送时间")
    last_attempted_at = models.DateTimeField(null=True, blank=True, verbose_name="最近定时尝试时间")
    last_succeeded_at = models.DateTimeField(null=True, blank=True, verbose_name="最近定时成功时间")
    last_manual_sent_at = models.DateTimeField(null=True, blank=True, verbose_name="最近手动发送时间")
    last_status = models.CharField(max_length=24, blank=True, default="", verbose_name="最近推送状态")
    last_error = models.TextField(blank=True, default="", verbose_name="最近错误信息")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_governance_subscriptions",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "governance_report_subscriptions"
        verbose_name = "治理报告订阅"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")


class GovernanceReportRun(models.Model):
    """Generated & delivered governance report archive."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="governance_report_runs",
        verbose_name="所属空间",
    )
    subscription = models.ForeignKey(
        GovernanceReportSubscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
        verbose_name="所属订阅",
    )
    subscription_name = models.CharField(max_length=128, blank=True, default="", verbose_name="订阅名称快照")
    period = models.CharField(max_length=16, default=ReportPeriod.WEEKLY, verbose_name="报告周期")
    days = models.PositiveSmallIntegerField(default=7, verbose_name="统计天数")
    trigger_mode = models.CharField(max_length=16, default="manual", db_index=True, verbose_name="触发方式")
    period_key = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="计划周期唯一键")
    channel_name = models.CharField(max_length=128, blank=True, default="", verbose_name="推送渠道名称")
    status = models.CharField(max_length=24, default="succeeded", db_index=True, verbose_name="推送状态")
    error_msg = models.TextField(blank=True, default="", verbose_name="错误信息")
    summary_json = models.JSONField(default=dict, blank=True, verbose_name="核心指标快照")
    markdown_body = models.TextField(blank=True, default="", verbose_name="完整报告正文(Markdown)")
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_governance_runs",
        verbose_name="触发人",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "governance_report_runs"
        verbose_name = "治理报告发送记录"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")


class GovernanceScheduledExecution(models.Model):
    """
    Cross-database (PostgreSQL / MySQL / SQLite) atomic period claim ledger for scheduled governance
    reports (#09). Uses an unconditional UniqueConstraint(subscription, period_key) — guaranteed to
    emit a real UNIQUE index on MySQL (which silently ignores partial UniqueConstraints) — plus lease
    expiry recovery so a crashed worker's `running` cycle never stays wedged.
    """

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="governance_scheduled_executions",
        verbose_name="所属空间",
    )
    subscription = models.ForeignKey(
        GovernanceReportSubscription,
        on_delete=models.CASCADE,
        related_name="scheduled_executions",
        verbose_name="所属订阅",
    )
    period_key = models.CharField(max_length=64, db_index=True, verbose_name="定时周期唯一键")
    status = models.CharField(
        max_length=16,
        default="running",
        db_index=True,
        verbose_name="执行状态（running/succeeded/failed/expired）",
    )
    report_run = models.ForeignKey(
        GovernanceReportRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scheduled_executions",
        verbose_name="关联报告发送记录",
    )
    scheduled_for = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="计划触发基准时间")
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="下次允许重试时间")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="执行租约过期时间")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="当前执行租约令牌")
    attempt_count = models.PositiveIntegerField(default=1, verbose_name="累计尝试次数")
    last_error = models.TextField(blank=True, default="", verbose_name="最近失败原因")
    started_at = models.DateTimeField(auto_now_add=True, verbose_name="首次开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="成功完成时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "governance_scheduled_executions"
        verbose_name = "治理报告定时周期锁台账"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "period_key"],
                name="uq_gov_sched_exec_sub_period",
            )
        ]
        indexes = [
            models.Index(fields=["status", "lease_expires_at"], name="idx_gov_sched_st_lease"),
        ]
