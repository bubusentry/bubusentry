"""Operational analytics APIs (MTTA/MTTR, noise reduction, daily trends, top noise, team/responder KPIs, CSV export)."""
import csv
import io
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Sum
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.alerts.models import Alert, RawEvent
from apps.incidents.models import Incident, IncidentStatus
from apps.notifications.models import NotificationLog, NotificationLogStatus
from apps.pipeline.tasks import cleanup_historical_data
from apps.workspace.models import WorkspaceRole
from apps.workspace.permissions import (
    IsWorkspaceAdmin,
    IsWorkspaceViewer,
    get_accessible_workspace_ids,
    is_effective_superuser,
    resolve_workspace_id,
)


def _resolve_scope(request):
    """Return (workspace_ids, days, since_dt)."""
    ws_id = resolve_workspace_id(request)
    if ws_id is not None:
        workspace_ids = [ws_id]
    elif is_effective_superuser(request.user):
        workspace_ids = None  # all workspaces
    else:
        workspace_ids = get_accessible_workspace_ids(request.user, WorkspaceRole.VIEWER)

    try:
        days = int(request.query_params.get("days", 30))
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(days, 365))
    since_dt = timezone.now() - timedelta(days=days)
    return workspace_ids, days, since_dt


def _filter_ws(qs, workspace_ids):
    if workspace_ids is None:
        return qs
    return qs.filter(workspace_id__in=workspace_ids)


def _percentile(values: list[int], pct: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * pct))
    return ordered[max(0, min(idx, len(ordered) - 1))]


def _avg(values: list[int]) -> int | None:
    if not values:
        return None
    return int(round(sum(values) / len(values)))


class AnalyticsOverviewView(APIView):
    """KPI summary: MTTA/MTTR, noise reduction ratio, severity breakdown, notification delivery rate."""

    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="运营看板总览（MTTA/MTTR、降噪比、严重度分布与通知送达率）")
    def get(self, request):
        from apps.alerts.silence import reconcile_expired_silences

        workspace_ids, days, since_dt = _resolve_scope(request)
        if workspace_ids is None:
            reconcile_expired_silences()
        else:
            for wid in workspace_ids:
                reconcile_expired_silences(workspace_id=wid)

        raw_qs = _filter_ws(RawEvent.objects.filter(received_at__gte=since_dt), workspace_ids)
        alert_qs = _filter_ws(Alert.objects.filter(first_fired_at__gte=since_dt), workspace_ids)
        inc_qs = _filter_ws(Incident.objects.filter(triggered_at__gte=since_dt), workspace_ids)
        log_qs = _filter_ws(NotificationLog.objects.filter(created_at__gte=since_dt), workspace_ids)

        raw_events_total = raw_qs.count()
        raw_split_events = raw_qs.aggregate(total=Sum("event_count")).get("total") or 0
        total_signals = max(raw_split_events, raw_events_total)

        alerts_total = alert_qs.count()
        total_triggers = alert_qs.aggregate(total=Sum("trigger_count")).get("total") or alerts_total
        silenced_alerts = alert_qs.filter(is_silenced=True).count()
        inhibited_alerts = alert_qs.filter(is_inhibited=True).count()

        incidents_total = inc_qs.count()
        open_incidents = _filter_ws(
            Incident.objects.exclude(status=IncidentStatus.RESOLVED), workspace_ids
        ).count()
        resolved_incidents = inc_qs.filter(status=IncidentStatus.RESOLVED).count()

        denominator = max(total_signals, total_triggers, alerts_total)
        noise_reduction_rate = (
            round((1.0 - incidents_total / denominator) * 100, 2) if denominator > 0 else 0.0
        )
        dedup_rate = (
            round((1.0 - alerts_total / total_triggers) * 100, 2) if total_triggers > 0 else 0.0
        )

        mtta_vals = list(
            inc_qs.exclude(mtta_seconds__isnull=True).values_list("mtta_seconds", flat=True)
        )
        mttr_vals = list(
            inc_qs.exclude(mttr_seconds__isnull=True).values_list("mttr_seconds", flat=True)
        )

        sev_counts = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "P4": 0}
        for row in alert_qs.values("severity").annotate(c=Count("id")):
            if row["severity"] in sev_counts:
                sev_counts[row["severity"]] = row["c"]

        notif_total = log_qs.count()
        notif_success = log_qs.filter(status=NotificationLogStatus.SUCCESS).count()
        notif_success_rate = round((notif_success / notif_total) * 100, 2) if notif_total > 0 else 100.0

        return Response(
            {
                "days": days,
                "raw_events_total": raw_events_total,
                "total_signals": denominator,
                "alerts_total": alerts_total,
                "total_triggers": total_triggers,
                "silenced_alerts": silenced_alerts,
                "inhibited_alerts": inhibited_alerts,
                "incidents_total": incidents_total,
                "open_incidents": open_incidents,
                "resolved_incidents": resolved_incidents,
                "noise_reduction_rate": max(0.0, noise_reduction_rate),
                "dedup_rate": max(0.0, dedup_rate),
                "avg_mtta_seconds": _avg(mtta_vals),
                "p95_mtta_seconds": _percentile(mtta_vals, 0.95),
                "avg_mttr_seconds": _avg(mttr_vals),
                "p95_mttr_seconds": _percentile(mttr_vals, 0.95),
                "severity_distribution": sev_counts,
                "notification_total": notif_total,
                "notification_success_rate": notif_success_rate,
            }
        )


