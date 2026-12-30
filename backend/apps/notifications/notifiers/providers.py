"""6 Built-in Notifier implementations: WeCom Bot, WeCom App Card, DingTalk, Feishu, SMTP Email, Outbound Webhook."""
import base64
import hashlib
import hmac
import html as html_lib
import json
import logging
import re
import smtplib
import time

logger = logging.getLogger(__name__)
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import make_msgid
from typing import Any
from urllib.parse import quote_plus

import requests
from django.core.cache import cache

from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
    classify_smtp_delivery_exception,
)
from apps.notifications.models import NotificationChannelType, get_users_external_ids_ordered

from application.url_utils import build_web_url

from .base import BaseNotifier, NotificationResult, render_template

_HTTP_TIMEOUT = (3.0, 6.0)


def _exception_delivery_result(
    exc: Exception,
    *,
    recipient: str,
    payload: dict[str, Any],
    is_smtp: bool = False,
) -> NotificationResult:
    disp = classify_smtp_delivery_exception(exc) if is_smtp else classify_http_delivery_exception(exc)
    if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
        return NotificationResult(
            success=False,
            recipient=recipient,
            payload=payload,
            error=str(exc),
            delivery_status="unknown",
            evidence={
                "source": "ambiguous_smtp_error" if is_smtp else "ambiguous_network_error",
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
        evidence={"source": "smtp_rejected_or_unreachable" if is_smtp else "network_error"},
    )


def _safe_resp_json(resp) -> dict[str, Any] | None:
    try:
        if getattr(resp, "content", None):
            data = resp.json()
            if isinstance(data, dict):
                return data
    except (ValueError, TypeError) as exc:
        logger.debug("Notifier response JSON parse fallback: %s", exc)
    try:
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt.startswith("{"):
            data = json.loads(txt)
            if isinstance(data, dict):
                return data
    except (ValueError, TypeError) as exc:
        logger.debug("Notifier response text JSON parse skipped: %s", exc)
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


class WeComBotNotifier(BaseNotifier):
    channel_type = NotificationChannelType.WECOM_BOT

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        url = config.get("webhook_url", "").strip()
        if not url:
            return NotificationResult(success=False, error="未配置企微群机器人 webhook_url", delivery_status="failed")
        content = render_template(template_override, context)
        payload = {"msgtype": "markdown", "markdown": {"content": content}}
        try:
            resp = requests.post(url, json=payload, timeout=_HTTP_TIMEOUT)
            body = _safe_resp_json(resp)
            if resp.status_code == 200 and isinstance(body, dict) and "errcode" in body:
                ok = body.get("errcode") == 0
                ext_id = str(body.get("msgid") or "").strip()
                return NotificationResult(
                    success=ok,
                    recipient="wecom_group",
                    payload=payload,
                    response_body=(resp.text or "")[:1000],
                    error="" if ok else str(body.get("errmsg") or f"errcode={body.get('errcode')}"),
                    delivery_status="success" if ok else "failed",
                    external_message_id=ext_id,
                    evidence={
                        "source": "wecom_bot_receipt" if ok else "wecom_bot_rejected",
                        "http_status": resp.status_code,
                        "errcode": body.get("errcode"),
                    },
                )
            receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_resp_headers(resp))
            return NotificationResult(
                success=receipt.ok,
                recipient="wecom_group",
                payload=payload,
                response_body=(resp.text or "")[:1000],
                error=receipt.error_msg,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient="wecom_group", payload=payload)


