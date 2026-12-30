"""
DingTalk Stream Interactive Card Rendering, Update API & Inbound Helpers (S19-05).

Extracted from `dingtalk_stream.py` so token retrieval, `IncidentCardSpec` -> ActionCard /
Interactive Card (`cardParamMap`) rendering, `PUT /v1.0/card/instances` in-place refresh,
and inbound card action / explicit evidence capture parsing stay cleanly modular.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from application.url_utils import build_web_url
from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.common.secrets import sanitize_secret_text
from apps.notifications.card_spec import (
    IncidentCardSpec,
    build_incident_card_spec_from_context,
    list_workspace_reassign_candidates,
)
from apps.notifications.models import get_users_external_ids_ordered
from apps.notifications.notifiers.base import NotificationResult, render_template

from .base import CardUpdateResult

logger = logging.getLogger(__name__)

DEFAULT_DINGTALK_API_BASE = "https://api.dingtalk.com"

TokenGetter = Callable[[str, str, str], tuple[str, str]]


def _append_url_query(url: str, extra_params: dict[str, str]) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        query_items = list(parse_qsl(parts.query, keep_blank_values=True))
        existing_keys = {k for k, _ in query_items}
        for k, v in extra_params.items():
            if k in existing_keys:
                query_items = [(ek, v if ek == k else ev) for ek, ev in query_items]
            else:
                query_items.append((k, v))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment))
    except Exception:
        sep = "&" if "?" in raw else "?"
        return f"{raw}{sep}{urlencode(extra_params)}"


def _safe_resp_json(resp) -> dict[str, Any] | None:
    try:
        if getattr(resp, "content", None):
            parsed = resp.json()
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        logger.debug("DingTalk response content is not valid JSON", exc_info=True)
    try:
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt.startswith("{"):
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        logger.debug("DingTalk response text is not valid JSON", exc_info=True)
    return None


def _safe_resp_headers(resp) -> dict[str, str] | None:
    raw = getattr(resp, "headers", None)
    if isinstance(raw, dict):
        return raw
    if raw is not None and hasattr(raw, "items"):
        try:
            return {str(k): str(v) for k, v in raw.items()}
        except Exception:
            return None
    return None


def _dingtalk_exc_result(
    exc: Exception,
    *,
    recipient: str,
    payload: dict[str, Any],
    extra_secrets: list[str] | None = None,
) -> NotificationResult:
    safe_err = sanitize_secret_text(exc, max_len=400, extra_secrets=extra_secrets or [])
    disp = classify_http_delivery_exception(exc)
    if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
        return NotificationResult(
            success=False,
            recipient=recipient,
            payload=payload,
            error=safe_err,
            delivery_status="unknown",
            evidence={
                "source": "ambiguous_network_error",
                "ambiguous_network_error": True,
                "manual_verification_required": True,
            },
        )
    return NotificationResult(
        success=False,
        recipient=recipient,
        payload=payload,
        error=safe_err,
        delivery_status="failed",
        evidence={"source": "network_error"},
    )


def get_dingtalk_access_token(
    api_base: str,
    client_id: str,
    client_secret: str,
    *,
    post_fn: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    import hashlib
    from django.core.cache import cache

    base = (api_base or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    use_cache = post_fn is None
    cache_key = ""
    if use_cache and client_id and client_secret:
        sig = hashlib.sha256(f"{base}|{client_id}|{client_secret}".encode("utf-8")).hexdigest()[:24]
        cache_key = f"dingtalk_access_token:{sig}"
        cached = cache.get(cache_key)
        if cached:
            return str(cached), ""

    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{base}/v1.0/oauth2/accessToken",
            json={"appKey": client_id, "appSecret": client_secret},
            timeout=(3.0, 8.0),
        )
        data = _safe_resp_json(resp) or {}
        if resp.status_code == 200 and data.get("accessToken"):
            token = str(data["accessToken"])
            if cache_key:
                try:
                    expire_in = int(data.get("expireIn") or data.get("expires_in") or 7200)
                except (TypeError, ValueError):
                    expire_in = 7200
                cache.set(cache_key, token, timeout=max(300, expire_in - 200))
            return token, ""
        msg = sanitize_secret_text(
            data.get("message") or (resp.text or "")[:200],
            max_len=250,
            extra_secrets=[client_secret],
        )
        return "", f"获取钉钉 accessToken 失败: {msg}"
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=250, extra_secrets=[client_secret])
        return "", f"请求钉钉鉴权接口异常: {safe_exc}"


def _format_duration_short(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m{rem}s" if rem else f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h{rem_m}m" if rem_m else f"{hours}h"


def _build_spec_markdown(spec: IncidentCardSpec, *, template_override: str = "", context: dict[str, Any] | None = None) -> str:
    if (template_override or "").strip() and isinstance(context, dict):
        return render_template(template_override, context)
    assignee_txt = spec.assignee_name or "待认领"
    if spec.team_name:
        assignee_txt = f"{assignee_txt}（{spec.team_name}）"
    lines = [
        f"### [{spec.severity or 'P2'}] {spec.title[:80]}",
        f"- 故障单号：`{spec.incident_no or '-'}` | 状态：**{spec.status_display}**",
        f"- 负责人：{assignee_txt} | 聚合告警：{spec.alert_count} 条 | 持续：{_format_duration_short(spec.duration_seconds)}",
    ]
    if spec.status == "resolved" and (spec.mtta_seconds is not None or spec.mttr_seconds is not None):
        lines.append(
            f"- 响应耗时：MTTA {_format_duration_short(spec.mtta_seconds)} | MTTR {_format_duration_short(spec.mttr_seconds)}"
        )
    if spec.snoozed_until and spec.status != "resolved":
        lines.append(f"- 暂缓通知至：{spec.snoozed_until[:19].replace('T', ' ')}")
    if spec.cmdb_summary:
        cmdb_txt = " · ".join(f"{k}={v}" for k, v in list(spec.cmdb_summary.items())[:5])
        lines.append(f"- 归属资产：{cmdb_txt}")
    if spec.recent_change is not None:
        chg = spec.recent_change
        ver = f" ({chg.version})" if chg.version else ""
        lines.append(f"- 近期变更：{chg.title}{ver}")
    if spec.warroom is not None:
        lines.append(f"- 活跃作战室：{spec.warroom.chat_name}")
    if spec.ai_summary is not None and spec.ai_summary.summary_lines:
        lines.append(f"- AI 只读研判：{spec.ai_summary.summary_lines[0]}")
    cta_url = (spec.postmortem_url or spec.detail_url) if spec.status == "resolved" else spec.detail_url
    cta_label = "点击查看故障详情与复盘" if spec.status == "resolved" else "点击查看故障详情与快速处置"
    if cta_url:
        lines.append(f"- [{cta_label}]({cta_url})")
    return "\n".join(lines)


def build_dingtalk_card_param_map_from_spec(
    spec: IncidentCardSpec,
    *,
    template_override: str = "",
    context: dict[str, Any] | None = None,
    reassign_candidates: list[dict[str, str]] | None = None,
    status_text: str = "",
) -> dict[str, str]:
    """
    Build official DingTalk Interactive Card `cardParamMap` from `IncidentCardSpec`.
    All values are strictly `str` per DingTalk Open API (`PUT /v1.0/card/instances`) contract.
    Preserves all legacy keys (`title`, `severity`, `incident_no`, `incident_id`, `status`,
    `assignee`, `alert_count`, `content`, `detail_url`, `can_ack`, `can_resolve`, `ack_action`,
    `resolve_action`) while exposing full Sprint 19 Card-First parameters.
    """
    sev = spec.severity or "P2"
    status_val = spec.status or "triggered"
    inc_id = int(spec.incident_id or 0)
    title_str = f"[{sev}] {spec.title}"[:80]
    detail_url = spec.detail_url or build_web_url(f"/bubusentry/incidents?incident_id={inc_id}" if inc_id else "/bubusentry/incidents")
    postmortem_url = spec.postmortem_url or build_web_url(f"/bubusentry/postmortems?incident_id={inc_id}" if inc_id else "/bubusentry/postmortems")
    md_text = _build_spec_markdown(spec, template_override=template_override, context=context)

    allowed_by_type = {a.action_type: a for a in spec.allowed_actions}
    can_ack = "ack" in allowed_by_type
    can_resolve = "resolve" in allowed_by_type
    can_warroom = "create_warroom" in allowed_by_type
    can_ai = "ai_triage" in allowed_by_type

    snooze_opts = allowed_by_type["snooze"].options if "snooze" in allowed_by_type else []
    sev_opts = allowed_by_type["severity"].options if "severity" in allowed_by_type else []
    reassign_opts: list[dict[str, str]] = []
    if "reassign" in allowed_by_type:
        cands = (
            reassign_candidates
            if reassign_candidates is not None
            else list_workspace_reassign_candidates(spec.workspace_id, limit=15)
        )
        reassign_opts = [
            {"label": c["label"], "value": f"reassign:{inc_id}:user:{c['user_id']}"}
            for c in cands
        ]

    cmdb_txt = " · ".join(f"{k}={v}" for k, v in list(spec.cmdb_summary.items())[:5]) if spec.cmdb_summary else ""
    change_txt = ""
    if spec.recent_change is not None:
        ver = f" ({spec.recent_change.version})" if spec.recent_change.version else ""
        change_txt = f"{spec.recent_change.title}{ver}"
    ai_txt = "；".join(spec.ai_summary.summary_lines[:2]) if (spec.ai_summary and spec.ai_summary.summary_lines) else ""

    param_map: dict[str, str] = {
        "title": title_str,
        "severity": sev,
        "incident_no": str(spec.incident_no or "-"),
        "incident_id": str(inc_id),
        "status": status_val,
        "status_display": str(spec.status_display or status_val),
        "status_text": str(status_text or spec.status_display or status_val),
        "assignee": str(spec.assignee_name or "待认领"),
        "alert_count": str(spec.alert_count),
        "content": md_text[:1000],
        "detail_url": detail_url,
        "postmortem_url": postmortem_url,
        "snoozed_until": str(spec.snoozed_until or ""),
        "cmdb_summary": cmdb_txt[:300],
        "recent_change": change_txt[:300],
        "ai_summary": ai_txt[:500],
        "warroom_name": str(spec.warroom.chat_name if spec.warroom else ""),
        "can_ack": "true" if can_ack else "false",
        "can_resolve": "true" if can_resolve else "false",
        "can_create_warroom": "true" if can_warroom else "false",
        "can_ai_triage": "true" if can_ai else "false",
        "ack_title": "✅ 认领故障",
        "resolve_title": "🎉 标记解决",
        "create_warroom_title": "🚨 拉起作战室",
        "ai_triage_title": "🤖 AI 只读研判",
        "ack_action": allowed_by_type["ack"].key if can_ack else (f"ack:{inc_id}" if inc_id > 0 else ""),
        "resolve_action": allowed_by_type["resolve"].key if can_resolve else (f"resolve:{inc_id}" if inc_id > 0 else ""),
        "create_warroom_action": allowed_by_type["create_warroom"].key if can_warroom else "",
        "ai_triage_action": allowed_by_type["ai_triage"].key if can_ai else "",
        "snooze_options_json": _dump_options_json_within_budget(snooze_opts, max_chars=900),
        "severity_options_json": _dump_options_json_within_budget(sev_opts, max_chars=900),
        "reassign_options_json": _dump_options_json_within_budget(reassign_opts, max_chars=900),
    }
    return {k: str(v) for k, v in param_map.items()}


def _dump_options_json_within_budget(items: list[dict[str, str]], *, max_chars: int = 900) -> str:
    """Serialize option dicts into guaranteed-valid JSON within `max_chars` (never mid-JSON truncation, S19-R12)."""
    kept: list[dict[str, str]] = []
    for item in items:
        candidate = json.dumps([*kept, item], ensure_ascii=False)
        if len(candidate) > max_chars:
            break
        kept.append(item)
    return json.dumps(kept, ensure_ascii=False)


def _build_dingtalk_message_parts(
    context: dict[str, Any],
    template_override: str = "",
    *,
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    spec = None
    try:
        spec = build_incident_card_spec_from_context(
            context,
            channel_config=channel_config,
            capabilities=capabilities,
        )
    except Exception:
        logger.debug("Fallback to lightweight DingTalk message parts", exc_info=True)

    if spec is not None:
        return {
            "spec": spec,
            "inc": (context or {}).get("incident") or {},
            "inc_id": int(spec.incident_id or 0),
            "severity": spec.severity or "P2",
            "status": (spec.status or "triggered").strip().lower(),
            "title": f"[{spec.severity or 'P2'}] {spec.title}"[:80],
            "detail_url": spec.detail_url or build_web_url("/bubusentry/incidents"),
            "postmortem_url": spec.postmortem_url or "",
            "md_text": _build_spec_markdown(spec, template_override=template_override, context=context),
        }

    inc = (context or {}).get("incident") or {}
    inc_id = inc.get("id", 0)
    try:
        inc_id_int = int(inc_id) if inc_id is not None else 0
    except (TypeError, ValueError):
        inc_id_int = 0
    sev = str(inc.get("severity") or "P2")
    status_val = str(inc.get("status") or "triggered").strip().lower()
    title = f"[{sev}] {inc.get('title', 'BubuSentry 通知')}"
    detail_url = str((context or {}).get("detail_url") or "").strip() or build_web_url("/bubusentry/incidents")
    md_text = (
        render_template(template_override, context)
        if (template_override or "").strip()
        else (
            f"### {title}\n"
            f"- 故障单号：`{inc.get('incident_no', '-')}`\n"
            f"- 负责人：{(context or {}).get('assignee_name', '待认领')} | 聚合告警：{inc.get('alert_count', 1)} 条\n"
            f"- [点击查看故障详情与快速处置]({detail_url})"
        )
    )
    return {
        "spec": None,
        "inc": inc,
        "inc_id": inc_id_int,
        "severity": sev,
        "status": status_val,
        "title": title[:80],
        "detail_url": detail_url,
        "postmortem_url": "",
        "md_text": md_text,
    }


def build_dingtalk_action_card_message(
    context: dict[str, Any],
    template_override: str = "",
    *,
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Build official DingTalk Robot ActionCard (`sampleActionCard3` / `sampleActionCard2` / `sampleActionCard`)
    carrying explicit Acknowledge, Resolve, and Detail/Postmortem action buttons for both group & DM deliveries.
    """
    parts = _build_dingtalk_message_parts(
        context,
        template_override,
        channel_config=channel_config,
        capabilities=capabilities,
    )
    inc_id = parts["inc_id"]
    status_val = parts["status"]
    detail_url = parts["detail_url"]

    if inc_id > 0 and status_val == "triggered":
        return "sampleActionCard3", {
            "title": parts["title"],
            "text": parts["md_text"],
            "actionTitle1": "✅ 认领故障",
            "actionURL1": _append_url_query(detail_url, {"action": "ack"}),
            "actionTitle2": "🎉 标记解决",
            "actionURL2": _append_url_query(detail_url, {"action": "resolve"}),
            "actionTitle3": "🔍 查看详情",
            "actionURL3": detail_url,
        }
    if inc_id > 0 and status_val == "acknowledged":
        return "sampleActionCard2", {
            "title": parts["title"],
            "text": parts["md_text"],
            "actionTitle1": "🎉 标记解决",
            "actionURL1": _append_url_query(detail_url, {"action": "resolve"}),
            "actionTitle2": "🔍 查看详情",
            "actionURL2": detail_url,
        }
    target_url = (parts["postmortem_url"] or detail_url) if status_val == "resolved" else detail_url
    return "sampleActionCard", {
        "title": parts["title"],
        "text": parts["md_text"],
        "singleTitle": "📑 查看详情 / 复盘" if status_val == "resolved" else "🔍 查看详情",
        "singleURL": target_url,
    }


