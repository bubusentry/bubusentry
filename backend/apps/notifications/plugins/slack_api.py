"""
Slack Web API Client, Signature Verification & War Room Lifecycle Helpers (S19-06).

Zero extra SDK dependencies (uses `requests` + `hmac`/`hashlib`), explicit timeouts on all I/O,
and full secret scrubbing for `bot_token`, `app_token`, and `signing_secret`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any, Callable

import requests

from apps.common.reliability import (
    DeliveryDisposition,
    classify_http_delivery_exception,
    classify_http_delivery_receipt,
)
from apps.common.secrets import sanitize_secret_text
from apps.notifications.card_spec import IncidentCardSpec
from apps.notifications.models import get_users_external_id_map, get_users_external_ids_ordered
from apps.notifications.notifiers.base import NotificationResult

from .base import CardUpdateResult, WarRoomGroupResult, WarRoomLifecycleResult, WarRoomMemberSyncResult
from .slack_blocks import (
    DEFAULT_SLACK_API_BASE,
    build_slack_blocks_from_spec,
    sanitize_slack_channel_name,
)

logger = logging.getLogger(__name__)

# Slack Web API error codes indicating a message/channel can never be updated again
SLACK_CARD_EXPIRED_ERRORS: frozenset[str] = frozenset(
    {
        "message_not_found",
        "channel_not_found",
        "is_archived",
        "cant_update_message",
    }
)


def _safe_json(resp) -> dict[str, Any] | None:
    try:
        if getattr(resp, "content", None):
            parsed = resp.json()
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        logger.debug("Slack API response content is not valid JSON", exc_info=True)
    try:
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt.startswith("{"):
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        logger.debug("Slack API response text is not valid JSON", exc_info=True)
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


def verify_slack_signature(
    signing_secret: str,
    timestamp: str,
    signature: str,
    raw_body: bytes,
    *,
    max_skew_seconds: int = 300,
    now_ts: float | None = None,
) -> bool:
    """Verify official Slack `X-Slack-Signature` (v0=HMAC-SHA256) with replay-window check."""
    secret = str(signing_secret or "").strip()
    ts_str = str(timestamp or "").strip()
    sig = str(signature or "").strip()
    if not (secret and ts_str and sig and ts_str.isdigit()):
        return False
    now_val = float(now_ts) if now_ts is not None else time.time()
    if abs(now_val - int(ts_str)) > max_skew_seconds:
        return False
    body_str = (raw_body or b"").decode("utf-8", errors="replace")
    basestring = f"v0:{ts_str}:{body_str}".encode("utf-8")
    expected = "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def open_slack_dm_channel(
    config: dict[str, Any],
    *,
    user_id: str,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """Open or resolve a Slack DM channel (`conversations.open`) for a Slack user ID."""
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token or not user_id:
        return "", "缺少 Slack bot_token 或目标用户 ID"
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/conversations.open",
            headers={"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"},
            json={"users": user_id},
            timeout=(3.0, 8.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and body.get("ok") is True:
            cid = str(((body.get("channel") or {}).get("id")) or "").strip()
            if cid:
                return cid, ""
        return "", sanitize_secret_text(
            f"打开 Slack 私聊会话失败: {body.get('error') or resp.status_code}",
            max_len=250,
            extra_secrets=secrets_list,
        )
    except Exception as exc:
        return "", sanitize_secret_text(exc, max_len=250, extra_secrets=secrets_list)


def post_slack_message_via_api(
    config: dict[str, Any],
    *,
    channel_id: str,
    text: str,
    blocks: list[dict[str, Any]],
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> NotificationResult:
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return NotificationResult(success=False, error="Slack 插件缺少 bot_token", delivery_status="failed")
    if not channel_id:
        return NotificationResult(success=False, error="未配置 Slack 目标频道或私聊用户", delivery_status="failed")

    payload: dict[str, Any] = {
        "channel": channel_id,
        "text": text,
        "blocks": blocks,
    }
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/chat.postMessage",
            headers={"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"},
            json=payload,
            timeout=(3.0, 10.0),
        )
        body = _safe_json(resp)
        if resp.status_code == 200 and isinstance(body, dict) and "ok" in body:
            ok = body.get("ok") is True
            ts = str(body.get("ts") or "").strip()
            resolved_ch = str(body.get("channel") or channel_id).strip()
            if ok and ts:
                delivery_status = "success"
                ev_source = "slack_chat_receipt"
            elif ok:
                delivery_status = "accepted"
                ev_source = "slack_chat_accepted_no_ts"
            else:
                delivery_status = "failed"
                ev_source = "slack_chat_rejected"
            return NotificationResult(
                success=ok,
                recipient=resolved_ch,
                payload=payload,
                response_body=sanitize_secret_text(resp.text or "", max_len=1000, extra_secrets=secrets_list),
                error="" if ok else sanitize_secret_text(f"Slack 发送失败: {body.get('error') or 'unknown'}", max_len=300, extra_secrets=secrets_list),
                delivery_status=delivery_status,
                external_message_id=ts[:128],
                evidence={
                    "source": ev_source,
                    "http_status": 200,
                    "ok": ok,
                    "error": str(body.get("error") or ""),
                },
                receipt_meta={"slack_channel": resolved_ch, "slack_ts": ts} if (ok and ts) else {},
            )
        receipt = classify_http_delivery_receipt(resp.status_code, resp.text or "", _safe_headers(resp))
        return NotificationResult(
            success=receipt.ok,
            recipient=channel_id,
            payload=payload,
            response_body=sanitize_secret_text(resp.text or "", max_len=1000, extra_secrets=secrets_list),
            error=sanitize_secret_text(receipt.error_msg, max_len=300, extra_secrets=secrets_list) if not receipt.ok else "",
            delivery_status=receipt.delivery_status,
            external_message_id=receipt.external_id,
            evidence=receipt.evidence,
        )
    except Exception as exc:
        safe_err = sanitize_secret_text(exc, max_len=400, extra_secrets=secrets_list)
        disp = classify_http_delivery_exception(exc)
        if disp == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT:
            return NotificationResult(
                success=False,
                recipient=channel_id,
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
            recipient=channel_id,
            payload=payload,
            error=safe_err,
            delivery_status="failed",
            evidence={"source": "network_error"},
        )


def update_slack_message_via_api(
    config: dict[str, Any],
    *,
    receipt,
    card_spec: IncidentCardSpec,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> CardUpdateResult:
    """In-place refresh a delivered Slack Block Kit message via `POST /chat.update`."""
    meta = getattr(receipt, "meta", None) if isinstance(getattr(receipt, "meta", None), dict) else {}
    slack_ts = str(meta.get("slack_ts") or getattr(receipt, "external_message_id", "") or "").strip()
    slack_ch = str(meta.get("slack_channel") or getattr(receipt, "chat_id", "") or "").strip()
    if not slack_ts or not slack_ch:
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=slack_ts,
            reason="缺少 Slack channel 或消息 ts 回执，无法原地刷新。",
        )

    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return CardUpdateResult(ok=False, status="failed", external_message_id=slack_ts, reason="Slack 插件缺少 bot_token。")

    text, blocks = build_slack_blocks_from_spec(card_spec)
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/chat.update",
            headers={"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"},
            json={"channel": slack_ch, "ts": slack_ts, "text": text, "blocks": blocks},
            timeout=(3.0, 10.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and body.get("ok") is True:
            return CardUpdateResult(
                ok=True,
                status="synced",
                external_message_id=slack_ts,
                raw_response=sanitize_secret_text(body, max_len=400, extra_secrets=secrets_list),
            )
        err_code = str(body.get("error") or "").strip()
        if resp.status_code in (404, 410) or err_code in SLACK_CARD_EXPIRED_ERRORS:
            return CardUpdateResult(
                ok=False,
                status="expired",
                external_message_id=slack_ts,
                reason=sanitize_secret_text(
                    f"Slack 消息已删除或频道已归档 (http={resp.status_code}, error={err_code})",
                    max_len=300,
                    extra_secrets=secrets_list,
                ),
            )
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=slack_ts,
            reason=sanitize_secret_text(
                f"Slack 卡片刷新失败 (http={resp.status_code}, error={err_code or (resp.text or '')[:140]})",
                max_len=300,
                extra_secrets=secrets_list,
            ),
        )
    except Exception as exc:
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=slack_ts,
            reason=sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list),
        )


def fetch_slack_message_text(
    config: dict[str, Any],
    *,
    channel_id: str,
    message_ts: str,
    extra_secrets: list[str] | None = None,
    get_fn: Callable[..., Any] | None = None,
) -> str:
    """Fetch a single Slack message text via `conversations.history` for explicit reaction capture."""
    if not channel_id or not message_ts:
        return ""
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return ""
    do_get = get_fn or requests.get
    try:
        resp = do_get(
            f"{api_base}/conversations.history",
            headers={"Authorization": f"Bearer {bot_token}"},
            params={
                "channel": channel_id,
                "oldest": message_ts,
                "latest": message_ts,
                "inclusive": "true",
                "limit": 1,
            },
            timeout=(3.0, 8.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and body.get("ok") is True:
            msgs = body.get("messages") or []
            if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
                # S19-R09: Fail-closed exact ts match so thread replies / deleted msgs never capture a wrong msg
                if str(msgs[0].get("ts") or "").strip() != str(message_ts).strip():
                    return ""
                return str(msgs[0].get("text") or "").strip()
        return ""
    except Exception as exc:
        logger.warning(
            "Failed to fetch Slack message (%s/%s): %s",
            channel_id,
            message_ts,
            sanitize_secret_text(exc, max_len=200, extra_secrets=secrets_list),
        )
        return ""


def create_slack_warroom_channel_via_api(
    config: dict[str, Any],
    *,
    chat_name: str,
    members: list[Any],
    identity_provider: str = "slack",
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomGroupResult:
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return WarRoomGroupResult(note="Slack 插件缺少 bot_token，无法自动建频道。", remote_created=False)

    is_private = bool(config.get("warroom_is_private", False))
    chan_name = sanitize_slack_channel_name(chat_name)
    do_post = post_fn or requests.post
    headers = {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"}

    try:
        resp = do_post(
            f"{api_base}/conversations.create",
            headers=headers,
            json={"name": chan_name, "is_private": is_private},
            timeout=(3.0, 8.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and body.get("ok") is True:
            ch_obj = body.get("channel") or {}
            cid = str(ch_obj.get("id") or "").strip()
            if cid:
                member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
                ext_map = get_users_external_id_map(member_uids, identity_provider or "slack")
                bound_pairs: list[tuple[int, str]] = []
                seen_ext: set[str] = set()
                for uid in member_uids:
                    eid = str(ext_map.get(uid) or "").strip()
                    if eid and eid not in seen_ext:
                        seen_ext.add(eid)
                        bound_pairs.append((uid, eid))
                batch_pairs = bound_pairs[:50]
                confirmed_uids: list[int] = []
                invite_hint = ""
                if batch_pairs:
                    try:
                        inv_resp = do_post(
                            f"{api_base}/conversations.invite",
                            headers=headers,
                            json={"channel": cid, "users": ",".join(eid for _, eid in batch_pairs)},
                            timeout=(3.0, 8.0),
                        )
                        inv_body = _safe_json(inv_resp) or {}
                        if inv_resp.status_code == 200 and (
                            inv_body.get("ok") is True or inv_body.get("error") == "already_in_channel"
                        ):
                            confirmed_uids = [uid for uid, _ in batch_pairs]
                        else:
                            safe_inv_err = sanitize_secret_text(
                                inv_body.get("error") or inv_resp.status_code,
                                max_len=160,
                                extra_secrets=secrets_list,
                            )
                            invite_hint = f"（初始拉人未确认：{safe_inv_err}，将保留待补拉）"
                    except Exception as inv_exc:
                        safe_inv_exc = sanitize_secret_text(inv_exc, max_len=160, extra_secrets=secrets_list)
                        logger.warning("Slack initial warroom invite failed for %s: %s", cid, safe_inv_exc)
                        invite_hint = f"（初始拉人异常：{safe_inv_exc}，将保留待补拉）"
                confirmed_set = set(confirmed_uids)
                skipped_uids = [uid for uid in member_uids if uid not in confirmed_set]
                return WarRoomGroupResult(
                    chat_id=cid,
                    join_url="",
                    note=f"已通过 Slack 自动创建专属作战频道 #{chan_name}{invite_hint}",
                    remote_created=True,
                    confirmed_member_user_ids=confirmed_uids,
                    skipped_member_user_ids=skipped_uids,
                )
        safe_msg = sanitize_secret_text(body.get("error") or resp.status_code, max_len=250, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"Slack 创建作战频道未成功（未外发至默认频道，仅保留站内作战室）：{safe_msg}",
            remote_created=False,
        )
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=250, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"Slack 远端建频道超时或受限（未外发至默认频道，仅保留站内作战室）：{safe_exc}",
            remote_created=False,
        )


def sync_slack_channel_members_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    members: list[Any],
    identity_provider: str = "slack",
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomMemberSyncResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomMemberSyncResult(
            ok=False, status="skipped", skipped_count=len(members or []), reason="缺少 Slack 频道 ID"
        )
    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_map = get_users_external_id_map(member_uids, identity_provider or "slack")
    bound_pairs: list[tuple[int, str]] = [(uid, ext_map[uid]) for uid in member_uids if ext_map.get(uid)]
    if not bound_pairs:
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="待补拉成员均未绑定 Slack UserID",
        )
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="Slack 插件缺少 bot_token",
        )

    do_post = post_fn or requests.post
    headers = {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"}
    confirmed_uids: list[int] = []
    errors: list[str] = []
    for offset in range(0, len(bound_pairs), 50):
        batch_pairs = bound_pairs[offset : offset + 50]
        batch_ids = [eid for _, eid in batch_pairs]
        try:
            resp = do_post(
                f"{api_base}/conversations.invite",
                headers=headers,
                json={"channel": clean_chat, "users": ",".join(batch_ids)},
                timeout=(3.0, 8.0),
            )
            body = _safe_json(resp) or {}
            if resp.status_code == 200 and (body.get("ok") is True or body.get("error") == "already_in_channel"):
                for uid, _ in batch_pairs:
                    if uid not in confirmed_uids:
                        confirmed_uids.append(uid)
            else:
                errors.append(
                    sanitize_secret_text(
                        f"Slack 补拉成员失败: {body.get('error') or resp.status_code}",
                        max_len=200,
                        extra_secrets=secrets_list,
                    )
                )
        except Exception as exc:
            errors.append(sanitize_secret_text(exc, max_len=200, extra_secrets=secrets_list))

    confirmed_set = set(confirmed_uids)
    skipped_uids = [uid for uid in member_uids if uid not in confirmed_set]
    if confirmed_uids:
        return WarRoomMemberSyncResult(
            ok=True,
            status="synced",
            added_count=len(confirmed_uids),
            skipped_count=len(skipped_uids),
            confirmed_user_ids=confirmed_uids,
            skipped_user_ids=skipped_uids,
            reason="; ".join(errors),
        )
    return WarRoomMemberSyncResult(
        ok=False,
        status="failed",
        added_count=0,
        skipped_count=len(member_uids),
        skipped_user_ids=list(member_uids),
        reason="; ".join(errors) or "Slack 补拉成员失败",
    )


def rename_slack_channel_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    new_name: str,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat or not str(new_name or "").strip():
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少 Slack 频道 ID 或目标频道名")
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return WarRoomLifecycleResult(ok=False, status="failed", reason="Slack 插件缺少 bot_token")

    clean_name = sanitize_slack_channel_name(new_name)
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/conversations.rename",
            headers={"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"},
            json={"channel": clean_chat, "name": clean_name},
            timeout=(3.0, 8.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and body.get("ok") is True:
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"Slack 改频道名失败: {body.get('error') or resp.status_code}",
                max_len=250,
                extra_secrets=secrets_list,
            ),
        )
    except Exception as exc:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(exc, max_len=250, extra_secrets=secrets_list),
        )


def archive_slack_channel_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少 Slack 频道 ID")
    api_base = (config.get("api_base") or DEFAULT_SLACK_API_BASE).strip().rstrip("/")
    bot_token = str(config.get("bot_token") or "").strip()
    secrets_list = [*(extra_secrets or []), bot_token]
    if not bot_token:
        return WarRoomLifecycleResult(ok=False, status="failed", reason="Slack 插件缺少 bot_token")

    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/conversations.archive",
            headers={"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json; charset=utf-8"},
            json={"channel": clean_chat},
            timeout=(3.0, 8.0),
        )
        body = _safe_json(resp) or {}
        if resp.status_code == 200 and (body.get("ok") is True or body.get("error") == "already_archived"):
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"Slack 归档频道失败: {body.get('error') or resp.status_code}",
                max_len=250,
                extra_secrets=secrets_list,
            ),
        )
    except Exception as exc:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(exc, max_len=250, extra_secrets=secrets_list),
        )
