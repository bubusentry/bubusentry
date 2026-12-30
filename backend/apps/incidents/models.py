from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.alerts.models import AlertSeverity


class RoutingTargetType(models.TextChoices):
    ESCALATION_POLICY = "escalation_policy", "多级升级策略"
    SCHEDULE = "schedule", "值班排班表"
    TEAM = "team", "值班团队"
    DEPT = "dept", "RBAC 部门"
    ROLE = "role", "RBAC 角色"
    USERS = "users", "指定人员"


class IncidentStatus(models.TextChoices):
    TRIGGERED = "triggered", "待认领"
    ACKNOWLEDGED = "acknowledged", "已认领"
    RESOLVED = "resolved", "已解决"


class TimelineActorType(models.TextChoices):
    SYSTEM = "system", "系统"
    USER = "user", "人工"


class TimelineEventType(models.TextChoices):
    CREATED = "created", "创建故障单"
    GROUPED = "grouped", "归并关联告警"
    NOTIFIED = "notified", "发送派单通知"
    ESCALATED = "escalated", "超时升级通知"
    ACKED = "acked", "认领接手"
    REASSIGNED = "reassigned", "转派处置"
    COMMENTED = "commented", "补充处理备注"
    RESOLVED = "resolved", "标记解决"
    REOPENED = "reopened", "重新打开"
    SNOOZED = "snoozed", "暂停通知"
    WOKEN = "woken", "恢复通知"
    UNACKED = "unacked", "取消认领"
    MERGED = "merged", "合并故障单"
    POSTMORTEM_CREATED = "postmortem_created", "创建故障复盘"
    POSTMORTEM_PUBLISHED = "postmortem_published", "发布故障复盘"
    WARROOM_CREATED = "warroom_created", "拉起故障作战室"
    WARROOM_ARCHIVED = "warroom_archived", "归档故障作战室"


class CalendarMatchMode(models.TextChoices):
    ALWAYS = "always", "全天候生效"
    IN_HOURS = "in_hours", "仅工作时段内生效"
    OFF_HOURS = "off_hours", "仅非工作时段生效"


class TopologyCrossTeamPolicy(models.TextChoices):
    MERGE_KEEP_OWNER = "merge_keep_owner", "并入原故障（保留原负责人）"
    LINK_ONLY = "link_only", "仅关联不合并（各自独立建单并互链）"
    MERGE_NOTIFY_BOTH = "merge_notify_both", "并入原故障并同时通知本规则对象"


