"""
Authoritative Alert Domain Command Service (S18.6-02).

Single execution entry point for ALL Alert write mutations across HTTP views,
Celery tasks, response automation workflows, IM ChatOps, and MCP tools.
Centralizes permission/comment policy checks, atomic DB updates, ActionLog
audit trails, SSE broadcast on_commit, outbound event staging, and post-close
inhibition reconciliation.
"""
from __future__ import annotations

import logging
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.workspace.policy import resolve_user_alert_capabilities, validate_alert_action_comment

from .broadcaster import publish_alert_event
from .models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertHandlingStatus,
    AlertLabel,
)
from .serializers import AlertSerializer

logger = logging.getLogger(__name__)

ALERT_ACTION_STATUS_MAP: dict[str, tuple[str, str]] = {
    "process": (AlertHandlingStatus.PROCESSING, AlertActionType.PROCESS),
    "observe": (AlertHandlingStatus.OBSERVING, AlertActionType.OBSERVE),
    "ignore": (AlertHandlingStatus.CLOSED, AlertActionType.IGNORE),
    "close": (AlertHandlingStatus.CLOSED, AlertActionType.CLOSE),
    "reopen": (AlertHandlingStatus.UNHANDLED, AlertActionType.REOPEN),
}

SINGLE_DEFAULT_COMMENT_MAP: dict[str, str] = {
    "process": "开始处理（免填）",
    "observe": "转入观察中",
    "ignore": "忽略关闭",
    "close": "手动关闭（免填）",
    "reopen": "重新打开告警",
}

BATCH_DEFAULT_COMMENT_MAP: dict[str, str] = {
    "process": "批量开始处理（免填）",
    "observe": "批量转入观察中",
    "ignore": "批量忽略关闭",
    "close": "批量手动关闭（免填）",
    "reopen": "批量重新打开告警",
}


class AlertCommandError(Exception):
    """Structured domain validation/permission/staging error raised by Alert commands."""

    def __init__(self, payload: dict[str, Any] | str, status_code: int = 400):
        self.payload = {"detail": payload} if isinstance(payload, str) else dict(payload)
        self.status_code = int(status_code)
        super().__init__(str(self.payload.get("detail") or self.payload))


def _actor_display(user) -> str:
    if not user:
        return "system"
    return getattr(user, "name", "") or getattr(user, "username", "") or "system"


def sync_alert_labels(alert: Alert, labels: dict[str, str]):
    """Synchronize AlertLabel inverted index with Alert.labels_json."""
    clean = {
        str(k).strip()[:64]: str(v).strip()[:255]
        for k, v in (labels or {}).items()
        if v is not None and str(k).strip()
    }
    AlertLabel.objects.filter(alert=alert).delete()
    if clean:
        AlertLabel.objects.bulk_create(
            [
                AlertLabel(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    label_key=k,
                    label_value=v,
                )
                for k, v in clean.items()
            ]
        )


def _reconcile_inhibited_after_close(
    *,
    workspace_id: int | None = None,
    source_alert_id: int | None = None,
    source_alert_ids: list[int] | None = None,
    reason_hint: str,
) -> None:
    try:
        from .inhibit import reconcile_inhibited_alerts

        kwargs: dict[str, Any] = {"reason_hint": reason_hint}
        if workspace_id is not None:
            kwargs["workspace_id"] = workspace_id
        if source_alert_id is not None:
            kwargs["source_alert_id"] = source_alert_id
        if source_alert_ids is not None:
            kwargs["source_alert_ids"] = source_alert_ids
        reconcile_inhibited_alerts(**kwargs)
    except Exception:
        logger.warning("Post-close inhibition reconciliation failed (%s)", reason_hint, exc_info=True)


