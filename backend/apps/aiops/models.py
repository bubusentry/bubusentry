"""Sprint 7 AI Ops Models:
- AiProvider: Multi-model / Enterprise Agent provider instances per Workspace (pluggable)
- WorkspaceAiSettings: Per-workspace scenario routing (primary/fallback), 5-layer context toggles,
  outbound data redaction rules & opt-in automatic diagnosis policy
- Runbook: Matcher-bound SRE troubleshooting SOP knowledge cards (human-readable + AI context)
- AiDiagnosisRun: Persistent, auditable AI diagnosis history for both Alerts and Incidents
"""
from __future__ import annotations

from django.conf import settings
from django.db import models


class AiScenario(models.TextChoices):
    ALERT_TRIAGE = "alert_triage", "实时告警研判"
    INCIDENT_TRIAGE = "incident_triage", "故障根因研判"
    POSTMORTEM_DRAFT = "postmortem_draft", "复盘草稿生成"


class AiTargetType(models.TextChoices):
    ALERT = "alert", "实时告警"
    INCIDENT = "incident", "故障事件"


class AiTriggerMode(models.TextChoices):
    MANUAL = "manual", "人工触发"
    AUTO_POLICY = "auto_policy", "策略自动触发"
    AUTOMATION = "automation", "响应自动化触发"


class AiRunStatus(models.TextChoices):
    PENDING = "pending", "排队中"
    RUNNING = "running", "研判中"
    SUCCEEDED = "succeeded", "已完成"
    FAILED = "failed", "失败"
    SKIPPED = "skipped", "已跳过"


class AiFeedback(models.TextChoices):
    NONE = "", "未评价"
    UP = "up", "有帮助"
    DOWN = "down", "不准确"


def default_related_alerts_match_keys() -> list[str]:
    return ["host", "service", "app"]


def default_agent_builtin_tools() -> list[str]:
    return [
        "query_related_alerts",
        "query_recent_changes",
        "query_cmdb_asset",
        "search_runbooks",
        "search_similar_postmortems",
        "get_incident_timeline",
    ]


def default_redaction_rules() -> list[dict]:
    """Editable standard regex redaction presets (users can toggle, edit, add, or delete any rule)."""
    return [
        {
            "name": "Bearer / API Token",
            "pattern": r"(?i)(bearer\s+|sk-|bs_live_|bs_sec_|ah_live_|ah_sec_|ghp_)[A-Za-z0-9_\-\.]{8,}",
            "replacement": "[REDACTED_TOKEN]",
            "is_active": True,
        },
        {
            "name": "密码/密钥键值对",
            "pattern": r"(?i)(password|passwd|pwd|secret|api_key|access_key)\s*[:=]\s*['\"]?[^\s,'\"}{]+",
            "replacement": r"\1=[REDACTED]",
            "is_active": True,
        },
        {
            "name": "中国大陆手机号",
            "pattern": r"(?<!\d)1[3-9]\d{9}(?!\d)",
            "replacement": "[REDACTED_PHONE]",
            "is_active": True,
        },
    ]


