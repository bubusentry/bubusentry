"""Heartbeat / Dead Man's Switch service: ping ingestion, missed-beat detection & standard pipeline synthesis."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from django.utils import timezone

from application.url_utils import build_ingest_url
from apps.alerts.models import Alert, AlertStatus, HeartbeatMonitor, HeartbeatStatus


def build_heartbeat_ping_url(hb: HeartbeatMonitor, request=None) -> str:
    """Resolve external Heartbeat Ping URL without hardcoding localhost (AGENTS.md Rule 6)."""
    return build_ingest_url(f"/api/v1/ingest/heartbeat/{hb.heartbeat_key}/", request=request)


def _heartbeat_fingerprint(hb: HeartbeatMonitor) -> str:
    return hashlib.sha256(f"heartbeat:{hb.workspace_id}:{hb.heartbeat_key}".encode("utf-8")).hexdigest()


def _dispatch_heartbeat_alert_event(hb: HeartbeatMonitor, *, status_val: str, description: str) -> Alert | None:
    """Route a synthesized Heartbeat firing/resolved event through BubuSentry's full standard pipeline."""
    from django.db.models import F

    from apps.alerts.drop import match_drop_rule
    from apps.alerts.inhibit import match_inhibit_rule
    from apps.alerts.models import DropRule
    from apps.alerts.silence import match_silence_rule
    from apps.enrichments.engine import run_enrichment, run_tag_rules
    from apps.incidents.service import route_and_group_alert
    from apps.pipeline.dedup import upsert_alert_from_event

    labels = {
        str(k).strip()[:64]: str(v).strip()[:255]
        for k, v in (hb.labels_json or {}).items()
        if str(k).strip() and v is not None
    }
    labels.setdefault("source", "heartbeat")
    labels.setdefault("heartbeat", hb.name)
    labels.setdefault("heartbeat_id", str(hb.id))

    title = (hb.alert_title or "").strip() or f"[心跳失联] {hb.name}"
    normalized: dict[str, Any] = {
        "fingerprint": _heartbeat_fingerprint(hb),
        "title": title[:512],
        "description": description,
        "severity": hb.alert_severity,
        "status": status_val,
        "host": labels.get("host") or labels.get("service") or hb.name[:128],
        "external_url": "",
        "labels": labels,
    }

    run_enrichment(hb.workspace_id, normalized)
    run_tag_rules(hb.workspace_id, normalized)

    if status_val == AlertStatus.FIRING:
        drop_rule = match_drop_rule(hb.workspace_id, normalized)
        if drop_rule is not None:
            DropRule.objects.filter(pk=drop_rule.id).update(
                dropped_count=F("dropped_count") + 1,
                last_dropped_at=timezone.now(),
            )
            return None

    silence_rule = (
        match_silence_rule(hb.workspace_id, normalized)
        if status_val == AlertStatus.FIRING
        else None
    )
    inhibit_rule = None
    inhibit_source_alert = None
    if status_val == AlertStatus.FIRING and silence_rule is None:
        inhibit_hit = match_inhibit_rule(hb.workspace_id, normalized)
        if inhibit_hit is not None:
            inhibit_rule, inhibit_source_alert = inhibit_hit

    alert, _ = upsert_alert_from_event(
        integration=None,
        raw_event=None,
        normalized=normalized,
        silence_rule=silence_rule,
        inhibit_rule=inhibit_rule,
        inhibit_source_alert=inhibit_source_alert,
        workspace_id_override=hb.workspace_id,
    )
    route_and_group_alert(alert)
    return alert