class WeComAppNotifier(BaseNotifier):
    """Enterprise WeChat self-built app notifier with interactive button_interaction template card."""

    channel_type = NotificationChannelType.WECOM_APP

    @staticmethod
    def fetch_access_token(corp_id: str, corp_secret: str) -> str:
        cache_key = f"bubusentry:wecom:token:{corp_id}:{hashlib.sha256(corp_secret.encode()).hexdigest()[:12]}"
        cached = cache.get(cache_key)
        if cached:
            return cached
        resp = requests.get(
            "https://qyapi.weixin.qq.com/cgi-bin/gettoken",
            params={"corpid": corp_id, "corpsecret": corp_secret},
            timeout=_HTTP_TIMEOUT,
        )
        data = resp.json()
        if data.get("errcode") != 0 or not data.get("access_token"):
            raise RuntimeError(f"WeCom gettoken failed: {data}")
        token = data["access_token"]
        cache.set(cache_key, token, timeout=max(300, int(data.get("expires_in", 7200)) - 200))
        return token

    @staticmethod
    def update_card_status(
        config: dict[str, Any],
        response_code: str,
        button_text: str,
        *,
        template_card: dict[str, Any] | None = None,
    ):
        """Best-effort update of interactive card (full template_card or disabled button fallback) after callback."""
        corp_id = config.get("corp_id", "").strip()
        corp_secret = config.get("corp_secret", "").strip()
        agent_id = config.get("agent_id")
        if not (corp_id and corp_secret and agent_id and response_code):
            return False
        token = ""
        try:
            token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
            body: dict[str, Any] = {
                "agentid": int(agent_id),
                "response_code": response_code,
            }
            if isinstance(template_card, dict) and template_card:
                body["template_card"] = template_card
            else:
                body["button"] = {"replace_name": button_text[:32]}
            resp = requests.post(
                "https://qyapi.weixin.qq.com/cgi-bin/message/update_template_card",
                params={"access_token": token},
                json=body,
                timeout=_HTTP_TIMEOUT,
            )
            try:
                data = resp.json() if getattr(resp, "content", None) else {}
            except Exception:
                data = {}
            return resp.status_code == 200 and (not isinstance(data, dict) or data.get("errcode", 0) == 0)
        except Exception as exc:
            from apps.common.secrets import sanitize_secret_text

            logger.warning(
                "WeCom template card button update failed: %s",
                sanitize_secret_text(exc, max_len=300, extra_secrets=[token, corp_secret, response_code]),
            )
            return False

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        corp_id = config.get("corp_id", "").strip()
        corp_secret = config.get("corp_secret", "").strip()
        agent_id = config.get("agent_id")
        if not (corp_id and corp_secret and agent_id):
            return NotificationResult(success=False, error="企微自建应用缺少 corp_id / corp_secret / agent_id")

        if "_pinned_touser" in config:
            touser = str(config.get("_pinned_touser") or "").strip()
        else:
            uids = [int(u.id) for u in (recipients or []) if getattr(u, "id", None) is not None]
            wecom_ids = get_users_external_ids_ordered(uids, "wecom") if uids else []
            touser = "|".join(wecom_ids) if wecom_ids else str(config.get("default_touser") or "").strip()
        if not touser:
            return NotificationResult(
                success=False,
                error="企微自建应用未解析到已绑定接收人且渠道未配置显式默认接收人（default_touser），已拒绝隐式发送。",
            )

        from apps.notifications.plugins.wecom_card import build_wecom_template_card_from_context

        import uuid as _uuid

        inc = context.get("incident", {})
        incident_id = inc.get("id", 0)
        task_id = f"bs-inc-{incident_id}-{int(time.time())}-{_uuid.uuid4().hex[:6]}"
        caps = config.get("_plugin_capabilities")
        template_card = build_wecom_template_card_from_context(
            context,
            channel_config=config,
            capabilities=caps,
            task_id=task_id,
            template_override=template_override,
        )

        payload = {
            "touser": touser,
            "msgtype": "template_card",
            "agentid": int(agent_id),
            "template_card": template_card,
        }
        try:
            token = self.fetch_access_token(corp_id, corp_secret)
            resp = requests.post(
                f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={token}",
                json=payload,
                timeout=_HTTP_TIMEOUT,
            )
            body = _safe_resp_json(resp)
            if resp.status_code == 200 and isinstance(body, dict) and "errcode" in body:
                from apps.common.secrets import encrypt_prefixed_secret

                ok = body.get("errcode") == 0
                ext_id = str(body.get("msgid") or "").strip()
                response_code = str(body.get("response_code") or "").strip()
                ev: dict[str, Any] = {
                    "source": "wecom_app_receipt" if ok else "wecom_app_rejected",
                    "http_status": resp.status_code,
                    "errcode": body.get("errcode"),
                }
                if body.get("invaliduser"):
                    ev["invaliduser"] = str(body.get("invaliduser"))[:200]
                rcpt_meta: dict[str, Any] = {
                    "delivery_mode": "app_card",
                    "task_id": str(template_card.get("task_id") or task_id),
                }
                if response_code:
                    # QA19-01: Never persist plaintext ephemeral response_code in DB or logs
                    rcpt_meta["response_code"] = encrypt_prefixed_secret(response_code)
                    rcpt_meta["response_code_issued_at"] = int(time.time())
                    rcpt_meta["response_code_used"] = False
                safe_body_dict = {k: v for k, v in body.items() if str(k).lower() != "response_code"}
                safe_resp_body = json.dumps(safe_body_dict, ensure_ascii=False)[:1000]
                return NotificationResult(
                    success=ok,
                    recipient=touser,
                    payload=payload,
                    response_body=safe_resp_body,
                    error="" if ok else str(body.get("errmsg") or f"errcode={body.get('errcode')}"),
                    delivery_status="success" if ok else "failed",
                    external_message_id=ext_id,
                    evidence=ev,
                    receipt_meta=rcpt_meta if ok else {},
                )
            receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_resp_headers(resp))
            return NotificationResult(
                success=receipt.ok,
                recipient=touser,
                payload=payload,
                response_body=(resp.text or "")[:1000],
                error=receipt.error_msg,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient=touser, payload=payload)


