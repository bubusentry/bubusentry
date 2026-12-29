"""Visual Event Orchestration & Workflow models (Vue Flow canvas + executable DAG steps + execution audit)."""
from __future__ import annotations

from django.conf import settings
from django.db import models


class WorkflowTriggerEvent(models.TextChoices):
    ALERT_INGESTED = "alert.ingested", "告警入库"
    INCIDENT_CREATED = "incident.created", "故障创建"
    INCIDENT_ACKNOWLEDGED = "incident.acknowledged", "故障认领"
    INCIDENT_RESOLVED = "incident.resolved", "故障解决"
    INCIDENT_ESCALATED = "incident.escalated", "故障升级"


class WorkflowExecutionStatus(models.TextChoices):
    PENDING = "pending", "待异步执行"
    RUNNING = "running", "执行中"
    NEEDS_REVIEW = "needs_review", "待人工核对"
    SUCCEEDED = "succeeded", "成功"
    PARTIAL = "partial", "部分成功"
    FAILED = "failed", "失败"
    SKIPPED = "skipped", "未命中"


WORKFLOW_ACTION_CATALOG: list[dict] = [
    {
        "type": "set_severity",
        "label": "调整严重级别",
        "category": "字段变换",
        "execution_phase": "inline",
        "desc": "动态提升或调整告警 / 故障单的严重级别（P0~P4）",
        "triggers": [
            "alert.ingested",
            "incident.created",
            "incident.acknowledged",
            "incident.escalated",
        ],
        "config_fields": [
            {"key": "severity", "label": "目标级别", "type": "select", "options": ["P0", "P1", "P2", "P3", "P4"]},
        ],
    },
    {
        "type": "set_labels",
        "label": "写入 / 覆盖标签",
        "category": "字段变换",
        "execution_phase": "inline",
        "desc": "向告警或故障单写入自定义业务标签（自动同步倒排索引）",
        "triggers": [
            "alert.ingested",
            "incident.created",
            "incident.acknowledged",
            "incident.resolved",
            "incident.escalated",
        ],
        "config_fields": [
            {"key": "labels", "label": "标签键值对 (JSON)", "type": "kv"},
        ],
    },
    {
        "type": "assign_owner",
        "label": "自动指派负责人 / 团队",
        "category": "协同处置",
        "execution_phase": "deferred",
        "desc": "将故障单指派给指定的团队或值班成员并写入时间线",
        "triggers": ["incident.created", "incident.acknowledged", "incident.escalated"],
        "config_fields": [
            {"key": "team_id", "label": "目标团队", "type": "team"},
            {"key": "user_id", "label": "目标负责人", "type": "user"},
            {"key": "comment", "label": "指派说明", "type": "text"},
        ],
    },
    {
        "type": "launch_warroom",
        "label": "自动拉起故障作战室",
        "category": "协同处置",
        "execution_phase": "deferred",
        "desc": "为故障单拉起专属 IM 作战室并推送开场指令卡片",
        "triggers": ["incident.created", "incident.escalated"],
        "config_fields": [
            {"key": "channel_id", "label": "IM 通知渠道", "type": "channel"},
            {"key": "chat_name", "label": "自定义群名（可选）", "type": "text"},
        ],
    },
    {
        "type": "trigger_ai_diagnosis",
        "label": "触发 AI 智能研判",
        "category": "AI 自动化",
        "execution_phase": "deferred",
        "desc": "按空间共享配额与冷却调用已配置 AI 模型执行研判并持久化留痕",
        "triggers": ["alert.ingested", "incident.created", "incident.escalated"],
        "config_fields": [
            {"key": "provider_id", "label": "AI 模型实例（留空取默认）", "type": "ai_provider"},
        ],
    },
    {
        "type": "dispatch_outbound",
        "label": "触发出站连接器（Jira/CI/Webhook）",
        "category": "生态联动",
        "execution_phase": "deferred",
        "desc": "调用已配置的出站生态连接器建单、触发流水线或回推第三方系统",
        "triggers": [
            "alert.ingested",
            "incident.created",
            "incident.acknowledged",
            "incident.resolved",
            "incident.escalated",
        ],
        "config_fields": [
            {"key": "connector_id", "label": "出站连接器", "type": "outbound_connector"},
        ],
    },
    {
        "type": "create_status_draft",
        "label": "生成状态页脱敏通报草稿",
        "category": "对外通报",
        "execution_phase": "deferred",
        "desc": "在指定状态页自动生成一条未发布的脱敏通报草稿（绝不未经人工确认直接对外发布）",
        "triggers": ["incident.created", "incident.escalated", "incident.resolved"],
        "config_fields": [
            {"key": "status_page_id", "label": "目标状态页", "type": "status_page"},
            {"key": "use_ai_polish", "label": "启用 AI 脱敏润色", "type": "boolean"},
            {"key": "title_template", "label": "草稿标题模板（关闭 AI 时必填）", "type": "text"},
            {"key": "message_template", "label": "草稿正文模板（关闭 AI 时必填）", "type": "textarea"},
            {
                "key": "impact",
                "label": "影响等级（关闭 AI 时必填）",
                "type": "select",
                "options": ["minor", "major", "critical", "maintenance"],
            },
        ],
    },
    {
        "type": "send_notification",
        "label": "发送补充 IM / 通知消息",
        "category": "协同处置",
        "execution_phase": "deferred",
        "desc": "向指定通知渠道发送自定义消息或故障播报",
        "triggers": [
            "alert.ingested",
            "incident.created",
            "incident.acknowledged",
            "incident.resolved",
            "incident.escalated",
        ],
        "config_fields": [
            {"key": "channel_id", "label": "通知渠道", "type": "channel"},
            {"key": "message", "label": "自定义播报内容（可选）", "type": "textarea"},
        ],
    },
]