def handle_alerts(
    target_alerts: list[Alert],
    *,
    actor,
    action: str,
    comment: str = "",
    enforce_policy: bool = True,
    batch_mode: bool = False,
    batch_close_mode: bool = False,
    workspace_id: int | None = None,
) -> dict[str, Any]:
    """
    Single authoritative Alert handling command powering:
      - `handle_alert` (single alert)
      - `batch_handle_alerts` (multi-alert handle)
      - `batch_close_alerts` (filter/ID batch close)
    """
    if action not in ALERT_ACTION_STATUS_MAP:
        raise AlertCommandError({"action": f"不支持的告警处置动作: {action}"}, status_code=400)

    clean_comment = str(comment or "").strip()

    # Pre-transaction authorization & workspace comment policy checks (AGENTS.md Rule 10)
    if enforce_policy and actor is not None:
        check_ws_ids = sorted({a.workspace_id for a in target_alerts})
        if not check_ws_ids and workspace_id:
            check_ws_ids = [int(workspace_id)]
        for ws_id in check_ws_ids:
            caps = resolve_user_alert_capabilities(actor, ws_id)
            if batch_close_mode:
                if not caps["can_batch_close"]:
                    raise AlertCommandError("当前角色无权执行批量关闭，请联系空间管理员授权。", status_code=403)
                comment_err = validate_alert_action_comment(
                    caps,
                    "batch_close",
                    clean_comment,
                    blank_placeholders=("批量关闭",),
                )
            else:
                if not caps["can_handle"]:
                    raise AlertCommandError("当前角色无权执行告警处置操作。", status_code=403)
                comment_err = validate_alert_action_comment(caps, action, clean_comment)
            if comment_err:
                raise AlertCommandError(comment_err, status_code=400)

    if not target_alerts:
        if batch_close_mode:
            return {"closed_count": 0, "alert_ids": []}
        raise AlertCommandError("未找到可操作的目标告警。", status_code=404)

    new_handling_status, base_log_action_type = ALERT_ACTION_STATUS_MAP[action]
    log_action_type = AlertActionType.BATCH_CLOSE if batch_close_mode else base_log_action_type
    now = timezone.now()
    actor_name = _actor_display(actor)
    is_single = (not batch_mode) and (not batch_close_mode) and len(target_alerts) == 1
    batch_size = len(target_alerts)
    target_ids = [a.id for a in target_alerts]
    ws_ids = sorted({a.workspace_id for a in target_alerts})

    if batch_close_mode:
        effective_comment = clean_comment or "批量关闭"
        closed_reason = effective_comment
    elif is_single:
        effective_comment = clean_comment or SINGLE_DEFAULT_COMMENT_MAP.get(action, "")
        closed_reason = clean_comment or ("忽略关闭" if action == "ignore" else "手动关闭")
    else:
        effective_comment = clean_comment or BATCH_DEFAULT_COMMENT_MAP.get(action, "")
        closed_reason = clean_comment or ("忽略关闭" if action == "ignore" else "手动关闭")

    outbound_ev = "alert.closed" if new_handling_status == AlertHandlingStatus.CLOSED else "alert.handled"
    serialized_single: dict[str, Any] | None = None

    try:
        with transaction.atomic():
            if is_single:
                alert = target_alerts[0]
                prev_status = alert.handling_status
                alert.handling_status = new_handling_status
                alert.handled_by = actor
                alert.handled_at = now
                if new_handling_status == AlertHandlingStatus.CLOSED:
                    alert.closed_at = now
                    alert.closed_reason = closed_reason
                elif action == "reopen":
                    alert.closed_at = None
                    alert.closed_reason = ""
                alert.save(
                    update_fields=[
                        "handling_status",
                        "handled_by",
                        "handled_at",
                        "closed_at",
                        "closed_reason",
                        "updated_at",
                    ]
                )
                action_log = AlertActionLog.objects.create(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    actor=actor,
                    actor_name=actor_name,
                    action_type=log_action_type,
                    comment=effective_comment,
                    meta={"from_status": prev_status, "to_status": new_handling_status},
                )
                serialized_single = AlertSerializer(alert).data
                transaction.on_commit(
                    lambda wid=alert.workspace_id, s=serialized_single: publish_alert_event(
                        wid,
                        "alert.updated",
                        {"alert": s},
                    )
                )
                from apps.openplatform.dispatcher import build_alert_event_context, emit_outbound_event

                emit_outbound_event(
                    workspace_id=alert.workspace_id,
                    event_type=outbound_ev,
                    context=build_alert_event_context(
                        alert,
                        actor=actor,
                        meta={"action": action, "comment": clean_comment},
                    ),
                    resource_type="alert",
                    resource_id=alert.id,
                    event_id_prefix=f"alert_act_{action_log.id}",
                )
            else:
                logs_to_create: list[AlertActionLog] = []
                for alert in target_alerts:
                    prev_status = alert.handling_status
                    alert.handling_status = new_handling_status
                    alert.handled_by = actor
                    alert.handled_at = now
                    if new_handling_status == AlertHandlingStatus.CLOSED:
                        alert.closed_at = now
                        alert.closed_reason = closed_reason
                    elif action == "reopen":
                        alert.closed_at = None
                        alert.closed_reason = ""
                    alert.updated_at = now
                    log_meta: dict[str, Any] = {
                        "from_status": prev_status,
                        "to_status": new_handling_status,
                    }
                    if not batch_close_mode:
                        log_meta["batch"] = True
                        log_meta["batch_size"] = batch_size
                    logs_to_create.append(
                        AlertActionLog(
                            workspace_id=alert.workspace_id,
                            alert=alert,
                            actor=actor,
                            actor_name=actor_name,
                            action_type=log_action_type,
                            comment=effective_comment,
                            meta=log_meta,
                        )
                    )

                Alert.objects.bulk_update(
                    target_alerts,
                    [
                        "handling_status",
                        "handled_by",
                        "handled_at",
                        "closed_at",
                        "closed_reason",
                        "updated_at",
                    ],
                )
                AlertActionLog.objects.bulk_create(logs_to_create)

                for ws_id in ws_ids:
                    ws_alert_ids = [a.id for a in target_alerts if a.workspace_id == ws_id]
                    if batch_close_mode:
                        transaction.on_commit(
                            lambda wid=ws_id, ids=ws_alert_ids: publish_alert_event(
                                wid,
                                "alerts.batch_closed",
                                {"alert_ids": ids, "closed_by": actor_name, "comment": effective_comment},
                            )
                        )
                    else:
                        transaction.on_commit(
                            lambda wid=ws_id, ids=ws_alert_ids: publish_alert_event(
                                wid,
                                "alerts.batch_handled",
                                {
                                    "alert_ids": ids,
                                    "action": action,
                                    "handling_status": new_handling_status,
                                    "handled_by": actor_name,
                                    "comment": effective_comment,
                                },
                            )
                        )

                from apps.openplatform.dispatcher import build_alert_event_context, emit_outbound_events_batch

                emit_outbound_events_batch(
                    [
                        {
                            "workspace_id": alert.workspace_id,
                            "event_type": outbound_ev,
                            "context": build_alert_event_context(
                                alert,
                                actor=actor,
                                meta={
                                    "action": action,
                                    "comment": effective_comment if batch_close_mode else clean_comment,
                                    "batch": True,
                                    "batch_size": batch_size,
                                },
                            ),
                            "resource_type": "alert",
                            "resource_id": alert.id,
                        }
                        for alert in target_alerts
                    ]
                )
    except AlertCommandError:
        raise
    except Exception as exc:
        if batch_close_mode:
            logger.exception("Atomic alert batch-close + outbound staging failed (count=%s)", batch_size)
            msg = f"批量关闭告警与出站意图写入失败，事务已安全回滚：{exc}"
        elif is_single:
            logger.exception("Atomic alert handle + outbound staging failed for alert #%s", target_alerts[0].id)
            msg = f"告警处置与出站意图写入失败，事务已安全回滚：{exc}"
        else:
            logger.exception("Atomic alert batch-handle + outbound staging failed (count=%s)", batch_size)
            msg = f"批量处置告警与出站意图写入失败，事务已安全回滚：{exc}"
        raise AlertCommandError(msg, status_code=503) from exc

    if new_handling_status == AlertHandlingStatus.CLOSED and target_ids:
        if is_single:
            _reconcile_inhibited_after_close(
                workspace_id=target_alerts[0].workspace_id,
                source_alert_id=target_alerts[0].id,
                reason_hint=f"源告警 #{target_alerts[0].id} 已关闭，自动解除抑制",
            )
        else:
            _reconcile_inhibited_after_close(
                source_alert_ids=target_ids,
                reason_hint="关联源告警已批量关闭，自动解除抑制",
            )

    if is_single:
        return {"alert": target_alerts[0], "serialized": serialized_single}
    if batch_close_mode:
        return {"closed_count": batch_size, "alert_ids": target_ids}
    return {
        "updated_count": batch_size,
        "alert_ids": target_ids,
        "action": action,
        "handling_status": new_handling_status,
        "alerts": AlertSerializer(target_alerts, many=True).data,
    }