class RoutingRule(models.Model):
    """Alert grouping and routing rule producing/updating Incidents."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="routing_rules",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="路由规则名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    priority = models.IntegerField(default=100, db_index=True, verbose_name="优先级（越小越先）")
    matchers = models.JSONField(default=list, blank=True, verbose_name="匹配条件")
    group_by_keys = models.JSONField(
        default=list,
        blank=True,
        verbose_name="聚合分组标签键",
        help_text="例如 ['service', 'env']，空列表表示每条告警独立建单",
    )
    group_wait_seconds = models.PositiveIntegerField(
        default=30, verbose_name="首波聚合等待秒数"
    )
    group_interval_seconds = models.PositiveIntegerField(
        default=300, verbose_name="增量通知节流间隔秒数"
    )
    topology_correlate_enabled = models.BooleanField(
        default=False,
        verbose_name="开启依赖拓扑关联聚合",
        help_text="开启后，若当前告警通过依赖拓扑在指定跳数与时间窗内与已有未解决故障连通，将自动归并至同一故障单",
    )
    topology_max_hops = models.PositiveSmallIntegerField(
        default=2,
        verbose_name="拓扑关联最大跳数 (1~3)",
    )
    topology_window_minutes = models.PositiveIntegerField(
        default=15,
        verbose_name="拓扑关联时间窗(分钟)",
    )
    topology_graph = models.ForeignKey(
        "incidents.TopologyGraph",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_rules",
        verbose_name="限定关联业务拓扑（留空=跨全空间融合拓扑）",
    )
    topology_cross_team_policy = models.CharField(
        max_length=24,
        choices=TopologyCrossTeamPolicy.choices,
        default=TopologyCrossTeamPolicy.MERGE_KEEP_OWNER,
        verbose_name="跨团队/跨路由拓扑策略",
        help_text="当拓扑命中的活跃故障来自不同路由规则或不同团队/负责人时的处置策略",
    )
    auto_warroom_enabled = models.BooleanField(
        default=False,
        verbose_name="自动拉起故障作战室",
    )
    auto_warroom_severities = models.JSONField(
        default=list,
        blank=True,
        verbose_name="自动拉起作战室的故障级别（如 ['P0','P1']，空=全部）",
    )
    auto_warroom_channel = models.ForeignKey(
        "notifications.NotificationChannel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="warroom_routing_rules",
        verbose_name="作战室所属 IM 渠道",
    )
    target_type = models.CharField(
        max_length=24,
        choices=RoutingTargetType.choices,
        default=RoutingTargetType.ESCALATION_POLICY,
        verbose_name="派单目标类型",
    )
    escalation_policy = models.ForeignKey(
        "oncall.EscalationPolicy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_rules",
        verbose_name="目标升级策略",
    )
    target_schedule = models.ForeignKey(
        "oncall.OnCallSchedule",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_rules",
        verbose_name="目标值班排班表",
    )
    target_team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_rules",
        verbose_name="目标团队",
    )
    target_dept_ids = models.JSONField(default=list, blank=True, verbose_name="目标 RBAC 部门 ID 列表")
    target_role_ids = models.JSONField(default=list, blank=True, verbose_name="目标 RBAC 角色 ID 列表")
    target_user_ids = models.JSONField(default=list, blank=True, verbose_name="指定用户 ID 列表")
    notify_channel_ids = models.JSONField(
        default=list, blank=True, verbose_name="附加抄送通知渠道 ID 列表"
    )
    auto_resolve_on_alerts_resolved = models.BooleanField(
        default=False,
        verbose_name="关联告警全部恢复时自动解决故障单",
    )
    notify_on_ack = models.BooleanField(
        default=False,
        verbose_name="认领接手时同步发送 IM 通知",
    )
    notify_on_resolve = models.BooleanField(
        default=False,
        verbose_name="故障解决或自动恢复时同步发送 IM 通知",
    )
    reopen_window_minutes = models.PositiveIntegerField(
        default=15,
        verbose_name="解决后重开窗口(分钟)",
        help_text="同分组告警在故障解决后该窗口内再次触发时自动重开原单；0 表示始终新建单",
    )
    service_calendar = models.ForeignKey(
        "oncall.ServiceCalendar",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routing_rules",
        verbose_name="绑定服务日历",
    )
    calendar_match_mode = models.CharField(
        max_length=16,
        choices=CalendarMatchMode.choices,
        default=CalendarMatchMode.ALWAYS,
        verbose_name="服务日历生效条件",
    )
    is_default = models.BooleanField(default=False, db_index=True, verbose_name="是否兜底路由")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "routing_rules"
        verbose_name = "聚合与路由规则"
        verbose_name_plural = verbose_name
        ordering = ("is_default", "priority", "id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_rr_ws_act_prio"),
        ]

    def __str__(self) -> str:
        return f"[{self.priority}] {self.name}"


class Incident(models.Model):
    """Human-facing incident ticket aggregating one or more Alerts with MTTA/MTTR tracking."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="incidents",
        verbose_name="所属空间",
    )
    incident_no = models.CharField(max_length=32, unique=True, db_index=True, verbose_name="故障单号")
    group_key = models.CharField(max_length=64, db_index=True, verbose_name="聚合分组键")
    routing_rule = models.ForeignKey(
        RoutingRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incidents",
        verbose_name="命中路由规则",
    )
    title = models.CharField(max_length=512, verbose_name="故障标题")
    description = models.TextField(blank=True, default="", verbose_name="故障详情")
    severity = models.CharField(
        max_length=8,
        choices=AlertSeverity.choices,
        default=AlertSeverity.P2,
        db_index=True,
        verbose_name="最高告警级别",
    )
    status = models.CharField(
        max_length=16,
        choices=IncidentStatus.choices,
        default=IncidentStatus.TRIGGERED,
        db_index=True,
        verbose_name="故障单状态",
    )
    team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incidents",
        verbose_name="负责团队",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_incidents",
        verbose_name="当前值班负责人",
    )
    escalation_policy = models.ForeignKey(
        "oncall.EscalationPolicy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incidents",
        verbose_name="升级策略",
    )
    current_escalation_level = models.PositiveSmallIntegerField(default=0, verbose_name="当前升级阶梯")
    escalation_repeat_count = models.PositiveSmallIntegerField(default=0, verbose_name="当前升级循环轮次")
    escalation_epoch = models.PositiveIntegerField(default=1, verbose_name="升级生命周期代次")
    labels_json = models.JSONField(default=dict, blank=True, verbose_name="聚合标签")
    alert_count = models.PositiveIntegerField(default=0, verbose_name="关联告警数")
    triggered_at = models.DateTimeField(db_index=True, verbose_name="触发时间")
    acknowledged_at = models.DateTimeField(null=True, blank=True, verbose_name="首次认领时间")
    resolved_at = models.DateTimeField(null=True, blank=True, verbose_name="解决时间")
    last_notified_at = models.DateTimeField(null=True, blank=True, verbose_name="最近通知时间")
    snoozed_until = models.DateTimeField(
        null=True, blank=True, db_index=True, verbose_name="暂停通知截止时间"
    )
    pending_group_alerts = models.PositiveIntegerField(
        default=0, verbose_name="待摘要播报的新增告警数"
    )
    last_group_notified_at = models.DateTimeField(
        null=True, blank=True, verbose_name="最近归并摘要通知时间"
    )
    mtta_seconds = models.PositiveIntegerField(null=True, blank=True, verbose_name="MTTA(秒)")
    mttr_seconds = models.PositiveIntegerField(null=True, blank=True, verbose_name="MTTR(秒)")
    updated_at = models.DateTimeField(auto_now=True, db_index=True, verbose_name="更新时间")

    class Meta:
        db_table = "incidents"
        verbose_name = "故障派单"
        verbose_name_plural = verbose_name
        ordering = ("-triggered_at",)
        indexes = [
            models.Index(fields=["workspace", "group_key", "status"], name="idx_inc_ws_grp_status"),
            models.Index(fields=["workspace", "status", "triggered_at"], name="idx_inc_ws_st_trig"),
        ]

    def __str__(self) -> str:
        return f"{self.incident_no} [{self.severity}] {self.title[:50]}"