INLINE_MUTATION_ACTION_TYPES = frozenset(
    item["type"] for item in WORKFLOW_ACTION_CATALOG if item.get("execution_phase") == "inline"
)
ACTION_LABEL_MAP: dict[str, str] = {item["type"]: item["label"] for item in WORKFLOW_ACTION_CATALOG}
VALID_WORKFLOW_ACTION_TYPES = {item["type"] for item in WORKFLOW_ACTION_CATALOG}
ACTION_ALLOWED_TRIGGERS: dict[str, frozenset[str]] = {
    item["type"]: frozenset(item.get("triggers") or ()) for item in WORKFLOW_ACTION_CATALOG
}


def normalize_explicit_steps(raw_steps: list | None) -> tuple[list[dict], list[str]]:
    """
    Normalize and validate an explicit ordered action list (`steps_json`).
    Execution order is strictly determined by array index — never by UI coordinates.
    Returns `(normalized_steps, errors)`.
    """
    if raw_steps is None:
        return [], []
    if not isinstance(raw_steps, list):
        return [], ["动作步骤 (steps_json) 必须是数组。"]

    normalized: list[dict] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for idx, st in enumerate(raw_steps):
        if not isinstance(st, dict):
            errors.append(f"第 {idx + 1} 步必须是对象。")
            continue
        atype = str(st.get("type") or "").strip()
        if atype not in VALID_WORKFLOW_ACTION_TYPES:
            errors.append(f"第 {idx + 1} 步动作类型「{atype}」无效。")
            continue
        raw_id = str(st.get("id") or "").strip()[:64]
        if not raw_id or raw_id in seen_ids:
            raw_id = f"step_{idx + 1}_{atype}"[:64]
            while raw_id in seen_ids:
                raw_id = f"{raw_id}_{idx + 1}"[:64]
        seen_ids.add(raw_id)
        cfg = st.get("config")
        if cfg is None:
            cfg = {}
        elif not isinstance(cfg, dict):
            errors.append(f"第 {idx + 1} 步配置 (config) 必须是对象。")
            continue
        name = str(st.get("name") or ACTION_LABEL_MAP.get(atype) or atype).strip()[:80]
        normalized.append(
            {
                "id": raw_id,
                "type": atype,
                "name": name,
                "config": cfg,
                "continue_on_error": bool(st.get("continue_on_error", True)),
            }
        )
    return normalized, errors


def build_execution_plan(steps: list[dict] | None) -> list[dict]:
    """
    Compute the exact runtime phase (`inline` vs `deferred`) for each step in explicit order.
    Leading `set_severity`/`set_labels` steps mutate in-transaction; from the first external/collaborative
    step onward, ALL remaining steps execute asynchronously post-commit in order to preserve context semantics.
    """
    plan: list[dict] = []
    deferred_started = False
    for idx, st in enumerate(steps or []):
        if not isinstance(st, dict):
            continue
        atype = str(st.get("type") or "").strip()
        if not deferred_started and atype not in INLINE_MUTATION_ACTION_TYPES:
            deferred_started = True
        phase = "deferred" if deferred_started else "inline"
        plan.append(
            {
                "index": idx + 1,
                "id": str(st.get("id") or f"step_{idx + 1}"),
                "type": atype,
                "name": str(st.get("name") or ACTION_LABEL_MAP.get(atype) or atype),
                "phase": phase,
                "phase_label": "事务内同步" if phase == "inline" else "提交后异步",
                "continue_on_error": bool(st.get("continue_on_error", True)),
            }
        )
    return plan


