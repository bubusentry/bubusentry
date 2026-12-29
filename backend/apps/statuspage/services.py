"""Status Page domain services: 90-day uptime bars, maintenance linkage, AI redacted polish, RSS & subscribers."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import smtplib
import socket
import uuid
from datetime import datetime, time as dt_time, timedelta
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import requests
from django.core import signing
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from apps.alerts.models import SilenceRule
from apps.common.metrics_store import incr_runtime_counter
from apps.common.reliability import (
    DeliveryDisposition,
    claim_leased_row,
    classify_http_delivery_exception,
    classify_smtp_delivery_exception,
    finalize_leased_row,
)
from apps.notifications.plugins import channel_plugin_registry

from .models import (
    ComponentStatus,
    NoticeImpact,
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberChannelType,
    SubscriberDeliveryStatus,
)

logger = logging.getLogger(__name__)

STATUS_SEVERITY_ORDER = {
    ComponentStatus.OPERATIONAL: 0,
    ComponentStatus.MAINTENANCE: 1,
    ComponentStatus.DEGRADED: 2,
    ComponentStatus.PARTIAL_OUTAGE: 3,
    ComponentStatus.MAJOR_OUTAGE: 4,
}

IMPACT_TO_COMPONENT_STATUS = {
    NoticeImpact.NONE: ComponentStatus.OPERATIONAL,
    NoticeImpact.MAINTENANCE: ComponentStatus.MAINTENANCE,
    NoticeImpact.MINOR: ComponentStatus.DEGRADED,
    NoticeImpact.MAJOR: ComponentStatus.PARTIAL_OUTAGE,
    NoticeImpact.CRITICAL: ComponentStatus.MAJOR_OUTAGE,
}

_UNLOCK_SALT = "bubusentry-statuspage-unlock-v1"
_UNLOCK_MAX_AGE_SECONDS = 86400 * 7


def issue_status_page_unlock_token(page: StatusPage) -> str:
    pw_fp = hashlib.sha256((page.password_hash or "").encode("utf-8")).hexdigest()[:16]
    return signing.dumps({"page_id": page.id, "slug": page.slug, "fp": pw_fp}, salt=_UNLOCK_SALT)


def verify_status_page_unlock_token(page: StatusPage, token: str) -> bool:
    if not token:
        return False
    try:
        data = signing.loads(token, salt=_UNLOCK_SALT, max_age=_UNLOCK_MAX_AGE_SECONDS)
    except Exception:
        return False
    pw_fp = hashlib.sha256((page.password_hash or "").encode("utf-8")).hexdigest()[:16]
    return (
        isinstance(data, dict)
        and data.get("page_id") == page.id
        and data.get("slug") == page.slug
        and data.get("fp") == pw_fp
    )


def compute_overall_page_status(components: list[StatusComponent]) -> dict[str, str]:
    worst = ComponentStatus.OPERATIONAL
    for c in components:
        if STATUS_SEVERITY_ORDER.get(c.status, 0) > STATUS_SEVERITY_ORDER.get(worst, 0):
            worst = c.status
    labels = {
        ComponentStatus.OPERATIONAL: "所有服务运行正常",
        ComponentStatus.MAINTENANCE: "当前存在计划维护窗口",
        ComponentStatus.DEGRADED: "部分服务性能降级",
        ComponentStatus.PARTIAL_OUTAGE: "部分核心服务中断",
        ComponentStatus.MAJOR_OUTAGE: "系统发生重大服务中断",
    }
    return {"status": worst, "label": labels.get(worst, "所有服务运行正常")}


def recompute_components_status(page_id: int, component_ids) -> None:
    """Recompute public StatusComponent statuses solely from active PUBLISHED notices (worst impact wins)."""
    ids = sorted({int(cid) for cid in component_ids if cid})
    if not ids:
        return
    active_published = list(
        StatusNotice.objects.filter(
            status_page_id=page_id,
            is_published=True,
            affected_components__id__in=ids,
        )
        .exclude(status=NoticeStatus.RESOLVED)
        .prefetch_related("affected_components")
        .distinct()
    )
    worst_by_comp: dict[int, str] = {cid: ComponentStatus.OPERATIONAL for cid in ids}
    for n in active_published:
        mapped = IMPACT_TO_COMPONENT_STATUS.get(n.impact, ComponentStatus.DEGRADED)
        for c in n.affected_components.all():
            if c.id in worst_by_comp:
                if STATUS_SEVERITY_ORDER.get(mapped, 0) > STATUS_SEVERITY_ORDER.get(worst_by_comp[c.id], 0):
                    worst_by_comp[c.id] = mapped
    for cid, target_status in worst_by_comp.items():
        StatusComponent.objects.filter(pk=cid, status_page_id=page_id).update(status=target_status)


def _merge_interval_union_minutes(intervals: list[tuple[datetime, datetime]]) -> float:
    """Compute exact union duration in minutes for possibly overlapping `[start, end]` intervals."""
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda pair: pair[0])
    cur_start, cur_end = ordered[0]
    total_seconds = 0.0
    for nxt_start, nxt_end in ordered[1:]:
        if nxt_start <= cur_end:
            if nxt_end > cur_end:
                cur_end = nxt_end
        else:
            total_seconds += max(0.0, (cur_end - cur_start).total_seconds())
            cur_start, cur_end = nxt_start, nxt_end
    total_seconds += max(0.0, (cur_end - cur_start).total_seconds())
    return total_seconds / 60.0


def compute_component_90d_uptime(
    component: StatusComponent,
    notices: list[StatusNotice],
    days: int = 90,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute daily 90-day uptime bars and aggregate availability % using exact outage interval union."""
    now = now or timezone.now()
    local_now = timezone.localtime(now)
    tz = local_now.tzinfo
    today = local_now.date()
    start_date = today - timedelta(days=days - 1)

    comp_notices = [n for n in notices if n.is_published and any(c.id == component.id for c in n.affected_components.all())]

    bars: list[dict[str, Any]] = []
    total_tracked_minutes = 0.0
    total_outage_minutes = 0.0

    for offset in range(days):
        d = start_date + timedelta(days=offset)
        day_start = datetime.combine(d, dt_time(0, 0), tzinfo=tz)
        day_end = min(local_now, day_start + timedelta(days=1)) if d == today else (day_start + timedelta(days=1))
        day_total_min = max(1.0, (day_end - day_start).total_seconds() / 60.0)
        total_tracked_minutes += day_total_min

        worst_status = ComponentStatus.OPERATIONAL
        outage_intervals: list[tuple[datetime, datetime]] = []
        notice_count = 0

        for n in comp_notices:
            n_start = timezone.localtime(n.started_at)
            n_end = timezone.localtime(n.resolved_at) if n.resolved_at else local_now
            if n_end <= day_start or n_start >= day_end:
                continue
            ov_start = max(day_start, n_start)
            ov_end = min(day_end, n_end)
            if ov_end <= ov_start:
                continue
            notice_count += 1
            mapped_st = IMPACT_TO_COMPONENT_STATUS.get(n.impact, ComponentStatus.DEGRADED)
            if STATUS_SEVERITY_ORDER.get(mapped_st, 0) > STATUS_SEVERITY_ORDER.get(worst_status, 0):
                worst_status = mapped_st
            if n.impact in (NoticeImpact.MAJOR, NoticeImpact.CRITICAL, NoticeImpact.MINOR):
                outage_intervals.append((ov_start, ov_end))

        outage_min = min(_merge_interval_union_minutes(outage_intervals), day_total_min)
        total_outage_minutes += outage_min
        day_uptime = round(max(0.0, (1.0 - outage_min / day_total_min) * 100.0), 2)

        if d == today and STATUS_SEVERITY_ORDER.get(component.status, 0) > STATUS_SEVERITY_ORDER.get(worst_status, 0):
            worst_status = component.status

        bars.append(
            {
                "date": d.isoformat(),
                "status": worst_status,
                "downtime_minutes": int(round(outage_min)),
                "uptime_pct": day_uptime,
                "notice_count": notice_count,
            }
        )

    overall_pct = round(max(0.0, (1.0 - total_outage_minutes / max(1.0, total_tracked_minutes)) * 100.0), 3)
    return {
        "uptime_90d_pct": overall_pct,
        "bars": bars,
    }


