"""
DingTalk Scene Group War Room Lifecycle REST Helpers (S19-05).

Uses official DingTalk Server API (`api.dingtalk.com`, `x-acs-dingtalk-access-token`):
  - Create scene group: POST {api_base}/v1.0/im/sceneGroup/create (requires user-configured `scene_group_template_id`)
  - Add members (add-only): POST {api_base}/v1.0/im/sceneGroup/member/add
  - Rename group (<= 30 chars): POST {api_base}/v1.0/im/sceneGroup/update
  - Disband/archive group: POST {api_base}/v1.0/im/chat/scenegroup/disband
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

import requests

from apps.common.secrets import sanitize_secret_text
from apps.notifications.card_spec import IncidentCardSpec
from apps.notifications.models import get_users_external_id_map, get_users_external_ids_ordered

from .base import CardUpdateResult, WarRoomGroupResult, WarRoomLifecycleResult, WarRoomMemberSyncResult
from .dingtalk_card import (
    DEFAULT_DINGTALK_API_BASE,
    TokenGetter,
    _safe_resp_json,
    build_dingtalk_card_param_map_from_spec,
    get_dingtalk_access_token,
)

logger = logging.getLogger(__name__)

DINGTALK_CARD_EXPIRED_CODES: frozenset[str] = frozenset(
    {
        "card.instance.notFound",
        "card.notFound",
        "cardInstanceNotFound",
        "NotFound",
    }
)

_CAPTURE_ACTION_RE = re.compile(
    r"^(?:记入改进项|记入改进|加入改进|转改进|转待办|action_item)[:：\s]+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_CAPTURE_TIMELINE_RE = re.compile(
    r"^(?:收录|记入时间线|加入时间线|写入时间线|/capture|capture)[:：\s]+(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def create_dingtalk_scenegroup_via_api(
    config: dict[str, Any],
    *,
    chat_name: str,
    members: list[Any],
    identity_provider: str = "dingtalk",
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomGroupResult:
    template_id = str(config.get("scene_group_template_id") or "").strip()
    if not template_id:
        bound_chat = str(config.get("open_conversation_id") or "").strip()
        if bound_chat:
            return WarRoomGroupResult(
                chat_id=bound_chat,
                join_url="",
                note="钉钉 Stream 渠道未配置场景群模板 ID (scene_group_template_id)，已复用渠道绑定群聊。",
                remote_created=False,
            )
        return WarRoomGroupResult(
            note="钉钉 Stream 渠道未配置场景群模板 ID (scene_group_template_id)，已保留站内作战室模式。",
            remote_created=False,
        )

    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), client_secret]
    if not (client_id and client_secret):
        return WarRoomGroupResult(
            note="钉钉 Stream 插件缺少 client_id 或 client_secret，无法自动建群。",
            remote_created=False,
        )

    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_map = get_users_external_id_map(member_uids, identity_provider or "dingtalk")
    bound_pairs: list[tuple[int, str]] = []
    seen_ext: set[str] = set()
    for uid in member_uids:
        eid = str(ext_map.get(uid) or "").strip()
        if eid and eid not in seen_ext:
            seen_ext.add(eid)
            bound_pairs.append((uid, eid))
    if not bound_pairs:
        return WarRoomGroupResult(
            note="钉钉场景群建群需至少 1 名已绑定钉钉 UserID 的成员作为群主，已降级为本地绑定模式。",
            remote_created=False,
        )
    batch_pairs = bound_pairs[:100]
    user_ids = [eid for _, eid in batch_pairs]
    trunc_hint = (
        f"（受平台单次建群上限限制，已拉入前 100/{len(bound_pairs)} 名成员）"
        if len(bound_pairs) > 100
        else ""
    )

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err or not token:
        safe_err = sanitize_secret_text(err or "钉钉鉴权失败", max_len=300, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"钉钉获取 accessToken 失败（已降级为本地绑定模式）：{safe_err}",
            remote_created=False,
        )

    secrets_list.append(token)
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/v1.0/im/sceneGroup/create",
            headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
            json={
                "title": str(chat_name or "故障作战室").strip()[:30],
                "template_id": template_id,
                "owner_user_id": user_ids[0],
                "user_ids": user_ids,
            },
            timeout=(3.0, 8.0),
        )
        body = _safe_resp_json(resp) or {}
        result_obj = body.get("result") if isinstance(body.get("result"), dict) else body
        conv_id = str(
            result_obj.get("open_conversation_id")
            or result_obj.get("openConversationId")
            or body.get("open_conversation_id")
            or body.get("openConversationId")
            or ""
        ).strip()
        if resp.status_code == 200 and conv_id and body.get("success") is not False:
            confirmed_uids = [uid for uid, _ in batch_pairs]
            confirmed_set = set(confirmed_uids)
            skipped_uids = [uid for uid in member_uids if uid not in confirmed_set]
            return WarRoomGroupResult(
                chat_id=conv_id,
                join_url="",
                note=f"已通过钉钉场景群 API 自动拉起专属作战群{trunc_hint}",
                remote_created=True,
                confirmed_member_user_ids=confirmed_uids,
                skipped_member_user_ids=skipped_uids,
            )
        safe_msg = sanitize_secret_text(body or resp.status_code, max_len=300, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"钉钉场景群建群未成功（未外发至默认群，仅保留站内作战室）：{safe_msg}",
            remote_created=False,
        )
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=300, extra_secrets=secrets_list)
        logger.info("DingTalk scene group creation failed: %s", safe_exc)
        return WarRoomGroupResult(
            note=f"钉钉远端建群超时或受限（未外发至默认群，仅保留站内作战室）：{safe_exc}",
            remote_created=False,
        )


def sync_dingtalk_scenegroup_members_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    members: list[Any],
    identity_provider: str = "dingtalk",
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomMemberSyncResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomMemberSyncResult(
            ok=False, status="skipped", skipped_count=len(members or []), reason="缺少钉钉群 openConversationId"
        )
    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_map = get_users_external_id_map(member_uids, identity_provider or "dingtalk")
    bound_pairs: list[tuple[int, str]] = [(uid, ext_map[uid]) for uid in member_uids if ext_map.get(uid)]
    if not bound_pairs:
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="待补拉成员均未绑定钉钉 UserID",
        )

    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), client_secret]
    if not (client_id and client_secret):
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason="钉钉 Stream 插件缺少 client_id / client_secret",
        )

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err or not token:
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            skipped_user_ids=list(member_uids),
            reason=sanitize_secret_text(err or "钉钉鉴权失败", max_len=300, extra_secrets=secrets_list),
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
                f"{api_base}/v1.0/im/sceneGroup/member/add",
                headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
                json={"open_conversation_id": clean_chat, "user_ids": batch_ids},
                timeout=(3.0, 8.0),
            )
            body = _safe_resp_json(resp) or {}
            if resp.status_code == 200 and body.get("success") is not False and not body.get("code"):
                for uid, _ in batch_pairs:
                    if uid not in confirmed_uids:
                        confirmed_uids.append(uid)
            else:
                errors.append(
                    sanitize_secret_text(
                        f"钉钉场景群补拉失败: {body.get('message') or resp.status_code}",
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
        reason="; ".join(errors) or "钉钉场景群补拉成员失败",
    )


def rename_dingtalk_scenegroup_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    new_name: str,
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    clean_name = str(new_name or "").strip()[:30]
    if not clean_chat or not clean_name:
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少钉钉群 openConversationId 或目标群名")
    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), client_secret]
    if not (client_id and client_secret):
        return WarRoomLifecycleResult(ok=False, status="failed", reason="钉钉 Stream 插件缺少 client_id / client_secret")

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err or not token:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(err or "钉钉鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/v1.0/im/sceneGroup/update",
            headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
            json={"open_conversation_id": clean_chat, "title": clean_name},
            timeout=(3.0, 8.0),
        )
        body = _safe_resp_json(resp) or {}
        if resp.status_code == 200 and body.get("success") is not False and not body.get("code"):
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"钉钉改群名失败: {body.get('message') or resp.status_code}",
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


def archive_dingtalk_scenegroup_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少钉钉群 openConversationId")
    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), client_secret]
    if not (client_id and client_secret):
        return WarRoomLifecycleResult(ok=False, status="failed", reason="钉钉 Stream 插件缺少 client_id / client_secret")

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err or not token:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(err or "钉钉鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    do_post = post_fn or requests.post
    try:
        resp = do_post(
            f"{api_base}/v1.0/im/chat/scenegroup/disband",
            headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
            json={"openConversationId": clean_chat},
            timeout=(3.0, 8.0),
        )
        body = _safe_resp_json(resp) or {}
        if resp.status_code == 200 and body.get("success") is not False and not body.get("code"):
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"钉钉归档/解散场景群失败: {body.get('message') or resp.status_code}",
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


def update_dingtalk_card_via_api(
    config: dict[str, Any],
    *,
    receipt,
    card_spec: IncidentCardSpec,
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
    put_fn: Callable[..., Any] | None = None,
    post_fn: Callable[..., Any] | None = None,
) -> CardUpdateResult:
    """In-place refresh a delivered DingTalk interactive card via `PUT /v1.0/card/instances`."""
    ext_msg_id = str(getattr(receipt, "external_message_id", "") or "")
    meta = getattr(receipt, "meta", None) if isinstance(getattr(receipt, "meta", None), dict) else {}
    raw_tracks = meta.get("out_track_ids") if isinstance(meta.get("out_track_ids"), list) else []
    track_ids = [str(x).strip() for x in raw_tracks if str(x).strip()]
    single_track = str(meta.get("out_track_id") or "").strip()
    if single_track and single_track not in track_ids:
        track_ids.insert(0, single_track)

    if meta.get("delivery_mode") == "action_card" or not track_ids:
        return CardUpdateResult(
            ok=False,
            status="skipped",
            external_message_id=ext_msg_id,
            reason="当前钉钉通知为普通 ActionCard 模式（未配置互动卡片模板 card_template_id），不支持原地刷新。",
        )

    api_base = (config.get("api_base") or DEFAULT_DINGTALK_API_BASE).strip().rstrip("/")
    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), client_secret]
    if not (client_id and client_secret):
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=ext_msg_id,
            reason="钉钉 Stream 插件缺少 client_id 或 client_secret。",
        )

    getter = token_getter or (lambda b, cid, csec: get_dingtalk_access_token(b, cid, csec, post_fn=post_fn))
    token, err = getter(api_base, client_id, client_secret)
    if err or not token:
        return CardUpdateResult(
            ok=False,
            status="failed",
            external_message_id=ext_msg_id,
            reason=sanitize_secret_text(err or "钉钉鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    param_map = build_dingtalk_card_param_map_from_spec(card_spec)
    do_put = put_fn or requests.put

    synced_cnt = 0
    expired_cnt = 0
    errors: list[str] = []
    last_raw = ""
    for tid in track_ids[:20]:
        try:
            resp = do_put(
                f"{api_base}/v1.0/card/instances",
                headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
                json={"outTrackId": tid, "cardData": {"cardParamMap": param_map}},
                timeout=(3.0, 10.0),
            )
            body = _safe_resp_json(resp) or {}
            err_code = str(body.get("code") or "").strip()
            if resp.status_code == 200 and body.get("success") is not False and not err_code:
                synced_cnt += 1
                last_raw = sanitize_secret_text(body or resp.text, max_len=400, extra_secrets=secrets_list)
            elif resp.status_code in (404, 410) or err_code in DINGTALK_CARD_EXPIRED_CODES:
                expired_cnt += 1
                errors.append(
                    sanitize_secret_text(
                        f"卡片实例不存在或已失效 (http={resp.status_code}, code={err_code}, msg={body.get('message', '')})",
                        max_len=240,
                        extra_secrets=secrets_list,
                    )
                )
            else:
                errors.append(
                    sanitize_secret_text(
                        f"钉钉卡片刷新失败 (http={resp.status_code}, code={err_code}, msg={body.get('message') or (resp.text or '')[:140]})",
                        max_len=240,
                        extra_secrets=secrets_list,
                    )
                )
        except Exception as exc:
            errors.append(sanitize_secret_text(exc, max_len=240, extra_secrets=secrets_list))

    if synced_cnt > 0:
        return CardUpdateResult(
            ok=True,
            status="synced",
            external_message_id=ext_msg_id,
            raw_response=last_raw,
            reason="; ".join(errors),
        )
    if expired_cnt == len(track_ids[:20]):
        return CardUpdateResult(
            ok=False,
            status="expired",
            external_message_id=ext_msg_id,
            reason="; ".join(errors) or "钉钉互动卡片实例已过期或不存在。",
        )
    return CardUpdateResult(
        ok=False,
        status="failed",
        external_message_id=ext_msg_id,
        reason="; ".join(errors) or "钉钉互动卡片刷新失败。",
    )


def extract_dingtalk_card_action_key(data: dict[str, Any] | None) -> str:
    """Extract normalized action_key from DingTalk Stream card callback (buttons + dropdown pickers)."""
    if not isinstance(data, dict):
        return ""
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

    for key_name in ("action_key", "selected_action", "option", "value"):
        raw_val = str(card_params.get(key_name) or "").strip()
        if raw_val and ":" in raw_val:
            return raw_val

    action_val = str(card_params.get("action") or "").strip().lower()
    raw_inc_id = card_params.get("incident_id")
    if action_val and raw_inc_id is not None and str(raw_inc_id).strip().isdigit():
        return f"{action_val}:{int(str(raw_inc_id).strip())}"
    return ""


def detect_dingtalk_evidence_capture(raw_text: str) -> tuple[str | None, str]:
    """Detect explicit War Room evidence capture directives in DingTalk group messages."""
    cleaned = re.sub(r"@[^\s]+\s*", "", (raw_text or "").strip()).strip()
    if not cleaned:
        return None, ""
    m_act = _CAPTURE_ACTION_RE.match(cleaned)
    if m_act:
        content = m_act.group(1).strip()
        if content:
            return "action_item", content
    m_tl = _CAPTURE_TIMELINE_RE.match(cleaned)
    if m_tl:
        content = m_tl.group(1).strip()
        if content:
            return "timeline", content
    return None, ""
