"""Silence rule matching evaluator and automatic expiration / deactivation reconciliation."""
import logging
from collections import defaultdict
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.matchers import alert_to_matcher_event, evaluate_matchers

from .broadcaster import publish_alert_event
from .models import Alert, AlertActionLog, AlertActionType, AlertHandlingStatus, AlertStatus, SilenceRule

logger = logging.getLogger(__name__)


def match_silence_rule(
    workspace_id: int,
    normalized_event: dict[str, Any],
    at_time=None,
) -> SilenceRule | None:
    """Return the first active, currently-effective SilenceRule matching the event, or None."""
    now = at_time or timezone.now()
    rules = SilenceRule.objects.filter(workspace_id=workspace_id, is_active=True).order_by("id")
    for rule in rules:
        if rule.is_effective_at(now) and evaluate_matchers(rule.matchers, normalized_event):
            return rule
    return None


def _explain_unsilence_reason(rule: SilenceRule | None, now, removed_rule_name: str = "") -> str:
    if rule is None:
        if removed_rule_name:
            return f"静默规则「{removed_rule_name}」已删除，自动解除静默"
        return "关联静默规则已删除，自动解除静默"
    if not rule.is_active:
        return f"静默规则「{rule.name}」已停用，自动解除静默"
    if not rule.is_effective_at(now):
        return f"静默规则「{rule.name}」时间窗已结束，自动解除静默"
    return f"静默规则「{rule.name}」匹配条件已变更，自动解除静默"


def reconcile_expired_silences(
    workspace_id: int | None = None,
    at_time=None,
    removed_rule_name: str = "",
    alert_ids: list[int] | None = None,
) -> dict[str, int]:
    """
    Reconcile active (non-closed) silenced alerts against current SilenceRules.

    For each silenced alert whose bound SilenceRule is deleted, disabled, expired, or
    no longer matches:
      1. If another currently-effective SilenceRule in the same workspace matches,
         reassign `silenced_by_rule` to that rule.
      2. Otherwise clear `is_silenced=False, silenced_by_rule=None`, append an
         `AlertActionType.UNSILENCED` audit log, publish an SSE refresh event, and
         route still-firing unrouted alerts through workspace routing rules.
    """
    now = at_time or timezone.now()
    qs = (
        Alert.objects.select_related("silenced_by_rule", "integration", "handled_by")
        .filter(is_silenced=True)
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
    )
    if workspace_id is not None:
        qs = qs.filter(workspace_id=workspace_id)
    if alert_ids is not None:
        qs = qs.filter(id__in=alert_ids)

    silenced_alerts = list(qs)
    if not silenced_alerts:
        return {"checked": 0, "unsilenced": 0, "reassigned": 0}

    # Pre-fetch active rules per affected workspace once to avoid N+1 queries
    ws_ids = {a.workspace_id for a in silenced_alerts}
    effective_rules_by_ws: dict[int, list[SilenceRule]] = defaultdict(list)
    for rule in SilenceRule.objects.filter(workspace_id__in=ws_ids, is_active=True).order_by("id"):
        if rule.is_effective_at(now):
            effective_rules_by_ws[rule.workspace_id].append(rule)

    unsilenced_alerts: list[Alert] = []
    unsilenced_ids_by_ws: dict[int, list[int]] = defaultdict(list)
    reassigned_count = 0

    for alert in silenced_alerts:
        event_view = alert_to_matcher_event(alert)
        current_rule = alert.silenced_by_rule

        # Still validly covered by its current rule -> no change
        if (
            current_rule is not None
            and current_rule.is_active
            and current_rule.is_effective_at(now)
            and evaluate_matchers(current_rule.matchers, event_view)
        ):
            continue

        # Check whether another currently-effective rule in the workspace still covers this alert
        fallback_rule = None
        for candidate in effective_rules_by_ws.get(alert.workspace_id, []):
            if current_rule is not None and candidate.id == current_rule.id:
                continue
            if evaluate_matchers(candidate.matchers, event_view):
                fallback_rule = candidate
                break

        if fallback_rule is not None:
            with transaction.atomic():
                updated = Alert.objects.filter(pk=alert.pk, is_silenced=True).update(
                    silenced_by_rule=fallback_rule,
                    updated_at=now,
                )
                if updated:
                    AlertActionLog.objects.create(
                        workspace_id=alert.workspace_id,
                        alert=alert,
                        actor_name="system",
                        action_type=AlertActionType.SILENCED,
                        comment=f"原静默失效，自动切换命中静默规则「{fallback_rule.name}」",
                    )
                    reassigned_count += 1
            continue

        reason = _explain_unsilence_reason(
            current_rule,
            now=now,
            removed_rule_name=removed_rule_name,
        )
        with transaction.atomic():
            updated = Alert.objects.filter(pk=alert.pk, is_silenced=True).update(
                is_silenced=False,
                silenced_by_rule=None,
                updated_at=now,
            )
            if updated:
                alert.is_silenced = False
                alert.silenced_by_rule = None
                alert.updated_at = now
                AlertActionLog.objects.create(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    actor_name="system",
                    action_type=AlertActionType.UNSILENCED,
                    comment=reason,
                )
                unsilenced_alerts.append(alert)
                unsilenced_ids_by_ws[alert.workspace_id].append(alert.id)

    # Post-commit: route still-firing unrouted alerts into incidents (if workspace has routing rules)
    if unsilenced_alerts:
        from apps.incidents.service import route_and_group_alert

        for alert in unsilenced_alerts:
            if (
                alert.status == AlertStatus.FIRING
                and not alert.is_inhibited
                and alert.incident_id is None
            ):
                try:
                    route_and_group_alert(alert)
                except Exception as exc:
                    logger.warning(
                        "Failed to route unsilenced alert #%s into incident: %s",
                        alert.id,
                        exc,
                    )

        for ws_id, ids in unsilenced_ids_by_ws.items():
            try:
                publish_alert_event(
                    ws_id,
                    "alerts.unsilenced",
                    {"alert_ids": ids},
                )
            except Exception as exc:
                logger.warning("Failed to publish alerts.unsilenced for workspace #%s: %s", ws_id, exc)

    return {
        "checked": len(silenced_alerts),
        "unsilenced": len(unsilenced_alerts),
        "reassigned": reassigned_count,
    }