def get_upcoming_maintenance_windows(page: StatusPage, limit: int = 5) -> list[dict[str, Any]]:
    """Surface workspace SilenceRules flagged `is_maintenance=True` (Sprint 11.1 linkage)."""
    if not page.auto_show_maintenance:
        return []
    rules = list(
        SilenceRule.objects.filter(
            workspace_id=page.workspace_id,
            is_active=True,
            is_maintenance=True,
        ).order_by("-created_at")[:20]
    )
    items: list[dict[str, Any]] = []
    for r in rules:
        windows = r.preview_next_windows(count=2)
        if not windows:
            continue
        first_w = windows[0]
        items.append(
            {
                "id": r.id,
                "title": r.name,
                "reason": r.reason,
                "mode": r.mode,
                "active_now": bool(r.is_effective_at()),
                "next_start": first_w.get("start"),
                "next_end": first_w.get("end"),
                "timezone": first_w.get("timezone") or r.timezone_name,
            }
        )
        if len(items) >= limit:
            break
    return items


def _strip_internal_details(text: str) -> str:
    """Deterministic hygiene pass: strip private IPs, stack traces & internal host/port strings."""
    if not text:
        return ""
    cleaned = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b", "[内部节点]", text)
    cleaned = re.sub(r"\b[a-zA-Z0-9_-]+\.(?:internal|local|corp|lan)\b", "[内部服务]", cleaned, flags=re.I)
    cleaned = re.sub(r"Traceback \(most recent call last\):[\s\S]*", "", cleaned)
    return cleaned.strip()


