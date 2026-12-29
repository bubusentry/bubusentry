"""Alert inhibition evaluator (suppress target symptom alerts when a matching source root-cause alert is firing)."""
from collections import defaultdict
from datetime import timedelta
import logging
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.matchers import alert_to_matcher_event, evaluate_matchers, resolve_matcher_field

from .broadcaster import publish_alert_event
from .models import Alert, AlertActionLog, AlertActionType, AlertHandlingStatus, AlertStatus, InhibitRule

logger = logging.getLogger(__name__)


def match_inhibit_rule(
    workspace_id: int,
    normalized_event: dict[str, Any],
) -> tuple[InhibitRule, Alert] | None:
    """
    Evaluate active InhibitRules for `workspace_id`.
    Returns `(inhibit_rule, source_alert)` if an active firing source alert suppresses `normalized_event`.
    """
    if normalized_event.get("status") == AlertStatus.RESOLVED:
        return None

    rules = list(
        InhibitRule.objects.filter(workspace_id=workspace_id, is_active=True).order_by("priority", "id")
    )
    if not rules:
        return None

    target_fp = normalized_event.get("fingerprint", "")
    active_sources: list[tuple[Alert, dict[str, Any]]] | None = None
    now = timezone.now()

    for rule in rules:
        if not evaluate_matchers(rule.target_matchers, normalized_event):
            continue

        if active_sources is None:
            qs = (
                Alert.objects.select_related("integration")
                .filter(
                    workspace_id=workspace_id,
                    status=AlertStatus.FIRING,
                    is_silenced=False,
                    is_inhibited=False,
                )
                .exclude(handling_status=AlertHandlingStatus.CLOSED)
                .order_by("-last_fired_at")[:500]
            )
            active_sources = [
                (a, alert_to_matcher_event(a))
                for a in qs
                if not target_fp or a.fingerprint != target_fp
            ]

        equal_keys = [str(k).strip() for k in (rule.equal_labels or []) if str(k).strip()]
        max_age = int(getattr(rule, "source_max_age_minutes", 0) or 0)
        freshness_cutoff = now - timedelta(minutes=max_age) if max_age > 0 else None

        for src_alert, src_view in active_sources:
            if freshness_cutoff is not None and src_alert.last_fired_at < freshness_cutoff:
                continue
            if not evaluate_matchers(rule.source_matchers, src_view):
                continue

            matched_all = True
            for eq_key in equal_keys:
                sv = resolve_matcher_field(src_view, eq_key)
                tv = resolve_matcher_field(normalized_event, eq_key)
                if not sv or sv != tv:
                    matched_all = False
                    break

            if matched_all:
                return rule, src_alert

    return None