def handle_alert(
    alert: Alert,
    *,
    actor,
    action: str,
    comment: str = "",
    enforce_policy: bool = True,
) -> dict[str, Any]:
    """Handle a single Alert via the unified Alert command service."""
    res = handle_alerts(
        [alert],
        actor=actor,
        action=action,
        comment=comment,
        enforce_policy=enforce_policy,
        batch_mode=False,
        batch_close_mode=False,
    )
    return res["serialized"]


def batch_handle_alerts(
    target_alerts: list[Alert],
    *,
    actor,
    action: str,
    comment: str = "",
    enforce_policy: bool = True,
) -> dict[str, Any]:
    """Batch-handle multiple Alerts via the unified Alert command service."""
    return handle_alerts(
        target_alerts,
        actor=actor,
        action=action,
        comment=comment,
        enforce_policy=enforce_policy,
        batch_mode=True,
        batch_close_mode=False,
    )


def batch_close_alerts(
    target_alerts: list[Alert],
    *,
    actor,
    comment: str = "",
    workspace_id: int | None = None,
    enforce_policy: bool = True,
) -> dict[str, Any]:
    """Batch-close Alerts via the unified Alert command service (including inhibition reconciliation)."""
    return handle_alerts(
        target_alerts,
        actor=actor,
        action="close",
        comment=comment,
        enforce_policy=enforce_policy,
        batch_mode=True,
        batch_close_mode=True,
        workspace_id=workspace_id,
    )