def polish_incident_for_status_page(
    incident,
    *,
    affected_component_names: list[str] | None = None,
    target_status: str = NoticeStatus.INVESTIGATING,
) -> dict[str, Any]:
    """
    Generate a customer-facing, sanitized Status Page announcement draft from an internal Incident.
    Uses workspace's configured LLM provider when available; falls back cleanly to a deterministic polite template.
    """
    comp_text = "、".join(affected_component_names or []) or "相关线上服务"

    stage_copy = {
        NoticeStatus.INVESTIGATING: f"我们监测到「{comp_text}」当前出现服务异常，工程团队正在紧急排查定位原因，我们将持续同步最新进展。",
        NoticeStatus.IDENTIFIED: f"工程团队已定位引起「{comp_text}」异常的原因，正在实施修复与恢复措施，请稍候。",
        NoticeStatus.MONITORING: f"针对「{comp_text}」的修复措施已部署生效，目前服务已基本恢复，团队正在持续观察稳定性指标。",
        NoticeStatus.RESOLVED: f"「{comp_text}」异常已完全恢复正常，感谢您的耐心等待与理解。我们将在内部完成复盘以持续提升服务稳定性。",
    }
    fallback_title = (
        f"{comp_text}服务异常通报"
        if target_status != NoticeStatus.RESOLVED
        else f"{comp_text}服务已恢复正常"
    )
    fallback_msg = stage_copy.get(target_status, stage_copy[NoticeStatus.INVESTIGATING])

    # Try workspace configured AI provider chain (primary -> fallback -> workspace default) with redaction & audit
    fallback_reason = "当前空间未配置或未启用 AI 主模型，已使用标准化脱敏模板"
    try:
        from apps.aiops.engine import invoke_ai_text
        from apps.aiops.models import AiScenario

        timelines = list(incident.timelines.all().order_by("-created_at")[:8])
        raw_summary = "\n".join(
            f"- [{t.event_type}] {_strip_internal_details(t.content[:240])}"
            for t in timelines
            if t.content
        )

        system_prompt = (
            "你是一位专业的技术公关与 SRE 状态页公告编辑。请把内部故障信息改写为面向外部客户/业务方的"
            "简洁、诚恳、得体的中文状态页通报。\n"
            "严格要求：\n"
            "1. 严禁出现任何内网 IP、主机名、数据库表名、代码堆栈、员工姓名、告警指纹、内部工单号；\n"
            "2. 输出纯 JSON：{\"title\": \"<=36字对外标题\", \"message\": \"80~180字清晰对外说明\", "
            "\"impact\": \"minor|major|critical|maintenance（可选，由业务影响评估）\"}。"
        )
        user_prompt = (
            f"受影响对外组件：{comp_text}\n"
            f"当前通报阶段：{target_status}\n"
            f"内部故障概要：{_strip_internal_details(incident.title)}\n"
            f"内部进展摘录：\n{raw_summary or '工程团队正在处理中'}"
        )
        ai_out = invoke_ai_text(
            incident.workspace_id,
            scenario=AiScenario.INCIDENT_TRIAGE,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            context={
                "sub_scenario": "status_notice_polish",
                "component_names": affected_component_names or [],
                "target_status": target_status,
            },
            temperature=0.3,
            max_tokens=400,
            audit_incident=incident,
            audit_scenario=AiScenario.INCIDENT_TRIAGE,
        )
        if ai_out is not None:
            content = (ai_out.get("content") or "").strip()
            provider_name = ai_out.get("provider_name") or ""
            match = re.search(r"\{[\s\S]*\}", content)
            if match:
                parsed = json.loads(match.group(0))
                ai_title = _strip_internal_details(str(parsed.get("title") or "")).strip()
                ai_msg = _strip_internal_details(str(parsed.get("message") or "")).strip()
                raw_ai_impact = str(parsed.get("impact") or parsed.get("suggested_impact") or "").strip().lower()
                ai_impact = raw_ai_impact if raw_ai_impact in NoticeImpact.values else ""
                if ai_title and ai_msg:
                    return {
                        "title": ai_title[:160],
                        "message": ai_msg[:1500],
                        "suggested_status": target_status,
                        "suggested_impact": ai_impact,
                        "used_ai": True,
                        "provider_name": provider_name,
                        "fallback_reason": "",
                    }
            fallback_reason = f"AI 模型「{provider_name}」未返回有效 JSON 润色结果，已回退标准化模板"
    except Exception as exc:
        logger.info("StatusPage AI polish fell back to deterministic template: %s", exc)
        fallback_reason = f"AI 润色调用失败（{exc}），已回退标准化模板"

    return {
        "title": fallback_title,
        "message": fallback_msg,
        "suggested_status": target_status,
        "suggested_impact": "",
        "used_ai": False,
        "provider_name": "",
        "fallback_reason": fallback_reason,
    }