class DingTalkNotifier(BaseNotifier):
    channel_type = NotificationChannelType.DINGTALK

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        url = config.get("webhook_url", "").strip()
        if not url:
            return NotificationResult(success=False, error="未配置钉钉 webhook_url")

        secret = config.get("secret", "").strip()
        if secret:
            ts = str(int(time.time() * 1000))
            string_to_sign = f"{ts}\n{secret}"
            hmac_code = hmac.new(
                secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
            ).digest()
            sign = quote_plus(base64.b64encode(hmac_code))
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={ts}&sign={sign}"

        inc = context.get("incident", {})
        mobiles = [getattr(u, "mobile", "") for u in (recipients or []) if getattr(u, "mobile", "")]
        text = render_template(template_override, context)
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": f"[{inc.get('severity', 'P2')}] {inc.get('title', 'BubuSentry 告警')}",
                "text": text,
            },
            "at": {"atMobiles": mobiles, "isAtAll": False},
        }
        try:
            resp = requests.post(url, json=payload, timeout=_HTTP_TIMEOUT)
            body = _safe_resp_json(resp)
            if resp.status_code == 200 and isinstance(body, dict) and "errcode" in body:
                ok = body.get("errcode") == 0
                ext_id = str(body.get("processQueryKey") or body.get("msgid") or "").strip()
                return NotificationResult(
                    success=ok,
                    recipient=",".join(mobiles) or "dingtalk_group",
                    payload=payload,
                    response_body=(resp.text or "")[:1000],
                    error="" if ok else str(body.get("errmsg") or f"errcode={body.get('errcode')}"),
                    delivery_status="success" if ok else "failed",
                    external_message_id=ext_id,
                    evidence={
                        "source": "dingtalk_bot_receipt" if ok else "dingtalk_bot_rejected",
                        "http_status": resp.status_code,
                        "errcode": body.get("errcode"),
                    },
                )
            receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_resp_headers(resp))
            return NotificationResult(
                success=receipt.ok,
                recipient=",".join(mobiles) or "dingtalk_group",
                payload=payload,
                response_body=(resp.text or "")[:1000],
                error=receipt.error_msg,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient=",".join(mobiles) or "dingtalk_group", payload=payload)


class FeishuNotifier(BaseNotifier):
    channel_type = NotificationChannelType.FEISHU

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        url = config.get("webhook_url", "").strip()
        if not url:
            return NotificationResult(success=False, error="未配置飞书 webhook_url")

        from apps.notifications.plugins.feishu_ws import sanitize_feishu_card_markdown

        inc = context.get("incident", {})
        markdown_text = sanitize_feishu_card_markdown(render_template(template_override, context))
        severity = inc.get("severity", "P2")
        header_color = "red" if severity in ("P0", "P1") else "orange" if severity == "P2" else "blue"

        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": header_color,
                    "title": {"tag": "plain_text", "content": f"[{severity}] {inc.get('title', 'BubuSentry 告警')}"},
                },
                "elements": [{"tag": "markdown", "content": markdown_text}],
            },
        }

        secret = config.get("secret", "").strip()
        if secret:
            ts = str(int(time.time()))
            string_to_sign = f"{ts}\n{secret}"
            hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
            payload["timestamp"] = ts
            payload["sign"] = base64.b64encode(hmac_code).decode("utf-8")

        try:
            resp = requests.post(url, json=payload, timeout=_HTTP_TIMEOUT)
            body = _safe_resp_json(resp)
            if resp.status_code == 200 and isinstance(body, dict) and ("code" in body or "StatusCode" in body):
                code_val = body.get("code", body.get("StatusCode"))
                ok = code_val == 0
                ext_id = str((body.get("data") or {}).get("message_id") or body.get("message_id") or "").strip()
                return NotificationResult(
                    success=ok,
                    recipient="feishu_group",
                    payload=payload,
                    response_body=(resp.text or "")[:1000],
                    error="" if ok else str(body.get("msg") or body.get("StatusMessage") or f"code={code_val}"),
                    delivery_status="success" if ok else "failed",
                    external_message_id=ext_id,
                    evidence={
                        "source": "feishu_bot_receipt" if ok else "feishu_bot_rejected",
                        "http_status": resp.status_code,
                        "code": code_val,
                    },
                )
            receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_resp_headers(resp))
            return NotificationResult(
                success=receipt.ok,
                recipient="feishu_group",
                payload=payload,
                response_body=(resp.text or "")[:1000],
                error=receipt.error_msg,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient="feishu_group", payload=payload)