def set_alert_severity(
    alert: Alert,
    *,
    severity: str,
    broadcast: bool = True,
) -> Alert:
    """Update Alert severity atomically with optional SSE broadcast."""
    clean_sev = str(severity or "").strip().upper()
    if not clean_sev or clean_sev == alert.severity:
        return alert
    with transaction.atomic():
        alert.severity = clean_sev
        alert.save(update_fields=["severity", "updated_at"])
        if broadcast:
            serialized = AlertSerializer(alert).data
            transaction.on_commit(
                lambda wid=alert.workspace_id, s=serialized: publish_alert_event(
                    wid, "alert.updated", {"alert": s}
                )
            )
    return alert


def add_alert_labels(
    alert: Alert,
    *,
    labels: dict[str, str],
    actor=None,
    record_log: bool = True,
    broadcast: bool = True,
) -> dict[str, Any]:
    """Append/update labels on an Alert and keep inverted AlertLabel index & SSE in sync."""
    clean = {str(k).strip(): str(v).strip() for k, v in (labels or {}).items() if str(k).strip()}
    actor_name = _actor_display(actor)
    with transaction.atomic():
        merged = dict(alert.labels_json or {})
        merged.update(clean)
        alert.labels_json = merged
        alert.save(update_fields=["labels_json", "updated_at"])
        sync_alert_labels(alert, merged)
        if record_log and clean:
            AlertActionLog.objects.create(
                workspace_id=alert.workspace_id,
                alert=alert,
                actor=actor,
                actor_name=actor_name,
                action_type=AlertActionType.LABEL_ADDED,
                comment=f"追加标签: {', '.join(f'{k}={v}' for k, v in clean.items())}",
                meta={"added_labels": clean},
            )
        serialized = AlertSerializer(alert).data
        if broadcast:
            transaction.on_commit(
                lambda wid=alert.workspace_id, s=serialized: publish_alert_event(
                    wid, "alert.updated", {"alert": s}
                )
            )
    return serialized