class AnalyticsTrendView(APIView):
    """Daily alert / incident volume and MTTA/MTTR trend series (dual-DB safe)."""

    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="按日统计告警收敛、故障单与 MTTA/MTTR 趋势")
    def get(self, request):
        workspace_ids, days, since_dt = _resolve_scope(request)
        now_local = timezone.localtime(timezone.now())
        start_date = (now_local - timedelta(days=days - 1)).date()

        buckets = {}
        for i in range(days):
            d = (start_date + timedelta(days=i)).isoformat()
            buckets[d] = {
                "date": d,
                "raw_events": 0,
                "alerts": 0,
                "incidents": 0,
                "resolved_incidents": 0,
                "_mttas": [],
                "_mttrs": [],
            }

        for dt, ev_cnt in _filter_ws(
            RawEvent.objects.filter(received_at__gte=since_dt), workspace_ids
        ).values_list("received_at", "event_count"):
            key = timezone.localtime(dt).date().isoformat()
            if key in buckets:
                buckets[key]["raw_events"] += max(1, ev_cnt or 1)

        for dt in _filter_ws(
            Alert.objects.filter(first_fired_at__gte=since_dt), workspace_ids
        ).values_list("first_fired_at", flat=True):
            key = timezone.localtime(dt).date().isoformat()
            if key in buckets:
                buckets[key]["alerts"] += 1

        for dt, st, mtta, mttr in _filter_ws(
            Incident.objects.filter(triggered_at__gte=since_dt), workspace_ids
        ).values_list("triggered_at", "status", "mtta_seconds", "mttr_seconds"):
            key = timezone.localtime(dt).date().isoformat()
            if key in buckets:
                buckets[key]["incidents"] += 1
                if st == IncidentStatus.RESOLVED:
                    buckets[key]["resolved_incidents"] += 1
                if mtta is not None:
                    buckets[key]["_mttas"].append(mtta)
                if mttr is not None:
                    buckets[key]["_mttrs"].append(mttr)

        series = []
        for item in buckets.values():
            series.append(
                {
                    "date": item["date"],
                    "raw_events": item["raw_events"],
                    "alerts": item["alerts"],
                    "incidents": item["incidents"],
                    "resolved_incidents": item["resolved_incidents"],
                    "avg_mtta_seconds": _avg(item["_mttas"]),
                    "avg_mttr_seconds": _avg(item["_mttrs"]),
                }
            )
        return Response({"days": days, "series": series})