def reconcile_inhibited_alerts(
    workspace_id: int | None = None,
    *,
    source_alert_id: int | None = None,
    source_alert_ids: list[int] | None = None,
    rule_id: int | None = None,
    alert_ids: list[int] | None = None,
    removed_rule_name: str = "",
    reason_hint: str = "",
) -> dict[str, int]:
    """
    Re-evaluate active inhibited alerts whose source alert resolved/closed or whose rule changed/disabled/deleted.
    Releases inhibition when no other active rule + firing source alert still suppresses them,
    routes still-firing alerts if applicable, and broadcasts `alerts.uninhibited` SSE.
    """
    now = timezone.now()
    qs = (
        Alert.objects.select_related("inhibited_by_rule", "inhibited_by_alert", "integration")
        .filter(is_inhibited=True)
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
    )
    if workspace_id is not None:
        qs = qs.filter(workspace_id=workspace_id)
    if source_alert_id is not None:
        qs = qs.filter(inhibited_by_alert_id=source_alert_id)
    if source_alert_ids is not None:
        qs = qs.filter(inhibited_by_alert_id__in=source_alert_ids)
    if rule_id is not None:
        qs = qs.filter(inhibited_by_rule_id=rule_id)
    if alert_ids is not None:
        qs = qs.filter(id__in=alert_ids)

    inhibited_alerts = list(qs.order_by("id"))
    if not inhibited_alerts:
        return {"checked": 0, "uninhibited": 0, "reassigned": 0}

    uninhibited_alerts: list[Alert] = []
    uninhibited_ids_by_ws: dict[int, list[int]] = defaultdict(list)
    reassigned_count = 0

    for alert in inhibited_alerts:
        event_view = alert_to_matcher_event(alert)
        fallback = match_inhibit_rule(alert.workspace_id, event_view)
        if fallback is not None:
            fb_rule, fb_src = fallback
            if fb_rule.id == alert.inhibited_by_rule_id and fb_src.id == alert.inhibited_by_alert_id:
                continue
            with transaction.atomic():
                updated = Alert.objects.filter(pk=alert.pk, is_inhibited=True).update(
                    inhibited_by_rule=fb_rule,
                    inhibited_by_alert=fb_src,
                    updated_at=now,
                )
                if updated:
                    AlertActionLog.objects.create(
                        workspace_id=alert.workspace_id,
                        alert=alert,
                        actor_name="system",
                        action_type=AlertActionType.INHIBITED,
                        comment=f"原抑制失效，自动切换命中抑制规则「{fb_rule.name}」（源告警 #{fb_src.id}）",
                    )
                    reassigned_count += 1
            continue

        if reason_hint:
            reason = reason_hint
        elif removed_rule_name:
            reason = f"抑制规则「{removed_rule_name}」已删除，自动解除抑制"
        elif alert.inhibited_by_rule and not alert.inhibited_by_rule.is_active:
            reason = f"抑制规则「{alert.inhibited_by_rule.name}」已停用，自动解除抑制"
        elif alert.inhibited_by_alert and (
            alert.inhibited_by_alert.status == AlertStatus.RESOLVED
            or alert.inhibited_by_alert.handling_status == AlertHandlingStatus.CLOSED
        ):
            reason = f"源告警 #{alert.inhibited_by_alert_id} 已恢复/关闭，自动解除抑制"
        elif (
            alert.inhibited_by_rule
            and int(getattr(alert.inhibited_by_rule, "source_max_age_minutes", 0) or 0) > 0
            and alert.inhibited_by_alert
            and alert.inhibited_by_alert.last_fired_at
            < now - timedelta(minutes=int(alert.inhibited_by_rule.source_max_age_minutes))
        ):
            reason = (
                f"源告警 #{alert.inhibited_by_alert_id} 已超过规则「{alert.inhibited_by_rule.name}」"
                f"有效时效（{alert.inhibited_by_rule.source_max_age_minutes} 分钟），自动解除抑制"
            )
        else:
            reason = "原抑制条件已不再满足，自动解除抑制"

        with transaction.atomic():
            updated = Alert.objects.filter(pk=alert.pk, is_inhibited=True).update(
                is_inhibited=False,
                inhibited_by_rule=None,
                inhibited_by_alert=None,
                updated_at=now,
            )
            if updated:
                alert.is_inhibited = False
                alert.inhibited_by_rule = None
                alert.inhibited_by_alert = None
                alert.updated_at = now
                AlertActionLog.objects.create(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    actor_name="system",
                    action_type=AlertActionType.UNINHIBITED,
                    comment=reason,
                )
                uninhibited_alerts.append(alert)
                uninhibited_ids_by_ws[alert.workspace_id].append(alert.id)

    if uninhibited_alerts:
        from apps.incidents.service import route_and_group_alert

        for alert in uninhibited_alerts:
            if (
                alert.status == AlertStatus.FIRING
                and not alert.is_silenced
                and alert.incident_id is None
            ):
                try:
                    route_and_group_alert(alert)
                except Exception as exc:
                    logger.warning(
                        "Failed to route uninhibited alert #%s into incident: %s",
                        alert.id,
                        exc,
                    )

        for ws_id, ids in uninhibited_ids_by_ws.items():
            try:
                publish_alert_event(
                    ws_id,
                    "alerts.uninhibited",
                    {"alert_ids": ids},
                )
            except Exception as exc:
                logger.warning("Failed to publish alerts.uninhibited for workspace #%s: %s", ws_id, exc)

    return {
        "checked": len(inhibited_alerts),
        "uninhibited": len(uninhibited_alerts),
        "reassigned": reassigned_count,
    }