def _format_inline_markdown_html(raw_text: str) -> str:
    """Safely render inline Markdown (`**bold**`, `` `code` ``, `[text](http...)`, bare URLs) into escaped HTML."""
    escaped = html_lib.escape(raw_text, quote=True)
    # Inline code first so asterisks inside code spans are untouched
    code_tokens: list[str] = []

    def _stash_code(m):
        idx = len(code_tokens)
        code_tokens.append(
            f'<code style="background:#f1f5f9;color:#0f172a;padding:1px 6px;border-radius:4px;'
            f'font-family:Menlo,Monaco,Consolas,monospace;font-size:12px;">{m.group(1)}</code>'
        )
        return f"@@CODE{idx}@@"

    escaped = re.sub(r"`([^`]+)`", _stash_code, escaped)

    # Markdown links [label](http(s)://...) — strictly http/https to prevent javascript: XSS
    link_tokens: list[str] = []

    def _stash_md_link(m):
        idx = len(link_tokens)
        label, url = m.group(1), m.group(2)
        link_tokens.append(
            f'<a href="{url}" style="color:#2563eb;text-decoration:none;" target="_blank">{label}</a>'
        )
        return f"@@LINK{idx}@@"

    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", _stash_md_link, escaped)
    # Bare http(s) URLs
    escaped = re.sub(
        r"(https?://[^\s<>\"']+)",
        lambda m: f'<a href="{m.group(1)}" style="color:#2563eb;text-decoration:none;" target="_blank">{m.group(1)}</a>',
        escaped,
    )
    # Bold **text**
    escaped = re.sub(r"\*\*([^*]+)\*\*", r'<strong style="color:#0f172a;">\1</strong>', escaped)

    for idx, tok in enumerate(link_tokens):
        escaped = escaped.replace(f"@@LINK{idx}@@", tok)
    for idx, tok in enumerate(code_tokens):
        escaped = escaped.replace(f"@@CODE{idx}@@", tok)
    return escaped


