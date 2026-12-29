"""
DingTalk Stream Mode Long-Connection Robot Plugin (`dingtalk_stream`, bidirectional cards & ChatOps).

Uses official DingTalk Open APIs:
  - Access Token: POST {api_base}/v1.0/oauth2/accessToken
  - Interactive Stream Card (when `card_template_id` configured): POST {api_base}/v1.0/card/instances/createAndDeliver
  - Robot ActionCard / Markdown Group Message: POST {api_base}/v1.0/robot/groupMessages/send
  - Robot ActionCard / Markdown User DM: POST {api_base}/v1.0/robot/oToMessages/batchSend
  - Stream Registration: POST {api_base}/v1.0/gateway/connections/open
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from django.core.cache import cache

from application.url_utils import build_web_url
from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.notifications.models import (
    GatewayConnectionStatus,
    NotificationChannelType,
    get_users_external_id_map,
    get_users_external_ids_ordered,
)
from apps.notifications.notifiers.base import NotificationResult, render_template

from .base import (
    BaseLongConnectionPlugin,
    CallbackActionIntent,
    ChannelPluginManifest,
    ConfigFieldSpec,
    DeliveryTarget,
)
from .inbound import (
    execute_inbound_intent,
    record_discovered_session,
    update_gateway_state,
)

logger = logging.getLogger(__name__)

DEFAULT_DINGTALK_API_BASE = "https://api.dingtalk.com"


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
        pass
    try:
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt.startswith("{"):
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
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


def _dingtalk_exc_result(exc: Exception, *, recipient: str, payload: dict[str, Any]) -> NotificationResult:
    disp = classify_http_delivery_exception(exc)
    if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
        return NotificationResult(
            success=False,
            recipient=recipient,
            payload=payload,
            error=str(exc),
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
        error=str(exc),
        delivery_status="failed",
        evidence={"source": "network_error"},
    )


def get_dingtalk_access_token(api_base: str, client_id: str, client_secret: str) -> tuple[str, str]:
    base = (api_base or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    try:
        resp = requests.post(
            f"{base}/v1.0/oauth2/accessToken",
            json={"appKey": client_id, "appSecret": client_secret},
            timeout=(3.0, 8.0),
        )
        data = _safe_resp_json(resp) or {}
        if resp.status_code == 200 and data.get("accessToken"):
            return str(data["accessToken"]), ""
        return "", f"获取钉钉 accessToken 失败: {data.get('message') or (resp.text or '')[:200]}"
    except Exception as exc:
        return "", f"请求钉钉鉴权接口异常: {exc}"


def _build_dingtalk_message_parts(context: dict[str, Any], template_override: str = "") -> dict[str, Any]:
    inc = context.get("incident") or {}
    inc_id = inc.get("id", 0)
    try:
        inc_id_int = int(inc_id) if inc_id is not None else 0
    except (TypeError, ValueError):
        inc_id_int = 0
    sev = str(inc.get("severity") or "P2")
    status_val = str(inc.get("status") or "triggered").strip().lower()
    title = f"[{sev}] {inc.get('title', 'BubuSentry 通知')}"
    detail_url = str(context.get("detail_url") or "").strip() or build_web_url("/bubusentry/incidents")
    md_text = (
        render_template(template_override, context)
        if (template_override or "").strip()
        else (
            f"### {title}\n"
            f"- 故障单号：`{inc.get('incident_no', '-')}`\n"
            f"- 负责人：{context.get('assignee_name', '待认领')} | 聚合告警：{inc.get('alert_count', 1)} 条\n"
            f"- [点击查看故障详情与快速处置]({detail_url})"
        )
    )
    return {
        "inc": inc,
        "inc_id": inc_id_int,
        "severity": sev,
        "status": status_val,
        "title": title[:80],
        "detail_url": detail_url,
        "md_text": md_text,
    }


def build_dingtalk_action_card_message(
    context: dict[str, Any],
    template_override: str = "",
) -> tuple[str, dict[str, Any]]:
    """
    Build official DingTalk Robot ActionCard (`sampleActionCard3` / `sampleActionCard2` / `sampleActionCard`)
    carrying explicit Acknowledge, Resolve, and Detail action buttons for both group & DM deliveries.
    """
    parts = _build_dingtalk_message_parts(context, template_override)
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
    return "sampleActionCard", {
        "title": parts["title"],
        "text": parts["md_text"],
        "singleTitle": "🔍 查看详情",
        "singleURL": detail_url,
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
) -> dict[str, Any]:
    """
    Build official DingTalk Interactive Card payload (`POST /v1.0/card/instances/createAndDeliver`)
    with `callbackType="STREAM"` so Ack / Resolve buttons invoke `/v1.0/card/instances/callback` over Stream WS.
    """
    parts = _build_dingtalk_message_parts(context, template_override)
    inc = parts["inc"]
    inc_id = parts["inc_id"]
    status_val = parts["status"]
    track_id = (out_track_id or "").strip() or f"bubusentry-inc-{inc_id}-{uuid.uuid4().hex[:12]}"

    card_param_map: dict[str, str] = {
        "title": parts["title"],
        "severity": parts["severity"],
        "incident_no": str(inc.get("incident_no") or "-"),
        "incident_id": str(inc_id),
        "status": status_val,
        "assignee": str(context.get("assignee_name") or "待认领"),
        "alert_count": str(inc.get("alert_count", 1)),
        "content": parts["md_text"],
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
            err_items = [str(dr.get("errorMsg") or dr) for dr in deliver_results if isinstance(dr, dict) and dr.get("success") is False]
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
            ext_id = carrier_id or str(result_obj.get("outTrackId") or out_track_id)
            return (
                True,
                "success",
                ext_id[:128],
                {
                    "source": "dingtalk_interactive_card_receipt",
                    "http_status": 200,
                    "out_track_id": str(result_obj.get("outTrackId") or out_track_id),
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

    token, err = get_dingtalk_access_token(api_base, client_id, client_secret)
    if err:
        return NotificationResult(success=False, error=err, delivery_status="failed")

    headers = {"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"}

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
            )
            try:
                resp = requests.post(card_url, headers=headers, json=payload, timeout=(3.0, 10.0))
                ok, d_status, ext_id, evidence, err_msg = _classify_dingtalk_card_response(
                    resp, payload["outTrackId"]
                )
                return NotificationResult(
                    success=ok,
                    recipient=open_conv_id,
                    payload=payload,
                    response_body=(resp.text or "")[:1000],
                    error=err_msg if not ok else "",
                    delivery_status=d_status,
                    external_message_id=ext_id,
                    evidence=evidence,
                )
            except Exception as exc:
                return _dingtalk_exc_result(exc, recipient=open_conv_id, payload=payload)

        # Single-user DM interactive card: deliver one Stream card per target user (`IM_ROBOT.<uid>`)
        target_desc = ",".join(dt_ids[:5])
        sent_payloads: list[dict[str, Any]] = []
        ext_ids: list[str] = []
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
            )
            sent_payloads.append(card_payload)
            try:
                resp = requests.post(card_url, headers=headers, json=card_payload, timeout=(3.0, 10.0))
                ok, d_status, ext_id, evidence, err_msg = _classify_dingtalk_card_response(
                    resp, card_payload["outTrackId"]
                )
                statuses.append(d_status)
                last_evidence = evidence
                if ext_id:
                    ext_ids.append(ext_id)
                if resp.text:
                    resp_snippets.append(resp.text[:300])
                if not ok:
                    errors.append(f"{uid}: {err_msg}")
            except Exception as exc:
                ex_res = _dingtalk_exc_result(exc, recipient=uid, payload=card_payload)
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
        return NotificationResult(
            success=agg_ok,
            recipient=target_desc,
            payload=agg_payload,
            response_body="; ".join(resp_snippets)[:1000],
            error="; ".join(errors)[:500] if not agg_ok else "",
            delivery_status=final_ds,
            external_message_id=",".join(ext_ids)[:128],
            evidence={**last_evidence, "card_count": len(sent_payloads)},
        )

    # Mode 2: Official Robot ActionCard (default with Ack/Resolve/Detail buttons) or Markdown (for reports)
    if prefer_markdown:
        parts = _build_dingtalk_message_parts(context, template_override)
        msg_key = "sampleMarkdown"
        msg_param_obj = {"title": parts["title"], "text": parts["md_text"]}
    else:
        msg_key, msg_param_obj = build_dingtalk_action_card_message(context, template_override)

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
        resp = requests.post(url, headers=headers, json=payload, timeout=(3.0, 10.0))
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
        )
    except Exception as exc:
        return _dingtalk_exc_result(exc, recipient=target_desc, payload=payload)


class DingTalkStreamPlugin(BaseLongConnectionPlugin):
    manifest = ChannelPluginManifest(
        channel_type=NotificationChannelType.DINGTALK_STREAM,
        name="钉钉 Stream 长连接机器人（双向卡片）",
        description="基于钉钉 Stream 长连接协议（免公网域名），支持群聊/单聊动作卡片及 Stream 双向互动卡片认领/解决与作战室 @机器人 协同指令。",
        mode="long_connection",
        platform="dingtalk",
        identity_provider="dingtalk",
        identity_provider_label="钉钉 UserID",
        identity_provider_placeholder="如 manager1234（留空表示解绑）",
        accent_color="#0284C7",
        badge="Stream 长连接",
        icon="robot",
        capabilities=[
            "long_connection",
            "push_card",
            "bidirectional_action",
            "auto_discover_chat",
            "chat_discovery",
            "warroom",
            "chatops_inbound",
        ],
        config_schema=[
            ConfigFieldSpec(key="client_id", label="AppKey / Client ID", required=True, col_span=12),
            ConfigFieldSpec(
                key="client_secret",
                label="AppSecret / Client Secret",
                field_type="password",
                required=True,
                sensitive=True,
                col_span=12,
            ),
            ConfigFieldSpec(key="robot_code", label="RobotCode（留空默认同 Client ID）", col_span=12),
            ConfigFieldSpec(
                key="open_conversation_id",
                label="目标群 openConversationId（可选）",
                placeholder="cidxxxxxxxx",
                col_span=12,
            ),
            ConfigFieldSpec(
                key="card_template_id",
                label="互动卡片模板 ID（可选，配置后启用 Stream 双向回调卡片）",
                placeholder="钉钉卡片平台发布后的 cardTemplateId（留空默认发送带认领/解决/详情入口的 ActionCard）",
                help_text="配置后将调用 /v1.0/card/instances/createAndDeliver (callbackType=STREAM) 推送双向互动卡片，点击按钮直接经 Stream 长连接回写故障状态；留空则使用 ActionCard 动作卡片。",
                col_span=24,
            ),
            ConfigFieldSpec(
                key="api_base",
                label="API 基地址",
                default=DEFAULT_DINGTALK_API_BASE,
            ),
        ],
    )

    def resolve_bound_chat_id(self, config: dict[str, Any]) -> str:
        return str(config.get("open_conversation_id") or "").strip()

    def build_delivery_snapshot(
        self,
        channel,
        config: dict[str, Any],
        *,
        context: dict[str, Any],
        recipients: list[Any] | None = None,
        target: DeliveryTarget | None = None,
        config_override: dict[str, Any] | None = None,
        template_override: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        override = dict(config_override or {})
        conv_id = ""
        if target and target.kind == "chat" and target.chat_id and not target.chat_id.startswith("wr_"):
            conv_id = target.chat_id.strip()
        elif "open_conversation_id" in override:
            conv_id = str(override.get("open_conversation_id") or "").strip()
        else:
            conv_id = str(config.get("open_conversation_id") or "").strip()

        prefer_markdown = bool(override.get("_prefer_markdown") or (target and target.extra.get("prefer_markdown")))
        card_template_id = str(
            override.get("card_template_id")
            if "card_template_id" in override
            else config.get("card_template_id") or ""
        ).strip()

        if conv_id:
            snap = {
                "delivery_mode": "group",
                "addressing_mode": "fixed_chat",
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return snap, {
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "_prefer_markdown": prefer_markdown,
            }

        pinned_ids = [str(x).strip() for x in (override.get("_pinned_user_ids") or []) if str(x).strip()]
        uids = [int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None]
        matched_uids: list[int] = []
        if not pinned_ids:
            id_map = get_users_external_id_map(uids, self.identity_provider() or "dingtalk") if uids else {}
            for uid in uids:
                ext_id = id_map.get(uid, "")
                if ext_id:
                    matched_uids.append(uid)
                    if ext_id not in pinned_ids:
                        pinned_ids.append(ext_id)
        else:
            matched_uids = uids
        snap = {
            "delivery_mode": "users",
            "addressing_mode": "user",
            "user_ids": pinned_ids,
            "recipient_user_ids": matched_uids,
            "card_template_id": card_template_id,
            "prefer_markdown": prefer_markdown,
        }
        return snap, {
            "open_conversation_id": "",
            "_pinned_user_ids": pinned_ids,
            "card_template_id": card_template_id,
            "_prefer_markdown": prefer_markdown,
        }

    def restore_retry_delivery(
        self,
        channel,
        config: dict[str, Any],
        *,
        log,
        retry_meta: dict[str, Any],
        recipients: list[Any],
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, list[Any], str | None, dict[str, Any]]:
        _, eff_recipients, tpl_override, snap = super().restore_retry_delivery(
            channel, config, log=log, retry_meta=retry_meta, recipients=recipients, context=context
        )
        mode = str(snap.get("delivery_mode") or "").strip()
        card_template_id = str(snap.get("card_template_id") or "").strip()
        prefer_markdown = bool(snap.get("prefer_markdown"))

        if mode == "group":
            conv_id = str(snap.get("open_conversation_id") or "").strip()
            if not conv_id:
                raise ValueError("该钉钉 Stream 群通知缺少原始 open_conversation_id，已拒绝重试。")
            preserved_snap = {
                "delivery_mode": "group",
                "addressing_mode": "fixed_chat",
                "open_conversation_id": conv_id,
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return (
                {
                    "open_conversation_id": conv_id,
                    "card_template_id": card_template_id,
                    "_prefer_markdown": prefer_markdown,
                },
                [],
                tpl_override,
                preserved_snap,
            )

        if mode == "users":
            user_ids = [str(x).strip() for x in (snap.get("user_ids") or []) if str(x).strip()]
            if not user_ids:
                raise ValueError("该钉钉 Stream 私聊通知缺少原始接收人信息，为避免误发至默认群已拒绝重试。")
            preserved_snap = {
                "delivery_mode": "users",
                "addressing_mode": "user",
                "user_ids": user_ids,
                "recipient_user_ids": list(snap.get("recipient_user_ids") or []),
                "card_template_id": card_template_id,
                "prefer_markdown": prefer_markdown,
            }
            return (
                {
                    "open_conversation_id": "",
                    "_pinned_user_ids": user_ids,
                    "card_template_id": card_template_id,
                    "_prefer_markdown": prefer_markdown,
                },
                [],
                tpl_override,
                preserved_snap,
            )

        # Legacy config_override compatibility
        legacy_cfg = retry_meta.get("config_override") if isinstance(retry_meta.get("config_override"), dict) else {}
        legacy_conv = str(legacy_cfg.get("open_conversation_id") or "").strip()
        if legacy_conv:
            return (
                {"open_conversation_id": legacy_conv, "card_template_id": card_template_id},
                [],
                tpl_override,
                {"delivery_mode": "group", "open_conversation_id": legacy_conv, "card_template_id": card_template_id},
            )

        raise ValueError(
            "该钉钉 Stream 通知缺少原始目标会话或收件人快照，为避免误发至变更后的默认群已拒绝重试。"
        )

    def deliver(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
        *,
        target_snapshot: dict[str, Any] | None = None,
    ) -> NotificationResult:
        snap = target_snapshot if isinstance(target_snapshot, dict) else {}
        mode = str(snap.get("delivery_mode") or "").strip()
        extra_card_cfg: dict[str, Any] = {}
        if "card_template_id" in snap:
            extra_card_cfg["card_template_id"] = str(snap.get("card_template_id") or "").strip()
        if "prefer_markdown" in snap:
            extra_card_cfg["_prefer_markdown"] = bool(snap.get("prefer_markdown"))

        if mode == "group":
            conv_id = str(snap.get("open_conversation_id") or "").strip()
            if not conv_id:
                return NotificationResult(
                    success=False,
                    error="钉钉 Stream 缺少目标群 open_conversation_id，已拒绝发送。",
                    delivery_status="failed",
                )
            return self.send(
                channel=channel,
                config={**config, **extra_card_cfg, "open_conversation_id": conv_id},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        if mode == "users":
            user_ids = [str(x).strip() for x in (snap.get("user_ids") or []) if str(x).strip()]
            if not user_ids:
                return NotificationResult(
                    success=False,
                    error="未配置目标群 open_conversation_id，且值班人未绑定钉钉 UserID，已拒绝发送。",
                    delivery_status="failed",
                )
            return self.send(
                channel=channel,
                config={**config, **extra_card_cfg, "open_conversation_id": "", "_pinned_user_ids": user_ids},
                context=context,
                recipients=[],
                template_override=template_override,
            )
        return self.send(
            channel=channel,
            config={**config, **extra_card_cfg},
            context=context,
            recipients=recipients,
            template_override=template_override,
        )

    def send(
        self,
        channel,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        return send_dingtalk_stream_message(
            config,
            context=context,
            recipients=recipients,
            template_override=template_override,
        )

    @staticmethod
    def _extract_card_action_key(data: dict[str, Any]) -> str:
        content = data.get("content")
        if isinstance(content, str) and content.strip().startswith("{"):
            try:
                content = json.loads(content)
            except Exception:
                content = {}
        if not isinstance(content, dict):
            return ""
        card_private = content.get("cardPrivateData") if isinstance(content.get("cardPrivateData"), dict) else {}
        card_params = card_private.get("params") if isinstance(card_private.get("params"), dict) else {}

        raw_key = str(card_params.get("action_key") or "").strip()
        if raw_key and ":" in raw_key:
            return raw_key

        action_val = str(card_params.get("action") or "").strip().lower()
        raw_inc_id = card_params.get("incident_id")
        if action_val and raw_inc_id is not None and str(raw_inc_id).strip().isdigit():
            return f"{action_val}:{int(str(raw_inc_id).strip())}"
        return ""

    def handle_stream_frame(self, channel_id: int, frame: dict[str, Any]) -> dict[str, Any]:
        """Handle incoming DingTalk Stream CALLBACK/EVENT frame with messageId dedup & card refresh payload."""
        headers = frame.get("headers") or {}
        topic = str(headers.get("topic") or "")
        msg_id = str(headers.get("messageId") or "").strip()
        raw_data = frame.get("data")
        if isinstance(raw_data, str) and raw_data.strip().startswith("{"):
            try:
                data = json.loads(raw_data)
            except Exception:
                data = {}
        else:
            data = raw_data if isinstance(raw_data, dict) else {}

        if topic == "/v1.0/card/instances/callback" or (isinstance(data, dict) and data.get("content")):
            action_key = self._extract_card_action_key(data)
            if action_key:
                # Stream redelivery deduplication by (channel_id, messageId)
                dedup_key = f"bubusentry:dt_stream:card_cb:{channel_id}:{msg_id}" if msg_id else ""
                if dedup_key:
                    cached = cache.get(dedup_key)
                    if isinstance(cached, dict):
                        return {**cached, "deduplicated": True, "applied": False}

                outcome = execute_inbound_intent(
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="card_action",
                        action_key=action_key,
                        external_user_id=str(data.get("userId") or "").strip(),
                        source_label="钉钉 Stream 交互卡片",
                    ),
                )
                inc_status = str(outcome.get("incident_status") or "")
                status_text = str(outcome.get("status_text") or "")
                result: dict[str, Any] = {
                    "handled": bool(outcome.get("ok")),
                    "kind": "card_action",
                    "applied": bool(outcome.get("applied")),
                    "idempotent_replay": bool(outcome.get("idempotent_replay")),
                    "incident_status": inc_status,
                    "message": status_text,
                }
                if outcome.get("ok") and inc_status:
                    result["card_update_response"] = {
                        "cardData": {
                            "cardParamMap": {
                                "status": inc_status,
                                "status_text": status_text,
                                "can_ack": "false" if inc_status in ("acknowledged", "resolved") else "true",
                                "can_resolve": "false" if inc_status == "resolved" else "true",
                            }
                        }
                    }
                if dedup_key and outcome.get("ok"):
                    cache.set(dedup_key, result, timeout=300)
                return result
            return {"handled": False, "kind": "card_action", "message": "无效的卡片动作参数"}

        if isinstance(data, dict) and data.get("conversationId"):
            conv_id = str(data["conversationId"])
            sender_id = str(data.get("senderStaffId") or data.get("senderId") or "")
            chat_type = 2 if str(data.get("conversationType")) == "2" else 1
            record_discovered_session(channel_id, chat_id=conv_id, chat_type=chat_type, from_user=sender_id)
            text = str((data.get("text") or {}).get("content") or "").strip()
            if text:
                cmd_res = execute_inbound_intent(
                    channel_id,
                    self,
                    CallbackActionIntent(
                        kind="chatops_command",
                        chat_id=conv_id,
                        text=text,
                        external_user_id=sender_id,
                        source_label="钉钉群聊指令",
                    ),
                )
                return {"handled": True, "kind": "message", "chat_id": conv_id, "command_result": cmd_res}

        return {"handled": False, "topic": topic}

    async def run_channel_loop(
        self,
        channel_id: int,
        config: dict[str, Any],
        stop_event: asyncio.Event,
    ) -> None:
        api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
        client_id = str(config.get("client_id") or "").strip()
        client_secret = str(config.get("client_secret") or "").strip()
        if not client_id or not client_secret:
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.ERROR,
                last_error="缺少钉钉 client_id / client_secret",
            )
            await stop_event.wait()
            return

        import websockets

        while not stop_event.is_set():
            await asyncio.to_thread(
                update_gateway_state,
                channel_id,
                status=GatewayConnectionStatus.CONNECTING,
                last_error="",
            )
            try:
                open_resp = await asyncio.to_thread(
                    requests.post,
                    f"{api_base}/v1.0/gateway/connections/open",
                    json={
                        "clientId": client_id,
                        "clientSecret": client_secret,
                        "subscriptions": [
                            {"type": "CALLBACK", "topic": "/v1.0/im/bot/messages/get"},
                            {"type": "CALLBACK", "topic": "/v1.0/card/instances/callback"},
                        ],
                    },
                    timeout=(4.0, 10.0),
                )
                open_data = _safe_resp_json(open_resp) or {}
                endpoint = open_data.get("endpoint") or ""
                ticket = open_data.get("ticket") or ""
                if not endpoint or not ticket:
                    raise RuntimeError(f"钉钉 Stream 握手失败: {open_data.get('message') or (open_resp.text or '')[:200]}")

                ws_url = f"{endpoint}?ticket={ticket}"
                async with websockets.connect(ws_url, ping_interval=30, ping_timeout=15) as ws:
                    await asyncio.to_thread(
                        update_gateway_state,
                        channel_id,
                        status=GatewayConnectionStatus.CONNECTED,
                        heartbeat=True,
                        last_error="",
                    )
                    while not stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                            frame = json.loads(raw)
                            f_type = frame.get("type")
                            msg_id = (frame.get("headers") or {}).get("messageId", "")
                            if f_type == "SYSTEM":
                                ack = {
                                    "code": 200,
                                    "headers": {"contentType": "application/json", "messageId": msg_id},
                                    "message": "OK",
                                    "data": frame.get("data") or "{}",
                                }
                                await ws.send(json.dumps(ack))
                            else:
                                handled_res = await asyncio.to_thread(self.handle_stream_frame, channel_id, frame)
                                if msg_id:
                                    ack_payload = (
                                        handled_res.get("card_update_response")
                                        if isinstance(handled_res, dict) and handled_res.get("card_update_response")
                                        else {"response": {}}
                                    )
                                    ack = {
                                        "code": 200,
                                        "headers": {"contentType": "application/json", "messageId": msg_id},
                                        "message": "OK",
                                        "data": json.dumps(ack_payload, ensure_ascii=False),
                                    }
                                    await ws.send(json.dumps(ack))
                        except asyncio.TimeoutError:
                            pass
            except Exception as exc:
                logger.warning("DingTalk Stream error (channel=%s): %s", channel_id, exc)
                await asyncio.to_thread(
                    update_gateway_state,
                    channel_id,
                    status=GatewayConnectionStatus.RECONNECTING,
                    last_error=str(exc)[:500],
                )
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
