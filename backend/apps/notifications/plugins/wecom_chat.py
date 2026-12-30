"""
Enterprise WeChat Self-Built App Chat & Card Update REST Helpers (S19-04).

Encapsulates outbound REST calls for `WeComAppPlugin`:
  - `POST /cgi-bin/appchat/create` (dedicated War Room group creation)
  - `POST /cgi-bin/appchat/update` (incremental `add_user_list` member sync & `name` rename)
  - `POST /cgi-bin/message/update_template_card` (72h single-use `response_code` card refresh)
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

import requests

from apps.common.secrets import ENC_PREFIX, decrypt_prefixed_secret, sanitize_secret_text
from apps.notifications.models import get_users_external_id_map, get_users_external_ids_ordered
from apps.notifications.notifiers.providers import WeComAppNotifier

from .base import CardUpdateResult, WarRoomGroupResult, WarRoomLifecycleResult, WarRoomMemberSyncResult
from .wecom_card import (
    WECOM_CARD_EXPIRED_ERRCODES,
    WECOM_RESPONSE_CODE_TTL_SECONDS,
    build_wecom_template_card_from_spec,
)

logger = logging.getLogger(__name__)


def create_wecom_appchat_via_api(
    config: dict[str, Any],
    *,
    chat_name: str,
    members: list[Any],
    identity_provider: str = "wecom",
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomGroupResult:
    corp_id = str(config.get("corp_id") or "").strip()
    corp_secret = str(config.get("corp_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), corp_secret]
    if not (corp_id and corp_secret):
        return WarRoomGroupResult(
            note="企微自建应用缺少 corp_id 或 corp_secret，无法自动建群",
            remote_created=False,
        )

    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_map = get_users_external_id_map(member_uids, identity_provider or "wecom")
    bound_pairs: list[tuple[int, str]] = []
    seen_ext: set[str] = set()
    for uid in member_uids:
        eid = str(ext_map.get(uid) or "").strip()
        if eid and eid not in seen_ext:
            seen_ext.add(eid)
            bound_pairs.append((uid, eid))
    batch_pairs = bound_pairs[:30]
    userlist = [eid for _, eid in batch_pairs]
    trunc_hint = (
        f"（受平台单次建群上限限制，已拉入前 30/{len(bound_pairs)} 名成员）"
        if len(bound_pairs) > 30
        else ""
    )
    if len(userlist) < 2:
        return WarRoomGroupResult(
            note=(
                f"企微自建应用建群需至少 2 名已绑定企微 UserID 的故障成员"
                f"（当前仅找到 {len(userlist)} 名），已降级为本地绑定模式"
            ),
            remote_created=False,
        )

    try:
        access_token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"企微获取 access_token 失败（已降级为本地绑定模式）：{safe_exc}",
            remote_created=False,
        )

    do_post = post_fn or requests.post
    try:
        c_resp = do_post(
            "https://qyapi.weixin.qq.com/cgi-bin/appchat/create",
            params={"access_token": access_token},
            json={"name": chat_name[:50], "owner": userlist[0], "userlist": userlist},
            timeout=(3.0, 8.0),
        )
        c_data = c_resp.json() if c_resp.content else {}
        if c_data.get("errcode") == 0 and c_data.get("chatid"):
            confirmed_uids = [uid for uid, _ in batch_pairs]
            confirmed_set = set(confirmed_uids)
            skipped_uids = [uid for uid in member_uids if uid not in confirmed_set]
            return WarRoomGroupResult(
                chat_id=str(c_data["chatid"]),
                join_url="",
                note=f"已通过企业微信自建应用自动拉起专属作战群{trunc_hint}",
                remote_created=True,
                confirmed_member_user_ids=confirmed_uids,
                skipped_member_user_ids=skipped_uids,
            )
        safe_msg = sanitize_secret_text(
            c_data if isinstance(c_data, dict) and c_data else c_resp.status_code,
            max_len=300,
            extra_secrets=[*secrets_list, access_token],
        )
        return WarRoomGroupResult(
            note=f"企微建群未成功（未外发至默认收件人，仅保留站内作战室）：{safe_msg}",
            remote_created=False,
        )
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=300, extra_secrets=[*secrets_list, access_token])
        logger.info("WeCom App warroom group creation failed: %s", safe_exc)
        return WarRoomGroupResult(
            note=f"远端建群超时或受限（未外发至默认收件人，仅保留站内作战室）：{safe_exc}",
            remote_created=False,
        )


def update_wecom_template_card_via_api(
    config: dict[str, Any],
    *,
    receipt,
    card_spec,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> CardUpdateResult:
    """
    Refresh a WeCom App `template_card` via `POST /cgi-bin/message/update_template_card`.
    Respects WeCom's official 72-hour TTL & single-use `response_code` contract:
      - Missing response_code (e.g. appchat markdown) or already consumed -> explicit `skipped`
      - Older than 72h or WeCom errcode 60140 -> terminal `expired` stop-loss
    """
    ext_msg_id = str(getattr(receipt, "external_message_id", "") or "")
    meta = getattr(receipt, "meta", None) if isinstance(getattr(receipt, "meta", None), dict) else {}
    stored_rc = str(meta.get("response_code") or "").strip()
    if meta.get("delivery_mode") == "appchat":
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=ext_msg_id,
            reason="企微消息无可用 response_code（如群 Markdown 或历史无回执消息），已显式跳过原地刷新。",
        )
    if meta.get("response_code_used"):
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=ext_msg_id,
            reason="企微模板卡片 response_code 为一次性凭证且已消费，已显式跳过原地刷新。",
        )
    if not stored_rc:
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=ext_msg_id,
            reason="企微消息无可用 response_code（如群 Markdown 或历史无回执消息），已显式跳过原地刷新。",
        )
    try:
        response_code = decrypt_prefixed_secret(stored_rc) if stored_rc.startswith(ENC_PREFIX) else stored_rc
    except Exception:
        return CardUpdateResult(
            ok=False,
            status="expired",
            external_message_id=ext_msg_id,
            reason="企微模板卡片 response_code 无法解密，已停止原地刷新。",
            meta_updates={"response_code_used": True, "response_code": ""},
        )
    if not response_code:
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=ext_msg_id,
            reason="企微消息无可用 response_code，已显式跳过原地刷新。",
        )
    issued_at = meta.get("response_code_issued_at")
    if isinstance(issued_at, (int, float)) and issued_at > 0:
        if (time.time() - float(issued_at)) >= WECOM_RESPONSE_CODE_TTL_SECONDS:
            return CardUpdateResult(
                ok=False,
                status="expired",
                external_message_id=ext_msg_id,
                reason="企微模板卡片已超过 72 小时 response_code 更新窗口，已停止原地刷新。",
                meta_updates={"response_code_used": True, "response_code": ""},
            )

    corp_id = str(config.get("corp_id") or "").strip()
    corp_secret = str(config.get("corp_secret") or "").strip()
    agent_id = config.get("agent_id")
    secrets_list = [*(extra_secrets or []), corp_secret, response_code]
    if not (corp_id and corp_secret and agent_id):
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=ext_msg_id,
            reason="企微自建应用缺少 corp_id / corp_secret / agent_id。",
        )

    token = ""
    do_post = post_fn or requests.post
    try:
        token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
        template_card = build_wecom_template_card_from_spec(
            card_spec,
            task_id=str(meta.get("task_id") or ""),
        )
        resp = do_post(
            "https://qyapi.weixin.qq.com/cgi-bin/message/update_template_card",
            params={"access_token": token},
            json={
                "agentid": int(agent_id),
                "response_code": response_code,
                "template_card": template_card,
            },
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        errcode = body.get("errcode") if isinstance(body, dict) else None
        if resp.status_code == 200 and errcode == 0:
            return CardUpdateResult(
                ok=True,
                status="synced",
                external_message_id=ext_msg_id,
                raw_response=sanitize_secret_text(body, max_len=400, extra_secrets=[*secrets_list, token]),
                meta_updates={"response_code_used": True, "response_code": ""},
            )
        if isinstance(errcode, int) and errcode in WECOM_CARD_EXPIRED_ERRCODES:
            return CardUpdateResult(
                ok=False,
                status="expired",
                external_message_id=ext_msg_id,
                reason=sanitize_secret_text(
                    f"企微 response_code 已失效或超 72 小时更新窗 (errcode={errcode}, errmsg={body.get('errmsg', '')})",
                    max_len=300,
                    extra_secrets=[*secrets_list, token],
                ),
                meta_updates={"response_code_used": True, "response_code": ""},
            )
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=ext_msg_id,
            reason=sanitize_secret_text(
                f"企微模板卡片刷新失败 (http={resp.status_code}, errcode={errcode}, errmsg={body.get('errmsg') if isinstance(body, dict) else ''})",
                max_len=300,
                extra_secrets=[*secrets_list, token],
            ),
        )
    except Exception as exc:
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=ext_msg_id,
            reason=sanitize_secret_text(exc, max_len=300, extra_secrets=[*secrets_list, token]),
        )


def sync_wecom_appchat_members_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    members: list[Any],
    identity_provider: str = "wecom",
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomMemberSyncResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomMemberSyncResult(
            ok=False, status="skipped", skipped_count=len(members or []), reason="缺少企微群 chatid"
        )
    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_map = get_users_external_id_map(member_uids, identity_provider or "wecom")
    bound_pairs: list[tuple[int, str]] = [(uid, ext_map[uid]) for uid in member_uids if ext_map.get(uid)]
    if not bound_pairs:
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="待补拉成员均未绑定企微 UserID",
        )
    corp_id = str(config.get("corp_id") or "").strip()
    corp_secret = str(config.get("corp_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), corp_secret]
    if not (corp_id and corp_secret):
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="企微自建应用缺少 corp_id / corp_secret",
        )
    try:
        token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
    except Exception as exc:
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason=sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    do_post = post_fn or requests.post
    confirmed_uids: list[int] = []
    errors: list[str] = []
    for offset in range(0, len(bound_pairs), 50):
        batch_pairs = bound_pairs[offset : offset + 50]
        batch_ids = [eid for _, eid in batch_pairs]
        try:
            resp = do_post(
                "https://qyapi.weixin.qq.com/cgi-bin/appchat/update",
                params={"access_token": token},
                json={"chatid": clean_chat, "add_user_list": batch_ids},
                timeout=(3.0, 8.0),
            )
            body = resp.json() if resp.content else {}
            if resp.status_code == 200 and isinstance(body, dict) and body.get("errcode") == 0:
                for uid, _ in batch_pairs:
                    if uid not in confirmed_uids:
                        confirmed_uids.append(uid)
            else:
                errors.append(
                    sanitize_secret_text(
                        f"企微群补拉失败: {body.get('errmsg') if isinstance(body, dict) else resp.status_code}",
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
        reason="; ".join(errors) or "企微群补拉成员失败",
    )


def rename_wecom_appchat_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    new_name: str,
    extra_secrets: list[str] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    clean_name = str(new_name or "").strip()[:50]
    if not clean_chat or not clean_name:
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少企微群 chatid 或目标群名")
    corp_id = str(config.get("corp_id") or "").strip()
    corp_secret = str(config.get("corp_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), corp_secret]
    if not (corp_id and corp_secret):
        return WarRoomLifecycleResult(ok=False, status="failed", reason="企微自建应用缺少 corp_id / corp_secret")
    token = ""
    do_post = post_fn or requests.post
    try:
        token = WeComAppNotifier.fetch_access_token(corp_id, corp_secret)
        resp = do_post(
            "https://qyapi.weixin.qq.com/cgi-bin/appchat/update",
            params={"access_token": token},
            json={"chatid": clean_chat, "name": clean_name},
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        if resp.status_code == 200 and isinstance(body, dict) and body.get("errcode") == 0:
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"企微改群名失败: {body.get('errmsg') if isinstance(body, dict) else resp.status_code}",
                max_len=250,
                extra_secrets=[*secrets_list, token],
            ),
        )
    except Exception as exc:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(exc, max_len=250, extra_secrets=[*secrets_list, token]),
        )