class IncidentLabel(models.Model):
    """Dual-DB B-Tree inverted index for Incident labels."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="incident_labels",
        verbose_name="所属空间",
    )
    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="label_entries",
        verbose_name="所属故障单",
    )
    label_key = models.CharField(max_length=64, verbose_name="标签键")
    label_value = models.CharField(max_length=255, verbose_name="标签值")

    class Meta:
        db_table = "incident_labels"
        verbose_name = "故障单标签索引"
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=["workspace", "label_key", "label_value"], name="idx_il_ws_kv"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["incident", "label_key"], name="uq_incident_label_key")
        ]


class IncidentTimeline(models.Model):
    """Complete chronological audit trail of an Incident."""

    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="timelines",
        verbose_name="关联故障单",
    )
    actor_type = models.CharField(
        max_length=16,
        choices=TimelineActorType.choices,
        default=TimelineActorType.SYSTEM,
        verbose_name="操作来源",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="incident_timelines",
        verbose_name="操作人",
    )
    actor_name = models.CharField(max_length=128, default="system", verbose_name="操作人名称")
    event_type = models.CharField(
        max_length=24,
        choices=TimelineEventType.choices,
        db_index=True,
        verbose_name="事件类型",
    )
    content = models.TextField(blank=True, default="", verbose_name="内容描述")
    meta = models.JSONField(default=dict, blank=True, verbose_name="扩展数据")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="创建时间")

    class Meta:
        db_table = "incident_timelines"
        verbose_name = "故障审计时间线"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["incident", "created_at"], name="idx_it_inc_ct"),
        ]


class ChangeEventType(models.TextChoices):
    DEPLOY = "deploy", "应用发布"
    CONFIG = "config", "配置变更"
    INFRA = "infra", "基础设施/网络"
    DB = "db", "数据库变更"
    ROLLBACK = "rollback", "版本回滚"
    FEATURE_FLAG = "feature_flag", "开关切换"
    OTHER = "other", "其他变更"


class ChangeEventStatus(models.TextChoices):
    IN_PROGRESS = "in_progress", "进行中"
    SUCCEEDED = "succeeded", "已完成"
    FAILED = "failed", "变更失败"
    ROLLED_BACK = "rolled_back", "已回滚"


class ChangeEvent(models.Model):
    """External or manual deployment/config/infra change event for incident root-cause correlation."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="change_events",
        verbose_name="所属空间",
    )
    external_id = models.CharField(
        max_length=128, blank=True, default="", db_index=True, verbose_name="外部变更单号/流水线ID"
    )
    title = models.CharField(max_length=255, verbose_name="变更标题")
    summary = models.TextField(blank=True, default="", verbose_name="变更说明")
    change_type = models.CharField(
        max_length=24,
        choices=ChangeEventType.choices,
        default=ChangeEventType.DEPLOY,
        db_index=True,
        verbose_name="变更类型",
    )
    status = models.CharField(
        max_length=24,
        choices=ChangeEventStatus.choices,
        default=ChangeEventStatus.SUCCEEDED,
        db_index=True,
        verbose_name="变更状态",
    )
    source = models.CharField(
        max_length=64, blank=True, default="manual", db_index=True, verbose_name="上报来源"
    )
    service = models.CharField(
        max_length=128, blank=True, default="", db_index=True, verbose_name="关联服务"
    )
    env = models.CharField(
        max_length=64, blank=True, default="", db_index=True, verbose_name="所属环境"
    )
    version = models.CharField(max_length=128, blank=True, default="", verbose_name="发布版本")
    commit_sha = models.CharField(max_length=64, blank=True, default="", verbose_name="Commit SHA")
    operator = models.CharField(max_length=128, blank=True, default="", verbose_name="执行人")
    external_url = models.CharField(max_length=1024, blank=True, default="", verbose_name="外部变更链接")
    labels_json = models.JSONField(default=dict, blank=True, verbose_name="扩展关联标签")
    occurred_at = models.DateTimeField(
        default=timezone.now, db_index=True, verbose_name="变更发生时间"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_change_events",
        verbose_name="记录人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "change_events"
        verbose_name = "变更事件"
        verbose_name_plural = verbose_name
        ordering = ("-occurred_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "occurred_at"], name="idx_chg_ws_occ"),
            models.Index(fields=["workspace", "service", "occurred_at"], name="idx_chg_ws_svc_occ"),
        ]

    def __str__(self) -> str:
        return f"[{self.change_type}] {self.service or '-'} {self.title[:50]}"


class PostmortemStatus(models.TextChoices):
    DRAFT = "draft", "草稿"
    IN_REVIEW = "in_review", "评审中"
    PUBLISHED = "published", "已发布归档"


class IncidentPostmortem(models.Model):
    """Structured SRE incident post-mortem report with Markdown export & action tracking."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="postmortems",
        verbose_name="所属空间",
    )
    incident = models.OneToOneField(
        Incident,
        on_delete=models.CASCADE,
        related_name="postmortem",
        verbose_name="关联故障单",
    )
    title = models.CharField(max_length=255, verbose_name="复盘标题")
    status = models.CharField(
        max_length=16,
        choices=PostmortemStatus.choices,
        default=PostmortemStatus.DRAFT,
        db_index=True,
        verbose_name="复盘状态",
    )
    severity = models.CharField(
        max_length=8,
        choices=AlertSeverity.choices,
        default=AlertSeverity.P2,
        verbose_name="故障定级",
    )
    root_cause_category = models.CharField(
        max_length=64, blank=True, default="", db_index=True, verbose_name="根因分类"
    )
    impact_summary = models.TextField(blank=True, default="", verbose_name="业务影响摘要")
    trigger_and_detection = models.TextField(blank=True, default="", verbose_name="触发与发现过程")
    root_cause = models.TextField(blank=True, default="", verbose_name="根因分析")
    resolution_steps = models.TextField(blank=True, default="", verbose_name="止血与恢复措施")
    lessons_learned = models.TextField(blank=True, default="", verbose_name="经验教训与反思")
    timeline_snapshot = models.JSONField(default=list, blank=True, verbose_name="关键时间线摘录")
    related_change_ids = models.JSONField(default=list, blank=True, verbose_name="关联变更事件 ID 列表")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="owned_postmortems",
        verbose_name="复盘负责人",
    )
    published_at = models.DateTimeField(null=True, blank=True, verbose_name="发布归档时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_postmortems",
        verbose_name="创建人",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_postmortems",
        verbose_name="最近修改人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "incident_postmortems"
        verbose_name = "故障复盘报告"
        verbose_name_plural = verbose_name
        ordering = ("-updated_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "status", "updated_at"], name="idx_pm_ws_st_upd"),
        ]

    def __str__(self) -> str:
        return f"PM#{self.id} {self.title[:50]}"


class ActionItemPriority(models.TextChoices):
    P0 = "P0", "P0 紧急"
    P1 = "P1", "P1 高"
    P2 = "P2", "P2 中"
    P3 = "P3", "P3 低"


class ActionItemStatus(models.TextChoices):
    OPEN = "open", "待开始"
    IN_PROGRESS = "in_progress", "进行中"
    DONE = "done", "已完成"
    WONT_FIX = "wont_fix", "不再处理"


class PostmortemActionItem(models.Model):
    """Trackable follow-up remediation task derived from an IncidentPostmortem."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="postmortem_action_items",
        verbose_name="所属空间",
    )
    postmortem = models.ForeignKey(
        IncidentPostmortem,
        on_delete=models.CASCADE,
        related_name="action_items",
        verbose_name="所属复盘报告",
    )
    title = models.CharField(max_length=255, verbose_name="改进项标题")
    description = models.TextField(blank=True, default="", verbose_name="具体实施方案")
    category = models.CharField(
        max_length=64, blank=True, default="", verbose_name="改进分类"
    )
    priority = models.CharField(
        max_length=8,
        choices=ActionItemPriority.choices,
        default=ActionItemPriority.P1,
        db_index=True,
        verbose_name="优先级",
    )
    status = models.CharField(
        max_length=16,
        choices=ActionItemStatus.choices,
        default=ActionItemStatus.OPEN,
        db_index=True,
        verbose_name="执行状态",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="postmortem_action_items",
        verbose_name="跟进人",
    )
    assignee_team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="postmortem_action_items",
        verbose_name="负责团队（组）",
    )
    assignee_dept = models.ForeignKey(
        "system.Dept",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="postmortem_action_items",
        verbose_name="负责部门",
    )
    due_date = models.DateField(null=True, blank=True, db_index=True, verbose_name="截止日期")
    escalation_chain = models.JSONField(
        default=list,
        blank=True,
        verbose_name="多级督办链用户 ID（L2 组长 → L3 主管/SRE，留空则继承空间默认）",
    )
    last_reminded_at = models.DateTimeField(null=True, blank=True, verbose_name="最近催办时间")
    remind_count = models.PositiveIntegerField(default=0, verbose_name="累计催办次数")
    current_escalation_level = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="当前督办升级层级 (0未催办/1已提醒L1/2已升级L2/3已升级L3)",
    )
    external_url = models.CharField(max_length=1024, blank=True, default="", verbose_name="关联外部任务链接")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_postmortem_action_items",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "postmortem_action_items"
        verbose_name = "复盘改进项"
        verbose_name_plural = verbose_name
        ordering = ("status", "priority", "due_date", "-id")
        indexes = [
            models.Index(fields=["workspace", "status", "due_date"], name="idx_pmai_ws_st_due"),
        ]

    def __str__(self) -> str:
        return f"[{self.priority}/{self.status}] {self.title[:50]}"


