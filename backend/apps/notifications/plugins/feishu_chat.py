"""
Feishu / Lark War Room Chat Lifecycle REST Helpers (S19-03).

Encapsulates Feishu Open API group chat lifecycle operations:
  - Create group: POST /open-apis/im/v1/chats
  - Sync members: POST /open-apis/im/v1/chats/{chat_id}/members?member_id_type=open_id|user_id
  - Rename group: PUT  /open-apis/im/v1/chats/{chat_id}
  - Archive/disband group: DELETE /open-apis/im/v1/chats/{chat_id}
"""
from __future__ import annotations

import logging
from typing import Any, Callable

import requests

from apps.common.secrets import sanitize_secret_text
from apps.notifications.models import get_users_external_ids_ordered

from .base import WarRoomGroupResult, WarRoomLifecycleResult, WarRoomMemberSyncResult
from .feishu_card import DEFAULT_FEISHU_API_BASE, get_feishu_tenant_access_token

logger = logging.getLogger(__name__)

TokenGetter = Callable[[str, str, str], tuple[str, str]]


def create_feishu_chat_via_api(
    config: dict[str, Any],
    *,
    chat_name: str,
    members: list[Any],
    identity_provider: str = "feishu",
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
) -> WarRoomGroupResult:
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]

    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    all_ext_ids = get_users_external_ids_ordered(member_uids, identity_provider or "feishu")
    open_ids = [eid for eid in all_ext_ids if eid.startswith("ou_")]
    user_ids = [eid for eid in all_ext_ids if not eid.startswith("ou_")]

    if open_ids:
        primary_type = "open_id"
        primary_ids = open_ids[:30]
        remaining_ids = open_ids[30:] + user_ids
    elif user_ids:
        primary_type = "user_id"
        primary_ids = user_ids[:30]
        remaining_ids = user_ids[30:]
    else:
        primary_type = "open_id"
        primary_ids = []
        remaining_ids = []

    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        safe_err = sanitize_secret_text(err or "缺少 app_id/app_secret", max_len=300, extra_secrets=secrets_list)
        return WarRoomGroupResult(
            note=f"飞书获取 Token 失败（已降级为群绑定模式）：{safe_err}",
            remote_created=False,
        )

    try:
        resp = requests.post(
            f"{api_base}/open-apis/im/v1/chats",
            params={"user_id_type": primary_type},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"name": chat_name[:60], "user_id_list": primary_ids, "chat_mode": "group"},
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        cid = (body.get("data") or {}).get("chat_id")
        if resp.status_code == 200 and body.get("code") == 0 and cid:
            extra_note = ""
            if remaining_ids:
                # Invite mixed-type or overflow (>30) members right after chat creation (S19-R07)
                rem_set = set(remaining_ids)
                rem_members = [
                    u for u in (members or [])
                    if getattr(u, "id", None) is not None
                    and any(
                        eid in rem_set
                        for eid in get_users_external_ids_ordered([u.id], identity_provider or "feishu")
                    )
                ]
                if rem_members:
                    sync_res = sync_feishu_chat_members_via_api(
                        config,
                        chat_id=str(cid),
                        members=rem_members,
                        identity_provider=identity_provider,
                        extra_secrets=secrets_list,
                        token_getter=getter,
                    )
                    if sync_res.added_count > 0:
                        extra_note = f"（已自动补拉其余 {sync_res.added_count} 名成员）"
            return WarRoomGroupResult(
                chat_id=str(cid),
                join_url="",
                note=f"已通过飞书开放平台自动拉起专属作战群{extra_note}",
                remote_created=True,
            )
        safe_msg = sanitize_secret_text(
            body if isinstance(body, dict) and body else resp.status_code,
            max_len=300,
            extra_secrets=[*secrets_list, token],
        )
        return WarRoomGroupResult(
            note=f"飞书建群未成功（未外发至默认群，仅保留站内作战室）：{safe_msg}",
            remote_created=False,
        )
    except Exception as exc:
        safe_exc = sanitize_secret_text(exc, max_len=300, extra_secrets=[*secrets_list, token])
        logger.info("Feishu WS warroom group creation failed: %s", safe_exc)
        return WarRoomGroupResult(
            note=f"远端建群超时或受限（未外发至默认群，仅保留站内作战室）：{safe_exc}",
            remote_created=False,
        )