def render_markdown_to_email_html(subject: str, body_text: str) -> str:
    """Convert BubuSentry Markdown notification text into a clean, XSS-safe commercial HTML email."""
    lines = (body_text or "").splitlines()
    blocks: list[str] = []
    in_list = False
    in_table = False

    def _close_containers():
        nonlocal in_list, in_table
        if in_list:
            blocks.append("</ul>")
            in_list = False
        if in_table:
            blocks.append("</tbody></table>")
            in_table = False

    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            _close_containers()
            i += 1
            continue

        # Markdown table block
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            is_sep = all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells)
            if not in_table:
                _close_containers()
                # Check if next line is separator -> render header row
                nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
                if nxt.startswith("|") and nxt.endswith("|") and all(
                    re.fullmatch(r":?-{2,}:?", c.strip() or "-") for c in nxt.strip("|").split("|")
                ):
                    blocks.append(
                        '<table style="width:100%;border-collapse:collapse;margin:12px 0;font-size:13px;">'
                        '<thead><tr style="background:#f8fafc;">'
                        + "".join(
                            f'<th style="text-align:left;padding:8px 10px;border:1px solid #e2e8f0;color:#334155;">'
                            f"{_format_inline_markdown_html(c)}</th>"
                            for c in cells
                        )
                        + "</tr></thead><tbody>"
                    )
                    in_table = True
                    i += 2
                    continue
                blocks.append('<table style="width:100%;border-collapse:collapse;margin:12px 0;font-size:13px;"><tbody>')
                in_table = True
            if is_sep:
                i += 1
                continue
            blocks.append(
                "<tr>"
                + "".join(
                    f'<td style="padding:7px 10px;border:1px solid #e2e8f0;color:#334155;">'
                    f"{_format_inline_markdown_html(c)}</td>"
                    for c in cells
                )
                + "</tr>"
            )
            i += 1
            continue

        if in_table:
            _close_containers()

        # Headings (# / ## / ###)
        h_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if h_match:
            _close_containers()
            level = len(h_match.group(1))
            size = {1: "18px", 2: "16px", 3: "15px", 4: "14px"}.get(level, "14px")
            blocks.append(
                f'<div style="font-size:{size};font-weight:700;color:#0f172a;margin:14px 0 8px;'
                f'line-height:1.4;">{_format_inline_markdown_html(h_match.group(2))}</div>'
            )
            i += 1
            continue

        # Horizontal rule
        if stripped in ("---", "***", "___"):
            _close_containers()
            blocks.append('<hr style="border:none;border-top:1px solid #e2e8f0;margin:14px 0;" />')
            i += 1
            continue

        # Bullet list (- / *)
        li_match = re.match(r"^[-*•]\s+(.+)$", stripped)
        if li_match:
            if not in_list:
                blocks.append('<ul style="margin:6px 0 10px;padding-left:20px;color:#334155;line-height:1.75;">')
                in_list = True
            blocks.append(f'<li style="margin:3px 0;">{_format_inline_markdown_html(li_match.group(1))}</li>')
            i += 1
            continue

        # Normal paragraph
        _close_containers()
        blocks.append(
            f'<p style="margin:6px 0;color:#334155;line-height:1.7;">{_format_inline_markdown_html(stripped)}</p>'
        )
        i += 1

    _close_containers()
    content_html = "\n".join(blocks)
    safe_subject = html_lib.escape(subject or "BubuSentry 通知", quote=True)
    return (
        '<!DOCTYPE html><html><body style="margin:0;padding:24px 16px;background:#f8fafc;'
        'font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;'
        'font-size:14px;color:#1e293b;">'
        '<div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:10px;overflow:hidden;">'
        '<div style="background:#0f172a;color:#ffffff;padding:14px 20px;font-size:15px;font-weight:600;">'
        f"{safe_subject}</div>"
        f'<div style="padding:18px 20px;">{content_html}</div>'
        '<div style="padding:10px 20px;background:#f8fafc;border-top:1px solid #e2e8f0;'
        'font-size:12px;color:#94a3b8;">由 BubuSentry 统一事件响应与通知引擎发送</div>'
        "</div></body></html>"
    )


def send_smtp_message(
    config: dict,
    to_emails: list[str],
    subject: str,
    body_text: str,
    *,
    timeout: int = 6,
) -> dict:
    """Shared SMTP transport primitive reused by EmailNotifier & StatusPage email subscribers."""
    smtp_host = str(config.get("smtp_host") or "").strip()
    smtp_port = int(config.get("smtp_port") or 465)
    smtp_user = str(config.get("smtp_user") or "").strip()
    smtp_password = str(config.get("smtp_password") or "").strip()
    from_addr = str(config.get("from_addr") or "").strip() or smtp_user
    use_ssl = bool(config.get("use_ssl", smtp_port == 465))
    use_tls = bool(config.get("use_tls", smtp_port == 587))
    recipients = [str(e).strip() for e in (to_emails or []) if str(e).strip()]

    if not smtp_host:
        raise ValueError("SMTP 配置不完整：缺少 smtp_host")
    if not recipients:
        raise ValueError("缺少有效收件邮箱")
    if not from_addr:
        raise ValueError("SMTP 配置不完整：缺少发件人地址 (from_addr / smtp_user)")

    msg = MIMEMultipart("alternative")
    msg_id = make_msgid(domain="bubusentry.local")
    msg["Message-ID"] = msg_id
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(body_text, "plain", "utf-8"))
    msg.attach(MIMEText(render_markdown_to_email_html(subject, body_text), "html", "utf-8"))

    if use_ssl:
        server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=timeout)
    else:
        server = smtplib.SMTP(smtp_host, smtp_port, timeout=timeout)
        if use_tls:
            server.starttls()
    try:
        if smtp_user and smtp_password:
            server.login(smtp_user, smtp_password)
        server.sendmail(from_addr, recipients, msg.as_string())
    finally:
        try:
            server.quit()
        except Exception as exc:
            logger.debug("SMTP server.quit() cleanup warning: %s", exc)
    return {"subject": subject, "to": recipients, "body": body_text, "message_id": msg_id}


