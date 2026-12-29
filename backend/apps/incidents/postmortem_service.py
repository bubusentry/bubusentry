"""Sprint 8.3 (ENH-005): Post-mortem Multi-Model AI Drafting, Action Item Extraction & Escalation Reminder Engine."""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.aiops.crypto import decrypt_provider_config
from apps.aiops.engine import (
    apply_redaction,
    create_and_run_diagnosis,
    get_or_build_ai_settings,
    resolve_provider_chain,
)
from apps.aiops.models import AiScenario, AiTargetType
from apps.aiops.plugins.registry import ai_provider_registry
from apps.notifications.dispatcher import dispatch_channel_notification

from .insights import analyze_incident_with_ai, get_or_build_insight_config
from .models import (
    ActionItemPriority,
    ActionItemStatus,
    IncidentPostmortem,
    IncidentTimeline,
    PostmortemActionItem,
    PostmortemStatus,
    TimelineActorType,
    TimelineEventType,
    default_action_overdue_policy,
)

logger = logging.getLogger(__name__)
Users = get_user_model()

SUGGEST_ACTIONS_SYSTEM_PROMPT = (
    "你是资深 SRE 故障复盘与工程效能专家。请基于提供的故障复盘报告（标题、定级、根因分类、业务影响、根因分析、恢复措施与经验教训），"
    "提炼 3~6 条具体、可执行、可验收的工程改进项（Action Items）。\n"
    "必须严格输出合法 JSON 数组（不要输出多余解释），每个元素包含以下字段：\n"
    '- "title": 简明改进项标题（35字以内）\n'
    '- "description": 具体实施方案与验收标准（1~3句）\n'
    '- "category": 必须是以下之一：代码修复 / 发布卡点 / 监控补齐 / 架构加固 / 容量扩容 / 应急预案\n'
    '- "priority": P0 / P1 / P2 / P3\n'
    '- "suggested_due_days": 建议从今天起多少天内完成（整数 1~30）'
)

CATEGORY_HEURISTIC_TEMPLATES: dict[str, list[dict[str, Any]]] = {
    "代码发布缺陷": [
        {"title": "补齐故障路径单元测试与灰度发布检查项", "category": "发布卡点", "priority": "P1", "suggested_due_days": 7, "description": "针对本次缺陷补充自动化回归用例，并在 CI/CD 流水线增加灰度验证卡点。"},
        {"title": "修复核心缺陷并固化代码评审 Checklist", "category": "代码修复", "priority": "P0", "suggested_due_days": 3, "description": "彻底修复触发故障的代码逻辑缺陷，避免同类边界条件回归。"},
    ],
    "配置变更失误": [
        {"title": "配置变更纳入 GitOps 双人审批与语法预检", "category": "发布卡点", "priority": "P1", "suggested_due_days": 7, "description": "建立配置中心变更前自动化校验与回滚演练机制。"},
    ],
    "数据库/慢查询": [
        {"title": "优化问题 SQL 索引并增设慢查询阈值告警", "category": "架构加固", "priority": "P1", "suggested_due_days": 5, "description": "补充核心表缺失索引或拆分大事务，对连接池与慢查询增加前置预警。"},
    ],
    "容量/资源瓶颈": [
        {"title": "梳理容量水位基线并配置弹性扩缩容策略", "category": "容量扩容", "priority": "P1", "suggested_due_days": 7, "description": "核查 CPU/内存/磁盘/连接数水位，配置 HPA 或容量预警阈值。"},
    ],
    "监控/告警盲区": [
        {"title": "补齐黄金指标监控与关键告警覆盖", "category": "监控补齐", "priority": "P1", "suggested_due_days": 5, "description": "针对本次未能及时发现的故障信号补齐核心告警与 Runbook。"},
    ],
}