def sync_feishu_chat_members_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    members: list[Any],
    identity_provider: str = "feishu",
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
) -> WarRoomMemberSyncResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(members or []),
            reason="缺少飞书群 chat_id",
        )
    member_uids = [u.id for u in (members or []) if getattr(u, "id", None) is not None]
    ext_ids = get_users_external_ids_ordered(member_uids, identity_provider or "feishu")
    if not ext_ids:
        return WarRoomMemberSyncResult(
            ok=False,
            status="skipped",
            skipped_count=len(member_uids),
            reason="待补拉成员均未绑定飞书身份",
        )

    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]
    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        return WarRoomMemberSyncResult(
            ok=False,
            status="failed",
            skipped_count=len(member_uids),
            reason=sanitize_secret_text(err or "飞书鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)

    grouped: dict[str, list[str]] = {"open_id": [], "user_id": []}
    for eid in ext_ids:
        grouped["open_id" if eid.startswith("ou_") else "user_id"].append(eid)

    added_total = 0
    errors: list[str] = []
    for id_type, id_list in grouped.items():
        for offset in range(0, len(id_list), 50):
            batch = id_list[offset : offset + 50]
            try:
                resp = requests.post(
                    f"{api_base}/open-apis/im/v1/chats/{clean_chat}/members",
                    params={"member_id_type": id_type},
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={"id_list": batch},
                    timeout=(3.0, 8.0),
                )
                body = resp.json() if resp.content else {}
                if resp.status_code == 200 and body.get("code") == 0:
                    invalid_ids = (body.get("data") or {}).get("invalid_id_list") or []
                    invalid_cnt = len(invalid_ids) if isinstance(invalid_ids, list) else 0
                    added_total += max(0, len(batch) - invalid_cnt)
                    if invalid_cnt:
                        errors.append(f"{id_type} 中有 {invalid_cnt} 个无效成员 ID")
                else:
                    errors.append(
                        sanitize_secret_text(
                            f"{id_type} 补拉失败: {body.get('msg') or resp.status_code}",
                            max_len=200,
                            extra_secrets=secrets_list,
                        )
                    )
            except Exception as exc:
                errors.append(sanitize_secret_text(exc, max_len=200, extra_secrets=secrets_list))

    if added_total > 0:
        return WarRoomMemberSyncResult(
            ok=True,
            status="synced",
            added_count=added_total,
            skipped_count=max(0, len(member_uids) - added_total),
            reason="; ".join(errors),
        )
    return WarRoomMemberSyncResult(
        ok=False,
        status="failed",
        added_count=0,
        skipped_count=len(member_uids),
        reason="; ".join(errors) or "飞书拉人入群失败",
    )


def rename_feishu_chat_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    new_name: str,
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat or not str(new_name or "").strip():
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少飞书群 chat_id 或目标群名")
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]
    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(err or "飞书鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    try:
        resp = requests.put(
            f"{api_base}/open-apis/im/v1/chats/{clean_chat}",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"name": str(new_name).strip()[:60]},
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        if resp.status_code == 200 and body.get("code") == 0:
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"飞书改群名失败: {body.get('msg') or resp.status_code}",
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


def archive_feishu_chat_via_api(
    config: dict[str, Any],
    *,
    chat_id: str,
    extra_secrets: list[str] | None = None,
    token_getter: TokenGetter | None = None,
) -> WarRoomLifecycleResult:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return WarRoomLifecycleResult(ok=False, status="skipped", reason="缺少飞书群 chat_id")
    api_base = (config.get("api_base") or DEFAULT_FEISHU_API_BASE).strip().rstrip("/")
    app_id = str(config.get("app_id") or "").strip()
    app_secret = str(config.get("app_secret") or "").strip()
    secrets_list = [*(extra_secrets or []), app_secret]
    getter = token_getter or get_feishu_tenant_access_token
    token, err = getter(api_base, app_id, app_secret)
    if err or not token:
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(err or "飞书鉴权失败", max_len=300, extra_secrets=secrets_list),
        )
    secrets_list.append(token)
    try:
        resp = requests.delete(
            f"{api_base}/open-apis/im/v1/chats/{clean_chat}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=(3.0, 8.0),
        )
        body = resp.json() if resp.content else {}
        if resp.status_code == 200 and body.get("code") == 0:
            return WarRoomLifecycleResult(ok=True, status="applied")
        return WarRoomLifecycleResult(
            ok=False,
            status="failed",
            reason=sanitize_secret_text(
                f"飞书归档/解散作战群失败: {body.get('msg') or resp.status_code}",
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