class AnalyticsTopNoiseView(APIView):
    """Top-N noisy alert titles, hosts, and integrations for noise-reduction governance."""

    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="高频噪声 TopN 排行（按告警标题、主机实例与接入源）")
    def get(self, request):
        workspace_ids, days, since_dt = _resolve_scope(request)
        try:
            limit = max(1, min(int(request.query_params.get("limit", 10)), 50))
        except (TypeError, ValueError):
            limit = 10

        alert_qs = _filter_ws(Alert.objects.filter(first_fired_at__gte=since_dt), workspace_ids)

        top_titles = list(
            alert_qs.values("title", "severity")
            .annotate(alert_count=Count("id"), total_triggers=Sum("trigger_count"))
            .order_by("-total_triggers", "-alert_count")[:limit]
        )
        top_hosts = list(
            alert_qs.exclude(host="")
            .values("host")
            .annotate(alert_count=Count("id"), total_triggers=Sum("trigger_count"))
            .order_by("-total_triggers", "-alert_count")[:limit]
        )
        top_integrations = list(
            alert_qs.values("integration_id", "integration__name", "integration__adapter_type")
            .annotate(alert_count=Count("id"), total_triggers=Sum("trigger_count"))
            .order_by("-total_triggers", "-alert_count")[:limit]
        )

        return Response(
            {
                "days": days,
                "top_titles": top_titles,
                "top_hosts": top_hosts,
                "top_integrations": [
                    {
                        "integration_id": r["integration_id"],
                        "name": r["integration__name"],
                        "adapter_type": r["integration__adapter_type"],
                        "alert_count": r["alert_count"],
                        "total_triggers": r["total_triggers"] or 0,
                    }
                    for r in top_integrations
                ],
            }
        )