VALID_CATEGORIES = ("代码修复", "发布卡点", "监控补齐", "架构加固", "容量扩容", "应急预案")
VALID_PRIORITIES = ("P0", "P1", "P2", "P3")


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return []
    fence = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("[")
        end = text.rfind("]")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _sanitize_suggested_actions(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = timezone.localdate()
    cleaned: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for item in raw_items:
        title = str(item.get("title") or "").strip()[:200]
        if not title or title.lower() in seen_titles:
            continue
        seen_titles.add(title.lower())
        cat = str(item.get("category") or "架构加固").strip()
        if cat not in VALID_CATEGORIES:
            cat = "架构加固"
        prio = str(item.get("priority") or "P1").strip().upper()
        if prio not in VALID_PRIORITIES:
            prio = "P1"
        try:
            due_days = max(1, min(60, int(item.get("suggested_due_days") or 7)))
        except (TypeError, ValueError):
            due_days = 7
        cleaned.append(
            {
                "title": title,
                "description": str(item.get("description") or "").strip()[:1000],
                "category": cat,
                "priority": prio,
                "suggested_due_days": due_days,
                "due_date": (today + timedelta(days=due_days)).isoformat(),
            }
        )
    return cleaned[:10]


def _heuristic_extract_actions(pm: IncidentPostmortem) -> list[dict[str, Any]]:
    """Deterministic fallback when workspace has no AI provider configured."""
    raw_items: list[dict[str, Any]] = []
    # 1. Extract explicit Markdown task list items `- [ ] ...` from lessons/root_cause/resolution
    combined_md = "\n".join([pm.lessons_learned or "", pm.root_cause or "", pm.resolution_steps or ""])
    for match in re.finditer(r"^\s*[-*]\s*\[\s*\]\s*(.+)$", combined_md, re.MULTILINE):
        line = match.group(1).strip()
        if line:
            raw_items.append(
                {
                    "title": line[:120],
                    "description": f"从复盘正文待办项自动提取：{line}",
                    "category": "架构加固",
                    "priority": "P1" if pm.severity in ("P0", "P1") else "P2",
                    "suggested_due_days": 5 if pm.severity in ("P0", "P1") else 10,
                }
            )

    # 2. Root cause category templates
    cat_items = CATEGORY_HEURISTIC_TEMPLATES.get((pm.root_cause_category or "").strip(), [])
    raw_items.extend(cat_items)

    # 3. Ensure at least basic SRE follow-up items if report is sparse
    if not raw_items:
        raw_items.extend(
            [
                {
                    "title": f"补齐「{pm.title[:30]}」监控告警与 Runbook 排查手册",
                    "description": "将本次故障根因与止血步骤沉淀为 BubuSentry Runbook，缩短下次 MTTR。",
                    "category": "监控补齐",
                    "priority": "P1",
                    "suggested_due_days": 7,
                },
                {
                    "title": f"针对「{pm.title[:30]}」制定根治与防复发方案",
                    "description": "评审本次故障单点风险，完成代码/架构加固并验收闭环。",
                    "category": "架构加固",
                    "priority": "P1" if pm.severity in ("P0", "P1") else "P2",
                    "suggested_due_days": 14,
                },
            ]
        )

    return _sanitize_suggested_actions(raw_items)


def _invoke_postmortem_llm(
    workspace_id: int,
    *,
    system_prompt: str,
    user_prompt: str,
    provider_id: int | None = None,
    incident=None,
) -> tuple[str, str, str] | None:
    """Invoke workspace's unified AI engine with primary->fallback failover, redaction & AiDiagnosisRun audit."""
    from apps.aiops.engine import invoke_ai_text

    res = invoke_ai_text(
        workspace_id,
        scenario=AiScenario.POSTMORTEM_DRAFT,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        context={"scenario": AiScenario.POSTMORTEM_DRAFT, "sub_scenario": "suggest_postmortem_actions"},
        provider_id=provider_id,
        audit_incident=incident,
        audit_scenario=AiScenario.POSTMORTEM_DRAFT,
    )
    if res is None:
        return None
    return res["content"], res["provider_name"], res["model_name"]


def generate_ai_postmortem_draft(
    pm: IncidentPostmortem, *, provider_id: int | None = None, actor=None
) -> dict[str, Any]:
    """Generate AI post-mortem draft using unified multi-model AiProvider (falling back to legacy InsightConfig)."""
    providers = resolve_provider_chain(
        pm.workspace_id, AiScenario.POSTMORTEM_DRAFT, explicit_provider_id=provider_id
    )

    if providers:
        run = create_and_run_diagnosis(
            workspace_id=pm.workspace_id,
            target_type=AiTargetType.INCIDENT,
            incident=pm.incident,
            scenario=AiScenario.POSTMORTEM_DRAFT,
            provider_id=provider_id,
            actor=actor,
            async_mode=False,
        )
        if run.status == "succeeded" and run.output_markdown:
            return {
                "content": run.output_markdown,
                "model": run.model_name,
                "provider_name": run.provider_name,
                "run_id": run.id,
                "usage": run.usage_json or {},
                "latency_ms": run.latency_ms,
                "source": "aiops_provider",
            }
        raise ValueError(run.error_msg or "AI 复盘草稿生成失败，请检查模型配置。")

    # Smooth fallback to legacy Sprint 6 WorkspaceInsightConfig if configured
    legacy = analyze_incident_with_ai(pm.incident, mode="postmortem_draft")
    legacy["source"] = "legacy_insight_config"
    return legacy


def suggest_postmortem_actions(pm: IncidentPostmortem, *, provider_id: int | None = None) -> dict[str, Any]:
    """Extract structured remediation action item suggestions from a post-mortem (AI-first with heuristic fallback)."""
    user_prompt = "\n".join(
        [
            f"# 故障复盘报告",
            f"- 标题：{pm.title}",
            f"- 故障单号：{pm.incident.incident_no} | 故障定级：{pm.severity}",
            f"- 根因分类：{pm.root_cause_category or '未分类'}",
            f"\n## 业务影响摘要\n{pm.impact_summary or '（空）'}",
            f"\n## 根因分析\n{pm.root_cause or '（空）'}",
            f"\n## 止血与恢复措施\n{pm.resolution_steps or '（空）'}",
            f"\n## 经验教训与反思\n{pm.lessons_learned or '（空）'}",
        ]
    )

    ai_error = ""
    try:
        llm_res = _invoke_postmortem_llm(
            pm.workspace_id,
            system_prompt=SUGGEST_ACTIONS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            provider_id=provider_id,
            incident=pm.incident,
        )
        if llm_res is not None:
            content, provider_name, model_name = llm_res
            parsed = _extract_json_array(content)
            suggestions = _sanitize_suggested_actions(parsed)
            if suggestions:
                return {
                    "source": "ai",
                    "provider_name": provider_name,
                    "model": model_name,
                    "suggestions": suggestions,
                    "warning": "",
                }
            ai_error = "AI 返回格式非结构化列表，已自动切换为规则提取兜底。"
    except Exception as exc:
        ai_error = f"AI 提炼失败（{exc}），已自动切换为规则提取兜底。"

    return {
        "source": "heuristic",
        "provider_name": "",
        "model": "",
        "suggestions": _heuristic_extract_actions(pm),
        "warning": ai_error,
    }


def resolve_effective_escalation_chain(item: PostmortemActionItem, cfg=None) -> list[int]:
    """Return ordered supervisor user IDs `[L2_uid, L3_uid, ...]` (item override > workspace default)."""
    raw = item.escalation_chain if item.escalation_chain else None
    if not raw:
        cfg = cfg or get_or_build_insight_config(item.workspace_id)
        raw = cfg.action_default_escalation_chain or []
    result: list[int] = []
    for uid in raw:
        try:
            iv = int(uid)
            if iv > 0 and iv not in result and iv != item.assignee_id:
                result.append(iv)
        except (TypeError, ValueError):
            continue
    return result


def _resolve_target_users_for_level(item: PostmortemActionItem, level: int, cfg=None) -> list:
    """
    level 1: L1 assignee (user, team members, or dept members)
    level 2: L1 targets + L2 supervisor (index 0)
    level >= 3: L1 targets + all supervisors up to index level-2 (L2 + L3)
    """
    from apps.workspace.org_resolver import resolve_team_effective_users, resolve_users_by_dept_ids

    ordered_users: list = []
    seen_ids: set[int] = set()

    def _add(u):
        if u and getattr(u, "is_active", True) and u.id not in seen_ids:
            seen_ids.add(u.id)
            ordered_users.append(u)

    if item.assignee_id:
        _add(item.assignee)
    if item.assignee_team_id and item.assignee_team:
        if item.assignee_team.workspace_id == item.workspace_id:
            for u in resolve_team_effective_users(item.assignee_team):
                _add(u)
        else:
            logger.warning(
                "Skipping cross-workspace assignee_team=%s (ws=%s) on PostmortemActionItem=%s (ws=%s)",
                item.assignee_team_id,
                item.assignee_team.workspace_id,
                item.id,
                item.workspace_id,
            )
    if item.assignee_dept_id:
        for u in resolve_users_by_dept_ids([item.assignee_dept_id], include_children=True):
            _add(u)

    chain = resolve_effective_escalation_chain(item, cfg=cfg)
    if level >= 2 and chain:
        take = chain[: max(1, level - 1)]
        user_map = {u.id: u for u in Users.objects.filter(id__in=take, is_active=True)}
        for uid in take:
            _add(user_map.get(uid))

    return ordered_users


def dispatch_action_item_reminder(
    item: PostmortemActionItem,
    *,
    event_kind: str = "manual_remind",
    escalation_level: int = 1,
    extra_note: str = "",
    actor=None,
    cfg=None,
) -> dict[str, Any]:
    """Send IM/Webhook/Email reminder for a PostmortemActionItem via configured NotificationChannel."""
    cfg = cfg or get_or_build_insight_config(item.workspace_id)
    channel = cfg.action_reminder_channel
    if not channel or not channel.is_active:
        raise ValueError("当前协作空间尚未配置或启用「复盘改进项催办通知通道」，请先在改进项催办策略中选择通知通道。")

    recipients = _resolve_target_users_for_level(item, escalation_level, cfg=cfg)
    today = timezone.localdate()
    overdue_days = (today - item.due_date).days if item.due_date and today > item.due_date else 0
    assignee_parts: list[str] = []
    if item.assignee:
        assignee_parts.append(getattr(item.assignee, "name", "") or item.assignee.username)
    if item.assignee_team and item.assignee_team.workspace_id == item.workspace_id:
        assignee_parts.append(f"团队:{item.assignee_team.name}")
    if item.assignee_dept:
        assignee_parts.append(f"部门:{item.assignee_dept.name}")
    assignee_name = " · ".join(assignee_parts) or "未指派"
    actor_name = (getattr(actor, "name", "") or actor.username) if actor else "BubuSentry 督办巡检"
    recipient_names = ", ".join((getattr(u, "name", "") or u.username) for u in recipients) or assignee_name

    kind_title_map = {
        "assigned": "📋 复盘改进项指派通知",
        "due_soon": "⏰ 复盘改进项即将到期提醒",
        "overdue_l2": "🚨 复盘改进项逾期升级督办（L2 组长介入）",
        "overdue_l3": "🔥 复盘改进项严重逾期升级督办（L3 主管介入）",
        "overdue_digest": "📌 复盘改进项逾期周期提醒",
        "manual_remind": "🔔 复盘改进项人工催办提醒",
    }
    from application.url_utils import build_web_url

    heading = kind_title_map.get(event_kind, "🔔 复盘改进项提醒")
    due_str = item.due_date.isoformat() if item.due_date else "未设定"
    overdue_hint = f"（已逾期 {overdue_days} 天）" if overdue_days > 0 else ""

    summary_lines = [
        f"{heading}",
        f"- 改进项：[{item.priority}] {item.title}",
        f"- 关联复盘：{item.postmortem.title} ({item.postmortem.incident.incident_no})",
        f"- 分类/状态：{item.category or '未分类'} / {item.get_status_display()}",
        f"- 主执行人 (L1)：{assignee_name} | 督办触达：{recipient_names}",
        f"- 截止日期：{due_str} {overdue_hint}".strip(),
    ]
    if extra_note:
        summary_lines.append(f"- 督办附言：{extra_note}")

    context = {
        "event_type": f"postmortem_action.{event_kind}",
        "assignee_name": recipient_names,
        "actor_name": actor_name,
        "action_comment": "\n".join(summary_lines),
        "detail_url": build_web_url("/bubusentry/postmortems?tab=actions"),
        "incident": {
            "id": item.postmortem.incident_id,
            "incident_no": item.postmortem.incident.incident_no,
            "title": f"[{heading}] {item.title}",
            "description": "\n".join(summary_lines),
            "severity": item.priority,
            "status": item.status,
            "host": "",
            "alert_count": 0,
            "current_escalation_level": escalation_level,
            "labels": {
                "postmortem_id": str(item.postmortem_id),
                "action_item_id": str(item.id),
                "due_date": due_str,
                "overdue_days": str(overdue_days),
            },
        },
        "action_item": {
            "id": item.id,
            "title": item.title,
            "priority": item.priority,
            "category": item.category,
            "status": item.status,
            "due_date": due_str,
            "overdue_days": overdue_days,
            "assignee_name": assignee_name,
            "recipient_names": recipient_names,
            "escalation_level": escalation_level,
        },
    }

    log = dispatch_channel_notification(
        channel=channel,
        context=context,
        recipients=recipients,
        incident=item.postmortem.incident,
        schedule_retry=True,
    )

    now = timezone.now()
    item.last_reminded_at = now
    item.remind_count = (item.remind_count or 0) + 1
    if escalation_level > (item.current_escalation_level or 0):
        item.current_escalation_level = escalation_level
    item.save(update_fields=["last_reminded_at", "remind_count", "current_escalation_level", "updated_at"])

    delivered_ok = log.status in ("success", "accepted")
    return {
        "sent": delivered_ok,
        "log_id": log.id,
        "status": log.status,
        "recipient": log.recipient,
        "escalation_level": escalation_level,
        "event_kind": event_kind,
        "error": "" if delivered_ok else log.response_body,
    }


def scan_and_remind_action_items(
    *, workspace_id: int | None = None, now=None
) -> dict[str, Any]:
    """Scheduled or manual scan across workspaces with `action_reminder_enabled=True`."""
    from .models import WorkspaceInsightConfig

    now = now or timezone.now()
    local_now = timezone.localtime(now) if timezone.is_aware(now) else now
    today = local_now.date()
    is_workday = today.weekday() < 5  # Mon-Fri

    cfg_qs = WorkspaceInsightConfig.objects.select_related(
        "action_reminder_channel", "action_reminder_template"
    ).filter(action_reminder_enabled=True, action_reminder_channel__isnull=False)
    if workspace_id is not None:
        cfg_qs = cfg_qs.filter(workspace_id=workspace_id)

    total_checked = 0
    total_sent = 0
    details: list[dict[str, Any]] = []

    for cfg in cfg_qs:
        if not cfg.action_reminder_channel or not cfg.action_reminder_channel.is_active:
            continue
        policy = {**default_action_overdue_policy(), **(cfg.action_overdue_policy or {})}
        if policy.get("workdays_only", True) and not is_workday:
            continue

        cooldown_hours = max(1, int(policy.get("cooldown_hours") or 24))
        high_priorities = set(policy.get("high_priorities") or ["P0", "P1"])
        l2_days = max(1, int(policy.get("high_l2_overdue_days") or 1))
        l3_days = max(l2_days, int(policy.get("high_l3_overdue_days") or 3))
        low_digest_days = max(1, int(policy.get("low_digest_interval_days") or 3))
        before_days = int(cfg.action_remind_before_days or 0)

        items = (
            PostmortemActionItem.objects.select_related(
                "postmortem",
                "postmortem__incident",
                "assignee",
                "assignee_team",
                "assignee_dept",
            )
            .filter(
                workspace_id=cfg.workspace_id,
                status__in=[ActionItemStatus.OPEN, ActionItemStatus.IN_PROGRESS],
                due_date__isnull=False,
            )
            .order_by("due_date", "id")
        )

        for item in items:
            total_checked += 1
            if item.last_reminded_at and (now - item.last_reminded_at) < timedelta(hours=cooldown_hours):
                continue

            days_until_due = (item.due_date - today).days
            event_kind = ""
            level = 1

            if days_until_due < 0:
                overdue_days = abs(days_until_due)
                if item.priority in high_priorities:
                    if overdue_days >= l3_days:
                        event_kind = "overdue_l3"
                        level = 3
                    elif overdue_days >= l2_days:
                        event_kind = "overdue_l2"
                        level = 2
                    else:
                        event_kind = "due_soon"
                        level = 1
                else:
                    # Low priority periodic reminder (anti-fatigue)
                    if overdue_days == 1 or overdue_days % low_digest_days == 0:
                        event_kind = "overdue_digest"
                        level = 1
            elif before_days > 0 and 0 <= days_until_due <= before_days:
                event_kind = "due_soon"
                level = 1

            if not event_kind:
                continue

            try:
                res = dispatch_action_item_reminder(
                    item,
                    event_kind=event_kind,
                    escalation_level=level,
                    cfg=cfg,
                )
                total_sent += 1
                details.append({"action_item_id": item.id, **res})
            except Exception as exc:
                logger.warning("Failed to remind action item %s: %s", item.id, exc)
                details.append({"action_item_id": item.id, "sent": False, "error": str(exc)})

    return {
        "checked": total_checked,
        "sent": total_sent,
        "workday": is_workday,
        "details": details,
    }


MAX_BULK_ACTION_ITEMS = 30


def _lock_postmortem_or_not_found(pm: IncidentPostmortem) -> IncidentPostmortem:
    """Acquire a workspace+pk row lock for an existing postmortem or raise 404 NotFound if concurrently deleted."""
    from rest_framework.exceptions import NotFound

    locked = (
        IncidentPostmortem.objects.select_for_update()
        .select_related("incident")
        .filter(pk=pm.pk, workspace_id=pm.workspace_id, incident_id=pm.incident_id)
        .first()
    )
    if locked is None:
        raise NotFound("复盘报告不存在或已被删除。")
    return locked


def resolve_postmortem_for_generate(
    incident: Incident, *, expected_postmortem_id: int | None = None
) -> IncidentPostmortem | None:
    """Resolve target postmortem for draft generation or targeted refresh.

    When `expected_postmortem_id` is supplied (refreshing an already-open report),
    strictly requires that exact report to still exist on `(workspace_id, incident)`;
    raises 404 when deleted or 409 when replaced by another report.
    """
    if expected_postmortem_id is None:
        return IncidentPostmortem.objects.filter(incident=incident, workspace_id=incident.workspace_id).first()

    target = IncidentPostmortem.objects.filter(
        pk=expected_postmortem_id,
        incident=incident,
        workspace_id=incident.workspace_id,
    ).first()
    if target is not None:
        return target

    from rest_framework import status as drf_status
    from rest_framework.exceptions import APIException, NotFound

    if IncidentPostmortem.objects.filter(incident=incident, workspace_id=incident.workspace_id).exists():
        exc = APIException("该故障单已关联新的复盘报告，原复盘已变更，请刷新页面后重试。")
        exc.status_code = drf_status.HTTP_409_CONFLICT
        raise exc
    raise NotFound("复盘报告不存在或已被删除。")


def _apply_locked_postmortem_update(
    locked: IncidentPostmortem,
    *,
    validated_data: dict[str, Any],
    actor,
) -> IncidentPostmortem:
    """Apply only explicitly submitted fields onto an already row-locked IncidentPostmortem."""
    now = timezone.now()
    actor_name = getattr(actor, "name", "") or getattr(actor, "username", "") or "system"
    has_explicit_status = "status" in validated_data
    explicit_status = validated_data.get("status") if has_explicit_status else None
    was_published = locked.status == PostmortemStatus.PUBLISHED and locked.published_at is not None

    update_fields: set[str] = {"updated_by", "updated_at"}
    for attr, val in validated_data.items():
        if attr in ("id", "pk", "workspace", "workspace_id", "published_at", "status"):
            continue
        setattr(locked, attr, val)
        update_fields.add(attr)

    locked.updated_by = actor
    should_record_publish_event = False
    if explicit_status == PostmortemStatus.PUBLISHED:
        locked.status = PostmortemStatus.PUBLISHED
        update_fields.add("status")
        if not was_published:
            locked.published_at = now
            update_fields.add("published_at")
            should_record_publish_event = True
    elif has_explicit_status and explicit_status != PostmortemStatus.PUBLISHED:
        locked.status = explicit_status
        update_fields.add("status")
        if locked.published_at is not None:
            locked.published_at = None
            update_fields.add("published_at")

    locked.save(update_fields=sorted(update_fields))

    if should_record_publish_event:
        IncidentTimeline.objects.create(
            incident=locked.incident,
            actor_type=(
                TimelineActorType.USER
                if actor and getattr(actor, "is_authenticated", False)
                else TimelineActorType.SYSTEM
            ),
            actor=actor if actor and getattr(actor, "is_authenticated", False) else None,
            actor_name=actor_name,
            event_type=TimelineEventType.POSTMORTEM_PUBLISHED,
            content=f"已发布归档故障复盘报告：{locked.title}",
            meta={"postmortem_id": locked.id},
        )
    return locked


def update_postmortem(
    pm: IncidentPostmortem,
    *,
    validated_data: dict[str, Any],
    actor,
) -> IncidentPostmortem:
    """Atomically update an IncidentPostmortem under workspace+pk row lock.

    Applies only explicitly submitted fields from `validated_data`. When `status`
    is omitted, preserves the latest committed publication state and timestamp.
    """
    with transaction.atomic():
        locked = _lock_postmortem_or_not_found(pm)
        return _apply_locked_postmortem_update(locked, validated_data=validated_data, actor=actor)


def publish_postmortem(
    pm: IncidentPostmortem,
    *,
    actor,
    validated_data: dict[str, Any] | None = None,
) -> IncidentPostmortem:
    """Atomically publish an IncidentPostmortem and record a single POSTMORTEM_PUBLISHED timeline event on valid transition."""
    payload = dict(validated_data or {})
    payload["status"] = PostmortemStatus.PUBLISHED
    return update_postmortem(pm, validated_data=payload, actor=actor)


def refresh_postmortem_draft(
    pm: IncidentPostmortem,
    *,
    draft_fields: dict[str, Any],
    default_category: str = "",
    actor,
) -> IncidentPostmortem:
    """Refresh auto-generated draft sections under a single workspace+pk row lock without overwriting status/published_at."""
    with transaction.atomic():
        locked = _lock_postmortem_or_not_found(pm)
        payload = dict(draft_fields)
        if not locked.root_cause_category and default_category:
            payload["root_cause_category"] = default_category
        return _apply_locked_postmortem_update(locked, validated_data=payload, actor=actor)


def maybe_dispatch_action_item_assigned_reminder(
    item: PostmortemActionItem,
    *,
    actor=None,
    cfg=None,
) -> None:
    """Dispatch best-effort assignment notification when workspace reminder policy enables it."""
    effective_cfg = cfg or get_or_build_insight_config(item.workspace_id)
    has_valid_team = bool(
        item.assignee_team_id
        and item.assignee_team
        and item.assignee_team.workspace_id == item.workspace_id
    )
    if not (
        effective_cfg.action_reminder_enabled
        and effective_cfg.action_notify_on_assign
        and (item.assignee_id or has_valid_team or item.assignee_dept_id)
    ):
        return
    try:
        dispatch_action_item_reminder(
            item,
            event_kind="assigned",
            escalation_level=1,
            actor=actor,
            cfg=effective_cfg,
        )
    except Exception:
        logger.warning("Failed to dispatch action item assignment reminder id=%s", item.id, exc_info=True)


def bulk_create_postmortem_action_items(
    pm: IncidentPostmortem,
    items_payload: list[dict[str, Any]],
    *,
    actor,
) -> list[PostmortemActionItem]:
    """Strictly validate all candidate action items in workspace scope up-front, create atomically, then notify post-commit."""
    from rest_framework.exceptions import ValidationError
    from .serializers import PostmortemActionItemSerializer

    if not isinstance(items_payload, list) or not items_payload:
        raise ValidationError({"items": "请至少选择一条改进项。"})
    if len(items_payload) > MAX_BULK_ACTION_ITEMS:
        raise ValidationError(
            {
                "items": f"单次批量创建最多支持 {MAX_BULK_ACTION_ITEMS} 条改进项，当前提交 {len(items_payload)} 条，请分批提交。"
            }
        )

    serializers_to_save: list[PostmortemActionItemSerializer] = []
    row_errors: dict[str, Any] = {}
    for idx, raw in enumerate(items_payload):
        if not isinstance(raw, dict):
            row_errors[str(idx)] = f"第 {idx + 1} 条改进项格式无效，必须为 JSON 对象。"
            continue
        row = dict(raw)
        row["postmortem"] = pm.id
        ser = PostmortemActionItemSerializer(data=row, context={"workspace_id": pm.workspace_id})
        if not ser.is_valid():
            row_errors[str(idx)] = ser.errors
            continue
        serializers_to_save.append(ser)

    if row_errors:
        raise ValidationError({"items": row_errors})

    now = timezone.now()
    created_objs: list[PostmortemActionItem] = []
    with transaction.atomic():
        for ser in serializers_to_save:
            status_val = ser.validated_data.get("status", ActionItemStatus.OPEN)
            obj = ser.save(
                workspace_id=pm.workspace_id,
                created_by=actor,
                completed_at=now if status_val == ActionItemStatus.DONE else None,
            )
            created_objs.append(obj)

        if created_objs:
            created_ids = [o.id for o in created_objs]
            ws_id = pm.workspace_id

            def _notify_after_commit(_ids=created_ids, _ws_id=ws_id, _actor=actor):
                cfg = get_or_build_insight_config(_ws_id)
                for fresh in PostmortemActionItem.objects.select_related(
                    "postmortem", "postmortem__incident", "assignee", "assignee_team", "assignee_dept"
                ).filter(id__in=_ids):
                    maybe_dispatch_action_item_assigned_reminder(fresh, actor=_actor, cfg=cfg)

            transaction.on_commit(_notify_after_commit)
    return created_objs