def default_change_match_keys() -> list[str]:
    return ["service", "env", "cluster", "app", "host"]


def default_similar_match_keys() -> list[str]:
    return ["service", "env", "alertname", "host", "cluster"]


def default_action_overdue_policy() -> dict:
    return {
        "high_priorities": ["P0", "P1"],
        "high_l2_overdue_days": 1,
        "high_l3_overdue_days": 3,
        "low_digest_interval_days": 3,
        "cooldown_hours": 24,
        "workdays_only": True,
    }


class WorkspaceInsightConfig(models.Model):
    """Per-workspace user-configurable parameters for change correlation, historical similarity & opt-in AI Copilot."""

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="insight_config",
        verbose_name="所属空间",
    )
    # B1: Change Correlation parameters
    change_window_before_minutes = models.PositiveIntegerField(
        default=30, verbose_name="故障前变更回溯窗口(分钟)"
    )
    change_window_after_minutes = models.PositiveIntegerField(
        default=15, verbose_name="故障后变更追踪窗口(分钟)"
    )
    change_match_keys = models.JSONField(
        default=default_change_match_keys, blank=True, verbose_name="变更关联匹配标签键"
    )
    # B3: Local Similar Incidents parameters
    similar_lookback_days = models.PositiveIntegerField(
        default=90, verbose_name="历史相似故障回溯天数"
    )
    similar_match_keys = models.JSONField(
        default=default_similar_match_keys, blank=True, verbose_name="历史相似匹配标签键"
    )
    similar_min_score = models.FloatField(default=0.15, verbose_name="最低相似度阈值(0-1)")
    similar_max_results = models.PositiveSmallIntegerField(default=5, verbose_name="最多推荐相似故障数")
    # B3: Optional Opt-in OpenAI-Compatible AI Copilot
    ai_enabled = models.BooleanField(default=False, verbose_name="启用 AI 辅助研判")
    ai_provider_name = models.CharField(
        max_length=64, blank=True, default="", verbose_name="模型提供方名称"
    )
    ai_base_url = models.CharField(
        max_length=512, blank=True, default="", verbose_name="OpenAI 兼容接口地址"
    )
    ai_model = models.CharField(max_length=128, blank=True, default="", verbose_name="模型标识")
    ai_api_key_encrypted = models.TextField(
        blank=True, default="", verbose_name="加密后的 API Key"
    )
    ai_timeout_seconds = models.PositiveSmallIntegerField(default=30, verbose_name="请求超时(秒)")
    ai_temperature = models.FloatField(default=0.2, verbose_name="采样温度")
    ai_system_prompt = models.TextField(
        blank=True, default="", verbose_name="自定义系统提示词（留空使用内置 SRE 提示词）"
    )
    # Sprint 8.3 (ENH-005): Configurable Post-mortem Action Item Reminder & Escalation Policy
    action_reminder_enabled = models.BooleanField(
        default=False, verbose_name="启用复盘改进项 IM 通知与逾期催办"
    )
    action_reminder_channel = models.ForeignKey(
        "notifications.NotificationChannel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="postmortem_reminder_configs",
        verbose_name="改进项催办通知通道",
    )
    action_reminder_template = models.ForeignKey(
        "notifications.NotificationTemplate",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="postmortem_reminder_configs",
        verbose_name="改进项催办模板（可选）",
    )
    action_default_escalation_chain = models.JSONField(
        default=list,
        blank=True,
        verbose_name="空间默认督办链用户 ID（L2 → L3）",
    )
    action_notify_on_assign = models.BooleanField(
        default=False, verbose_name="新建/指派改进项时自动发送通知"
    )
    action_remind_before_days = models.PositiveSmallIntegerField(
        default=1, verbose_name="截止前提醒天数（提醒 L1 执行人）"
    )
    action_overdue_policy = models.JSONField(
        default=default_action_overdue_policy,
        blank=True,
        verbose_name="逾期分级催办策略",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_insight_configs",
        verbose_name="最近修改人",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "workspace_insight_configs"
        verbose_name = "空间智能关联与 AI 配置"
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"InsightConfig(ws={self.workspace_id}, ai={self.ai_enabled})"


class TopologyRelationType(models.TextChoices):
    DEPENDS_ON = "depends_on", "依赖（上游故障影响下游）"
    CALLS = "calls", "调用（下游调用上游）"
    HOSTED_ON = "hosted_on", "部署于（宿主/节点承载服务）"
    CONTAINS = "contains", "包含（集群/机房包含实例）"


class TopologyGraph(models.Model):
    """Named business-line topology view (e.g. 收单核心链路 / 商户平台链路 / 清结算中台); shared nodes link across graphs."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="topology_graphs",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="业务拓扑名称")
    business_domain = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="所属业务域/条线",
        help_text="如：收单业务、商户服务、清结算中台、基础架构",
    )
    description = models.TextField(blank=True, default="", verbose_name="拓扑说明")
    owner_team = models.ForeignKey(
        "workspace.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="topology_graphs",
        verbose_name="负责团队",
    )
    sort_order = models.IntegerField(default=100, verbose_name="排序权重")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "topology_graphs"
        verbose_name = "业务依赖拓扑视图"
        verbose_name_plural = verbose_name
        ordering = ("sort_order", "name", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "name"],
                name="uq_topo_graph_ws_name",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.business_domain or '通用'})"


class TopologyEdge(models.Model):
    """Directed dependency edge (upstream -> downstream) scoped to a workspace & optional business TopologyGraph."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="topology_edges",
        verbose_name="所属空间",
    )
    graph = models.ForeignKey(
        TopologyGraph,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="edges",
        verbose_name="所属业务拓扑",
    )
    upstream_key = models.CharField(max_length=64, default="service", verbose_name="上游实体标签键")
    upstream_value = models.CharField(max_length=128, verbose_name="上游实体值")
    downstream_key = models.CharField(max_length=64, default="service", verbose_name="下游实体标签键")
    downstream_value = models.CharField(max_length=128, verbose_name="下游实体值")
    relation_type = models.CharField(
        max_length=24,
        choices=TopologyRelationType.choices,
        default=TopologyRelationType.DEPENDS_ON,
        verbose_name="关系类型",
    )
    weight = models.PositiveSmallIntegerField(default=1, verbose_name="权重")
    source = models.CharField(
        max_length=24,
        default="manual",
        db_index=True,
        verbose_name="来源（manual / cmdb）",
    )
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="说明")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "topology_edges"
        verbose_name = "服务依赖拓扑边"
        verbose_name_plural = verbose_name
        ordering = ("upstream_key", "upstream_value", "downstream_key", "downstream_value")
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "workspace",
                    "graph",
                    "upstream_key",
                    "upstream_value",
                    "downstream_key",
                    "downstream_value",
                ],
                name="uq_topo_ws_graph_up_down",
            )
        ]
        indexes = [
            models.Index(
                fields=["workspace", "is_active", "upstream_key", "upstream_value"],
                name="idx_topo_ws_up",
            ),
            models.Index(
                fields=["workspace", "is_active", "downstream_key", "downstream_value"],
                name="idx_topo_ws_down",
            ),
            models.Index(
                fields=["workspace", "graph", "is_active"],
                name="idx_topo_ws_graph_act",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.upstream_key}:{self.upstream_value} "
            f"--[{self.relation_type}]--> {self.downstream_key}:{self.downstream_value}"
        )