# Backward-compatible aliases delegating to shared `apps.common.reliability` classifiers (BE-P1-2)
_classify_http_exception = classify_http_delivery_exception
_classify_email_exception = classify_smtp_delivery_exception


def _deliver_to_single_subscriber(
    page: StatusPage,
    sub: StatusSubscriber,
    *,
    title: str,
    status_label: str,
    update_message: str,
    comp_names: list[str],
    body_bytes: bytes,
    delivery_key: str = "",
    event_name: str = "status_page.notice_updated",
) -> tuple[bool, str, DeliveryDisposition | None]:
    try:
        if sub.channel_type == SubscriberChannelType.WEBHOOK:
            headers = {
                "Content-Type": "application/json",
                "X-BubuSentry-Event": event_name,
            }
            if delivery_key:
                headers["X-BubuSentry-Delivery-ID"] = delivery_key
            secret = sub.get_secret()
            if secret:
                from apps.common.secrets import sign_hmac_sha256

                headers["X-BubuSentry-Signature"] = sign_hmac_sha256(body_bytes, secret)
            resp = requests.post(sub.target, data=body_bytes, headers=headers, timeout=(3.0, 5.0))
            if 200 <= resp.status_code < 300:
                return True, "", None
            return False, f"HTTP {resp.status_code}", DeliveryDisposition.EXPLICIT_REJECT
        if sub.channel_type == SubscriberChannelType.EMAIL:
            ch = page.email_channel
            if ch is None or ch.workspace_id != page.workspace_id:
                return (
                    False,
                    "未绑定邮件发信通道：请在「编辑状态页」中选择本空间已配置的邮件 (SMTP) 通知通道",
                    DeliveryDisposition.EXPLICIT_REJECT,
                )
            if not ch.is_active:
                return (
                    False,
                    f"所绑定的邮件发信通道「{ch.name}」已停用，请先启用或更换发信通道",
                    DeliveryDisposition.EXPLICIT_REJECT,
                )
            plugin = channel_plugin_registry.get_or_none(ch.channel_type)
            if not plugin or not plugin.has_capability("push_email"):
                return (
                    False,
                    f"所绑定通道「{ch.name}」未声明邮件发送能力 (push_email)，请重新选择",
                    DeliveryDisposition.EXPLICIT_REJECT,
                )
            plugin.send_direct_email(
                ch.get_decrypted_config(),
                to_emails=[sub.target],
                subject=f"[{page.title}] {title} ({status_label})",
                body_text=(
                    f"{title}\n"
                    f"状态：{status_label}\n"
                    f"受影响组件：{', '.join(comp_names) or '-'}\n\n"
                    f"{update_message}"
                ),
                timeout=6,
            )
            return True, "", None
        return False, f"不支持的订阅渠道类型：{sub.channel_type}", DeliveryDisposition.EXPLICIT_REJECT
    except Exception as exc:
        disposition = (
            _classify_email_exception(exc)
            if sub.channel_type == SubscriberChannelType.EMAIL
            else _classify_http_exception(exc)
        )
        logger.warning(
            "StatusPage subscriber delivery failed (sub=%s, disposition=%s): %s",
            sub.id,
            disposition.value,
            exc,
        )
        if disposition == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            return (
                False,
                f"请求已发出但等待响应超时/中断，接收状态未知（请人工核对）：{exc}"[:300],
                disposition,
            )
        return False, str(exc)[:300], disposition


