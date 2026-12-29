"""SLA attainment calculator, Excel/CSV exporter & automated weekly/monthly governance report engine."""
from __future__ import annotations

import csv
import io
import logging
from collections import defaultdict
from datetime import timedelta
from typing import Any

from django.db.models import Count, Sum
from django.utils import timezone

from apps.alerts.models import Alert, RawEvent
from apps.incidents.models import (
    ActionItemStatus,
    Incident,
    IncidentStatus,
    PostmortemActionItem,
)
from apps.notifications.plugins import channel_plugin_registry
from apps.notifications.plugins.base import DeliveryTarget

from .models import (
    GovernanceReportRun,
    GovernanceReportSubscription,
    ReportPeriod,
    WorkspaceSlaConfig,
)

logger = logging.getLogger(__name__)

SEVERITIES = ("P0", "P1", "P2", "P3", "P4")


def _rate(met: int, measured: int) -> float | None:
    if measured <= 0:
        return None
    return round((met / measured) * 100.0, 2)


def _health(rate_val: float | None) -> str:
    if rate_val is None:
        return "unconfigured"
    if rate_val >= 95.0:
        return "green"
    if rate_val >= 80.0:
        return "amber"
    return "red"


def _parse_targets(raw: dict[str, Any] | None) -> dict[str, dict[str, int | None]]:
    out: dict[str, dict[str, int | None]] = {}
    src = raw if isinstance(raw, dict) else {}
    for sev in SEVERITIES:
        entry = src.get(sev) if isinstance(src.get(sev), dict) else {}
        mtta = entry.get("mtta_seconds")
        mttr = entry.get("mttr_seconds")
        out[sev] = {
            "mtta_seconds": int(mtta) if isinstance(mtta, (int, float)) and mtta > 0 else None,
            "mttr_seconds": int(mttr) if isinstance(mttr, (int, float)) and mttr > 0 else None,
        }
    return out