class WarRoomStatus(models.TextChoices):
    ACTIVE = "active", "作战中"
    ARCHIVED = "archived", "已归档"


class IncidentWarRoom(models.Model):
    """Dedicated ChatOps War Room bound to an Incident for IM collaboration & @bot commands."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="war_rooms",
        verbose_name="所属空间",
    )
    incident = models.OneToOneField(
        Incident,
        on_delete=models.CASCADE,
        related_name="war_room",
        verbose_name="关联故障单",
    )
    channel = models.ForeignKey(
        "notifications.NotificationChannel",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="war_rooms",
        verbose_name="关联 IM 渠道",
    )
    platform = models.CharField(max_length=32, default="wecom", verbose_name="IM 平台")
    chat_id = models.CharField(max_length=128, db_index=True, verbose_name="作战群会话 ID")
    chat_name = models.CharField(max_length=160, verbose_name="作战群名称")
    join_url = models.CharField(max_length=512, blank=True, default="", verbose_name="快速进群链接")
    status = models.CharField(
        max_length=16, choices=WarRoomStatus.choices, default=WarRoomStatus.ACTIVE, db_index=True, verbose_name="作战室状态"
    )
    member_user_ids = models.JSONField(default=list, blank=True, verbose_name="拉群成员用户 ID 列表")
    meta = models.JSONField(default=dict, blank=True, verbose_name="扩展元数据")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_war_rooms", verbose_name="创建人"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    scheduled_archive_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="计划自动归档时间")
    archived_at = models.DateTimeField(null=True, blank=True, verbose_name="归档时间")

    class Meta:
        db_table = "incident_war_rooms"
        verbose_name = "故障专属作战室"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["status", "scheduled_archive_at"], name="idx_wr_status_sched_arch")]

    def __str__(self) -> str:
        return f"WarRoom<{self.chat_name}> ({self.status})"


class EscalationExecutionStatus(models.TextChoices):
    PENDING = "pending", "待执行"
    RUNNING = "running", "执行中"
    SUCCEEDED = "succeeded", "全部送达"
    PARTIAL = "partial", "部分送达"
    UNKNOWN = "unknown", "结果未知"
    FAILED = "failed", "发送失败"
    SKIPPED = "skipped", "已跳过"


class IncidentEscalationExecution(models.Model):
    """Durable per-(incident, escalation_epoch, repeat_round, step_order) execution ledger:
    - Persists PENDING initial dispatch rows atomically with Incident creation/reopen.
    - Guarantees atomic single-worker claim with lease expiry recovery and per-channel
      outcome tracking (`pending/success/failed/unknown/skipped`) plus durable next-tier slots.
    """

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="escalation_executions",
        verbose_name="所属空间",
    )
    incident = models.ForeignKey(
        Incident,
        on_delete=models.CASCADE,
        related_name="escalation_executions",
        verbose_name="所属故障单",
    )
    escalation_epoch = models.PositiveIntegerField(default=1, verbose_name="升级代次")
    repeat_round = models.PositiveIntegerField(default=0, verbose_name="循环轮次")
    step_order = models.PositiveIntegerField(default=1, verbose_name="升级阶梯")
    is_initial_dispatch = models.BooleanField(default=False, verbose_name="是否首波派单")
    status = models.CharField(
        max_length=16,
        choices=EscalationExecutionStatus.choices,
        default=EscalationExecutionStatus.RUNNING,
        db_index=True,
        verbose_name="执行状态",
    )
    due_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="本阶梯应触发时间")
    enqueued_at = models.DateTimeField(null=True, blank=True, verbose_name="本阶梯已入队时间")
    channel_results_json = models.JSONField(default=dict, blank=True, verbose_name="各渠道投递状态")
    sent_count = models.PositiveIntegerField(default=0, verbose_name="成功发送渠道数")
    failed_count = models.PositiveIntegerField(default=0, verbose_name="失败渠道数")
    next_step_order = models.PositiveIntegerField(null=True, blank=True, verbose_name="下一阶梯序号")
    next_repeat_round = models.PositiveIntegerField(null=True, blank=True, verbose_name="下一阶梯轮次")
    next_due_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="下一阶梯应触发时间")
    next_enqueued_at = models.DateTimeField(null=True, blank=True, verbose_name="下一阶梯已入队时间")
    escalated_event_pending = models.BooleanField(default=False, db_index=True, verbose_name="待分发升级事件标记")
    escalated_event_emitted_at = models.DateTimeField(null=True, blank=True, verbose_name="升级事件已广播时间")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="当前执行租约令牌")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="执行租约过期时间")
    attempt_count = models.PositiveIntegerField(default=0, verbose_name="累计尝试次数")
    last_error = models.TextField(blank=True, default="", verbose_name="最近异常信息")
    started_at = models.DateTimeField(auto_now_add=True, verbose_name="首次开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "incident_escalation_executions"
        verbose_name = "故障升级阶梯执行台账"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["incident", "escalation_epoch", "repeat_round", "step_order"],
                name="uq_inc_esc_exec_key",
            )
        ]
        indexes = [
            models.Index(fields=["status", "lease_expires_at"], name="idx_iesc_status_lease"),
            models.Index(fields=["status", "due_at"], name="idx_iesc_status_due"),
            models.Index(fields=["next_due_at", "next_enqueued_at"], name="idx_iesc_next_due"),
        ]

    def __str__(self) -> str:
        return f"IncEscExec<{self.incident_id}:e{self.escalation_epoch}:r{self.repeat_round}:L{self.step_order}> [{self.status}]"
