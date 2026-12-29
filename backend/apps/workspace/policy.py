"""Workspace-scoped configurable alert handling policy & role capability resolver."""
from typing import Any

from .grants import resolve_user_workspace_role
from .models import WORKSPACE_ROLE_RANK, Workspace, WorkspaceMember, WorkspaceRole
from .org_resolver import get_user_active_role_ids
from .permissions import is_effective_superuser

VALID_HANDLE_ACTIONS = ("process", "observe", "ignore", "close", "reopen", "batch_close")
VALID_WORKSPACE_ROLES = (
    WorkspaceRole.OWNER,
    WorkspaceRole.ADMIN,
    WorkspaceRole.MEMBER,
    WorkspaceRole.VIEWER,
)

DEFAULT_ALERT_POLICY: dict[str, Any] = {
    "require_comment_actions": ["process", "close"],
    "min_comment_length": 0,
    "comment_exempt_roles": [WorkspaceRole.OWNER, WorkspaceRole.ADMIN],
    "comment_exempt_rbac_role_ids": [],
    "edit_comment_roles": [WorkspaceRole.OWNER, WorkspaceRole.ADMIN],
    "edit_comment_rbac_role_ids": [],
    "allow_author_edit_own_comment": False,
    "batch_close_roles": [WorkspaceRole.OWNER, WorkspaceRole.ADMIN],
    "batch_close_rbac_role_ids": [],
    # Sprint 11.3: Flapping Detection (disabled by default — Configuration-First)
    "flapping_enabled": False,
    "flapping_window_minutes": 15,
    "flapping_threshold": 4,
    "flapping_cooldown_minutes": 30,
    "flapping_suppress_notifications": True,
    # Opt-in per-workspace historical retention policy (disabled by default — Rule 1 & Rule 7)
    "retention": {
        "enabled": False,
        "raw_event_days": None,
        "notification_log_days": None,
        "closed_alert_days": None,
    },
}