def compute_sla_metrics(workspace_id: int, *, days: int = 30) -> dict[str, Any]:
    """Compute per-severity, overall, per-team, and per-service MTTA/MTTR SLA attainment metrics."""
    days = max(1, min(int(days or 30), 365))
    since_dt = timezone.now() - timedelta(days=days)
    cfg = WorkspaceSlaConfig.objects.filter(workspace_id=workspace_id).first()
    enabled = bool(cfg and cfg.enabled)
    targets = _parse_targets(cfg.targets_json if cfg else {})

    incidents = list(
        Incident.objects.select_related("team")
        .filter(workspace_id=workspace_id, triggered_at__gte=since_dt)
        .order_by("-triggered_at")
    )

    by_sev: dict[str, dict[str, Any]] = {}
    for sev in SEVERITIES:
        by_sev[sev] = {
            "severity": sev,
            "mtta_target_seconds": targets[sev]["mtta_seconds"],
            "mttr_target_seconds": targets[sev]["mttr_seconds"],
            "incident_count": 0,
            "mtta_measured": 0,
            "mtta_met": 0,
            "mtta_breached": 0,
            "mttr_measured": 0,
            "mttr_met": 0,
            "mttr_breached": 0,
        }

    team_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "name": "",
            "incident_count": 0,
            "mtta_measured": 0,
            "mtta_met": 0,
            "mttr_measured": 0,
            "mttr_met": 0,
            "breached_total": 0,
        }
    )
    svc_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "name": "",
            "incident_count": 0,
            "mtta_measured": 0,
            "mtta_met": 0,
            "mttr_measured": 0,
            "mttr_met": 0,
            "breached_total": 0,
        }
    )

    tot_mtta_measured = tot_mtta_met = 0
    tot_mttr_measured = tot_mttr_met = 0

    for inc in incidents:
        sev = inc.severity if inc.severity in by_sev else "P2"
        bucket = by_sev[sev]
        bucket["incident_count"] += 1

        team_name = inc.team.name if inc.team else "未分派团队"
        labels = inc.labels_json or {}
        svc_name = str(labels.get("service") or labels.get("app") or labels.get("cmdb_app") or "未标记服务")

        t_row = team_acc[team_name]
        t_row["name"] = team_name
        t_row["incident_count"] += 1

        s_row = svc_acc[svc_name]
        s_row["name"] = svc_name
        s_row["incident_count"] += 1

        mtta_t = targets[sev]["mtta_seconds"]
        mttr_t = targets[sev]["mttr_seconds"]

        if enabled and mtta_t and inc.mtta_seconds is not None:
            bucket["mtta_measured"] += 1
            t_row["mtta_measured"] += 1
            s_row["mtta_measured"] += 1
            tot_mtta_measured += 1
            if inc.mtta_seconds <= mtta_t:
                bucket["mtta_met"] += 1
                t_row["mtta_met"] += 1
                s_row["mtta_met"] += 1
                tot_mtta_met += 1
            else:
                bucket["mtta_breached"] += 1
                t_row["breached_total"] += 1
                s_row["breached_total"] += 1

        if enabled and mttr_t and inc.mttr_seconds is not None:
            bucket["mttr_measured"] += 1
            t_row["mttr_measured"] += 1
            s_row["mttr_measured"] += 1
            tot_mttr_measured += 1
            if inc.mttr_seconds <= mttr_t:
                bucket["mttr_met"] += 1
                t_row["mttr_met"] += 1
                s_row["mttr_met"] += 1
                tot_mttr_met += 1
            else:
                bucket["mttr_breached"] += 1
                t_row["breached_total"] += 1
                s_row["breached_total"] += 1

    severity_rows = []
    for sev in SEVERITIES:
        b = by_sev[sev]
        b["mtta_rate"] = _rate(b["mtta_met"], b["mtta_measured"])
        b["mttr_rate"] = _rate(b["mttr_met"], b["mttr_measured"])
        b["mtta_health"] = _health(b["mtta_rate"])
        b["mttr_health"] = _health(b["mttr_rate"])
        severity_rows.append(b)

    def _finalize_board(acc: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        rows = []
        for item in acc.values():
            mtta_r = _rate(item["mtta_met"], item["mtta_measured"])
            mttr_r = _rate(item["mttr_met"], item["mttr_measured"])
            item["mtta_rate"] = mtta_r
            item["mttr_rate"] = mttr_r
            item["health"] = _health(mttr_r if mttr_r is not None else mtta_r)
            rows.append(item)
        rows.sort(key=lambda r: (-r["breached_total"], -r["incident_count"], r["name"]))
        return rows[:30]

    overall_mtta_rate = _rate(tot_mtta_met, tot_mtta_measured)
    overall_mttr_rate = _rate(tot_mttr_met, tot_mttr_measured)
    return {
        "workspace_id": workspace_id,
        "days": days,
        "enabled": enabled,
        "targets": targets,
        "overall": {
            "incident_count": len(incidents),
            "mtta_measured": tot_mtta_measured,
            "mtta_met": tot_mtta_met,
            "mtta_breached": tot_mtta_measured - tot_mtta_met,
            "mtta_rate": overall_mtta_rate,
            "mtta_health": _health(overall_mtta_rate),
            "mttr_measured": tot_mttr_measured,
            "mttr_met": tot_mttr_met,
            "mttr_breached": tot_mttr_measured - tot_mttr_met,
            "mttr_rate": overall_mttr_rate,
            "mttr_health": _health(overall_mttr_rate),
        },
        "by_severity": severity_rows,
        "by_team": _finalize_board(team_acc),
        "by_service": _finalize_board(svc_acc),
    }


def render_sla_csv(metrics: dict[str, Any]) -> str:
    """Render SLA metrics as UTF-8 BOM CSV for direct Excel download."""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["维度", "名称", "故障总数", "MTTA目标(s)", "MTTA达标/统计", "MTTA达标率(%)", "MTTR目标(s)", "MTTR达标/统计", "MTTR达标率(%)", "健康状态"])
    for r in metrics.get("by_severity") or []:
        writer.writerow([
            "严重级别",
            r["severity"],
            r["incident_count"],
            r["mtta_target_seconds"] or "-",
            f"{r['mtta_met']}/{r['mtta_measured']}",
            r["mtta_rate"] if r["mtta_rate"] is not None else "-",
            r["mttr_target_seconds"] or "-",
            f"{r['mttr_met']}/{r['mttr_measured']}",
            r["mttr_rate"] if r["mttr_rate"] is not None else "-",
            r["mttr_health"] if r["mttr_rate"] is not None else r["mtta_health"],
        ])
    for r in metrics.get("by_team") or []:
        writer.writerow([
            "负责团队",
            r["name"],
            r["incident_count"],
            "-",
            f"{r['mtta_met']}/{r['mtta_measured']}",
            r["mtta_rate"] if r["mtta_rate"] is not None else "-",
            "-",
            f"{r['mttr_met']}/{r['mttr_measured']}",
            r["mttr_rate"] if r["mttr_rate"] is not None else "-",
            r["health"],
        ])
    for r in metrics.get("by_service") or []:
        writer.writerow([
            "业务服务",
            r["name"],
            r["incident_count"],
            "-",
            f"{r['mtta_met']}/{r['mtta_measured']}",
            r["mtta_rate"] if r["mtta_rate"] is not None else "-",
            "-",
            f"{r['mttr_met']}/{r['mttr_measured']}",
            r["mttr_rate"] if r["mttr_rate"] is not None else "-",
            r["health"],
        ])
    return buf.getvalue()


