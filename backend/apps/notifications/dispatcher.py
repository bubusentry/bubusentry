"""
Vendor-agnostic notification dispatcher with audit logging, universal secret scrubbing,
evidence-backed delivery states (S17-02), and plugin-owned faithful retry replay (AGENTS.md Rule 11).
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.utils import timezone

from application.url_utils import build_web_url
from apps.common.reliability import classify_http_delivery_receipt
from apps.common.secrets import sanitize_secret_obj, sanitize_secret_text

from .models import NotificationChannel, NotificationLog, NotificationLogStatus
from .plugins import channel_plugin_registry
from .plugins.base import BaseChannelPlugin, DeliveryTarget, compute_channel_config_fingerprint

logger = logging.getLogger(__name__)

MAX_NOTIFICATION_RETRIES = 3

AMBIGUOUS_DELIVERY_MARKERS = (
    "read timed out",
    "read timeout",
    "remotedisconnected",
    "connectionreseterror",
    "connection aborted",
    "incompleteread",
    "broken pipe",
    "504 gateway",
    "http 504",
    "http 408",
    "request timeout",
    "timed out",
    "server disconnected",
    "响应超时",
)


def _classify_delivery_outcome(result, resp_text: str) -> tuple[str, dict[str, Any]]:
    """
    Determine evidence-backed NotificationLogStatus (S17-02 / V11-01):
      - Honors explicit plugin `delivery_status` (`accepted` / `success` / `failed` / `unknown` / `skipped`).
      - NEVER blindly promotes generic `success=True` without receipt evidence into `SUCCESS` (`provider_2xx_ok`).
      - Inspects receipt body / external IDs for minimal plugins that omit `delivery_status`, distinguishing
        explicit rejection (`failed`), async/unconfirmed acceptance (`accepted`), confirmed receipt (`success`),
        and ambiguous/unknown outcomes (`unknown`).
      - Ambiguous read-timeout / broken-connection failures map to `unknown` (no blind auto-retry).
    """
    explicit = str(getattr(result, "delivery_status", "") or "").strip().lower()
    raw_evidence = getattr(result, "evidence", None)
    evidence: dict[str, Any] = dict(raw_evidence) if isinstance(raw_evidence, dict) else {}
    ext_msg_id = str(getattr(result, "external_message_id", "") or "").strip()
    if ext_msg_id:
        evidence["external_message_id"] = ext_msg_id

    if explicit in (
        NotificationLogStatus.ACCEPTED,
        NotificationLogStatus.SUCCESS,
        NotificationLogStatus.FAILED,
        NotificationLogStatus.UNKNOWN,
        NotificationLogStatus.SKIPPED,
    ):
        evidence.setdefault("source", "plugin_explicit")
        if explicit == NotificationLogStatus.UNKNOWN:
            evidence.setdefault("manual_verification_required", True)
        return explicit, evidence

    if getattr(result, "success", False):
        # Parse structured receipt body if present so minimal plugins cannot mask queued/rejected/unknown receipts
        receipt = classify_http_delivery_receipt(200, resp_text or "") if str(resp_text or "").strip() else None
        if receipt is not None:
            if receipt.external_id and not ext_msg_id:
                evidence["external_message_id"] = receipt.external_id
            if receipt.delivery_status == NotificationLogStatus.FAILED:
                evidence.update({k: v for k, v in receipt.evidence.items() if k != "http_status"})
                return NotificationLogStatus.FAILED, evidence
            if receipt.delivery_status == NotificationLogStatus.UNKNOWN:
                evidence.update({k: v for k, v in receipt.evidence.items() if k != "http_status"})
                evidence["manual_verification_required"] = True
                return NotificationLogStatus.UNKNOWN, evidence
            if receipt.delivery_status == NotificationLogStatus.ACCEPTED:
                if receipt.evidence.get("source") in ("receipt_body_accepted", "receipt_text_accepted"):
                    evidence.update({k: v for k, v in receipt.evidence.items() if k != "http_status"})
                    return NotificationLogStatus.ACCEPTED, evidence
            if receipt.delivery_status == NotificationLogStatus.SUCCESS:
                evidence.update({k: v for k, v in receipt.evidence.items() if k != "http_status"})
                evidence.setdefault("source", "plugin_confirmed_receipt")
                return NotificationLogStatus.SUCCESS, evidence

        if ext_msg_id or evidence.get("confirmed_delivery") is True:
            evidence.setdefault("source", "plugin_confirmed_receipt")
            return NotificationLogStatus.SUCCESS, evidence

        # No concrete delivery confirmation evidence -> record as ACCEPTED (never pretend confirmed delivery!)
        evidence.setdefault("source", "plugin_unconfirmed_acceptance")
        evidence.setdefault("confirmed_delivery", False)
        return NotificationLogStatus.ACCEPTED, evidence

    err_lower = f"{getattr(result, 'error', '')} {resp_text}".lower()
    if any(m in err_lower for m in AMBIGUOUS_DELIVERY_MARKERS):
        evidence.update(
            {
                "source": "ambiguous_network_error",
                "ambiguous_network_error": True,
                "manual_verification_required": True,
            }
        )
        return NotificationLogStatus.UNKNOWN, evidence

    evidence.setdefault("source", "provider_rejected_or_unreachable")
    return NotificationLogStatus.FAILED, evidence


def build_incident_notification_context(
    incident,
    event_type: str = "incident.triggered",
    *,
    actor_name: str = "",
    action_comment: str = "",
    request=None,
) -> dict[str, Any]:
    from .card_spec import build_incident_card_display_snapshot

    assignee_name = "待认领"
    if getattr(incident, "assignee", None):
        assignee_name = getattr(incident.assignee, "name", "") or incident.assignee.username
    team_name = getattr(getattr(incident, "team", None), "name", "") or ""
    frozen_labels = dict(incident.labels_json or {})

    return {
        "event_type": event_type,
        "assignee_name": assignee_name,
        "team_name": team_name,
        "actor_name": actor_name or assignee_name,
        "action_comment": action_comment,
        "detail_url": build_web_url(f"/bubusentry/incidents?incident_id={incident.id}", request=request),
        "card_display_snapshot": build_incident_card_display_snapshot(incident),
        "incident": {
            "id": incident.id,
            "incident_no": incident.incident_no,
            "title": incident.title,
            "description": incident.description,
            "severity": incident.severity,
            "status": incident.status,
            "team_name": team_name,
            "host": frozen_labels.get("host", ""),
            "alert_count": incident.alert_count,
            "current_escalation_level": incident.current_escalation_level,
            "mtta_seconds": incident.mtta_seconds,
            "mttr_seconds": incident.mttr_seconds,
            "labels": frozen_labels,
        },
    }


def _resolve_effective_template(channel: NotificationChannel, context: dict[str, Any]) -> str:
    """Explicit precedence: channel.template_override > linked active NotificationTemplate > built-in."""
    if (channel.template_override or "").strip():
        return channel.template_override
    tpl = getattr(channel, "template", None)
    if tpl and tpl.is_active and (tpl.content or "").strip():
        ev = str(context.get("event_type") or "incident.triggered")
        if tpl.event_type in ("all", ev):
            return tpl.content
    return ""


def dispatch_channel_notification(
    channel: NotificationChannel,
    context: dict[str, Any],
    recipients: list | None = None,
    incident=None,
    retry_count: int = 0,
    schedule_retry: bool = True,
    *,
    config_override: dict[str, Any] | None = None,
    template_override: str | None = None,
    target: DeliveryTarget | None = None,
    _target_snapshot_override: dict[str, Any] | None = None,
    _retry_origin: dict[str, Any] | None = None,
    _governance_users: list | None = None,
    _escalation_ref: dict[str, Any] | None = None,
) -> NotificationLog:
    """
    Execute a registered channel plugin through the unified contract, scrub all sensitive values,
    record an evidence-backed NotificationLog with replayable target snapshot, and schedule retry on failure.
    """
    from .preferences import filter_recipients_by_preferences

    inc_sev = str((context.get("incident") or {}).get("severity") or "P2")
    is_retry = isinstance(_retry_origin, dict)
    effective_recipients = recipients
    skipped_prefs: list[dict[str, str]] = []
    pref_check_users = _governance_users if (is_retry and _governance_users is not None) else recipients
    if pref_check_users:
        filtered_pref_users, skipped_prefs = filter_recipients_by_preferences(
            pref_check_users,
            channel_type=channel.channel_type,
            severity=inc_sev,
            workspace_id=channel.workspace_id,
        )
        if not is_retry:
            effective_recipients = filtered_pref_users
        if (not filtered_pref_users and skipped_prefs) or (is_retry and skipped_prefs):
            reason_txt = "; ".join(f"{s['user']}: {s['reason']}" for s in skipped_prefs)
            skip_msg = (
                f"原定收件人当前受个人通知偏好/免打扰策略过滤，已跳过重试（未外发、未顺延）：{reason_txt}"
                if is_retry
                else f"按个人通知偏好/免打扰策略跳过发送：{reason_txt}"
            )
            return NotificationLog.objects.create(
                workspace_id=channel.workspace_id,
                incident=incident,
                channel=channel,
                channel_type=channel.channel_type,
                recipient=",".join(s["user"] for s in skipped_prefs)[:255],
                status=NotificationLogStatus.SKIPPED,
                payload={"skipped_by_user_preferences": skipped_prefs},
                response_body=skip_msg[:2000],
                delivery_evidence_json={
                    "source": "user_preferences_or_dnd",
                    "skipped_users": skipped_prefs,
                },
                retry_count=retry_count,
                next_retry_at=None,
            )

    plugin = channel_plugin_registry.get(channel.channel_type)
    is_contract_plugin = isinstance(plugin, BaseChannelPlugin)
    decrypted_cfg = dict(channel.get_decrypted_config())
    extra_secrets = plugin.sensitive_values_from_config(decrypted_cfg) if is_contract_plugin else []
    if config_override and is_contract_plugin:
        extra_secrets.extend(plugin.sensitive_values_from_config(config_override))

    effective_tpl = (
        template_override
        if template_override is not None
        else _resolve_effective_template(channel, context)
    )

    ident_prov = plugin.identity_provider() if is_contract_plugin else ""

    # Freeze immutable delivery provenance BEFORE any external I/O so mid-send identity mutations
    # cannot poison the snapshot AND multi-hop retries (L0 -> L1 -> L2) inherit original provenance.
    if isinstance(_retry_origin, dict):
        origin_log_id = _retry_origin.get("origin_log_id")
        origin_recipient_user_ids = [
            int(uid) for uid in (_retry_origin.get("recipient_user_ids") or []) if str(uid).isdigit()
        ]
        origin_ident_prov = str(_retry_origin.get("identity_provider") or ident_prov or "").strip()
        origin_resolved_ext_ids = (
            dict(_retry_origin.get("resolved_external_identities"))
            if isinstance(_retry_origin.get("resolved_external_identities"), dict)
            else {}
        )
        origin_config_fp = str(
            _retry_origin.get("config_fingerprint") or compute_channel_config_fingerprint(decrypted_cfg)
        )
    else:
        origin_log_id = None
        origin_recipient_user_ids = [
            int(u.id) for u in (effective_recipients or []) if getattr(u, "id", None) is not None
        ]
        origin_ident_prov = ident_prov
        origin_resolved_ext_ids = {}
        if origin_ident_prov and origin_recipient_user_ids:
            from .models import get_users_external_id_map

            batch_map = get_users_external_id_map(origin_recipient_user_ids, origin_ident_prov)
            origin_resolved_ext_ids = {
                str(uid): str(batch_map.get(uid, "") or "").strip()
                for uid in origin_recipient_user_ids
            }
        origin_config_fp = compute_channel_config_fingerprint(decrypted_cfg)

    run_cfg = dict(decrypted_cfg)
    if config_override:
        run_cfg.update(config_override)
    if not is_retry and incident is not None:
        from .card_spec import resolve_channel_frozen_context

        context = resolve_channel_frozen_context(context, incident=incident, channel_config=run_cfg)

    if _target_snapshot_override is not None:
        target_snapshot = dict(_target_snapshot_override)
        plugin_override = dict(config_override or {})
    elif is_contract_plugin:
        target_snapshot, plugin_override = plugin.build_delivery_snapshot(
            channel=channel,
            config=decrypted_cfg,
            context=context,
            recipients=effective_recipients,
            target=target,
            config_override=config_override,
            template_override=template_override,
        )
    else:
        target_snapshot, plugin_override = {}, dict(config_override or {})

    if plugin_override:
        run_cfg.update(plugin_override)

    if is_contract_plugin:
        result = plugin.deliver(
            channel=channel,
            config=run_cfg,
            context=context,
            recipients=effective_recipients,
            template_override=effective_tpl,
            target_snapshot=target_snapshot,
        )
    else:
        result = plugin.send(
            channel=channel,
            config=run_cfg,
            context=context,
            recipients=effective_recipients,
            template_override=effective_tpl,
        )

    raw_recipient = getattr(result, "recipient", "")
    recipient_str = sanitize_secret_text(
        raw_recipient if isinstance(raw_recipient, str) else str(raw_recipient or ""),
        max_len=255,
        extra_secrets=extra_secrets,
    )
    raw_resp = getattr(result, "response_body", "")
    raw_err = getattr(result, "error", "")
    resp_text = (
        raw_resp
        if isinstance(raw_resp, str) and raw_resp
        else (raw_err if isinstance(raw_err, str) else str(raw_err or ""))
    )

    final_status, evidence = _classify_delivery_outcome(result, resp_text)
    safe_resp_text = sanitize_secret_text(resp_text, max_len=2000, extra_secrets=extra_secrets)
    safe_evidence = sanitize_secret_obj(evidence, extra_secrets=extra_secrets)
    raw_ext_msg_id = str(
        getattr(result, "external_message_id", "") or safe_evidence.get("external_message_id") or ""
    ).strip()
    ext_msg_id = sanitize_secret_text(raw_ext_msg_id, max_len=128, extra_secrets=extra_secrets)

    # Never auto-retry UNKNOWN deliveries blindly — wait for manual verification to avoid duplicates (S17-02)
    next_retry_at = None
    if (
        final_status == NotificationLogStatus.FAILED
        and schedule_retry
        and retry_count < MAX_NOTIFICATION_RETRIES
    ):
        backoff_seconds = 60 * (2**retry_count)
        next_retry_at = timezone.now() + timedelta(seconds=backoff_seconds)

    raw_stored_payload = (
        dict(result.payload)
        if isinstance(result.payload, dict)
        else {
            "raw": ""
            if result.payload is None
            else sanitize_secret_text(result.payload, max_len=2000, extra_secrets=extra_secrets)
        }
    )
    stored_payload = sanitize_secret_obj(raw_stored_payload, extra_secrets=extra_secrets)
    safe_snapshot = sanitize_secret_obj(target_snapshot, extra_secrets=extra_secrets)
    safe_tpl_override = (
        sanitize_secret_text(template_override, extra_secrets=extra_secrets)
        if template_override is not None
        else None
    )
    safe_effective_tpl = sanitize_secret_text(effective_tpl or "", extra_secrets=extra_secrets)
    frozen_ctx: dict[str, Any] = {
        "event_type": str(context.get("event_type") or ""),
        "assignee_name": str(context.get("assignee_name") or ""),
        "actor_name": str(context.get("actor_name") or ""),
        "action_comment": str(context.get("action_comment") or ""),
        "detail_url": str(context.get("detail_url") or ""),
        "incident": dict(context.get("incident")) if isinstance(context.get("incident"), dict) else {},
    }
    for extra_k, extra_v in context.items():
        if extra_k not in frozen_ctx and isinstance(extra_v, (str, int, float, bool, dict, list)):
            frozen_ctx[extra_k] = extra_v
    safe_escalation_ref: dict[str, Any] | None = None
    raw_esc_ref = _escalation_ref if isinstance(_escalation_ref, dict) else (
        _retry_origin.get("escalation_ref") if isinstance(_retry_origin, dict) else None
    )
    if isinstance(raw_esc_ref, dict) and raw_esc_ref.get("execution_id"):
        safe_escalation_ref = {
            "execution_id": int(raw_esc_ref["execution_id"]),
            "escalation_epoch": int(raw_esc_ref.get("escalation_epoch") or 1),
            "step_order": int(raw_esc_ref.get("step_order") or 0),
            "repeat_round": int(raw_esc_ref.get("repeat_round") or 0),
            "is_initial_dispatch": bool(raw_esc_ref.get("is_initial_dispatch", False)),
        }
    safe_retry_meta = sanitize_secret_obj(
        {
            "version": 7,
            "origin_log_id": origin_log_id,
            "escalation_ref": safe_escalation_ref,
            "channel_type": channel.channel_type,
            "config_fingerprint": origin_config_fp,
            "event_type": str(context.get("event_type") or ""),
            "recipient_user_ids": origin_recipient_user_ids,
            "identity_provider": origin_ident_prov,
            "resolved_external_identities": origin_resolved_ext_ids,
            "target_snapshot": safe_snapshot,
            "has_effective_template": True,
            "effective_template": safe_effective_tpl,
            "has_template_override": template_override is not None,
            "template_override": safe_tpl_override,
            "context": frozen_ctx,
        },
        extra_secrets=extra_secrets,
    )
    stored_payload["_retry_meta"] = safe_retry_meta

    log = NotificationLog.objects.create(
        workspace_id=channel.workspace_id,
        incident=incident,
        channel=channel,
        channel_type=channel.channel_type,
        recipient=recipient_str,
        status=final_status,
        payload=stored_payload,
        response_body=safe_resp_text,
        external_message_id=ext_msg_id,
        delivery_evidence_json=safe_evidence,
        retry_count=retry_count,
        next_retry_at=next_retry_at,
    )

    skip_card_receipt = bool(
        isinstance(getattr(target, "extra", None), dict) and target.extra.get("skip_card_receipt")
    )
    if (
        is_contract_plugin
        and incident is not None
        and final_status == NotificationLogStatus.SUCCESS
        and ext_msg_id
        and not skip_card_receipt
        and plugin.has_capability("card_update")
    ):
        try:
            from apps.notifications.card_sync import record_incident_message_receipt

            snap_dict = safe_snapshot if isinstance(safe_snapshot, dict) else {}
            recv_type = str(snap_dict.get("receive_id_type") or "").strip().lower()
            is_user_target = (
                snap_dict.get("addressing_mode") == "user"
                or recv_type in ("open_id", "user_id")
            )
            target_id = str(snap_dict.get("receive_id") or snap_dict.get("chat_id") or recipient_str or "")
            receipt_meta = plugin.extract_receipt_meta(result, snap_dict)
            record_incident_message_receipt(
                incident=incident,
                channel=channel,
                external_message_id=ext_msg_id,
                platform=plugin.platform_key(),
                target_kind="user" if is_user_target else "chat",
                chat_id="" if is_user_target else target_id,
                recipient_external_id=target_id if is_user_target else "",
                notification_log=log,
                meta=receipt_meta if isinstance(receipt_meta, dict) else None,
            )
        except Exception:
            logger.warning(
                "Failed to record IncidentMessageReceipt for log#%s (inc=%s, ch=%s)",
                log.id,
                incident.id,
                channel.id,
                exc_info=True,
            )

    if next_retry_at is not None and final_status == NotificationLogStatus.FAILED:
        from apps.common.reliability import schedule_after_commit
        from apps.pipeline.tasks import retry_notification_log

        delay = max(1, int((next_retry_at - timezone.now()).total_seconds()))
        schedule_after_commit(retry_notification_log.apply_async, args=[log.id], countdown=delay)

    return log


def build_retry_dispatch_args(
    log: NotificationLog,
    *,
    request=None,
    fallback_user=None,
) -> tuple[dict[str, Any], list[Any]]:
    """Reconstruct original context & recipients from `log.payload["_retry_meta"]` for manual & Celery retries."""
    retry_meta = (log.payload or {}).get("_retry_meta") if isinstance(log.payload, dict) else None
    saved_ctx = retry_meta.get("context") if isinstance(retry_meta, dict) else None
    has_saved_user_ids = isinstance(retry_meta, dict) and "recipient_user_ids" in retry_meta
    saved_user_ids = retry_meta.get("recipient_user_ids") if has_saved_user_ids else []

    recipients: list[Any] = []
    if saved_user_ids:
        from django.contrib.auth import get_user_model

        ordered_uids: list[int] = []
        for raw_uid in saved_user_ids:
            try:
                ordered_uids.append(int(raw_uid))
            except (TypeError, ValueError):
                continue
        users_by_id = {u.id: u for u in get_user_model().objects.filter(id__in=ordered_uids)}
        recipients = [users_by_id[uid] for uid in ordered_uids if uid in users_by_id]

    # Prefer frozen original context snapshot so retries faithfully replay original message content (WR-07)
    if isinstance(saved_ctx, dict) and (saved_ctx.get("incident") or saved_ctx.get("event_type")):
        ctx = dict(saved_ctx)
        if not ctx.get("event_type"):
            ctx["event_type"] = (retry_meta or {}).get("event_type") or "incident.triggered"
        if not ctx.get("detail_url"):
            if log.incident_id:
                ctx["detail_url"] = build_web_url(
                    f"/bubusentry/incidents?incident_id={log.incident_id}", request=request
                )
            else:
                ctx["detail_url"] = build_web_url("/bubusentry/notifications", request=request)
        if not has_saved_user_ids:
            if not recipients and log.incident and log.incident.assignee:
                recipients = [log.incident.assignee]
            elif not recipients and not log.incident and fallback_user is not None:
                recipients = [fallback_user]
    elif log.incident:
        orig_event_type = (retry_meta or {}).get("event_type") or "incident.triggered"
        ctx = build_incident_notification_context(
            log.incident,
            event_type=orig_event_type,
            actor_name=(saved_ctx or {}).get("actor_name", ""),
            action_comment=(saved_ctx or {}).get("action_comment", ""),
            request=request,
        )
        if not recipients and not has_saved_user_ids and log.incident.assignee:
            recipients = [log.incident.assignee]
    else:
        default_assignee = (
            log.recipient
            or (getattr(fallback_user, "name", "") or getattr(fallback_user, "username", "") if fallback_user else "")
        )
        ctx = {
            "event_type": (retry_meta or {}).get("event_type") or "channel.retry",
            "assignee_name": default_assignee,
            "detail_url": build_web_url("/bubusentry/notifications", request=request),
            "incident": {
                "id": 0,
                "incident_no": "RETRY",
                "title": "重试通知",
                "description": "",
                "severity": "P2",
                "status": "triggered",
                "alert_count": 1,
                "current_escalation_level": 1,
            },
        }
        if not recipients and not has_saved_user_ids and fallback_user is not None:
            recipients = [fallback_user]

    return ctx, recipients


def _prepare_retry_plan(
    log: NotificationLog,
    *,
    request=None,
    fallback_user=None,
) -> dict[str, Any]:
    """
    Delegate target/content restoration strictly to the registered channel plugin (AGENTS.md Rule 11).
    Raises `ValueError` whenever original target or content cannot be faithfully restored.
    """
    if not log.channel or not log.channel.is_active:
        raise ValueError("关联通知渠道不存在或已停用。")

    payload = log.payload if isinstance(log.payload, dict) else {}
    retry_meta = payload.get("_retry_meta") if isinstance(payload.get("_retry_meta"), dict) else {}
    orig_channel_type = str(retry_meta.get("channel_type") or log.channel_type or "").strip()
    if orig_channel_type and log.channel.channel_type != orig_channel_type:
        raise ValueError(
            f"关联通知渠道类型已从 `{orig_channel_type}` 变更为 `{log.channel.channel_type}`，"
            "为防止跨通道误投递已拒绝重试。"
        )

    plugin = channel_plugin_registry.get(log.channel.channel_type)
    ctx, recipients = build_retry_dispatch_args(log, request=request, fallback_user=fallback_user)
    decrypted_cfg = dict(log.channel.get_decrypted_config())

    if isinstance(plugin, BaseChannelPlugin):
        cfg_override, eff_recipients, tpl_override, target_snapshot = plugin.restore_retry_delivery(
            channel=log.channel,
            config=decrypted_cfg,
            log=log,
            retry_meta=retry_meta,
            recipients=recipients,
            context=ctx,
        )
    else:
        cfg_override, eff_recipients, tpl_override, target_snapshot = None, recipients, None, {}

    # Unified engine-level recipient eligibility governance across ALL plugins (AGENTS.md Rule 11):
    # Separates governance accounts (`addressed_uids` that actually contributed to the frozen target)
    # from runtime transport `eff_recipients` (which may be `[]` when target is frozen in snapshot).
    governance_users: list[Any] = []
    snap_dict = target_snapshot if isinstance(target_snapshot, dict) else {}
    addr_mode = str(snap_dict.get("addressing_mode") or "").strip()
    if addr_mode == "user":
        raw_addressed = snap_dict.get("recipient_user_ids") or []
        addressed_uids: list[int] = []
        for item in raw_addressed:
            try:
                addressed_uids.append(int(item))
            except (TypeError, ValueError):
                continue
        if not addressed_uids:
            raise ValueError(
                "该用户定向通知缺少实际关联收件人账号快照，为避免向已失效账号重试已拒绝发送。"
            )
        from django.contrib.auth import get_user_model

        users_by_id = {u.id: u for u in get_user_model().objects.filter(id__in=addressed_uids)}
        for uid in addressed_uids:
            user_obj = users_by_id.get(uid)
            if user_obj is None or not getattr(user_obj, "is_active", False):
                raise ValueError(
                    "原始收件人账号不存在或已停用，为避免向已失效账号重试已拒绝发送。"
                )
            governance_users.append(user_obj)
        if isinstance(plugin, BaseChannelPlugin) and plugin.identity_provider():
            plugin._verify_recipient_external_identities(retry_meta, snap_dict, require_snapshot=True)

    retry_origin = {
        "origin_log_id": retry_meta.get("origin_log_id") or log.id,
        "escalation_ref": (
            dict(retry_meta.get("escalation_ref"))
            if isinstance(retry_meta.get("escalation_ref"), dict)
            else None
        ),
        "recipient_user_ids": list(retry_meta.get("recipient_user_ids") or []),
        "identity_provider": str(
            retry_meta.get("identity_provider")
            or (plugin.identity_provider() if isinstance(plugin, BaseChannelPlugin) else "")
            or ""
        ).strip(),
        "resolved_external_identities": (
            dict(retry_meta.get("resolved_external_identities"))
            if isinstance(retry_meta.get("resolved_external_identities"), dict)
            else {}
        ),
        "config_fingerprint": str(retry_meta.get("config_fingerprint") or "").strip(),
    }
    return {
        "context": ctx,
        "recipients": eff_recipients,
        "config_override": cfg_override,
        "template_override": tpl_override,
        "target_snapshot": target_snapshot,
        "retry_origin": retry_origin,
        "governance_users": governance_users,
    }


def execute_retry_notification_log(
    log: NotificationLog,
    *,
    request=None,
    fallback_user=None,
    schedule_retry: bool = False,
    dispatch_fn=None,
) -> NotificationLog:
    """
    Single shared retry executor used by Manual Retry API, Verify+Retry, and Celery retry task (WR-07).
    Faithfully replays the original endpoint, target group/recipients, and message content via plugin contract,
    or raises `ValueError` when restoration is impossible.
    """
    plan = _prepare_retry_plan(log, request=request, fallback_user=fallback_user)
    effective_dispatch = dispatch_fn or dispatch_channel_notification
    dispatch_kwargs: dict[str, Any] = {
        "channel": log.channel,
        "context": plan["context"],
        "recipients": plan["recipients"],
        "incident": log.incident,
        "retry_count": log.retry_count + 1,
        "schedule_retry": schedule_retry,
        "config_override": plan["config_override"],
        "template_override": plan["template_override"],
    }
    if effective_dispatch is dispatch_channel_notification:
        dispatch_kwargs["_target_snapshot_override"] = plan["target_snapshot"]
        dispatch_kwargs["_retry_origin"] = plan["retry_origin"]
        dispatch_kwargs["_governance_users"] = plan["governance_users"]
    from apps.pipeline.escalation_sync import (
        acquire_execution_retry_lease,
        release_execution_retry_lease_on_error,
        sync_escalation_execution_from_notification_log,
    )

    lease_handle = acquire_execution_retry_lease(log)
    try:
        new_log = effective_dispatch(**dispatch_kwargs)
    except BaseException:
        if lease_handle is not None:
            release_execution_retry_lease_on_error(lease_handle)
        raise
    if getattr(log, "next_retry_at", None) is not None and getattr(log, "pk", None) is not None:
        NotificationLog.objects.filter(pk=log.pk, next_retry_at__isnull=False).update(next_retry_at=None)
    if isinstance(new_log, NotificationLog) and new_log.incident_id and new_log.channel_id:
        sync_escalation_execution_from_notification_log(
            new_log,
            source_log=log,
            lease_handle=lease_handle,
        )
    elif lease_handle is not None:
        release_execution_retry_lease_on_error(lease_handle)
    return new_log


def verify_notification_log(
    log: NotificationLog,
    *,
    actor,
    outcome: str,
    note: str = "",
    trigger_retry: bool = False,
    request=None,
) -> tuple[NotificationLog, NotificationLog | None]:
    """
    Manual delivery verification workflow (S17-02):
    Allows responders to resolve UNKNOWN / ACCEPTED / FAILED notification logs with audited
    evidence (`delivered` / `failed`), and optionally trigger a single safe retry on confirmed failure.
    """
    from django.db import transaction

    norm = str(outcome or "").strip().lower()
    if norm in ("delivered", "success"):
        new_status = NotificationLogStatus.SUCCESS
    elif norm == "failed":
        new_status = NotificationLogStatus.FAILED
    else:
        raise ValueError("核对结论必须为 delivered（确认送达）或 failed（确认失败）。")

    now = timezone.now()
    actor_name = (getattr(actor, "name", "") or getattr(actor, "username", "")) if actor else "system"
    clean_note = str(note or "").strip()[:1000]

    # Validate retry recoverability BEFORE committing verification when trigger_retry=True (WR-07)
    if new_status == NotificationLogStatus.FAILED and trigger_retry:
        precheck_log = NotificationLog.objects.select_related("channel", "incident", "incident__assignee").get(pk=log.pk)
        _prepare_retry_plan(precheck_log, request=request, fallback_user=actor)

    with transaction.atomic():
        # Do NOT chain `.select_related()` on nullable FKs (`channel`, `incident`) with `select_for_update()`:
        # PostgreSQL rejects `FOR UPDATE` on the nullable side of a LEFT OUTER JOIN.
        locked = NotificationLog.objects.select_for_update().get(pk=log.pk)
        old_status = locked.status
        evidence = dict(locked.delivery_evidence_json or {})
        history = list(evidence.get("verification_history") or [])
        history.append(
            {
                "from_status": old_status,
                "to_status": new_status,
                "verified_by": actor_name,
                "verified_by_id": getattr(actor, "id", None),
                "verified_at": now.isoformat(),
                "note": clean_note,
            }
        )
        evidence["verification_history"] = history
        evidence["manual_verification_required"] = False
        evidence["last_verified_outcome"] = new_status

        locked.status = new_status
        locked.verified_by = actor if getattr(actor, "is_authenticated", False) else None
        locked.verified_at = now
        locked.verification_note = clean_note
        locked.next_retry_at = None
        locked.delivery_evidence_json = evidence
        locked.save(
            update_fields=[
                "status",
                "verified_by",
                "verified_at",
                "verification_note",
                "next_retry_at",
                "delivery_evidence_json",
            ]
        )

        if locked.incident_id:
            from apps.incidents.models import IncidentTimeline, TimelineActorType, TimelineEventType

            ch_label = locked.channel.name if locked.channel else locked.channel_type
            status_txt = "确认已送达" if new_status == NotificationLogStatus.SUCCESS else "确认投递失败"
            IncidentTimeline.objects.create(
                incident_id=locked.incident_id,
                actor_type=TimelineActorType.USER if actor else TimelineActorType.SYSTEM,
                actor=actor if getattr(actor, "is_authenticated", False) else None,
                actor_name=actor_name,
                event_type=TimelineEventType.COMMENTED,
                content=(
                    f"人工核对通知日志 #{locked.id}（{ch_label}）：{status_txt}"
                    + (f"（说明：{clean_note}）" if clean_note else "")
                ),
                meta={
                    "notification_log_id": locked.id,
                    "from_status": old_status,
                    "to_status": new_status,
                },
            )

    if locked.incident_id and locked.channel_id:
        from apps.pipeline.escalation_sync import sync_escalation_execution_from_notification_log

        sync_escalation_execution_from_notification_log(locked, source_log=locked)

    retried_log: NotificationLog | None = None
    if new_status == NotificationLogStatus.FAILED and trigger_retry:
        retried_log = execute_retry_notification_log(
            locked,
            request=request,
            fallback_user=actor,
            schedule_retry=False,
        )

    return locked, retried_log
