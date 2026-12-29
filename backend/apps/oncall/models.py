from django.conf import settings
from django.db import models


class RotationType(models.TextChoices):
    DAILY = "daily", "按天轮换"
    WEEKLY = "weekly", "按周轮换"


class EscalationTargetType(models.TextChoices):
    SCHEDULE = "schedule", "值班排班表"
    TEAM = "team", "值班团队全员"
    DEPT = "dept", "RBAC 部门全员"
    ROLE = "role", "RBAC 角色全员"
    USERS = "users", "指定人员"


class CalendarExceptionType(models.TextChoices):
    OFF = "off", "节假日 / 非工作日"
    WORK = "work", "调休补班 / 特别工作日"


class ServiceCalendar(models.Model):
    """Workspace-scoped working hours / service calendar (no hardcoded holidays)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="service_calendars",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="日历名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    timezone_name = models.CharField(max_length=64, default="Asia/Shanghai", verbose_name="时区")
    work_days = models.JSONField(
        default=list,
        blank=True,
        verbose_name="常规工作日 (ISO 1=周一..7=周日)",
        help_text="例如 [1, 2, 3, 4, 5]",
    )
    time_windows = models.JSONField(
        default=list,
        blank=True,
        verbose_name="工作时段列表",
        help_text="例如 [{'start': '09:00', 'end': '18:00'}]，支持跨午夜时段如 22:00-08:00",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "service_calendars"
        verbose_name = "服务日历 / 工作时段"
        verbose_name_plural = verbose_name
        ordering = ("name", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_sc_ws_active"),
        ]

    def __str__(self) -> str:
        return self.name


class ServiceCalendarException(models.Model):
    """Per-date holiday or special workday override for a ServiceCalendar."""

    calendar = models.ForeignKey(
        ServiceCalendar,
        on_delete=models.CASCADE,
        related_name="exceptions",
        verbose_name="所属服务日历",
    )
    date = models.DateField(db_index=True, verbose_name="例外日期")
    exception_type = models.CharField(
        max_length=16,
        choices=CalendarExceptionType.choices,
        default=CalendarExceptionType.OFF,
        verbose_name="例外类型",
    )
    name = models.CharField(max_length=128, blank=True, default="", verbose_name="节假日/调休说明")
    custom_time_windows = models.JSONField(
        default=list,
        blank=True,
        verbose_name="当日自定义时段（可选，留空沿用日历默认时段）",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        db_table = "service_calendar_exceptions"
        verbose_name = "服务日历例外日期"
        verbose_name_plural = verbose_name
        ordering = ("date",)
        constraints = [
            models.UniqueConstraint(fields=["calendar", "date"], name="uq_sc_cal_date")
        ]

    def __str__(self) -> str:
        return f"{self.calendar.name} {self.date} ({self.exception_type})"


class OnCallSchedule(models.Model):
    """On-call schedule container scoped to a Workspace (and optionally a Team)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="oncall_schedules",
        verbose_name="所属空间",
    )
    team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="oncall_schedules",
        verbose_name="关联值班团队",
    )
    name = models.CharField(max_length=128, verbose_name="排班表名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    timezone_name = models.CharField(max_length=64, default="Asia/Shanghai", verbose_name="时区")
    notify_channel_ids = models.JSONField(
        default=list,
        blank=True,
        verbose_name="默认关联 IM 通知渠道 ID 列表",
        help_text="当路由或升级指向此排班表时，自动沿用或合并这些 IM 通知渠道",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "oncall_schedules"
        verbose_name = "值班排班表"
        verbose_name_plural = verbose_name
        ordering = ("name",)
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_os_ws_active"),
        ]

    def __str__(self) -> str:
        return self.name


class OnCallLayer(models.Model):
    """Single rotation layer inside an OnCallSchedule (e.g., Primary / Secondary)."""

    schedule = models.ForeignKey(
        OnCallSchedule,
        on_delete=models.CASCADE,
        related_name="layers",
        verbose_name="所属排班表",
    )
    name = models.CharField(max_length=64, default="主值班", verbose_name="层级名称")
    priority = models.PositiveSmallIntegerField(default=1, verbose_name="优先级（越小越优先）")
    rotation_type = models.CharField(
        max_length=16,
        choices=RotationType.choices,
        default=RotationType.WEEKLY,
        verbose_name="轮换周期类型",
    )
    rotation_interval = models.PositiveIntegerField(default=1, verbose_name="每 N 天/周轮换")
    handoff_hour = models.PositiveSmallIntegerField(default=9, verbose_name="每日交班小时(0-23)")
    start_time = models.DateTimeField(verbose_name="生效开始时间")
    end_time = models.DateTimeField(null=True, blank=True, verbose_name="生效结束时间")
    user_ids = models.JSONField(default=list, verbose_name="轮值成员 ID 列表（按顺序）")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        db_table = "oncall_layers"
        verbose_name = "排班层级"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")

    def __str__(self) -> str:
        return f"{self.schedule.name} - {self.name}"


class OnCallOverride(models.Model):
    """Temporary shift override (highest precedence over regular rotation layers)."""

    schedule = models.ForeignKey(
        OnCallSchedule,
        on_delete=models.CASCADE,
        related_name="overrides",
        verbose_name="所属排班表",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="oncall_overrides",
        verbose_name="顶班人",
    )
    starts_at = models.DateTimeField(db_index=True, verbose_name="开始时间")
    ends_at = models.DateTimeField(db_index=True, verbose_name="结束时间")
    reason = models.CharField(max_length=255, blank=True, default="", verbose_name="换班说明")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_oncall_overrides",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        db_table = "oncall_overrides"
        verbose_name = "临时换班覆盖"
        verbose_name_plural = verbose_name
        ordering = ("-starts_at",)
        indexes = [
            models.Index(fields=["schedule", "starts_at", "ends_at"], name="idx_oo_sched_range"),
        ]

    def __str__(self) -> str:
        return f"Override({self.schedule_id} -> user={self.user_id})"


class EscalationPolicy(models.Model):
    """Multi-level timeout escalation policy (L1 -> L2 -> L3)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="escalation_policies",
        verbose_name="所属空间",
    )
    team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="escalation_policies",
        verbose_name="关联团队",
    )
    name = models.CharField(max_length=128, verbose_name="升级策略名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    repeat_times = models.PositiveSmallIntegerField(default=0, verbose_name="循环升级次数")
    repeat_interval_minutes = models.PositiveIntegerField(
        default=15,
        verbose_name="循环轮次间隔(分钟)",
        help_text="走完最后一级后等待多少分钟回到 L1 开启下一轮循环",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "escalation_policies"
        verbose_name = "多级升级策略"
        verbose_name_plural = verbose_name
        ordering = ("name",)
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_ep_ws_active"),
        ]

    def __str__(self) -> str:
        return self.name


class EscalationStep(models.Model):
    """Single escalation tier inside an EscalationPolicy."""

    policy = models.ForeignKey(
        EscalationPolicy,
        on_delete=models.CASCADE,
        related_name="steps",
        verbose_name="所属升级策略",
    )
    step_order = models.PositiveSmallIntegerField(verbose_name="升级阶梯序号(1=L1, 2=L2...)")
    delay_minutes = models.PositiveIntegerField(
        default=0,
        verbose_name="触发延迟分钟数（L1 通常为 0，L2 为 10 等）",
    )
    target_type = models.CharField(
        max_length=16,
        choices=EscalationTargetType.choices,
        default=EscalationTargetType.SCHEDULE,
        verbose_name="通知目标类型",
    )
    schedule = models.ForeignKey(
        OnCallSchedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="escalation_steps",
        verbose_name="目标排班表",
    )
    target_team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="escalation_steps",
        verbose_name="目标值班团队",
    )
    target_dept_ids = models.JSONField(default=list, blank=True, verbose_name="目标 RBAC 部门 ID 列表")
    target_role_ids = models.JSONField(default=list, blank=True, verbose_name="目标 RBAC 角色 ID 列表")
    target_user_ids = models.JSONField(default=list, blank=True, verbose_name="指定用户 ID 列表")
    notify_channel_ids = models.JSONField(default=list, blank=True, verbose_name="通知渠道 ID 列表")

    class Meta:
        db_table = "escalation_steps"
        verbose_name = "升级策略阶梯"
        verbose_name_plural = verbose_name
        ordering = ("step_order",)
        constraints = [
            models.UniqueConstraint(
                fields=["policy", "step_order"],
                name="uq_escalation_policy_step_order",
            )
        ]

    def __str__(self) -> str:
        return f"{self.policy.name} L{self.step_order} (+{self.delay_minutes}m)"