def test_status_subscriber(subscriber: StatusSubscriber) -> dict[str, Any]:
    """Send a one-shot connectivity test to a single StatusSubscriber via the shared delivery engine."""
    page = subscriber.status_page
    now_iso = timezone.now().isoformat()
    title = "状态页订阅推送连通性测试"
    status_label = "测试验证"
    update_message = (
        f"这是一条来自状态页「{page.title}」的测试推送，用于验证您的"
        f"{'邮箱' if subscriber.channel_type == SubscriberChannelType.EMAIL else 'Webhook'}订阅配置是否正常连通。"
        "本条测试不会对外展示，也不会影响 90 天可用率统计。"
    )
    payload = {
        "event": "status_page.test",
        "status_page": {"slug": page.slug, "title": page.title},
        "notice": {
            "id": 0,
            "title": title,
            "status": "test",
            "status_label": status_label,
            "impact": "none",
            "affected_components": [],
            "update_message": update_message,
            "updated_at": now_iso,
        },
    }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ok, err, _ = _deliver_to_single_subscriber(
        page,
        subscriber,
        title=title,
        status_label=status_label,
        update_message=update_message,
        comp_names=[],
        body_bytes=body_bytes,
        delivery_key=f"sp-test-{subscriber.id}-{uuid.uuid4().hex[:8]}",
        event_name="status_page.test",
    )
    return {
        "ok": ok,
        "detail": (
            f"测试消息已成功发送至 {subscriber.target}"
            if ok
            else (err or "测试推送失败")
        ),
        "channel_type": subscriber.channel_type,
        "target": subscriber.target,
    }


def schedule_status_delivery_task(
    notice_id: int,
    publish_version: int,
    *,
    delivery_id: int | None = None,
) -> tuple[bool, str]:
    """Safely enqueue a StatusPage delivery Celery task without ever leaking broker 500s (#11)."""
    try:
        from .tasks import deliver_status_notice_subscribers_task

        if delivery_id is not None:
            deliver_status_notice_subscribers_task.delay(notice_id, publish_version, delivery_id=delivery_id)
        else:
            deliver_status_notice_subscribers_task.delay(notice_id, publish_version)
        return True, ""
    except Exception as exc:
        incr_runtime_counter("statuspage_enqueue_failed_total")
        logger.warning(
            "Failed to enqueue status subscriber delivery (notice=%s, v=%s, delivery_id=%s): %s",
            notice_id,
            publish_version,
            delivery_id,
            exc,
        )
        return False, str(exc)[:200]


def enqueue_status_subscriber_deliveries(
    page: StatusPage,
    notice: StatusNotice,
    update_message: str,
) -> dict[str, Any]:
    """
    Create per-(notice, publish_version, subscriber) PENDING delivery rows with a FULL immutable
    publish snapshot inside the caller's active transaction, and schedule async Celery execution
    strictly inside `transaction.on_commit`.
    """
    subs = list(StatusSubscriber.objects.filter(status_page=page, is_active=True))
    StatusNotice.objects.filter(pk=notice.pk).update(publish_version=F("publish_version") + 1)
    notice.refresh_from_db(fields=["publish_version"])
    ver = int(notice.publish_version or 1)

    if not subs:
        return {
            "publish_version": ver,
            "queued": 0,
            "task_enqueued": None,
            "enqueue_error": "",
            "sent": 0,
            "failed": 0,
        }

    comp_names = list(notice.affected_components.values_list("name", flat=True))
    snap_title = (notice.title or "")[:255]
    snap_status = notice.status or NoticeStatus.INVESTIGATING
    snap_status_label = notice.get_status_display()
    snap_impact = notice.impact or NoticeImpact.MINOR

    rows = [
        StatusSubscriberDelivery(
            workspace_id=page.workspace_id,
            status_page=page,
            notice=notice,
            publish_version=ver,
            subscriber=sub,
            snapshot_title=snap_title,
            snapshot_status=snap_status,
            snapshot_status_label=snap_status_label,
            snapshot_impact=snap_impact,
            snapshot_components_json=comp_names,
            message=update_message,
            status=SubscriberDeliveryStatus.PENDING,
        )
        for sub in subs
    ]
    StatusSubscriberDelivery.objects.bulk_create(rows, ignore_conflicts=True)

    stats: dict[str, Any] = {
        "publish_version": ver,
        "queued": len(subs),
        "task_enqueued": None,
        "enqueue_error": "",
        "sent": 0,
        "failed": 0,
    }

    def _on_commit_enqueue(nid=notice.id, version=ver, target_stats=stats):
        ok, err = schedule_status_delivery_task(nid, version)
        target_stats["task_enqueued"] = ok
        target_stats["enqueue_error"] = err

    transaction.on_commit(_on_commit_enqueue)
    return stats