def remove_alert_labels(
    alert: Alert,
    *,
    keys: list[str],
    actor=None,
    record_log: bool = True,
    broadcast: bool = True,
) -> dict[str, Any]:
    """Remove specified label keys from an Alert and keep inverted AlertLabel index & SSE in sync."""
    clean_keys = list(dict.fromkeys(str(k).strip() for k in (keys or []) if str(k).strip()))
    if not clean_keys:
        raise AlertCommandError("请通过 query 参数 ?key= 或请求体 keys 指定要移除的标签键。", status_code=400)
    actor_name = _actor_display(actor)
    with transaction.atomic():
        merged = dict(alert.labels_json or {})
        removed = {}
        for k in clean_keys:
            if k in merged:
                removed[k] = merged.pop(k)
        if removed:
            alert.labels_json = merged
            alert.save(update_fields=["labels_json", "updated_at"])
            sync_alert_labels(alert, merged)
            if record_log:
                AlertActionLog.objects.create(
                    workspace_id=alert.workspace_id,
                    alert=alert,
                    actor=actor,
                    actor_name=actor_name,
                    action_type=AlertActionType.LABEL_REMOVED,
                    comment=f"移除标签: {', '.join(f'{k}={v}' for k, v in removed.items())}",
                    meta={"removed_labels": removed},
                )
        serialized = AlertSerializer(alert).data
        if removed and broadcast:
            transaction.on_commit(
                lambda wid=alert.workspace_id, s=serialized: publish_alert_event(
                    wid, "alert.updated", {"alert": s}
                )
            )
    return serialized


def _sanitize_label_key(key: Any) -> str:
    return str(key or "").strip()[:64]


def _sanitize_label_value(value: Any) -> str:
    return str(value).strip()[:255] if value is not None else ""


def _sanitize_label_dict(labels: dict[str, Any]) -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in (labels or {}).items():
        sk = _sanitize_label_key(k)
        if not sk or v is None:
            continue
        clean[sk] = _sanitize_label_value(v)
    return clean


def _batch_mutate_alert_labels(
    *,
    workspace_id: int,
    alert_ids: list[int],
    mutator,
    actor=None,
    action_type: str | None = None,
    broadcast_mode: str = "auto",
    broadcast_action: str = "update",
    per_alert_limit: int = 20,
) -> list[int]:
    """Internal atomic batch label mutator enforcing ordered row locking, sanitization, index sync, audit, and SSE."""
    ordered_ids = sorted({int(aid) for aid in (alert_ids or []) if aid})
    if not ordered_ids:
        return []

    actor_name = _actor_display(actor)
    updated_ids: list[int] = []
    serialized_alerts: list[dict[str, Any]] = []

    with transaction.atomic():
        locked_alerts = list(
            Alert.objects.select_for_update()
            .filter(workspace_id=workspace_id, id__in=ordered_ids)
            .order_by("id")
        )
        collect_per_alert = broadcast_mode == "per_alert" or (
            broadcast_mode == "auto" and len(locked_alerts) <= per_alert_limit
        )
        logs: list[AlertActionLog] = []
        for alert in locked_alerts:
            merged = dict(alert.labels_json or {})
            outcome = mutator(alert, merged)
            if not outcome:
                continue
            changed, comment, meta = outcome
            if not changed:
                continue
            sanitized = _sanitize_label_dict(merged)
            alert.labels_json = sanitized
            alert.save(update_fields=["labels_json", "updated_at"])
            sync_alert_labels(alert, sanitized)
            updated_ids.append(alert.id)
            if action_type:
                logs.append(
                    AlertActionLog(
                        workspace_id=workspace_id,
                        alert=alert,
                        actor=actor,
                        actor_name=actor_name,
                        action_type=action_type,
                        comment=str(comment or ""),
                        meta=dict(meta or {}),
                    )
                )
            if collect_per_alert:
                serialized_alerts.append(AlertSerializer(alert).data)

        if logs:
            AlertActionLog.objects.bulk_create(logs)

        if updated_ids and broadcast_mode != "none":
            if serialized_alerts:
                def _broadcast_each(wid=workspace_id, items=serialized_alerts):
                    for sa in items:
                        publish_alert_event(wid, "alert.updated", {"alert": sa})

                transaction.on_commit(_broadcast_each)
            else:
                transaction.on_commit(
                    lambda wid=workspace_id, ids=list(updated_ids), act=broadcast_action: publish_alert_event(
                        wid,
                        "alerts.labels_updated",
                        {"alert_ids": ids, "action": act},
                    )
                )

    return updated_ids