def validate_steps_for_trigger(trigger_event: str, steps: list[dict]) -> list[str]:
    """Validate that every workflow step action type exists and is admissible for `trigger_event`."""
    errors: list[str] = []
    for idx, st in enumerate(steps or []):
        if not isinstance(st, dict):
            errors.append(f"第 {idx + 1} 步必须是对象。")
            continue
        atype = str(st.get("type") or "").strip()
        if atype not in VALID_WORKFLOW_ACTION_TYPES:
            errors.append(f"第 {idx + 1} 步动作类型「{atype}」无效。")
            continue
        allowed = ACTION_ALLOWED_TRIGGERS.get(atype)
        if allowed is not None and trigger_event and trigger_event not in allowed:
            errors.append(f"第 {idx + 1} 步动作「{atype}」不支持触发事件「{trigger_event}」。")
    return errors


class EventWorkflow(models.Model):
    """Visual event orchestration workflow configured via Vue Flow canvas."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="event_workflows",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="工作流名称")
    description = models.TextField(blank=True, default="", verbose_name="说明")
    trigger_event = models.CharField(
        max_length=32,
        choices=WorkflowTriggerEvent.choices,
        default=WorkflowTriggerEvent.INCIDENT_CREATED,
        db_index=True,
        verbose_name="触发事件",
    )
    priority = models.PositiveIntegerField(default=100, db_index=True, verbose_name="优先级（越小越先执行）")
    match_all = models.BooleanField(default=False, verbose_name="显式匹配全部对象")
    matchers = models.JSONField(default=list, blank=True, verbose_name="触发匹配条件")
    nodes_json = models.JSONField(default=list, blank=True, verbose_name="Vue Flow 节点画布数据")
    edges_json = models.JSONField(default=list, blank=True, verbose_name="Vue Flow 连线数据")
    steps_json = models.JSONField(default=list, blank=True, verbose_name="编译后可执行动作步骤")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_event_workflows",
        verbose_name="创建人",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_event_workflows",
        verbose_name="最后修改人",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "event_workflows"
        verbose_name = "事件编排工作流"
        verbose_name_plural = verbose_name
        ordering = ("priority", "id")
        indexes = [
            models.Index(fields=["workspace", "trigger_event", "is_active"], name="idx_wf_ws_trig_act"),
        ]

    def __str__(self) -> str:
        return f"[{self.workspace_id}] {self.name} ({self.trigger_event})"


class WorkflowExecutionLog(models.Model):
    """Per-run execution audit log for real runs & online Dry-Run simulations."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="workflow_execution_logs",
        verbose_name="所属空间",
    )
    workflow = models.ForeignKey(
        EventWorkflow,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="execution_logs",
        verbose_name="所属工作流",
    )
    workflow_name = models.CharField(max_length=128, blank=True, default="", verbose_name="工作流名称快照")
    trigger_event = models.CharField(max_length=32, db_index=True, verbose_name="触发事件")
    target_type = models.CharField(max_length=24, default="incident", verbose_name="目标类型")
    target_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True, verbose_name="目标 ID")
    target_label = models.CharField(max_length=200, blank=True, default="", verbose_name="目标摘要")
    is_dry_run = models.BooleanField(default=False, db_index=True, verbose_name="是否演练(Dry-Run)")
    matched = models.BooleanField(default=True, verbose_name="是否命中条件")
    status = models.CharField(
        max_length=16,
        choices=WorkflowExecutionStatus.choices,
        default=WorkflowExecutionStatus.SUCCEEDED,
        db_index=True,
        verbose_name="执行状态",
    )
    step_results_json = models.JSONField(default=list, blank=True, verbose_name="各步骤执行轨迹")
    pending_steps_json = models.JSONField(default=list, blank=True, verbose_name="待提交后异步执行的步骤")
    in_flight_step_json = models.JSONField(
        null=True,
        blank=True,
        verbose_name="当前外呼在途步骤快照（含稳定幂等键，用于崩溃核对）",
    )
    dedup_key = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="触发去重键")
    context_meta_json = models.JSONField(default=dict, blank=True, verbose_name="异步执行上下文元数据")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="异步执行租约过期时间")
    lease_token = models.CharField(max_length=64, blank=True, default="", verbose_name="当前执行租约令牌")
    attempt_count = models.PositiveIntegerField(default=0, verbose_name="异步执行总尝试次数")
    step_attempt_count = models.PositiveIntegerField(default=0, verbose_name="当前步骤/核对代次尝试次数")
    review_version = models.PositiveIntegerField(default=0, verbose_name="待人工核对版本号")
    duration_ms = models.PositiveIntegerField(default=0, verbose_name="总耗时(ms)")
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_workflow_logs",
        verbose_name="触发人",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "workflow_execution_logs"
        verbose_name = "工作流执行日志"
        verbose_name_plural = verbose_name
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=["workspace", "created_at"], name="idx_wflog_ws_created"),
            models.Index(fields=["workflow", "created_at"], name="idx_wflog_wf_created"),
            models.Index(fields=["status", "lease_expires_at"], name="idx_wflog_status_lease"),
        ]