class AiProvider(models.Model):
    """Workspace-scoped AI LLM or external Agent platform instance (1-to-N)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="ai_providers",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="提供方名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    plugin_type = models.CharField(max_length=64, db_index=True, verbose_name="插件类型")
    config = models.JSONField(default=dict, blank=True, verbose_name="插件配置（密钥加密存储）")
    enable_redaction = models.BooleanField(
        default=True,
        verbose_name="发送前启用出站脱敏",
        help_text="公网大模型建议开启；内网私有部署 Ollama/vLLM 可按需关闭",
    )
    timeout_seconds = models.PositiveSmallIntegerField(default=45, verbose_name="请求超时(秒)")
    temperature = models.FloatField(default=0.2, verbose_name="采样温度")
    max_tokens = models.PositiveIntegerField(default=1800, verbose_name="最大输出 Token")
    is_default = models.BooleanField(default=False, db_index=True, verbose_name="是否为空间默认模型")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_ai_providers",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_providers"
        verbose_name = "AI 模型与 Agent 提供方"
        verbose_name_plural = verbose_name
        ordering = ("-is_default", "-is_active", "-id")
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_aiprov_ws_active"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.plugin_type})"


class WorkspaceAiSettings(models.Model):
    """Workspace-level configuration for scenario routing, 5-layer context assembly, redaction & auto-triage policy."""

    workspace = models.OneToOneField(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="ai_settings",
        verbose_name="所属空间",
    )
    # Scenario Routing (Primary + Fallback + Custom Prompt)
    alert_primary_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_alert_primary",
        verbose_name="实时告警研判主模型",
    )
    alert_fallback_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_alert_fallback",
        verbose_name="实时告警研判备用模型",
    )
    alert_system_prompt = models.TextField(blank=True, default="", verbose_name="实时告警自定义提示词")

    incident_primary_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_incident_primary",
        verbose_name="故障根因研判主模型",
    )
    incident_fallback_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_incident_fallback",
        verbose_name="故障根因研判备用模型",
    )
    incident_system_prompt = models.TextField(blank=True, default="", verbose_name="故障研判自定义提示词")

    postmortem_primary_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_postmortem_primary",
        verbose_name="复盘生成主模型",
    )
    postmortem_fallback_provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="as_postmortem_fallback",
        verbose_name="复盘生成备用模型",
    )
    postmortem_system_prompt = models.TextField(blank=True, default="", verbose_name="复盘生成自定义提示词")

    # Incident Title Naming Convention (user-configurable for consistent AI title suggestions)
    incident_title_style = models.TextField(
        blank=True,
        default="",
        verbose_name="工单标题统一命名风格规范",
    )
    auto_apply_suggested_title = models.BooleanField(
        default=False,
        verbose_name="AI 研判完成后自动应用建议工单标题",
    )

    # Context Engineering Toggles & Budgets
    include_raw_events = models.BooleanField(default=True, verbose_name="注入 L1 原始监控报文")
    max_raw_event_chars = models.PositiveIntegerField(default=2000, verbose_name="原始报文最大字符数")
    include_related_alerts = models.BooleanField(default=True, verbose_name="注入 L2 同主机/同服务并发告警")
    related_alerts_window_minutes = models.PositiveIntegerField(default=30, verbose_name="同域告警回溯窗口(分钟)")
    related_alerts_limit = models.PositiveSmallIntegerField(default=10, verbose_name="同域告警最多条数")
    related_alerts_match_keys = models.JSONField(
        default=default_related_alerts_match_keys, blank=True, verbose_name="同域告警关联键"
    )
    include_correlated_changes = models.BooleanField(default=True, verbose_name="注入 L3 关联变更事件")
    correlated_changes_limit = models.PositiveSmallIntegerField(default=5, verbose_name="关联变更最多条数")
    include_similar_incidents = models.BooleanField(default=True, verbose_name="注入 L3 历史相似故障与复盘")
    similar_incidents_limit = models.PositiveSmallIntegerField(default=3, verbose_name="相似故障最多条数")
    include_runbooks = models.BooleanField(default=True, verbose_name="注入 L4 命中排查手册 (Runbook)")
    max_runbook_chars = models.PositiveIntegerField(default=3000, verbose_name="Runbook 最大字符数")

    # Data Redaction Rules (user-editable list of {name, pattern, replacement, is_active})
    redaction_rules = models.JSONField(
        default=default_redaction_rules, blank=True, verbose_name="出站脱敏正则规则"
    )

    # Optional Automatic Diagnosis Policy (strictly opt-in, default OFF)
    auto_alert_enabled = models.BooleanField(default=False, verbose_name="启用新告警自动 AI 研判")
    auto_alert_matchers = models.JSONField(default=list, blank=True, verbose_name="自动研判告警匹配条件")
    auto_incident_enabled = models.BooleanField(default=False, verbose_name="启用新故障单自动 AI 研判")
    auto_incident_matchers = models.JSONField(default=list, blank=True, verbose_name="自动研判故障匹配条件")
    auto_cooldown_minutes = models.PositiveIntegerField(default=30, verbose_name="同目标自动研判冷却(分钟)")
    auto_daily_quota = models.PositiveIntegerField(default=100, verbose_name="空间每日自动研判配额上限")

    # Sprint 9: Controllable Multi-Step SRE Agent Harness (strictly opt-in, default OFF)
    agent_mode_enabled = models.BooleanField(
        default=False,
        verbose_name="启用多步只读 Agent 调查模式",
        help_text="开启后 AI 研判将按步调用只读工具（内置 SRE 工具 + 已审批 MCP/HTTP 工具）自主查数并输出完整轨迹",
    )
    agent_max_steps = models.PositiveSmallIntegerField(default=5, verbose_name="单次调查最大步数")
    agent_max_duration_seconds = models.PositiveSmallIntegerField(default=45, verbose_name="单次调查最大耗时(秒)")
    agent_token_budget = models.PositiveIntegerField(
        default=12000,
        verbose_name="单次调查 Token 预算上限（0 为不限）",
    )
    agent_enabled_builtin_tools = models.JSONField(
        default=default_agent_builtin_tools,
        blank=True,
        verbose_name="启用的内置只读调查工具白名单",
    )

    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_ai_settings",
        verbose_name="最近修改人",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "workspace_ai_settings"
        verbose_name = "空间 AI 研判策略配置"
        verbose_name_plural = verbose_name


class Runbook(models.Model):
    """Matcher-bound SRE troubleshooting Runbook / SOP card displayed to responders and injected into AI context."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="runbooks",
        verbose_name="所属空间",
    )
    title = models.CharField(max_length=255, verbose_name="排查手册标题")
    description = models.TextField(blank=True, default="", verbose_name="适用场景摘要")
    category = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="分类")
    matchers = models.JSONField(default=list, blank=True, verbose_name="自动匹配条件")
    content_markdown = models.TextField(blank=True, default="", verbose_name="排查与止血步骤 (Markdown)")
    external_url = models.CharField(max_length=1024, blank=True, default="", verbose_name="外部知识库链接")
    priority = models.IntegerField(default=100, db_index=True, verbose_name="优先级（越小越靠前）")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_runbooks",
        verbose_name="创建人",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_runbooks",
        verbose_name="修改人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_runbooks"
        verbose_name = "故障排查手册 (Runbook)"
        verbose_name_plural = verbose_name
        ordering = ("priority", "-updated_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "is_active", "priority"], name="idx_rb_ws_act_prio"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.title[:50]}"


class AiDiagnosisRun(models.Model):
    """Persistent, auditable AI diagnosis execution record linked to an Alert or Incident."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="ai_diagnosis_runs",
        verbose_name="所属空间",
    )
    target_type = models.CharField(
        max_length=16, choices=AiTargetType.choices, db_index=True, verbose_name="研判对象类型"
    )
    alert = models.ForeignKey(
        "alerts.Alert",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="ai_diagnosis_runs",
        verbose_name="关联实时告警",
    )
    incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="ai_diagnosis_runs",
        verbose_name="关联故障单",
    )
    scenario = models.CharField(
        max_length=32,
        choices=AiScenario.choices,
        default=AiScenario.ALERT_TRIAGE,
        db_index=True,
        verbose_name="研判场景",
    )
    trigger_mode = models.CharField(
        max_length=16,
        choices=AiTriggerMode.choices,
        default=AiTriggerMode.MANUAL,
        db_index=True,
        verbose_name="触发方式",
    )
    trigger_source = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        verbose_name="触发来源标识",
    )
    trigger_rule_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        verbose_name="触发规则 ID",
    )
    trigger_rule_name = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name="触发规则名称快照",
    )
    skip_reason = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="跳过原因（配额/冷却/前置校验）",
    )
    status = models.CharField(
        max_length=16,
        choices=AiRunStatus.choices,
        default=AiRunStatus.PENDING,
        db_index=True,
        verbose_name="执行状态",
    )
    provider = models.ForeignKey(
        AiProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="diagnosis_runs",
        verbose_name="执行的 AI 提供方",
    )
    provider_name = models.CharField(max_length=128, blank=True, default="", verbose_name="提供方名称快照")
    plugin_type = models.CharField(max_length=64, blank=True, default="", verbose_name="插件类型快照")
    model_name = models.CharField(max_length=128, blank=True, default="", verbose_name="实际模型标识")
    used_fallback = models.BooleanField(default=False, verbose_name="是否触发备用降级")
    redacted_count = models.PositiveIntegerField(default=0, verbose_name="出站脱敏命中次数")
    context_snapshot = models.JSONField(default=dict, blank=True, verbose_name="脱敏后的上下文快照（可审计）")
    context_stats = models.JSONField(default=dict, blank=True, verbose_name="上下文统计摘要")
    suggested_title = models.CharField(
        max_length=255, blank=True, default="", verbose_name="AI 建议工单标题"
    )
    output_markdown = models.TextField(blank=True, default="", verbose_name="AI 研判结论 (Markdown)")
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="edited_ai_diagnosis_runs",
        verbose_name="人工修订人",
    )
    edited_at = models.DateTimeField(null=True, blank=True, verbose_name="人工修订时间")
    usage_json = models.JSONField(default=dict, blank=True, verbose_name="Token 消耗统计")
    agent_mode = models.BooleanField(default=False, db_index=True, verbose_name="是否启用 Agent 多步调查")
    tool_trace_json = models.JSONField(default=list, blank=True, verbose_name="Agent 工具调用轨迹")
    tool_steps_count = models.PositiveSmallIntegerField(default=0, verbose_name="工具调用步数")
    latency_ms = models.IntegerField(null=True, blank=True, verbose_name="耗时(ms)")
    error_msg = models.TextField(blank=True, default="", verbose_name="错误信息")
    feedback = models.CharField(
        max_length=16, choices=AiFeedback.choices, blank=True, default="", verbose_name="人工反馈"
    )
    feedback_note = models.TextField(blank=True, default="", verbose_name="纠偏或补充意见")
    adopted_at = models.DateTimeField(null=True, blank=True, verbose_name="采纳写入时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ai_diagnosis_runs",
        verbose_name="触发人",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "ai_diagnosis_runs"
        verbose_name = "AI 研判记录"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "target_type", "created_at"], name="idx_airun_ws_tt_ct"),
            models.Index(fields=["alert", "created_at"], name="idx_airun_alert_ct"),
            models.Index(fields=["incident", "created_at"], name="idx_airun_inc_ct"),
        ]

    def __str__(self) -> str:
        return f"AiRun#{self.id} [{self.target_type}/{self.status}] {self.provider_name}"


class AgentToolSourceType(models.TextChoices):
    MCP_HTTP = "mcp_http", "MCP Server (Streamable HTTP / SSE)"
    HTTP_READONLY = "http_readonly", "自定义只读 HTTP 工具"


class AgentToolSource(models.Model):
    """Workspace-scoped external read-only Agent Tool or MCP Server with strict tool whitelisting."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="agent_tool_sources",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="工具源 / MCP 名称")
    description = models.TextField(blank=True, default="", verbose_name="用途说明")
    source_type = models.CharField(
        max_length=24,
        choices=AgentToolSourceType.choices,
        default=AgentToolSourceType.MCP_HTTP,
        db_index=True,
        verbose_name="接入协议类型",
    )
    endpoint_url = models.CharField(max_length=1024, verbose_name="服务 / 接口 URL")
    config = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="鉴权与协议配置（敏感凭证 Fernet 加密）",
        help_text="支持 authorization / api_key / headers / method(GET|POST) / tool_name / tool_description / parameters_schema / response_jmespath",
    )
    discovered_tools = models.JSONField(
        default=list,
        blank=True,
        verbose_name="已发现工具清单",
    )
    allowed_tool_names = models.JSONField(
        default=list,
        blank=True,
        verbose_name="管理员批准的只读工具白名单",
        help_text="仅白名单内的只读工具允许被 Agent 调用，严禁未审批工具隐式放行",
    )
    timeout_seconds = models.PositiveSmallIntegerField(default=15, verbose_name="单次调用超时(秒)")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    last_discovered_at = models.DateTimeField(null=True, blank=True, verbose_name="最近工具发现时间")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_agent_tool_sources",
        verbose_name="创建人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_agent_tool_sources"
        verbose_name = "Agent 外部只读工具与 MCP Server"
        verbose_name_plural = verbose_name
        ordering = ("-is_active", "-id")
        indexes = [
            models.Index(fields=["workspace", "is_active"], name="idx_agtool_ws_act"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.source_type})"