def apply_alert_labels_batch(
    *,
    workspace_id: int,
    alert_ids: list[int],
    add_labels: dict[str, Any] | None = None,
    remove_keys: list[str] | None = None,
    overwrite: bool = True,
    force_update: bool = False,
    actor=None,
    record_log: bool = False,
    broadcast_mode: str = "auto",
    broadcast_action: str = "bind",
) -> list[int]:
    """Typed command to add/remove labels across a batch of Alerts with centralized sanitization & audit."""
    clean_add = _sanitize_label_dict(add_labels or {})
    clean_remove = list(dict.fromkeys(_sanitize_label_key(k) for k in (remove_keys or []) if _sanitize_label_key(k)))
    if not clean_add and not clean_remove:
        return []

    log_comment = f"批量关联标签: {', '.join(f'{k}={v}' for k, v in clean_add.items())}"
    log_meta = {"added_labels": clean_add} if clean_add else {}

    def _mutator(_alert: Alert, labels: dict[str, str]):
        changed = False
        for rk in clean_remove:
            if rk in labels:
                labels.pop(rk, None)
                changed = True
        for k, v in clean_add.items():
            if not overwrite and labels.get(k):
                continue
            if labels.get(k) != v:
                labels[k] = v
                changed = True
        if not changed and not force_update:
            return None
        return (True, log_comment, log_meta)

    return _batch_mutate_alert_labels(
        workspace_id=workspace_id,
        alert_ids=alert_ids,
        mutator=_mutator,
        actor=actor,
        action_type=AlertActionType.LABEL_ADDED if record_log else None,
        broadcast_mode=broadcast_mode,
        broadcast_action=broadcast_action,
    )


def rename_alert_labels_batch(
    *,
    workspace_id: int,
    alert_ids: list[int],
    old_key: str,
    old_value: str = "",
    new_key: str,
    new_value: str = "",
    actor=None,
    broadcast_action: str = "rename",
) -> list[int]:
    """Typed command to rename/remap a label key or key=value across a batch of Alerts."""
    clean_old_key = _sanitize_label_key(old_key)
    clean_new_key = _sanitize_label_key(new_key)
    clean_old_val = _sanitize_label_value(old_value) if old_value else ""
    clean_new_val = _sanitize_label_value(new_value) if new_value else ""
    if not clean_old_key or not clean_new_key:
        return []

    def _mutator(_alert: Alert, labels: dict[str, str]):
        if clean_old_key not in labels:
            return None
        cur_val = str(labels.get(clean_old_key, ""))
        if clean_old_val and cur_val != clean_old_val:
            return None
        target_val = clean_new_val if clean_new_val else cur_val
        if clean_old_key != clean_new_key:
            labels.pop(clean_old_key, None)
        labels[clean_new_key] = target_val
        return (
            True,
            f"标签变更映射: {clean_old_key}:{cur_val} -> {clean_new_key}:{target_val}",
            {
                "old_key": clean_old_key,
                "old_value": cur_val,
                "new_key": clean_new_key,
                "new_value": target_val,
            },
        )

    return _batch_mutate_alert_labels(
        workspace_id=workspace_id,
        alert_ids=alert_ids,
        mutator=_mutator,
        actor=actor,
        action_type=AlertActionType.LABEL_UPDATED,
        broadcast_mode="batch_only",
        broadcast_action=broadcast_action,
    )