def record_heartbeat_ping(
    hb: HeartbeatMonitor,
    *,
    client_ip: str = "",
    payload: Any = None,
) -> dict[str, Any]:
    """Record an inbound Heartbeat ping; auto-resolve active missed-beat alert if previously firing."""
    now = timezone.now()
    was_firing = hb.status == HeartbeatStatus.FIRING

    hb.last_ping_at = now
    hb.last_ping_ip = (client_ip or "")[:64]
    hb.ping_count = (hb.ping_count or 0) + 1
    if hb.is_active:
        hb.status = HeartbeatStatus.ALIVE
    if payload is not None:
        hb.last_ping_payload = payload if isinstance(payload, dict) else {"raw": str(payload)[:1000]}
    hb.save(
        update_fields=[
            "last_ping_at",
            "last_ping_ip",
            "ping_count",
            "status",
            "last_ping_payload",
            "updated_at",
        ]
    )

    resolved_alert_id = None
    if was_firing:
        alert = _dispatch_heartbeat_alert_event(
            hb,
            status_val=AlertStatus.RESOLVED,
            description=f"心跳监测器「{hb.name}」已于 {timezone.localtime(now).strftime('%Y-%m-%d %H:%M:%S')} 恢复上报（来源 IP: {hb.last_ping_ip or '-'}）。",
        )
        if alert:
            resolved_alert_id = alert.id
        if hb.active_alert_id:
            hb.active_alert = None
            hb.save(update_fields=["active_alert", "updated_at"])

    return {
        "heartbeat_id": hb.id,
        "name": hb.name,
        "status": hb.status,
        "recovered": was_firing,
        "resolved_alert_id": resolved_alert_id,
        "last_ping_at": now.isoformat(),
        "next_deadline_at": (now + timedelta(seconds=hb.interval_seconds + hb.grace_seconds)).isoformat(),
    }


def evaluate_missed_heartbeats(*, workspace_id: int | None = None, now=None) -> dict[str, Any]:
    """Check active HeartbeatMonitors for missed deadlines and synthesize alerts into standard pipeline."""
    now = now or timezone.now()
    qs = HeartbeatMonitor.objects.select_related("active_alert").filter(is_active=True)
    if workspace_id is not None:
        qs = qs.filter(workspace_id=workspace_id)

    checked = 0
    fired = 0
    details: list[dict[str, Any]] = []

    for hb in qs.order_by("id"):
        checked += 1
        deadline_seconds = max(10, int(hb.interval_seconds or 300)) + max(0, int(hb.grace_seconds or 0))
        ref_time = hb.last_ping_at
        if ref_time is None:
            if not hb.alert_on_never_pinged:
                continue
            ref_time = hb.created_at

        elapsed = (now - ref_time).total_seconds()
        if elapsed <= deadline_seconds:
            continue

        # Already firing with an active unresolved alert: skip duplicate dispatch so Beat ticks
        # do not inflate `trigger_count`, pollute Top Noise / AI context, or emit redundant SSE.
        if (
            hb.status == HeartbeatStatus.FIRING
            and hb.active_alert is not None
            and hb.active_alert.status == AlertStatus.FIRING
        ):
            continue

        overdue_sec = int(elapsed - deadline_seconds)
        last_str = (
            timezone.localtime(hb.last_ping_at).strftime("%Y-%m-%d %H:%M:%S")
            if hb.last_ping_at
            else "从未上报"
        )
        desc = (
            f"心跳监测器「{hb.name}」已超时未收到心跳上报。\n"
            f"- 预期周期：{hb.interval_seconds} 秒 + 宽限期：{hb.grace_seconds} 秒\n"
            f"- 最近心跳时间：{last_str}（已超时 {overdue_sec} 秒）\n"
            f"- 请检查上游监控采集器（如 Prometheus Watchdog / Zabbix / 定时任务）是否存活或网络中断。"
        )
        alert = _dispatch_heartbeat_alert_event(hb, status_val=AlertStatus.FIRING, description=desc)
        hb.status = HeartbeatStatus.FIRING
        if alert is not None:
            hb.active_alert = alert
        hb.save(update_fields=["status", "active_alert", "updated_at"])
        fired += 1
        details.append(
            {
                "heartbeat_id": hb.id,
                "name": hb.name,
                "overdue_seconds": overdue_sec,
                "alert_id": alert.id if alert else None,
            }
        )

    return {"checked": checked, "fired": fired, "details": details}