class AnalyticsTeamPerformanceView(APIView):
    """Team & Responder response KPIs (MTTA / MTTR / volume), with optional CSV export."""

    permission_classes = [IsWorkspaceViewer]

    @extend_schema(summary="团队与值班人员响应绩效统计（支持 ?export=csv 导出）")
    def get(self, request):
        workspace_ids, days, since_dt = _resolve_scope(request)
        inc_qs = _filter_ws(
            Incident.objects.select_related("team", "assignee").filter(triggered_at__gte=since_dt),
            workspace_ids,
        )

        team_stats: dict[str, dict] = defaultdict(
            lambda: {"name": "未分配团队", "incidents": 0, "resolved": 0, "_mttas": [], "_mttrs": []}
        )
        responder_stats: dict[str, dict] = defaultdict(
            lambda: {"name": "待认领", "username": "", "incidents": 0, "resolved": 0, "_mttas": [], "_mttrs": []}
        )

        for inc in inc_qs:
            t_key = str(inc.team_id or 0)
            ts = team_stats[t_key]
            ts["team_id"] = inc.team_id
            ts["name"] = inc.team.name if inc.team else "未分配团队"
            ts["incidents"] += 1
            if inc.status == IncidentStatus.RESOLVED:
                ts["resolved"] += 1
            if inc.mtta_seconds is not None:
                ts["_mttas"].append(inc.mtta_seconds)
            if inc.mttr_seconds is not None:
                ts["_mttrs"].append(inc.mttr_seconds)

            u_key = str(inc.assignee_id or 0)
            rs = responder_stats[u_key]
            rs["user_id"] = inc.assignee_id
            if inc.assignee:
                rs["name"] = getattr(inc.assignee, "name", "") or inc.assignee.username
                rs["username"] = inc.assignee.username
            rs["incidents"] += 1
            if inc.status == IncidentStatus.RESOLVED:
                rs["resolved"] += 1
            if inc.mtta_seconds is not None:
                rs["_mttas"].append(inc.mtta_seconds)
            if inc.mttr_seconds is not None:
                rs["_mttrs"].append(inc.mttr_seconds)

        teams_list = sorted(
            [
                {
                    "team_id": v.get("team_id"),
                    "name": v["name"],
                    "incidents": v["incidents"],
                    "resolved": v["resolved"],
                    "avg_mtta_seconds": _avg(v["_mttas"]),
                    "avg_mttr_seconds": _avg(v["_mttrs"]),
                }
                for v in team_stats.values()
            ],
            key=lambda x: x["incidents"],
            reverse=True,
        )
        responders_list = sorted(
            [
                {
                    "user_id": v.get("user_id"),
                    "name": v["name"],
                    "username": v["username"],
                    "incidents": v["incidents"],
                    "resolved": v["resolved"],
                    "avg_mtta_seconds": _avg(v["_mttas"]),
                    "avg_mttr_seconds": _avg(v["_mttrs"]),
                }
                for v in responder_stats.values()
            ],
            key=lambda x: x["incidents"],
            reverse=True,
        )

        if request.query_params.get("export") == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["维度", "名称", "故障总数", "已解决数", "平均MTTA(秒)", "平均MTTR(秒)"])
            for t in teams_list:
                writer.writerow(
                    ["团队", t["name"], t["incidents"], t["resolved"], t["avg_mtta_seconds"] or "", t["avg_mttr_seconds"] or ""]
                )
            for r in responders_list:
                writer.writerow(
                    ["值班人", r["name"], r["incidents"], r["resolved"], r["avg_mtta_seconds"] or "", r["avg_mttr_seconds"] or ""]
                )
            resp = HttpResponse("\ufeff" + buf.getvalue(), content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="bubusentry_kpi_{days}d.csv"'
            return resp

        return Response({"days": days, "teams": teams_list, "responders": responders_list})


class AnalyticsCleanupTriggerView(APIView):
    """Admin-only endpoint to trigger lock-free batched historical data cleanup on demand (strictly workspace-scoped)."""

    permission_classes = [IsWorkspaceAdmin]

    @extend_schema(summary="手动触发或预览分批无锁历史数据清理任务（仅清理显式指定的数据类型，按当前协作空间隔离）")
    def post(self, request):
        from rest_framework import status as drf_status

        from apps.pipeline.tasks import preview_historical_cleanup

        ws_id = resolve_workspace_id(request, self)
        if ws_id is None:
            return Response(
                {"detail": "必须指定当前协作空间（X-Workspace-Id）才可执行或预览历史数据清理。"},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )

        data = request.data if isinstance(request.data, dict) else {}
        dry_run_raw = data.get("dry_run", False)
        if not isinstance(dry_run_raw, bool):
            return Response(
                {"dry_run": "dry_run 参数必须为严格的布尔值 (true / false)。"},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )

        parsed_days: dict[str, int | None] = {}
        errors: dict[str, str] = {}
        for field_name in ("raw_event_days", "notification_log_days", "closed_alert_days"):
            if field_name not in data or data.get(field_name) is None or data.get(field_name) == "":
                parsed_days[field_name] = None
                continue
            val = data.get(field_name)
            if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 3650):
                errors[field_name] = "保留天数必须为 1~3650 之间的严格整数。"
            else:
                parsed_days[field_name] = val

        if errors:
            return Response(errors, status=drf_status.HTTP_400_BAD_REQUEST)

        if all(v is None for v in parsed_days.values()):
            return Response(
                {"detail": "请至少显式指定一种要清理的历史数据类型及有效保留天数（1~3650 的整数）。"},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )

        if dry_run_raw:
            return Response(
                preview_historical_cleanup(
                    workspace_id=ws_id,
                    raw_event_days=parsed_days["raw_event_days"],
                    notification_log_days=parsed_days["notification_log_days"],
                    closed_alert_days=parsed_days["closed_alert_days"],
                )
            )

        result = cleanup_historical_data(
            raw_event_days=parsed_days["raw_event_days"],
            notification_log_days=parsed_days["notification_log_days"],
            closed_alert_days=parsed_days["closed_alert_days"],
            workspace_id=ws_id,
        )
        return Response(result)