def invalidate_notice_deliveries_on_retract(notice: StatusNotice) -> int:
    """
    Record invalidated publish version floor on notice retract (#02) and cancel all unstarted or
    expired-lease deliveries for versions <= current publish_version inside the retract transaction.
    In-flight SENDING deliveries with active leases remain untouched so their HTTP outcomes are preserved.
    """
    now = timezone.now()
    notice.refresh_from_db(fields=["publish_version", "min_valid_publish_version"])
    new_floor = max(int(notice.min_valid_publish_version or 0), int(notice.publish_version or 0) + 1)
    StatusNotice.objects.filter(pk=notice.pk).update(min_valid_publish_version=new_floor)
    notice.min_valid_publish_version = new_floor
    cancelled = (
        StatusSubscriberDelivery.objects.filter(
            notice_id=notice.id,
            publish_version__lt=new_floor,
        )
        .filter(
            Q(status__in=[SubscriberDeliveryStatus.PENDING, SubscriberDeliveryStatus.FAILED])
            | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__lte=now)
            | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__isnull=True)
        )
        .update(
            status=SubscriberDeliveryStatus.SKIPPED,
            lease_expires_at=None,
            error_msg="通报已撤回，旧版本投递已作废",
            attempted_at=now,
        )
    )
    return int(cancelled)