def remove_alert_label_batch(
    *,
    workspace_id: int,
    alert_ids: list[int],
    label_key: str,
    label_value: str = "",
    actor=None,
    broadcast_action: str = "unbind",
) -> list[int]:
    """Typed command to remove a label key (or exact key=value) across a batch of Alerts."""
    clean_key = _sanitize_label_key(label_key)
    clean_val = _sanitize_label_value(label_value) if label_value else ""
    if not clean_key:
        return []

    def _mutator(_alert: Alert, labels: dict[str, str]):
        if clean_key not in labels:
            return None
        if clean_val and str(labels.get(clean_key, "")) != clean_val:
            return None
        removed_val = labels.pop(clean_key)
        return (
            True,
            f"移除标签: {clean_key}={removed_val}",
            {"removed_labels": {clean_key: removed_val}},
        )

    return _batch_mutate_alert_labels(
        workspace_id=workspace_id,
        alert_ids=alert_ids,
        mutator=_mutator,
        actor=actor,
        action_type=AlertActionType.LABEL_REMOVED,
        broadcast_mode="auto",
        broadcast_action=broadcast_action,
    )


def edit_alert_action_log(
    alert: Alert,
    log_id: int,
    *,
    new_comment: str,
    actor,
) -> AlertActionLog:
    """Edit an AlertActionLog comment with policy enforcement, revision history, and closed_reason sync."""
    log = AlertActionLog.objects.filter(pk=log_id, alert=alert).first()
    if not log:
        raise AlertCommandError("操作记录不存在。", status_code=404)

    caps = resolve_user_alert_capabilities(actor, alert.workspace_id)
    is_author_allowed = bool(caps["allow_author_edit_own_comment"] and log.actor_id == getattr(actor, "id", None))
    if not (caps["can_edit_action_comment"] or is_author_allowed):
        raise AlertCommandError("当前角色无权修改历史操作记录备注。", status_code=403)

    with transaction.atomic():
        locked_alert = Alert.objects.select_for_update().get(pk=alert.pk)
        locked_log = AlertActionLog.objects.select_for_update().filter(pk=log.pk, alert=locked_alert).first()
        if not locked_log:
            raise AlertCommandError("操作记录不存在。", status_code=404)

        old_comment = locked_log.comment or ""
        if new_comment != old_comment:
            now = timezone.now()
            actor_name = _actor_display(actor)
            meta = dict(locked_log.meta or {})
            history = list(meta.get("edit_history") or [])
            history.append(
                {
                    "old_comment": old_comment,
                    "new_comment": new_comment,
                    "edited_by": actor_name,
                    "edited_by_id": getattr(actor, "id", None),
                    "edited_at": now.isoformat(),
                }
            )
            meta["edit_history"] = history
            meta["edited"] = True
            meta["last_edited_by"] = actor_name
            meta["last_edited_at"] = now.isoformat()
            locked_log.comment = new_comment
            locked_log.meta = meta
            locked_log.save(update_fields=["comment", "meta"])

            close_types = (AlertActionType.CLOSE, AlertActionType.IGNORE, AlertActionType.BATCH_CLOSE)
            if (
                locked_alert.handling_status == AlertHandlingStatus.CLOSED
                and locked_log.action_type in close_types
            ):
                latest_close = (
                    locked_alert.action_logs.filter(action_type__in=close_types)
                    .order_by("-created_at", "-id")
                    .first()
                )
                if latest_close and latest_close.id == locked_log.id:
                    locked_alert.closed_reason = new_comment
                    locked_alert.save(update_fields=["closed_reason", "updated_at"])
    return locked_log