def build_governance_report_markdown(
    workspace,
    *,
    days: int = 7,
    period: str = ReportPeriod.WEEKLY,
    include_sla: bool = True,
    include_noise_top: bool = True,
    include_open_postmortem_actions: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Compile a structured executive governance report (Markdown + compact JSON summary)."""
    since_dt = timezone.now() - timedelta(days=days)
    period_label = "月度" if period == ReportPeriod.MONTHLY else "周度"

    raw_total = RawEvent.objects.filter(workspace_id=workspace.id, received_at__gte=since_dt).count()
    alert_qs = Alert.objects.filter(workspace_id=workspace.id, first_fired_at__gte=since_dt)
    alerts_total = alert_qs.count()
    total_triggers = alert_qs.aggregate(t=Sum("trigger_count")).get("t") or alerts_total

    inc_qs = Incident.objects.filter(workspace_id=workspace.id, triggered_at__gte=since_dt)
    incidents_total = inc_qs.count()
    p0_p1_total = inc_qs.filter(severity__in=["P0", "P1"]).count()
    open_incidents = Incident.objects.filter(workspace_id=workspace.id).exclude(status=IncidentStatus.RESOLVED).count()

    denom = max(raw_total, total_triggers, alerts_total)
    noise_rate = round((1.0 - incidents_total / denom) * 100.0, 2) if denom > 0 else 0.0

    lines: list[str] = [
        f"## 📊 BubuSentry {period_label}故障、SLA 与噪音治理报告（{workspace.name}）",
        f"> 统计周期：近 **{days} 天**（生成时间：{timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M')}）",
        "",
        "### 1. 故障与降噪核心总览",
        f"- **原始信号 / 去重告警**：{denom} 次触发 → {alerts_total} 条告警",
        f"- **聚合故障单**：**{incidents_total}** 单（其中 P0/P1 高优 **{p0_p1_total}** 单，当前未关闭 **{open_incidents}** 单）",
        f"- **综合降噪比**：**{noise_rate}%**",
    ]

    summary: dict[str, Any] = {
        "days": days,
        "alerts_total": alerts_total,
        "incidents_total": incidents_total,
        "p0_p1_total": p0_p1_total,
        "open_incidents": open_incidents,
        "noise_reduction_rate": noise_rate,
    }

    if include_sla:
        sla = compute_sla_metrics(workspace.id, days=days)
        ov = sla["overall"]
        summary["sla_enabled"] = sla["enabled"]
        summary["mtta_rate"] = ov["mtta_rate"]
        summary["mttr_rate"] = ov["mttr_rate"]
        lines.append("")
        lines.append("### 2. SLA 达标度量")
        if not sla["enabled"]:
            lines.append("- 当前空间尚未启用 SLA 目标阈值，可在「运营看板 → SLA 达标度量」中按 P0~P4 配置。")
        else:
            mtta_txt = f"{ov['mtta_rate']}% ({ov['mtta_met']}/{ov['mtta_measured']})" if ov["mtta_rate"] is not None else "暂无达标样本"
            mttr_txt = f"{ov['mttr_rate']}% ({ov['mttr_met']}/{ov['mttr_measured']})" if ov["mttr_rate"] is not None else "暂无达标样本"
            lines.append(f"- **综合 MTTA 达标率**：**{mtta_txt}**｜**综合 MTTR 达标率**：**{mttr_txt}**")
            for row in sla["by_severity"]:
                if row["incident_count"] > 0:
                    lines.append(
                        f"  - `{row['severity']}`：{row['incident_count']} 单｜MTTA 达标 {row['mtta_rate'] if row['mtta_rate'] is not None else '-'}%（违约 {row['mtta_breached']}）｜MTTR 达标 {row['mttr_rate'] if row['mttr_rate'] is not None else '-'}%（违约 {row['mttr_breached']}）"
                    )

    if include_noise_top:
        top_noise = list(
            alert_qs.values("title")
            .annotate(cnt=Count("id"), triggers=Sum("trigger_count"))
            .order_by("-triggers", "-cnt")[:5]
        )
        summary["top_noise_count"] = len(top_noise)
        lines.append("")
        lines.append("### 3. Top 5 高频噪声告警源")
        if not top_noise:
            lines.append("- 本周期内无高频噪声告警。")
        else:
            for idx, row in enumerate(top_noise, 1):
                lines.append(f"{idx}. **{row['title'][:60]}** — 触发 {row['triggers'] or row['cnt']} 次（{row['cnt']} 条告警）")

    if include_open_postmortem_actions:
        today = timezone.localdate()
        open_qs = (
            PostmortemActionItem.objects.select_related("assignee", "postmortem")
            .filter(workspace_id=workspace.id)
            .exclude(status__in=[ActionItemStatus.DONE, ActionItemStatus.WONT_FIX])
        )
        open_total = open_qs.count()
        overdue_cnt = open_qs.filter(due_date__isnull=False, due_date__lt=today).count()
        open_actions = list(open_qs.order_by("due_date", "id")[:8])
        summary["open_postmortem_actions"] = open_total
        summary["overdue_postmortem_actions"] = overdue_cnt
        lines.append("")
        lines.append(f"### 4. 未闭环故障复盘改进项（共 {open_total} 项，逾期 {overdue_cnt} 项）")
        if not open_total:
            lines.append("- 所有故障复盘改进项均已闭环。")
        else:
            for a in open_actions:
                owner = (getattr(a.assignee, "name", "") or a.assignee.username) if a.assignee else "待指派"
                due = str(a.due_date) if a.due_date else "未设截止日"
                flag = " ⚠️逾期" if (a.due_date and a.due_date < today) else ""
                lines.append(f"- [{a.priority}] {a.title[:60]}（负责人：{owner}｜截止：{due}{flag}）")
            if open_total > len(open_actions):
                lines.append(f"- …其余 {open_total - len(open_actions)} 项请在故障复盘台查看。")

    return "\n".join(lines), summary


def send_governance_report(
    subscription: GovernanceReportSubscription,
    *,
    actor=None,
    trigger_mode: str = "manual",
    period_key: str = "",
    existing_run: GovernanceReportRun | None = None,
    persist: bool = True,
) -> GovernanceReportRun:
    """
    Generate and deliver a governance report through `subscription.channel`.
    Separates manual triggers (`last_manual_sent_at`), scheduled attempts (`last_attempted_at`),
    and scheduled successes (`last_succeeded_at`) so manual previews/sends or transient failures
    never suppress scheduled deliveries.
    """
    days = 30 if subscription.period == ReportPeriod.MONTHLY else 7
    md_body, summary = build_governance_report_markdown(
        subscription.workspace,
        days=days,
        period=subscription.period,
        include_sla=subscription.include_sla,
        include_noise_top=subscription.include_noise_top,
        include_open_postmortem_actions=subscription.include_open_postmortem_actions,
    )

    ch = subscription.channel
    status_str = "succeeded"
    error_msg = ""
    if ch is None:
        status_str = "failed"
        error_msg = "未配置推送通知渠道"
    elif ch.workspace_id != subscription.workspace_id:
        status_str = "failed"
        error_msg = "所选推送通知渠道不属于当前协作空间，已拒绝发送"
    elif not ch.is_active:
        status_str = "failed"
        error_msg = f"所选推送通知渠道「{ch.name}」已停用，已跳过发送"
    else:
        try:
            from apps.notifications.dispatcher import dispatch_channel_notification
            from apps.notifications.models import NotificationLogStatus

            ctx = {
                "event_type": "governance.report",
                "assignee_name": "治理报告订阅",
                "actor_name": subscription.name,
                "action_comment": subscription.name,
                "detail_url": "",
                "incident": {
                    "id": 0,
                    "incident_no": f"RPT-{subscription.id}",
                    "title": subscription.name,
                    "description": md_body,
                    "severity": "P3",
                    "status": "resolved",
                    "alert_count": summary.get("alerts_total", 0),
                    "current_escalation_level": 1,
                    "labels": {},
                },
            }
            log = dispatch_channel_notification(
                channel=ch,
                context=ctx,
                recipients=[],
                incident=None,
                schedule_retry=False,
                target=DeliveryTarget(kind="default", extra={"prefer_markdown": True}),
                template_override=md_body,
            )
            if log.status not in (NotificationLogStatus.SUCCESS, NotificationLogStatus.ACCEPTED):
                status_str = "failed"
                error_msg = str(log.response_body or "通知渠道推送失败")[:500]
        except Exception as exc:
            logger.warning("Governance report delivery failed (sub=%s): %s", subscription.id, exc)
            status_str = "failed"
            error_msg = str(exc)[:500]

    if not persist:
        # Caller owns lease-fenced transactional persistence of run, ledger, and subscription summary (R6 #11)
        if existing_run is not None:
            existing_run.channel_name = ch.name if ch else ""
            existing_run.status = status_str
            existing_run.error_msg = error_msg
            existing_run.summary_json = summary
            existing_run.markdown_body = md_body
            return existing_run
        return GovernanceReportRun(
            workspace_id=subscription.workspace_id,
            subscription=subscription,
            subscription_name=subscription.name[:128],
            period=subscription.period,
            days=days,
            trigger_mode=trigger_mode,
            period_key=period_key if trigger_mode == "scheduled" else "",
            channel_name=ch.name if ch else "",
            status=status_str,
            error_msg=error_msg,
            summary_json=summary,
            markdown_body=md_body,
            triggered_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
        )

    now = timezone.now()
    sub_update_fields = ["last_status", "last_error", "updated_at"]
    subscription.last_status = status_str
    subscription.last_error = error_msg
    if trigger_mode == "scheduled":
        subscription.last_attempted_at = now
        sub_update_fields.append("last_attempted_at")
        if status_str == "succeeded":
            subscription.last_succeeded_at = now
            subscription.last_sent_at = now
            sub_update_fields.extend(["last_succeeded_at", "last_sent_at"])
    else:
        subscription.last_manual_sent_at = now
        subscription.last_sent_at = now
        sub_update_fields.extend(["last_manual_sent_at", "last_sent_at"])
    subscription.save(update_fields=sub_update_fields)

    if existing_run is not None:
        existing_run.channel_name = ch.name if ch else ""
        existing_run.status = status_str
        existing_run.error_msg = error_msg
        existing_run.summary_json = summary
        existing_run.markdown_body = md_body
        existing_run.save(
            update_fields=["channel_name", "status", "error_msg", "summary_json", "markdown_body"]
        )
        return existing_run

    return GovernanceReportRun.objects.create(
        workspace_id=subscription.workspace_id,
        subscription=subscription,
        subscription_name=subscription.name[:128],
        period=subscription.period,
        days=days,
        trigger_mode=trigger_mode,
        period_key=period_key if trigger_mode == "scheduled" else "",
        channel_name=ch.name if ch else "",
        status=status_str,
        error_msg=error_msg,
        summary_json=summary,
        markdown_body=md_body,
        triggered_by=actor if actor and getattr(actor, "is_authenticated", False) else None,
    )