def execute_status_subscriber_deliveries(
    notice_id: int,
    publish_version: int,
    *,
    lease_seconds: int = 30,
    max_attempts: int = 3,
    delivery_id: int | None = None,
) -> dict[str, int]:
    """
    Atomically claim and deliver `(notice_id, publish_version)` (or a single targeted `delivery_id` #04)
    to subscribers (#02, #04, #08, #09):
      - Re-checks `notice.is_published` AND `publish_version >= notice.min_valid_publish_version`
        before dispatching AND before each subscriber claim so retracted versions NEVER resurrect
        even after a subsequent republish.
      - When `delivery_id` is given (manual single-row retry), strictly scopes processing to that row
        so other failed rows of the same version are NOT inadvertently triggered.
      - Transitions exhausted expired-lease SENDING rows to UNKNOWN (needs manual reconciliation).
      - Claims each delivery row atomically (`PENDING/FAILED/expired-SENDING -> SENDING` with lease)
        so concurrent workers NEVER duplicate-POST the same subscriber.
      - Uses the immutable per-version snapshot (`snapshot_title`, `snapshot_status`, `snapshot_impact`,
        `snapshot_components_json`, `message`) so subsequent edits never mix fields across versions.
    """
    notice = StatusNotice.objects.select_related("status_page__email_channel").filter(pk=notice_id).first()
    if not notice:
        return {"sent": 0, "failed": 0, "skipped": 0, "unknown": 0}
    page = notice.status_page
    now = timezone.now()

    scope_qs = StatusSubscriberDelivery.objects.filter(
        notice_id=notice_id,
        publish_version=publish_version,
    )
    if delivery_id is not None:
        scope_qs = scope_qs.filter(pk=delivery_id)

    if not notice.is_published or int(publish_version) < int(notice.min_valid_publish_version or 0):
        cancelled = (
            scope_qs.filter(
                Q(status__in=[SubscriberDeliveryStatus.PENDING, SubscriberDeliveryStatus.FAILED])
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__lte=now)
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__isnull=True)
            ).update(
                status=SubscriberDeliveryStatus.SKIPPED,
                lease_expires_at=None,
                lease_token="",
                revision=F("revision") + 1,
                error_msg="通报已撤回或版本已作废，已取消投递",
                attempted_at=now,
            )
        )
        return {"sent": 0, "failed": 0, "skipped": int(cancelled), "unknown": 0}

    deliveries = list(scope_qs.select_related("subscriber").order_by("id"))
    if not deliveries:
        return {"sent": 0, "failed": 0, "skipped": 0, "unknown": 0}

    fallback_comp_names: list[str] | None = None
    lease_ttl = max(10, int(lease_seconds or 30))
    sent = 0
    failed = 0
    skipped = 0
    marked_unknown = 0

    for d in deliveries:
        if d.status in (
            SubscriberDeliveryStatus.SUCCESS,
            SubscriberDeliveryStatus.SKIPPED,
            SubscriberDeliveryStatus.UNKNOWN,
        ):
            skipped += 1
            continue

        claim_ts = timezone.now()
        # Re-verify notice is still published and version still valid before claiming each subscriber (#02)
        still_valid = StatusNotice.objects.filter(
            pk=notice_id,
            is_published=True,
            min_valid_publish_version__lte=publish_version,
        ).exists()
        if not still_valid:
            StatusSubscriberDelivery.objects.filter(
                pk=d.pk,
            ).filter(
                Q(status__in=[SubscriberDeliveryStatus.PENDING, SubscriberDeliveryStatus.FAILED])
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__lte=claim_ts)
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__isnull=True)
            ).update(
                status=SubscriberDeliveryStatus.SKIPPED,
                lease_expires_at=None,
                lease_token="",
                revision=F("revision") + 1,
                error_msg="通报已撤回或版本已作废，已取消投递",
                attempted_at=claim_ts,
            )
            skipped += 1
            continue

        # Re-read LIVE subscriber state & target config before claiming each row (R6 #05)
        live_sub = StatusSubscriber.objects.filter(
            pk=d.subscriber_id,
            status_page_id=page.id,
            workspace_id=notice.workspace_id,
        ).first()
        if not live_sub or not live_sub.is_active:
            StatusSubscriberDelivery.objects.filter(pk=d.pk).filter(
                Q(status__in=[SubscriberDeliveryStatus.PENDING, SubscriberDeliveryStatus.FAILED])
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__lte=claim_ts)
                | Q(status=SubscriberDeliveryStatus.SENDING, lease_expires_at__isnull=True)
            ).update(
                status=SubscriberDeliveryStatus.SKIPPED,
                lease_expires_at=None,
                lease_token="",
                revision=F("revision") + 1,
                error_msg="订阅者已停用或已移出状态页",
                attempted_at=claim_ts,
            )
            skipped += 1
            continue

        # G3: ANY expired-lease SENDING row has ambiguous receipt (receiver may have already received it
        # before our worker died). Transition IMMEDIATELY to UNKNOWN for operator review rather than auto-resending!
        if (
            d.status == SubscriberDeliveryStatus.SENDING
            and (d.lease_expires_at is None or d.lease_expires_at <= claim_ts)
        ):
            unk = (
                StatusSubscriberDelivery.objects.filter(
                    pk=d.pk,
                    status=SubscriberDeliveryStatus.SENDING,
                )
                .filter(Q(lease_expires_at__lte=claim_ts) | Q(lease_expires_at__isnull=True))
                .update(
                    status=SubscriberDeliveryStatus.UNKNOWN,
                    lease_expires_at=None,
                    lease_token="",
                    revision=F("revision") + 1,
                    error_msg="投递过程在结果写回前中断且租约过期，接收状态未知，已暂停自动重发并等待人工核对",
                    attempted_at=claim_ts,
                )
            )
            if unk:
                marked_unknown += 1
            else:
                skipped += 1
            continue

        # Claim ONLY explicit PENDING or auto-retriable FAILED rows via single-table conditional UPDATE (G2 / G3)
        claimable_q = Q(status=SubscriberDeliveryStatus.PENDING) | Q(
            status=SubscriberDeliveryStatus.FAILED,
            auto_retry_disabled=False,
        )
        active_sub_exists = Exists(
            StatusSubscriber.objects.filter(
                pk=OuterRef("subscriber_id"),
                status_page_id=page.id,
                is_active=True,
            )
        )
        valid_notice_exists = Exists(
            StatusNotice.objects.filter(
                pk=OuterRef("notice_id"),
                is_published=True,
                min_valid_publish_version__lte=publish_version,
            )
        )
        claim = claim_leased_row(
            StatusSubscriberDelivery,
            d.pk,
            running_status=SubscriberDeliveryStatus.SENDING,
            claimable_q=claimable_q,
            lease_seconds=lease_ttl,
            max_attempts=max_attempts,
            exists_checks=[active_sub_exists, valid_notice_exists],
            extra_updates={
                "revision": F("revision") + 1,
                "attempted_at": claim_ts,
            },
            now=claim_ts,
        )
        if not claim.claimed:
            skipped += 1
            continue

        # Re-read LIVE subscriber after claim AND verify active/ownership (R7 #06: never send to disabled/deleted sub!)
        live_sub = StatusSubscriber.objects.filter(
            pk=d.subscriber_id,
            status_page_id=page.id,
            workspace_id=notice.workspace_id,
        ).first()
        if not live_sub or not live_sub.is_active:
            finalize_leased_row(
                StatusSubscriberDelivery,
                d.pk,
                claim.lease_token,
                running_status=SubscriberDeliveryStatus.SENDING,
                target_status=SubscriberDeliveryStatus.SKIPPED,
                extra_updates={
                    "revision": F("revision") + 1,
                    "error_msg": "订阅者已停用或已移出状态页",
                    "attempted_at": timezone.now(),
                },
            )
            skipped += 1
            continue

        snap_title = d.snapshot_title or notice.title
        snap_status = d.snapshot_status or notice.status
        snap_status_label = d.snapshot_status_label or notice.get_status_display()
        snap_impact = d.snapshot_impact or notice.impact
        if isinstance(d.snapshot_components_json, list) and (d.snapshot_components_json or d.snapshot_title):
            comp_names = list(d.snapshot_components_json)
        else:
            if fallback_comp_names is None:
                fallback_comp_names = list(notice.affected_components.values_list("name", flat=True))
            comp_names = fallback_comp_names
        msg = d.message or snap_title
        delivery_key = f"notice-{notice.id}-v{publish_version}-sub-{live_sub.id}"

        payload = {
            "event": "status_page.notice_updated",
            "delivery_id": delivery_key,
            "publish_version": publish_version,
            "status_page": {"name": page.name, "slug": page.slug, "title": page.title},
            "notice": {
                "id": notice.id,
                "title": snap_title,
                "status": snap_status,
                "impact": snap_impact,
                "affected_components": comp_names,
                "message": msg,
                "updated_at": claim_ts.isoformat(),
            },
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        ok, err, disposition = _deliver_to_single_subscriber(
            page,
            live_sub,
            title=snap_title,
            status_label=snap_status_label,
            update_message=msg,
            comp_names=comp_names,
            body_bytes=body_bytes,
            delivery_key=delivery_key,
        )
        if ok:
            target_status = SubscriberDeliveryStatus.SUCCESS
        elif disposition == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            target_status = SubscriberDeliveryStatus.UNKNOWN
        else:
            target_status = SubscriberDeliveryStatus.FAILED

        # Fence result writeback strictly on unique `lease_token` via shared `finalize_leased_row`
        finalized = finalize_leased_row(
            StatusSubscriberDelivery,
            d.pk,
            claim.lease_token,
            running_status=SubscriberDeliveryStatus.SENDING,
            target_status=target_status,
            extra_updates={
                "error_msg": err,
                "revision": F("revision") + 1,
                "attempted_at": timezone.now(),
            },
        )
        if finalized:
            if ok:
                sent += 1
            elif target_status == SubscriberDeliveryStatus.UNKNOWN:
                marked_unknown += 1
            else:
                failed += 1
        else:
            skipped += 1
    return {"sent": sent, "failed": failed, "skipped": skipped, "unknown": marked_unknown}


def notify_status_subscribers(page: StatusPage, notice: StatusNotice, update_message: str) -> dict[str, int]:
    """Enqueue version-deduped async subscriber deliveries (non-blocking inside HTTP publish requests)."""
    return enqueue_status_subscriber_deliveries(page, notice, update_message)


def render_status_page_rss(page: StatusPage, notices: list[StatusNotice], page_url: str) -> str:
    """Render RFC-compliant RSS 2.0 XML for a public StatusPage using strictly public updates."""
    items_xml = []
    for n in notices[:30]:
        public_updates = [u for u in n.updates.all() if getattr(u, "is_public", True)]
        latest = public_updates[0] if public_updates else None
        desc = latest.message if latest else ""
        pub_date = timezone.localtime(n.updated_at or n.created_at).strftime("%a, %d %b %Y %H:%M:%S %z")
        items_xml.append(
            f"    <item>\n"
            f"      <title>{xml_escape(f'[{n.get_status_display()}] {n.title}')}</title>\n"
            f"      <link>{xml_escape(page_url)}</link>\n"
            f"      <guid isPermaLink=\"false\">status-notice-{page.id}-{n.id}-{int((n.updated_at or n.created_at).timestamp())}</guid>\n"
            f"      <pubDate>{pub_date}</pubDate>\n"
            f"      <description>{xml_escape(desc)}</description>\n"
            f"    </item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "  <channel>\n"
        f"    <title>{xml_escape(page.title)}</title>\n"
        f"    <link>{xml_escape(page_url)}</link>\n"
        f"    <description>{xml_escape(page.subtitle or page.title)}</description>\n"
        + "\n".join(items_xml)
        + "\n  </channel>\n</rss>\n"
    )