def apply_silence_rule_to_existing_alerts(rule: SilenceRule, *, actor=None) -> list[int]:
    """Retroactively silence currently-open alerts matching an active effective SilenceRule."""
    if not rule.is_active or not rule.is_effective_at():
        return []

    candidates = list(
        Alert.objects.select_related("integration")
        .filter(
            workspace_id=rule.workspace_id,
            is_silenced=False,
        )
        .exclude(handling_status=AlertHandlingStatus.CLOSED)
    )
    integrations_by_id = {a.integration_id: a.integration for a in candidates if a.integration_id}
    candidate_ids = [
        alert.id
        for alert in candidates
        if evaluate_matchers(rule.matchers, alert_to_matcher_event(alert))
    ]
    if not candidate_ids:
        return []

    is_auth_actor = bool(actor and getattr(actor, "is_authenticated", False))
    actor_obj = actor if is_auth_actor else None
    actor_name = (getattr(actor, "name", "") or actor.username) if is_auth_actor else "system"
    silenced_ids: list[int] = []

    with transaction.atomic():
        # PostgreSQL forbids select_for_update() over nullable outer joins, so keep integration
        # preloaded in `integrations_by_id` and pass it explicitly to avoid 2N N+1 lookups.
        locked_alerts = list(
            Alert.objects.select_for_update()
            .filter(
                workspace_id=rule.workspace_id,
                id__in=sorted(candidate_ids),
                is_silenced=False,
            )
            .exclude(handling_status=AlertHandlingStatus.CLOSED)
            .order_by("id")
        )
        now = timezone.now()
        logs: list[AlertActionLog] = []
        for alert in locked_alerts:
            preloaded_integ = integrations_by_id.get(alert.integration_id) if alert.integration_id else None
            if not evaluate_matchers(rule.matchers, alert_to_matcher_event(alert, integration=preloaded_integ)):
                continue
            alert.is_silenced = True
            alert.silenced_by_rule = rule
            alert.save(update_fields=["is_silenced", "silenced_by_rule", "updated_at"])
            logs.append(
                AlertActionLog(
                    workspace_id=rule.workspace_id,
                    alert=alert,
                    actor=actor_obj,
                    actor_name=actor_name,
                    action_type=AlertActionType.SILENCED,
                    comment=f"命中静默规则「{rule.name}」: {rule.reason}",
                )
            )
            silenced_ids.append(alert.id)
        if logs:
            AlertActionLog.objects.bulk_create(logs)
        if silenced_ids:
            transaction.on_commit(
                lambda wid=rule.workspace_id, ids=list(silenced_ids), rid=rule.id, rname=rule.name: publish_alert_event(
                    wid,
                    "alerts.silenced",
                    {"alert_ids": ids, "rule_id": rid, "rule_name": rname},
                )
            )
    return silenced_ids