def build_dingtalk_interactive_card_payload(
    *,
    card_template_id: str,
    robot_code: str,
    context: dict[str, Any],
    template_override: str = "",
    open_conversation_id: str = "",
    user_id: str = "",
    out_track_id: str = "",
    channel_config: dict[str, Any] | None = None,
    capabilities: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """
    Build official DingTalk Interactive Card payload (`POST /v1.0/card/instances/createAndDeliver`)
    with `callbackType="STREAM"` so buttons/pickers invoke `/v1.0/card/instances/callback` over Stream WS.
    """
    parts = _build_dingtalk_message_parts(
        context,
        template_override,
        channel_config=channel_config,
        capabilities=capabilities,
    )
    inc = parts["inc"]
    inc_id = parts["inc_id"]
    status_val = parts["status"]
    track_id = (out_track_id or "").strip() or f"bubusentry-inc-{inc_id}-{uuid.uuid4().hex[:12]}"

    if parts["spec"] is not None:
        card_param_map = build_dingtalk_card_param_map_from_spec(
            parts["spec"],
            template_override=template_override,
            context=context,
        )
    else:
        card_param_map = {
            "title": parts["title"],
            "severity": parts["severity"],
            "incident_no": str(inc.get("incident_no") or "-"),
            "incident_id": str(inc_id),
            "status": status_val,
            "assignee": str((context or {}).get("assignee_name") or "待认领"),
            "alert_count": str(inc.get("alert_count", 1)),
            "content": parts["md_text"][:1000],
            "detail_url": parts["detail_url"],
            "can_ack": "true" if (inc_id > 0 and status_val == "triggered") else "false",
            "can_resolve": "true" if (inc_id > 0 and status_val != "resolved") else "false",
            "ack_title": "✅ 认领故障",
            "resolve_title": "🎉 标记解决",
            "ack_action": f"ack:{inc_id}" if inc_id > 0 else "",
            "resolve_action": f"resolve:{inc_id}" if inc_id > 0 else "",
        }

    payload: dict[str, Any] = {
        "cardTemplateId": card_template_id,
        "outTrackId": track_id,
        "callbackType": "STREAM",
        "cardData": {"cardParamMap": card_param_map},
    }
    if open_conversation_id:
        payload["openSpaceId"] = f"dtv1.card//IM_GROUP.{open_conversation_id}"
        payload["imGroupOpenDeliverModel"] = {"robotCode": robot_code}
    else:
        payload["openSpaceId"] = f"dtv1.card//IM_ROBOT.{user_id}"
        payload["imRobotOpenDeliverModel"] = {"spaceType": "IM_ROBOT"}
    return payload


def _classify_dingtalk_card_response(resp, out_track_id: str) -> tuple[bool, str, str, dict[str, Any], str]:
    body = _safe_resp_json(resp)
    hdrs = _safe_resp_headers(resp)
    if resp.status_code == 200 and isinstance(body, dict):
        result_obj = body.get("result") if isinstance(body.get("result"), dict) else {}
        deliver_results = result_obj.get("deliverResults") if isinstance(result_obj.get("deliverResults"), list) else []
        if deliver_results and any(isinstance(dr, dict) and dr.get("success") is False for dr in deliver_results):
            err_items = [
                str(dr.get("errorMsg") or dr)
                for dr in deliver_results
                if isinstance(dr, dict) and dr.get("success") is False
            ]
            return (
                False,
                "failed",
                "",
                {"source": "dingtalk_card_deliver_failed", "http_status": 200, "deliver_results": deliver_results},
                f"钉钉互动卡片投放失败: {'; '.join(err_items)[:200]}",
            )
        if body.get("success") is True or result_obj.get("outTrackId") or deliver_results:
            carrier_id = ""
            for dr in deliver_results:
                if isinstance(dr, dict) and str(dr.get("carrierId") or "").strip():
                    carrier_id = str(dr["carrierId"]).strip()
                    break
            resolved_track = str(result_obj.get("outTrackId") or out_track_id)
            ext_id = carrier_id or resolved_track
            return (
                True,
                "success",
                ext_id[:128],
                {
                    "source": "dingtalk_interactive_card_receipt",
                    "http_status": 200,
                    "out_track_id": resolved_track,
                    "confirmed_delivery": True,
                },
                "",
            )
    receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", hdrs)
    return (
        receipt.ok,
        receipt.delivery_status,
        receipt.external_id or (out_track_id if receipt.delivery_status == "success" else ""),
        receipt.evidence,
        receipt.error_msg,
    )


def send_dingtalk_stream_message(
    config: dict[str, Any],
    context: dict[str, Any],
    recipients: list | None = None,
    template_override: str = "",
    *,
    capabilities: list[str] | set[str] | None = None,
    token_getter: TokenGetter | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> NotificationResult:
    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    robot_code = str(config.get("robot_code") or client_id).strip()
    open_conv_id = str(config.get("open_conversation_id") or "").strip()
    card_template_id = str(config.get("card_template_id") or "").strip()
    prefer_markdown = bool(config.get("_prefer_markdown"))

    if not client_id or not client_secret:
        return NotificationResult(
            success=False,
            error="钉钉 Stream 插件缺少 client_id 或 client_secret",
            delivery_status="failed",
        )

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err:
        return NotificationResult(success=False, error=err, delivery_status="failed")

    secrets_list = [client_secret, token]
    headers = {"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"}
    do_post = post_fn or requests.post

    dt_ids: list[str] = []
    if not open_conv_id:
        pinned_ids = [str(x).strip() for x in (config.get("_pinned_user_ids") or []) if str(x).strip()]
        if pinned_ids:
            dt_ids = pinned_ids
        else:
            uids = [u.id for u in (recipients or []) if getattr(u, "id", None) is not None]
            dt_ids = get_users_external_ids_ordered(uids, "dingtalk")
        if not dt_ids:
            return NotificationResult(
                success=False,
                error="未配置目标群 open_conversation_id，且值班人未绑定钉钉 UserID",
                delivery_status="failed",
            )

    # Mode 1: Full DingTalk Stream Interactive Card (`POST /v1.0/card/instances/createAndDeliver`, callbackType=STREAM)
    if card_template_id and not prefer_markdown:
        card_url = f"{api_base}/v1.0/card/instances/createAndDeliver"
        if open_conv_id:
            payload = build_dingtalk_interactive_card_payload(
                card_template_id=card_template_id,
                robot_code=robot_code,
                context=context,
                template_override=template_override,
                open_conversation_id=open_conv_id,
                channel_config=config,
                capabilities=capabilities,
            )
            try:
                resp = do_post(card_url, headers=headers, json=payload, timeout=(3.0, 10.0))
                ok, d_status, ext_id, evidence, err_msg = _classify_dingtalk_card_response(
                    resp, payload["outTrackId"]
                )
                track_id = str(evidence.get("out_track_id") or payload["outTrackId"])
                return NotificationResult(
                    success=ok,
                    recipient=open_conv_id,
                    payload=payload,
                    response_body=(resp.text or "")[:1000],
                    error=err_msg if not ok else "",
                    delivery_status=d_status,
                    external_message_id=ext_id,
                    evidence=evidence,
                    receipt_meta={"delivery_mode": "interactive_card", "out_track_id": track_id} if ok else {},
                )
            except Exception as exc:
                return _dingtalk_exc_result(exc, recipient=open_conv_id, payload=payload, extra_secrets=secrets_list)

        # Single-user DM interactive card: deliver one Stream card per target user (`IM_ROBOT.<uid>`)
        target_desc = ",".join(dt_ids[:5])
        sent_payloads: list[dict[str, Any]] = []
        ext_ids: list[str] = []
        track_ids: list[str] = []
        statuses: list[str] = []
        resp_snippets: list[str] = []
        errors: list[str] = []
        last_evidence: dict[str, Any] = {}
        for uid in dt_ids[:20]:
            card_payload = build_dingtalk_interactive_card_payload(
                card_template_id=card_template_id,
                robot_code=robot_code,
                context=context,
                template_override=template_override,
                user_id=uid,
                channel_config=config,
                capabilities=capabilities,
            )
            sent_payloads.append(card_payload)
            try:
                resp = do_post(card_url, headers=headers, json=card_payload, timeout=(3.0, 10.0))
                ok, d_status, ext_id, evidence, err_msg = _classify_dingtalk_card_response(
                    resp, card_payload["outTrackId"]
                )
                statuses.append(d_status)
                last_evidence = evidence
                if ext_id:
                    ext_ids.append(ext_id)
                if ok:
                    track_ids.append(str(evidence.get("out_track_id") or card_payload["outTrackId"]))
                if resp.text:
                    resp_snippets.append(resp.text[:300])
                if not ok:
                    errors.append(f"{uid}: {err_msg}")
            except Exception as exc:
                ex_res = _dingtalk_exc_result(exc, recipient=uid, payload=card_payload, extra_secrets=secrets_list)
                statuses.append(ex_res.delivery_status)
                last_evidence = ex_res.evidence
                errors.append(f"{uid}: {ex_res.error}")

        agg_payload = sent_payloads[0] if len(sent_payloads) == 1 else {"cards": sent_payloads}
        if any(s == "unknown" for s in statuses):
            final_ds = "unknown"
            agg_ok = False
        elif all(s == "success" for s in statuses) and statuses:
            final_ds = "success"
            agg_ok = True
        elif any(s in ("success", "accepted") for s in statuses) and not any(s == "failed" for s in statuses):
            final_ds = "accepted"
            agg_ok = True
        else:
            final_ds = "failed"
            agg_ok = False
        rcpt_meta: dict[str, Any] = {}
        if agg_ok and track_ids:
            rcpt_meta = {
                "delivery_mode": "interactive_card",
                "out_track_id": track_ids[0],
                "out_track_ids": track_ids,
            }
        return NotificationResult(
            success=agg_ok,
            recipient=target_desc,
            payload=agg_payload,
            response_body="; ".join(resp_snippets)[:1000],
            error="; ".join(errors)[:500] if not agg_ok else "",
            delivery_status=final_ds,
            external_message_id=",".join(ext_ids)[:128],
            evidence={**last_evidence, "card_count": len(sent_payloads)},
            receipt_meta=rcpt_meta,
        )

    # Mode 2: Official Robot ActionCard (default with Ack/Resolve/Detail buttons) or Markdown (for reports)
    if prefer_markdown:
        parts = _build_dingtalk_message_parts(
            context, template_override, channel_config=config, capabilities=capabilities
        )
        msg_key = "sampleMarkdown"
        msg_param_obj = {"title": parts["title"], "text": parts["md_text"]}
    else:
        msg_key, msg_param_obj = build_dingtalk_action_card_message(
            context, template_override, channel_config=config, capabilities=capabilities
        )

    msg_param = json.dumps(msg_param_obj, ensure_ascii=False)
    if open_conv_id:
        url = f"{api_base}/v1.0/robot/groupMessages/send"
        payload = {
            "msgParam": msg_param,
            "msgKey": msg_key,
            "openConversationId": open_conv_id,
            "robotCode": robot_code,
        }
        target_desc = open_conv_id
    else:
        url = f"{api_base}/v1.0/robot/oToMessages/batchSend"
        payload = {
            "robotCode": robot_code,
            "userIds": dt_ids[:20],
            "msgKey": msg_key,
            "msgParam": msg_param,
        }
        target_desc = ",".join(dt_ids[:5])

    try:
        resp = do_post(url, headers=headers, json=payload, timeout=(3.0, 10.0))
        body = _safe_resp_json(resp)
        if resp.status_code == 200 and isinstance(body, dict) and str(body.get("processQueryKey") or "").strip():
            pqk = str(body["processQueryKey"]).strip()
            return NotificationResult(
                success=True,
                recipient=target_desc,
                payload=payload,
                response_body=(resp.text or "")[:1000],
                delivery_status="success",
                external_message_id=pqk[:128],
                evidence={
                    "source": "dingtalk_robot_receipt",
                    "http_status": 200,
                    "process_query_key": pqk,
                    "msg_key": msg_key,
                    "confirmed_delivery": True,
                },
                receipt_meta={"delivery_mode": "action_card"},
            )
        receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_resp_headers(resp))
        return NotificationResult(
            success=receipt.ok,
            recipient=target_desc,
            payload=payload,
            response_body=(resp.text or "")[:1000],
            error=receipt.error_msg if not receipt.ok else "",
            delivery_status=receipt.delivery_status,
            external_message_id=receipt.external_id,
            evidence={**receipt.evidence, "msg_key": msg_key},
            receipt_meta={"delivery_mode": "action_card"} if receipt.ok else {},
        )
    except Exception as exc:
        return _dingtalk_exc_result(exc, recipient=target_desc, payload=payload, extra_secrets=secrets_list)