class EmailNotifier(BaseNotifier):
    channel_type = NotificationChannelType.EMAIL

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        smtp_host = str(config.get("smtp_host") or "").strip()

        to_emails = [getattr(u, "email", "") for u in (recipients or []) if getattr(u, "email", "")]
        default_to = config.get("default_recipients") or []
        if isinstance(default_to, str):
            default_to = [e.strip() for e in default_to.split(",") if e.strip()]
        if not to_emails:
            to_emails = list(default_to)

        if not smtp_host or not to_emails:
            return NotificationResult(
                success=False,
                recipient=",".join(to_emails),
                error="SMTP 配置不完整或无有效收件邮箱",
                delivery_status="failed",
            )

        inc = context.get("incident", {})
        subject = f"[BubuSentry {inc.get('severity', 'P2')}] {inc.get('title', '故障派单通知')} ({inc.get('incident_no', '')})"
        body_text = render_template(template_override, context)
        payload = {"subject": subject, "to": to_emails, "body": body_text}

        try:
            smtp_meta = send_smtp_message(config, to_emails, subject=subject, body_text=body_text, timeout=6) or {}
            msg_id = str(smtp_meta.get("message_id") or "").strip()
            return NotificationResult(
                success=True,
                recipient=",".join(to_emails),
                payload=payload,
                response_body="SMTP 250 OK (MTA accepted)",
                delivery_status="accepted",
                external_message_id=msg_id,
                evidence={
                    "source": "smtp_mta_accepted",
                    "smtp_host": smtp_host,
                    "confirmed_delivery": False,
                },
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient=",".join(to_emails), payload=payload, is_smtp=True)


class OutboundWebhookNotifier(BaseNotifier):
    channel_type = NotificationChannelType.WEBHOOK

    def send(self, config, context, recipients=None, template_override="") -> NotificationResult:
        url = config.get("webhook_url", "").strip()
        if not url:
            return NotificationResult(success=False, error="未配置 Outbound Webhook URL", delivery_status="failed")

        method = str(config.get("method", "POST")).upper()
        headers = dict(config.get("headers") or {})
        if config.get("authorization"):
            headers["Authorization"] = config["authorization"]

        if template_override.strip():
            rendered = render_template(template_override, context)
            try:
                payload = json.loads(rendered)
            except json.JSONDecodeError:
                payload = {"text": rendered}
        else:
            payload = {
                "event": context.get("event_type", "incident.triggered"),
                "incident": context.get("incident", {}),
                "assignee": context.get("assignee_name", ""),
                "detail_url": context.get("detail_url", ""),
            }

        try:
            resp = requests.request(method, url, json=payload, headers=headers, timeout=_HTTP_TIMEOUT)
            resp_text = resp.text or ""
            receipt = classify_http_delivery_receipt(resp.status_code, resp_text, _safe_resp_headers(resp))
            return NotificationResult(
                success=receipt.ok,
                recipient=url[:120],
                payload=payload,
                response_body=resp_text[:1000],
                error=receipt.error_msg,
                delivery_status=receipt.delivery_status,
                external_message_id=receipt.external_id,
                evidence=receipt.evidence,
            )
        except Exception as exc:
            return _exception_delivery_result(exc, recipient=url[:120], payload=payload)


NOTIFIER_REGISTRY: dict[str, BaseNotifier] = {
    NotificationChannelType.WECOM_BOT: WeComBotNotifier(),
    NotificationChannelType.WECOM_APP: WeComAppNotifier(),
    NotificationChannelType.DINGTALK: DingTalkNotifier(),
    NotificationChannelType.FEISHU: FeishuNotifier(),
    NotificationChannelType.EMAIL: EmailNotifier(),
    NotificationChannelType.WEBHOOK: OutboundWebhookNotifier(),
}


def get_notifier(channel_type: str) -> BaseNotifier:
    notifier = NOTIFIER_REGISTRY.get(channel_type)
    if notifier is None:
        raise ValueError(f"Unsupported notification channel_type: {channel_type}")
    return notifier