def normalize_alert_policy(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Merge workspace settings.alert_policy with safe defaults and sanitize types."""
    src = raw if isinstance(raw, dict) else {}

    def _clean_actions(val, fallback):
        if not isinstance(val, list):
            return list(fallback)
        return [a for a in dict.fromkeys(str(x).strip() for x in val) if a in VALID_HANDLE_ACTIONS]

    def _clean_roles(val, fallback):
        if not isinstance(val, list):
            return list(fallback)
        return [r for r in dict.fromkeys(str(x).strip() for x in val) if r in VALID_WORKSPACE_ROLES]

    def _clean_int_ids(val):
        if not isinstance(val, list):
            return []
        return list(dict.fromkeys(int(x) for x in val if str(x).isdigit()))

    try:
        min_len = max(0, min(500, int(src.get("min_comment_length", DEFAULT_ALERT_POLICY["min_comment_length"]))))
    except (TypeError, ValueError):
        min_len = 0

    def _clean_int(key: str, low: int, high: int) -> int:
        try:
            return max(low, min(high, int(src.get(key, DEFAULT_ALERT_POLICY[key]))))
        except (TypeError, ValueError):
            return int(DEFAULT_ALERT_POLICY[key])

    def _clean_strict_bool(val, default: bool = False) -> bool:
        return val if isinstance(val, bool) else default

    def _clean_opt_retention_days(val) -> int | None:
        if val is None or isinstance(val, bool) or val == "":
            return None
        if isinstance(val, int):
            return val if 1 <= val <= 3650 else None
        if isinstance(val, str):
            stripped = val.strip()
            if stripped.isdigit():
                iv = int(stripped)
                return iv if 1 <= iv <= 3650 else None
        return None

    raw_ret = src.get("retention") if isinstance(src.get("retention"), dict) else {}
    retention_cfg = {
        "enabled": _clean_strict_bool(raw_ret.get("enabled"), False),
        "raw_event_days": _clean_opt_retention_days(raw_ret.get("raw_event_days")),
        "notification_log_days": _clean_opt_retention_days(raw_ret.get("notification_log_days")),
        "closed_alert_days": _clean_opt_retention_days(raw_ret.get("closed_alert_days")),
    }
    if isinstance(raw_ret.get("last_cleanup"), dict):
        retention_cfg["last_cleanup"] = raw_ret["last_cleanup"]

    return {
        "require_comment_actions": _clean_actions(
            src.get("require_comment_actions"), DEFAULT_ALERT_POLICY["require_comment_actions"]
        ),
        "min_comment_length": min_len,
        "comment_exempt_roles": _clean_roles(
            src.get("comment_exempt_roles"), DEFAULT_ALERT_POLICY["comment_exempt_roles"]
        ),
        "comment_exempt_rbac_role_ids": _clean_int_ids(src.get("comment_exempt_rbac_role_ids")),
        "edit_comment_roles": _clean_roles(
            src.get("edit_comment_roles"), DEFAULT_ALERT_POLICY["edit_comment_roles"]
        ),
        "edit_comment_rbac_role_ids": _clean_int_ids(src.get("edit_comment_rbac_role_ids")),
        "allow_author_edit_own_comment": bool(
            src.get("allow_author_edit_own_comment", DEFAULT_ALERT_POLICY["allow_author_edit_own_comment"])
        ),
        "batch_close_roles": _clean_roles(
            src.get("batch_close_roles"), DEFAULT_ALERT_POLICY["batch_close_roles"]
        ),
        "batch_close_rbac_role_ids": _clean_int_ids(src.get("batch_close_rbac_role_ids")),
        "flapping_enabled": bool(src.get("flapping_enabled", DEFAULT_ALERT_POLICY["flapping_enabled"])),
        "flapping_window_minutes": _clean_int("flapping_window_minutes", 1, 1440),
        "flapping_threshold": _clean_int("flapping_threshold", 2, 100),
        "flapping_cooldown_minutes": _clean_int("flapping_cooldown_minutes", 1, 1440),
        "flapping_suppress_notifications": bool(
            src.get(
                "flapping_suppress_notifications",
                DEFAULT_ALERT_POLICY["flapping_suppress_notifications"],
            )
        ),
        "retention": retention_cfg,
    }


def get_workspace_alert_policy(workspace: Workspace | int) -> dict[str, Any]:
    if isinstance(workspace, int):
        ws = Workspace.objects.filter(pk=workspace).only("id", "settings").first()
    else:
        ws = workspace
    if not ws or not isinstance(ws.settings, dict):
        return dict(DEFAULT_ALERT_POLICY)
    return normalize_alert_policy(ws.settings.get("alert_policy"))


def _get_user_rbac_role_ids(user) -> set[int]:
    return get_user_active_role_ids(user)


def _get_user_workspace_role(user, workspace_id: int) -> str | None:
    return resolve_user_workspace_role(user, workspace_id)


def resolve_user_alert_capabilities(
    user,
    workspace: Workspace | int,
    workspace_role: str | None = None,
) -> dict[str, Any]:
    """Compute effective UI & API capabilities for `user` inside `workspace`."""
    ws_id = workspace if isinstance(workspace, int) else workspace.id
    policy = get_workspace_alert_policy(workspace)
    role_code = workspace_role or _get_user_workspace_role(user, ws_id)
    role_rank = WORKSPACE_ROLE_RANK.get(role_code, 0) if role_code else 0
    ak = getattr(user, "_bubusentry_api_key", None)
    is_su = is_effective_superuser(user)
    rbac_ids = set() if ak is not None else _get_user_rbac_role_ids(user)

    def _matches(ws_roles: list[str], rbac_role_ids: list[int], *, allow_superuser_bypass: bool = True) -> bool:
        if allow_superuser_bypass and is_su:
            return True
        if role_code and role_code in ws_roles:
            return True
        if rbac_role_ids and rbac_ids.intersection(rbac_role_ids):
            return True
        return False

    can_view = is_su or role_rank >= WORKSPACE_ROLE_RANK[WorkspaceRole.VIEWER]
    can_handle = is_su or role_rank >= WORKSPACE_ROLE_RANK[WorkspaceRole.MEMBER]
    can_configure = is_su or role_rank >= WORKSPACE_ROLE_RANK[WorkspaceRole.ADMIN]

    is_comment_exempt = _matches(
        policy["comment_exempt_roles"],
        policy["comment_exempt_rbac_role_ids"],
        allow_superuser_bypass=False,
    )
    can_edit_action_comment = can_handle and _matches(
        policy["edit_comment_roles"],
        policy["edit_comment_rbac_role_ids"],
    )
    can_batch_close = can_handle and _matches(
        policy["batch_close_roles"],
        policy["batch_close_rbac_role_ids"],
    )

    return {
        "role_code": role_code,
        "can_view": can_view,
        "can_handle": can_handle,
        "can_manage_labels": can_handle,
        "can_configure": can_configure,
        "can_batch_close": can_batch_close,
        "can_edit_action_comment": can_edit_action_comment,
        "allow_author_edit_own_comment": bool(policy["allow_author_edit_own_comment"]) and can_handle,
        "is_comment_exempt": is_comment_exempt,
        "required_comment_actions": [] if is_comment_exempt else list(policy["require_comment_actions"]),
        "min_comment_length": 0 if is_comment_exempt else int(policy["min_comment_length"]),
        "policy": policy,
    }


def validate_alert_action_comment(
    caps: dict[str, Any],
    action_name: str,
    comment: str | None,
    *,
    blank_placeholders: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """
    Single authoritative validation for workspace alert comment policy
    (`required_comment_actions` + `min_comment_length`), shared across
    `handle_alert`, `batch_handle`, and `batch_close`.
    Returns an HTTP 400 error payload dict when invalid, or None when valid.
    """
    required_actions = caps.get("required_comment_actions") or []
    if action_name not in required_actions:
        return None
    raw = str(comment or "").strip()
    is_batch_close = action_name == "batch_close"
    if not raw or (blank_placeholders and raw in blank_placeholders):
        if is_batch_close:
            return {
                "detail": "当前空间策略要求批量关闭必须填写具体关闭原因。",
                "comment": ["当前空间策略要求必填理由。"],
            }
        return {
            "detail": "当前空间策略要求该操作必须填写处理措施或原因。",
            "comment": ["当前空间策略要求必填理由。"],
        }
    min_len = int(caps.get("min_comment_length") or 0)
    if min_len > 0 and len(raw) < min_len:
        if is_batch_close:
            return {
                "detail": f"当前空间策略要求批量关闭原因不少于 {min_len} 个字。",
                "comment": [f"理由不能少于 {min_len} 个字。"],
            }
        return {
            "detail": f"当前空间策略要求填写理由不少于 {min_len} 个字。",
            "comment": [f"理由不能少于 {min_len} 个字。"],
        }
    return None
