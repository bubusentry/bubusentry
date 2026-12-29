"""
SMS & Voice Call Strong-Alerting Plugins (`sms`, `voice_call`) for Aliyun / Tencent Cloud / Enterprise HTTP Gateways.

Zero hardcoded credentials or URLs; explicit connect/read timeouts; reusable SMS sender for phone login OTP;
and DTMF keypress callback support (press 1 = ACK, press 2 = RESOLVE) for voice escalation calls.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import urllib.parse
import uuid
from datetime import datetime, timezone as dt_timezone
from typing import Any

import requests

from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.notifications.notifiers.base import BaseNotifier, NotificationResult, render_template
from .base import compute_channel_config_fingerprint

logger = logging.getLogger(__name__)


def _safe_json_dict(resp) -> dict[str, Any] | None:
    try:
        if getattr(resp, "content", None):
            data = resp.json()
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    try:
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt.startswith("{"):
            data = json.loads(txt)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return None


def _safe_headers(resp) -> dict[str, str] | None:
    raw = getattr(resp, "headers", None)
    if isinstance(raw, dict):
        return raw
    if raw is not None and hasattr(raw, "items"):
        try:
            return {str(k): str(v) for k, v in raw.items()}
        except Exception:
            return None
    return None


def _http_exc_result(exc: Exception, *, recipient: str, prefix: str) -> NotificationResult:
    disp = classify_http_delivery_exception(exc)
    if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
        return NotificationResult(
            success=False,
            recipient=recipient,
            error=f"{prefix}: {exc}",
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
        error=f"{prefix}: {exc}",
        delivery_status="failed",
        evidence={"source": "network_error"},
    )


def _default_delivery_config_subset(config: dict[str, Any]) -> dict[str, Any]:
    """
    Extract delivery-affecting config keys for SMS/Voice fingerprinting while excluding `fallback_mobiles`
    and internal `_pinned_actual_mobiles` (which are explicitly pinned in `target_snapshot`). Covers gateway
    URLs, headers, cloud templates/sign_names/tts_codes, Tencent sdk_app_id/template_id, and custom params.
    """
    return {
        str(k): v
        for k, v in (config or {}).items()
        if str(k) not in ("fallback_mobiles", "_pinned_actual_mobiles")
    }


def _extract_recipient_mobiles(config: dict[str, Any], recipients: list | None) -> list[str]:
    mobiles: list[str] = []
    for u in recipients or []:
        m = str(getattr(u, "mobile", "") or "").strip()
        if m and m not in mobiles:
            mobiles.append(m)
    if not mobiles:
        fallback = str(config.get("fallback_mobiles") or "").strip()
        for raw in fallback.split(","):
            m = raw.strip()
            if m and m not in mobiles:
                mobiles.append(m)
    return mobiles


def _sign_aliyun_rpc(params: dict[str, str], access_key_secret: str) -> str:
    sorted_items = sorted(params.items())
    canonical = "&".join(
        f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(str(v), safe='-_.~')}"
        for k, v in sorted_items
    )
    string_to_sign = f"POST&%2F&{urllib.parse.quote(canonical, safe='-_.~')}"
    digest = hmac.new(
        f"{access_key_secret}&".encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _sign_tencent_v3(
    *,
    service: str,
    host: str,
    action: str,
    version: str,
    region: str,
    payload_str: str,
    secret_id: str,
    secret_key: str,
) -> dict[str, str]:
    now = datetime.now(dt_timezone.utc)
    ts = str(int(now.timestamp()))
    date_str = now.strftime("%Y-%m-%d")
    hashed_payload = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
    canonical_headers = f"content-type:application/json; charset=utf-8\nhost:{host}\n"
    signed_headers = "content-type;host"
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date_str}/{service}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{ts}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    secret_date = _hmac(f"TC3{secret_key}".encode("utf-8"), date_str)
    secret_service = _hmac(secret_date, service)
    secret_signing = _hmac(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    return {
        "Authorization": f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, SignedHeaders={signed_headers}, Signature={signature}",
        "Content-Type": "application/json; charset=utf-8",
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Timestamp": ts,
        "X-TC-Version": version,
        "X-TC-Region": region or "ap-guangzhou",
    }


def _send_sms_aliyun(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    recipient_str: str,
    message_text: str,
    template_params: dict[str, Any] | None,
) -> NotificationResult:
    ak = str(config.get("access_key_id") or "").strip()
    sk = str(config.get("access_key_secret") or "").strip()
    sign_name = str(config.get("sign_name") or "").strip()
    tpl_code = str(config.get("template_code") or "").strip()
    endpoint = str(config.get("endpoint") or "https://dysmsapi.aliyuncs.com/").strip()
    if not (ak and sk and sign_name and tpl_code):
        return NotificationResult(success=False, recipient=recipient_str, error="阿里云短信缺少必要凭证或模板配置")
    params = {
        "AccessKeyId": ak,
        "Action": "SendSms",
        "Format": "JSON",
        "PhoneNumbers": ",".join(mobiles[:50]),
        "SignName": sign_name,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": uuid.uuid4().hex,
        "SignatureVersion": "1.0",
        "TemplateCode": tpl_code,
        "TemplateParam": json.dumps(template_params or {"content": message_text[:200]}, ensure_ascii=False),
        "Timestamp": datetime.now(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Version": "2017-05-25",
    }
    params["Signature"] = _sign_aliyun_rpc(params, sk)
    resp = requests.post(endpoint, data=params, timeout=(3.0, 10.0))
    body = _safe_json_dict(resp) or {}
    payload_out = {"provider": "aliyun", "mobiles": mobiles, "template_code": tpl_code}
    if resp.status_code == 200 and body.get("Code") == "OK":
        biz_id = str(body.get("BizId") or body.get("RequestId") or "").strip()
        return NotificationResult(
            success=True,
            recipient=recipient_str,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            delivery_status="accepted",
            external_message_id=biz_id,
            evidence={
                "source": "aliyun_sms_accepted",
                "http_status": resp.status_code,
                "code": "OK",
                "confirmed_delivery": False,
            },
        )
    if resp.status_code in (408, 504):
        return NotificationResult(
            success=False,
            recipient=recipient_str,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            error=f"阿里云短信网关超时 (HTTP {resp.status_code})，请核对后再决定是否重试",
            delivery_status="unknown",
            evidence={
                "source": "http_timeout_status",
                "http_status": resp.status_code,
                "manual_verification_required": True,
            },
        )
    return NotificationResult(
        success=False,
        recipient=recipient_str,
        payload=payload_out,
        response_body=(resp.text or "")[:1000],
        error=f"阿里云短信失败: {body.get('Message') or (resp.text or '')[:200]}",
        delivery_status="failed",
        evidence={"source": "aliyun_sms_rejected", "http_status": resp.status_code},
    )


def _send_sms_tencent(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    recipient_str: str,
    message_text: str,
    template_params: dict[str, Any] | None,
) -> NotificationResult:
    sid = str(config.get("access_key_id") or "").strip()
    skey = str(config.get("access_key_secret") or "").strip()
    sdk_app_id = str(config.get("sdk_app_id") or "").strip()
    sign_name = str(config.get("sign_name") or "").strip()
    tpl_id = str(config.get("template_code") or "").strip()
    region = str(config.get("region") or "ap-guangzhou").strip()
    host = str(config.get("endpoint") or "sms.tencentcloudapi.com").replace("https://", "").strip("/")
    if not (sid and skey and sdk_app_id and tpl_id):
        return NotificationResult(success=False, recipient=recipient_str, error="腾讯云短信缺少必要凭证或模板 ID")
    e164 = [m if m.startswith("+") else f"+86{m}" for m in mobiles[:50]]
    req_body = {
        "PhoneNumberSet": e164,
        "SmsSdkAppId": sdk_app_id,
        "SignName": sign_name,
        "TemplateId": tpl_id,
        "TemplateParamSet": [str(v) for v in (template_params or {"content": message_text[:200]}).values()],
    }
    payload_str = json.dumps(req_body, ensure_ascii=False)
    headers = _sign_tencent_v3(
        service="sms",
        host=host,
        action="SendSms",
        version="2021-01-11",
        region=region,
        payload_str=payload_str,
        secret_id=sid,
        secret_key=skey,
    )
    resp = requests.post(f"https://{host}/", headers=headers, data=payload_str.encode("utf-8"), timeout=(3.0, 10.0))
    body = _safe_json_dict(resp) or {}
    resp_obj = body.get("Response") if isinstance(body.get("Response"), dict) else {}
    payload_out = {"provider": "tencent", "mobiles": e164}
    if resp.status_code in (408, 504):
        return NotificationResult(
            success=False,
            recipient=recipient_str,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            error=f"腾讯云短信网关超时 (HTTP {resp.status_code})，请核对后再决定是否重试",
            delivery_status="unknown",
            evidence={
                "source": "http_timeout_status",
                "http_status": resp.status_code,
                "manual_verification_required": True,
            },
        )
    send_set = resp_obj.get("SendStatusSet") if isinstance(resp_obj.get("SendStatusSet"), list) else []
    has_item_err = bool(send_set) and all(str(it.get("Code") or "").lower() != "ok" for it in send_set if isinstance(it, dict))
    ok = resp.status_code == 200 and "Error" not in resp_obj and not has_item_err
    serial_no = ""
    for it in send_set:
        if isinstance(it, dict) and str(it.get("SerialNo") or "").strip():
            serial_no = str(it["SerialNo"]).strip()
            break
    if not serial_no:
        serial_no = str(resp_obj.get("RequestId") or "").strip()
    return NotificationResult(
        success=ok,
        recipient=recipient_str,
        payload=payload_out,
        response_body=(resp.text or "")[:1000],
        error="" if ok else f"腾讯云短信失败: {(resp.text or '')[:200]}",
        delivery_status="accepted" if ok else "failed",
        external_message_id=serial_no,
        evidence={
            "source": "tencent_sms_accepted" if ok else "tencent_sms_rejected",
            "http_status": resp.status_code,
            "confirmed_delivery": False,
        },
    )


def _send_sms_generic_http(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    recipient_str: str,
    message_text: str,
    template_params: dict[str, Any] | None,
) -> NotificationResult:
    gw_url = str(config.get("endpoint") or "").strip()
    if not gw_url:
        return NotificationResult(success=False, recipient=recipient_str, error="通用 HTTP 短信网关缺少 endpoint URL")
    headers = {"Content-Type": "application/json"}
    auth_token = str(config.get("access_key_secret") or "").strip()
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req_body = {
        "mobiles": mobiles,
        "message": message_text,
        "template_params": template_params or {},
    }
    resp = requests.post(gw_url, headers=headers, json=req_body, timeout=(3.0, 10.0))
    resp_text = resp.text or ""
    receipt = classify_http_delivery_receipt(resp.status_code, resp_text, _safe_headers(resp))
    return NotificationResult(
        success=receipt.ok,
        recipient=recipient_str,
        payload=req_body,
        response_body=resp_text[:1000],
        error=receipt.error_msg if not receipt.ok else "",
        delivery_status=receipt.delivery_status,
        external_message_id=receipt.external_id,
        evidence=receipt.evidence,
    )


SMS_PROVIDER_ADAPTERS: dict[str, Any] = {
    "generic_http": _send_sms_generic_http,
    "aliyun": _send_sms_aliyun,
    "tencent": _send_sms_tencent,
}

SMS_PROVIDER_META: dict[str, dict[str, Any]] = {
    "generic_http": {"label": "通用企业 HTTP 短信网关", "max_targets": None},
    "aliyun": {"label": "阿里云短信 (Dysmsapi)", "max_targets": 50},
    "tencent": {"label": "腾讯云短信 (SMS)", "max_targets": 50},
}


def register_sms_provider(
    name: str,
    adapter,
    *,
    label: str = "",
    max_targets: int | None = None,
    resolve_targets=None,
    delivery_config_extractor=None,
) -> None:
    """Register an SMS vendor protocol adapter dynamically (auto-exposed in manifest schema & validation)."""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("SMS provider name cannot be empty")
    SMS_PROVIDER_ADAPTERS[key] = adapter
    SMS_PROVIDER_META[key] = {
        "label": str(label or key).strip(),
        "max_targets": max_targets,
        "resolve_targets": resolve_targets,
        "delivery_config_extractor": delivery_config_extractor,
    }


def compute_sms_delivery_config_fingerprint(provider: str, config: dict[str, Any]) -> str:
    """Compute a non-sensitive SHA-256 fingerprint of effective SMS gateway/template delivery config."""
    key = str(provider or "generic_http").strip().lower()
    meta = SMS_PROVIDER_META.get(key) or {}
    extractor = meta.get("delivery_config_extractor")
    subset = extractor(config or {}) if callable(extractor) else _default_delivery_config_subset(config or {})
    return compute_channel_config_fingerprint({"provider": key, **(subset or {})})


def unregister_sms_provider(name: str) -> None:
    key = str(name or "").strip().lower()
    SMS_PROVIDER_ADAPTERS.pop(key, None)
    SMS_PROVIDER_META.pop(key, None)


def list_sms_provider_options() -> list[dict[str, str]]:
    return [
        {"label": str((SMS_PROVIDER_META.get(k) or {}).get("label") or k), "value": k}
        for k in SMS_PROVIDER_ADAPTERS
    ]


def resolve_sms_actual_targets(provider: str, candidate_mobiles: list[str]) -> list[str]:
    """Determine the exact mobiles that will actually be transmitted by `provider` BEFORE dispatch."""
    key = str(provider or "generic_http").strip().lower()
    if key not in SMS_PROVIDER_ADAPTERS:
        raise ValueError(f"未注册的短信服务商：{key}（已注册：{', '.join(SMS_PROVIDER_ADAPTERS.keys())}）")
    clean = [str(m).strip() for m in (candidate_mobiles or []) if str(m).strip()]
    if not clean:
        return []
    meta = SMS_PROVIDER_META.get(key) or {}
    resolver = meta.get("resolve_targets")
    if callable(resolver):
        return [str(m).strip() for m in (resolver(clean) or []) if str(m).strip()]
    max_t = meta.get("max_targets")
    return clean[: int(max_t)] if max_t else clean


def send_sms_via_config(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    message_text: str,
    template_params: dict[str, Any] | None = None,
    pre_resolved: bool = False,
) -> NotificationResult:
    """Reusable SMS dispatch helper routed strictly through `SMS_PROVIDER_ADAPTERS` (refuses unknown providers)."""
    if not mobiles:
        return NotificationResult(success=False, error="未找到有效的接收手机号（请检查值班人手机号或配置兜底手机号）")

    provider = str(config.get("provider") or "generic_http").strip().lower()
    adapter = SMS_PROVIDER_ADAPTERS.get(provider)
    if adapter is None:
        return NotificationResult(
            success=False,
            error=f"未注册或不支持的短信服务商：{provider}（已注册：{', '.join(SMS_PROVIDER_ADAPTERS.keys())}）",
        )
    if pre_resolved:
        actual_mobiles = [str(m).strip() for m in mobiles if str(m).strip()]
    else:
        actual_mobiles = resolve_sms_actual_targets(provider, mobiles)
    if not actual_mobiles:
        return NotificationResult(success=False, error="未找到有效的接收手机号（请检查值班人手机号或配置兜底手机号）")
    recipient_str = ",".join(actual_mobiles[:10])
    try:
        return adapter(
            config,
            mobiles=actual_mobiles,
            recipient_str=recipient_str,
            message_text=message_text,
            template_params=template_params,
        )
    except Exception as exc:
        return _http_exc_result(exc, recipient=recipient_str, prefix="短信发送异常")


class SmsNotifier(BaseNotifier):
    def send(
        self,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        if "_pinned_actual_mobiles" in config:
            mobiles = [str(m).strip() for m in (config.get("_pinned_actual_mobiles") or []) if str(m).strip()]
            pre_resolved = True
        else:
            mobiles = _extract_recipient_mobiles(config, recipients)
            pre_resolved = False
        inc = context.get("incident") or {}
        text = (
            render_template(template_override, context)
            if (template_override or "").strip()
            else f"[BubuSentry {inc.get('severity', 'P1')}] {inc.get('title', '故障告警')} (单号:{inc.get('incident_no', '-')})，请立即响应。"
        )
        tpl_params = {
            "severity": str(inc.get("severity", "P1")),
            "incident_no": str(inc.get("incident_no", "-")),
            "title": str(inc.get("title", "故障告警"))[:60],
        }
        return send_sms_via_config(
            config,
            mobiles=mobiles,
            message_text=text,
            template_params=tpl_params,
            pre_resolved=pre_resolved,
        )


def _send_voice_aliyun(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    called_number: str,
    inc: dict[str, Any],
    inc_id: Any,
    tts_text: str,
) -> NotificationResult:
    ak = str(config.get("access_key_id") or "").strip()
    sk = str(config.get("access_key_secret") or "").strip()
    tts_code = str(config.get("tts_code") or "").strip()
    called_show = str(config.get("called_show_number") or "").strip()
    endpoint = str(config.get("endpoint") or "https://dyvmsapi.aliyuncs.com/").strip()
    if not (ak and sk and tts_code):
        return NotificationResult(success=False, recipient=called_number, error="阿里云语音外呼缺少凭证或 TTS 模板编码")
    params = {
        "AccessKeyId": ak,
        "Action": "SingleCallByTts",
        "CalledNumber": called_number,
        "Format": "JSON",
        "OutId": f"incident:{inc_id}",
        "PlayTimes": str(max(1, min(3, int(config.get("play_times") or 2)))),
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": uuid.uuid4().hex,
        "SignatureVersion": "1.0",
        "TtsCode": tts_code,
        "TtsParam": json.dumps(
            {"severity": inc.get("severity", "P0"), "title": str(inc.get("title", ""))[:40]},
            ensure_ascii=False,
        ),
        "Timestamp": datetime.now(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Version": "2017-05-25",
    }
    if called_show:
        params["CalledShowNumber"] = called_show
    params["Signature"] = _sign_aliyun_rpc(params, sk)
    resp = requests.post(endpoint, data=params, timeout=(3.0, 10.0))
    body = _safe_json_dict(resp) or {}
    payload_out = {"provider": "aliyun_vms", "called_number": called_number, "incident_id": inc_id}
    if resp.status_code == 200 and body.get("Code") == "OK":
        call_id = str(body.get("CallId") or body.get("RequestId") or "").strip()
        return NotificationResult(
            success=True,
            recipient=called_number,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            delivery_status="accepted",
            external_message_id=call_id,
            evidence={
                "source": "aliyun_vms_accepted",
                "http_status": resp.status_code,
                "code": "OK",
                "confirmed_delivery": False,
            },
        )
    if resp.status_code in (408, 504):
        return NotificationResult(
            success=False,
            recipient=called_number,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            error=f"阿里云语音网关超时 (HTTP {resp.status_code})，请核对后再决定是否重试",
            delivery_status="unknown",
            evidence={
                "source": "http_timeout_status",
                "http_status": resp.status_code,
                "manual_verification_required": True,
            },
        )
    return NotificationResult(
        success=False,
        recipient=called_number,
        payload=payload_out,
        response_body=(resp.text or "")[:1000],
        error=f"阿里云语音外呼失败: {body.get('Message') or (resp.text or '')[:200]}",
        delivery_status="failed",
        evidence={"source": "aliyun_vms_rejected", "http_status": resp.status_code},
    )


def _send_voice_tencent(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    called_number: str,
    inc: dict[str, Any],
    inc_id: Any,
    tts_text: str,
) -> NotificationResult:
    sid = str(config.get("access_key_id") or "").strip()
    skey = str(config.get("access_key_secret") or "").strip()
    sdk_app_id = str(config.get("sdk_app_id") or "").strip()
    tts_code = str(config.get("tts_code") or "").strip()
    region = str(config.get("region") or "ap-guangzhou").strip()
    host = str(config.get("endpoint") or "vms.tencentcloudapi.com").replace("https://", "").strip("/")
    if not (sid and skey and sdk_app_id and tts_code):
        return NotificationResult(success=False, recipient=called_number, error="腾讯云语音外呼缺少凭证或模板 ID")
    e164 = called_number if called_number.startswith("+") else f"+86{called_number}"
    req_body = {
        "TemplateId": tts_code,
        "CalledNumber": e164,
        "VoiceSdkAppid": sdk_app_id,
        "TemplateParamSet": [str(inc.get("severity", "P0")), str(inc.get("title", ""))[:40]],
        "PlayTimes": max(1, min(3, int(config.get("play_times") or 2))),
        "SessionContext": f"incident:{inc_id}",
    }
    payload_str = json.dumps(req_body, ensure_ascii=False)
    headers = _sign_tencent_v3(
        service="vms",
        host=host,
        action="SendTtsVoice",
        version="2020-09-02",
        region=region,
        payload_str=payload_str,
        secret_id=sid,
        secret_key=skey,
    )
    resp = requests.post(f"https://{host}/", headers=headers, data=payload_str.encode("utf-8"), timeout=(3.0, 10.0))
    body = _safe_json_dict(resp) or {}
    resp_obj = body.get("Response") if isinstance(body.get("Response"), dict) else {}
    payload_out = {"provider": "tencent_vms", "called_number": e164, "incident_id": inc_id}
    if resp.status_code in (408, 504):
        return NotificationResult(
            success=False,
            recipient=called_number,
            payload=payload_out,
            response_body=(resp.text or "")[:1000],
            error=f"腾讯云语音网关超时 (HTTP {resp.status_code})，请核对后再决定是否重试",
            delivery_status="unknown",
            evidence={
                "source": "http_timeout_status",
                "http_status": resp.status_code,
                "manual_verification_required": True,
            },
        )
    ok = resp.status_code == 200 and "Error" not in resp_obj
    send_status = resp_obj.get("SendStatus") if isinstance(resp_obj.get("SendStatus"), dict) else {}
    call_id = str(send_status.get("CallId") or resp_obj.get("RequestId") or "").strip()
    return NotificationResult(
        success=ok,
        recipient=called_number,
        payload=payload_out,
        response_body=(resp.text or "")[:1000],
        error="" if ok else f"腾讯云语音外呼失败: {(resp.text or '')[:200]}",
        delivery_status="accepted" if ok else "failed",
        external_message_id=call_id,
        evidence={
            "source": "tencent_vms_accepted" if ok else "tencent_vms_rejected",
            "http_status": resp.status_code,
            "confirmed_delivery": False,
        },
    )


def _send_voice_generic_http(
    config: dict[str, Any],
    *,
    mobiles: list[str],
    called_number: str,
    inc: dict[str, Any],
    inc_id: Any,
    tts_text: str,
) -> NotificationResult:
    gw_url = str(config.get("endpoint") or "").strip()
    if not gw_url:
        return NotificationResult(success=False, recipient=called_number, error="通用 HTTP 语音网关缺少 endpoint URL")
    headers = {"Content-Type": "application/json"}
    auth_token = str(config.get("access_key_secret") or "").strip()
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req_body = {
        "called_numbers": mobiles,
        "tts_text": tts_text,
        "incident_id": inc_id,
        "incident_no": inc.get("incident_no", ""),
        "dtmf_actions": {"1": "ack", "2": "resolve"},
    }
    resp = requests.post(gw_url, headers=headers, json=req_body, timeout=(3.0, 10.0))
    resp_text = resp.text or ""
    receipt = classify_http_delivery_receipt(resp.status_code, resp_text, _safe_headers(resp))
    return NotificationResult(
        success=receipt.ok,
        recipient=",".join(mobiles[:5]),
        payload=req_body,
        response_body=resp_text[:1000],
        error=receipt.error_msg if not receipt.ok else "",
        delivery_status=receipt.delivery_status,
        external_message_id=receipt.external_id,
        evidence=receipt.evidence,
    )


VOICE_PROVIDER_ADAPTERS: dict[str, Any] = {
    "generic_http": _send_voice_generic_http,
    "aliyun": _send_voice_aliyun,
    "tencent": _send_voice_tencent,
}

VOICE_PROVIDER_META: dict[str, dict[str, Any]] = {
    "generic_http": {"label": "通用企业 HTTP 语音网关", "max_targets": None},
    "aliyun": {"label": "阿里云语音服务 (Dyvmsapi)", "max_targets": 1},
    "tencent": {"label": "腾讯云语音消息 (VMS)", "max_targets": 1},
}


def register_voice_provider(
    name: str,
    adapter,
    *,
    label: str = "",
    max_targets: int | None = None,
    resolve_targets=None,
    delivery_config_extractor=None,
) -> None:
    """Register a Voice Call vendor protocol adapter dynamically (auto-exposed in manifest schema & validation)."""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("Voice provider name cannot be empty")
    VOICE_PROVIDER_ADAPTERS[key] = adapter
    VOICE_PROVIDER_META[key] = {
        "label": str(label or key).strip(),
        "max_targets": max_targets,
        "resolve_targets": resolve_targets,
        "delivery_config_extractor": delivery_config_extractor,
    }


def compute_voice_delivery_config_fingerprint(provider: str, config: dict[str, Any]) -> str:
    """Compute a non-sensitive SHA-256 fingerprint of effective Voice gateway/TTS template delivery config."""
    key = str(provider or "generic_http").strip().lower()
    meta = VOICE_PROVIDER_META.get(key) or {}
    extractor = meta.get("delivery_config_extractor")
    subset = extractor(config or {}) if callable(extractor) else _default_delivery_config_subset(config or {})
    return compute_channel_config_fingerprint({"provider": key, **(subset or {})})


def unregister_voice_provider(name: str) -> None:
    key = str(name or "").strip().lower()
    VOICE_PROVIDER_ADAPTERS.pop(key, None)
    VOICE_PROVIDER_META.pop(key, None)


def list_voice_provider_options() -> list[dict[str, str]]:
    return [
        {"label": str((VOICE_PROVIDER_META.get(k) or {}).get("label") or k), "value": k}
        for k in VOICE_PROVIDER_ADAPTERS
    ]


def resolve_voice_actual_targets(provider: str, candidate_mobiles: list[str]) -> list[str]:
    """Determine the exact called number(s) that will actually be dialed by `provider` BEFORE dispatch."""
    key = str(provider or "generic_http").strip().lower()
    if key not in VOICE_PROVIDER_ADAPTERS:
        raise ValueError(f"未注册的语音外呼服务商：{key}（已注册：{', '.join(VOICE_PROVIDER_ADAPTERS.keys())}）")
    clean = [str(m).strip() for m in (candidate_mobiles or []) if str(m).strip()]
    if not clean:
        return []
    meta = VOICE_PROVIDER_META.get(key) or {}
    resolver = meta.get("resolve_targets")
    if callable(resolver):
        return [str(m).strip() for m in (resolver(clean) or []) if str(m).strip()]
    max_t = meta.get("max_targets")
    return clean[: int(max_t)] if max_t else clean


class VoiceCallNotifier(BaseNotifier):
    """Voice Call TTS strong-alerting notifier dispatched via `VOICE_PROVIDER_ADAPTERS` (refuses unknown providers)."""

    def send(
        self,
        config: dict[str, Any],
        context: dict[str, Any],
        recipients: list | None = None,
        template_override: str = "",
    ) -> NotificationResult:
        provider = str(config.get("provider") or "generic_http").strip().lower()
        adapter = VOICE_PROVIDER_ADAPTERS.get(provider)
        if adapter is None:
            return NotificationResult(
                success=False,
                error=f"未注册或不支持的语音外呼服务商：{provider}（已注册：{', '.join(VOICE_PROVIDER_ADAPTERS.keys())}）",
            )
        if "_pinned_actual_mobiles" in config:
            actual_mobiles = [str(m).strip() for m in (config.get("_pinned_actual_mobiles") or []) if str(m).strip()]
        else:
            candidate_mobiles = _extract_recipient_mobiles(config, recipients)
            if not candidate_mobiles:
                return NotificationResult(success=False, error="未找到有效的语音外呼手机号（请检查值班人手机号或配置兜底号码）")
            actual_mobiles = resolve_voice_actual_targets(provider, candidate_mobiles)
        if not actual_mobiles:
            return NotificationResult(success=False, error="未找到有效的语音外呼手机号（请检查值班人手机号或配置兜底号码）")

        inc = context.get("incident") or {}
        inc_id = inc.get("id", 0)
        tts_text = (
            render_template(template_override, context)
            if (template_override or "").strip()
            else f"告警中心紧急呼叫，{inc.get('severity', 'P0')}级故障，{inc.get('title', '核心服务异常')}，按 1 键认领故障，按 2 键标记解决。"
        )
        called_number = actual_mobiles[0]
        try:
            return adapter(
                config,
                mobiles=actual_mobiles,
                called_number=called_number,
                inc=inc,
                inc_id=inc_id,
                tts_text=tts_text,
            )
        except Exception as exc:
            return _http_exc_result(exc, recipient=called_number, prefix="语音外呼异常")
