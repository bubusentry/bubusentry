"""Authoritative Workspace & Org Membership Write Commands (S18.8-01).

Centralizes transactional writes for:
  - Platform RBAC Dept/Role membership adjustments (strictly effective superuser)
  - Workspace alert policy updates (strict pre-validation + row-locked settings JSON merge)
  - Workspace RBAC auto-grant full replacement (row-locked settings JSON update)
  - Workspace member batch import (enforcing OWNER > ADMIN > MEMBER > VIEWER hierarchy)
"""
from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404

from core.system.models import Dept, Role

from .grants import normalize_rbac_grants
from .models import Workspace, WorkspaceMember, WorkspaceRole
from .org_resolver import (
    expand_dept_ids,
    resolve_users_by_dept_ids,
    resolve_users_by_role_ids,
    serialize_org_subject_members,
)
from .permissions import has_workspace_role, is_effective_superuser
from .policy import get_workspace_alert_policy, normalize_alert_policy

User = get_user_model()


class WorkspaceCommandError(Exception):
    """Structured domain validation/permission error raised by Workspace commands."""

    def __init__(self, payload: dict[str, Any] | str, status_code: int = 400):
        self.payload = {"detail": payload} if isinstance(payload, str) else dict(payload)
        self.status_code = int(status_code)
        super().__init__(str(self.payload.get("detail") or self.payload))


def can_manage_workspace_owner_role(user, workspace_id: int) -> bool:
    """Return True iff `user` is an effective platform superuser or OWNER of `workspace_id`."""
    if is_effective_superuser(user):
        return True
    return has_workspace_role(user, workspace_id, WorkspaceRole.OWNER)


def add_org_subject_members(
    *,
    subject_type: str,
    subject_id: int,
    raw_user_ids: Any,
    actor,
) -> dict[str, Any]:
    """Assign one or more active users to a platform RBAC Dept or Role (platform superuser only)."""
    if not is_effective_superuser(actor):
        raise WorkspaceCommandError("仅平台超级管理员可增删组织部门或角色成员。", status_code=403)
    if not isinstance(raw_user_ids, list) or not raw_user_ids:
        raise WorkspaceCommandError({"user_ids": "请至少选择 1 名成员。"}, status_code=400)
    clean_uids = [int(x) for x in raw_user_ids if str(x).isdigit()]
    if not clean_uids:
        raise WorkspaceCommandError({"user_ids": "成员 ID 列表无效。"}, status_code=400)

    users = list(User.objects.filter(id__in=clean_uids, is_active=True))
    if not users:
        raise WorkspaceCommandError("未找到有效的启用用户。", status_code=404)

    with transaction.atomic():
        if subject_type == "dept":
            dept = get_object_or_404(Dept, pk=subject_id)
            User.objects.filter(id__in=[u.id for u in users]).update(dept=dept)
        else:
            role = get_object_or_404(Role, pk=subject_id)
            for u in users:
                u.role.add(role)

    subject_name, rows = serialize_org_subject_members(subject_type, subject_id, include_contacts=True)
    return {
        "updated_count": len(users),
        "subject_type": subject_type,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "can_manage": True,
        "members": rows,
    }


def remove_org_subject_member(
    *,
    subject_type: str,
    subject_id: int,
    user_id: int,
    actor,
) -> dict[str, Any]:
    """Remove a single user from a platform RBAC Dept or Role (platform superuser only)."""
    if not is_effective_superuser(actor):
        raise WorkspaceCommandError("仅平台超级管理员可增删组织部门或角色成员。", status_code=403)

    target_user = get_object_or_404(User, pk=user_id)
    if subject_type == "dept":
        dept = get_object_or_404(Dept, pk=subject_id)
        expanded_ids = set(expand_dept_ids([dept.id], include_children=True))
        if target_user.dept_id not in expanded_ids:
            raise WorkspaceCommandError("该成员当前不在该部门及其子部门中。", status_code=400)
        with transaction.atomic():
            target_user.dept = None
            target_user.save(update_fields=["dept"])
    else:
        role = get_object_or_404(Role, pk=subject_id)
        with transaction.atomic():
            target_user.role.remove(role)

    subject_name, rows = serialize_org_subject_members(subject_type, subject_id, include_contacts=True)
    return {
        "removed": True,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "can_manage": True,
        "members": rows,
    }


def _validate_retention_patch(raw_ret: Any) -> dict[str, Any]:
    """Strictly validate incoming retention settings before entering transaction."""
    if not isinstance(raw_ret, dict):
        raise WorkspaceCommandError({"retention": "保留策略必须为 JSON 对象。"}, status_code=400)
    ret_errors: dict[str, str] = {}
    parsed: dict[str, Any] = {}
    if "enabled" in raw_ret:
        if not isinstance(raw_ret["enabled"], bool):
            ret_errors["enabled"] = "启停开关必须为严格的布尔值 (true / false)。"
        else:
            parsed["enabled"] = raw_ret["enabled"]
    for field_name in ("raw_event_days", "notification_log_days", "closed_alert_days"):
        if field_name in raw_ret:
            val = raw_ret[field_name]
            if val is None or val == "":
                parsed[field_name] = None
            elif isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 3650):
                ret_errors[field_name] = "保留天数必须为 1~3650 之间的严格整数，或留空表示不清理。"
            else:
                parsed[field_name] = val
    if ret_errors:
        raise WorkspaceCommandError({"retention": ret_errors}, status_code=400)
    return parsed


def update_workspace_alert_policy(
    workspace: Workspace,
    incoming: Any,
    *,
    actor,
) -> tuple[Workspace, dict[str, Any]]:
    """Validate and atomically update `workspace.settings['alert_policy']` under row lock."""
    if not has_workspace_role(actor, workspace.id, WorkspaceRole.ADMIN):
        raise WorkspaceCommandError("仅空间管理员可修改处置策略。", status_code=403)
    if not isinstance(incoming, dict):
        raise WorkspaceCommandError("策略配置必须为 JSON 对象。", status_code=400)

    validated_ret_patch = _validate_retention_patch(incoming["retention"]) if "retention" in incoming else None

    with transaction.atomic():
        locked_ws = Workspace.objects.select_for_update().get(pk=workspace.pk)
        current = get_workspace_alert_policy(locked_ws)
        merged = {**current, **incoming}
        if validated_ret_patch is not None:
            merged_ret = dict(current.get("retention") or {})
            merged_ret.update(validated_ret_patch)
            merged["retention"] = merged_ret
        normalized = normalize_alert_policy(merged)

        settings_obj = dict(locked_ws.settings) if isinstance(locked_ws.settings, dict) else {}
        settings_obj["alert_policy"] = normalized
        locked_ws.settings = settings_obj
        locked_ws.save(update_fields=["settings", "updated_at"])
        workspace.settings = locked_ws.settings
    return locked_ws, normalized


def _validate_im_card_policy_patch(raw: Any) -> dict[str, Any]:
    """Strictly validate incoming `im_card_policy` fields before entering atomic transaction (S19-07)."""
    from apps.notifications.card_spec import ALLOWED_CARD_ACTIONS

    if not isinstance(raw, dict):
        raise WorkspaceCommandError({"im_card_policy": "交互卡片策略必须为 JSON 对象。"}, status_code=400)
    errors: dict[str, str] = {}
    parsed: dict[str, Any] = {}
    for bool_key in ("show_cmdb_summary", "show_recent_change", "show_ai_summary", "show_warroom_link"):
        if bool_key in raw:
            if not isinstance(raw[bool_key], bool):
                errors[bool_key] = "开关项必须为严格的布尔值 (true / false)。"
            else:
                parsed[bool_key] = raw[bool_key]
    if "change_window_minutes" in raw:
        val = raw["change_window_minutes"]
        if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 1440):
            errors["change_window_minutes"] = "关联变更回溯窗口必须为 1~1440 之间的严格整数（分钟）。"
        else:
            parsed["change_window_minutes"] = val
    if "enabled_actions" in raw:
        val = raw["enabled_actions"]
        if not isinstance(val, list):
            errors["enabled_actions"] = "启用卡片动作必须为字符串数组。"
        else:
            allowed = set(ALLOWED_CARD_ACTIONS)
            deduped: list[str] = []
            invalid: list[str] = []
            for item in val:
                if not isinstance(item, str) or item.strip() not in allowed:
                    invalid.append(str(item))
                else:
                    code = item.strip()
                    if code not in deduped:
                        deduped.append(code)
            if invalid:
                errors["enabled_actions"] = f"包含不支持的卡片动作: {', '.join(invalid[:5])}"
            else:
                parsed["enabled_actions"] = deduped
    if errors:
        raise WorkspaceCommandError({"im_card_policy": errors}, status_code=400)
    return parsed


def _validate_warroom_policy_patch(raw: Any) -> dict[str, Any]:
    """Strictly validate incoming `warroom_policy` fields before entering atomic transaction (S19-07)."""
    if not isinstance(raw, dict):
        raise WorkspaceCommandError({"warroom_policy": "作战室联动策略必须为 JSON 对象。"}, status_code=400)
    errors: dict[str, str] = {}
    parsed: dict[str, Any] = {}
    for bool_key in ("auto_sync_members_on_reassign", "auto_sync_members_on_escalate", "rename_on_resolve"):
        if bool_key in raw:
            if not isinstance(raw[bool_key], bool):
                errors[bool_key] = "开关项必须为严格的布尔值 (true / false)。"
            else:
                parsed[bool_key] = raw[bool_key]
    if "resolved_name_prefix" in raw:
        val = raw["resolved_name_prefix"]
        if not isinstance(val, str) or not val.strip():
            errors["resolved_name_prefix"] = "结案改名前缀必须为非空字符串（最长 32 字符）。"
        elif len(val) > 32:
            errors["resolved_name_prefix"] = "结案改名前缀长度不能超过 32 个字符。"
        else:
            parsed["resolved_name_prefix"] = val
    if "auto_archive_after_days" in raw:
        val = raw["auto_archive_after_days"]
        if isinstance(val, bool) or not isinstance(val, int) or not (0 <= val <= 90):
            errors["auto_archive_after_days"] = "结案后自动归档天数必须为 0~90 之间的严格整数（0 表示关闭）。"
        else:
            parsed["auto_archive_after_days"] = val
    if errors:
        raise WorkspaceCommandError({"warroom_policy": errors}, status_code=400)
    return parsed


def get_workspace_im_collab_policy(workspace: Workspace) -> dict[str, Any]:
    """Read normalized `im_card_policy` and `warroom_policy` from authoritative domain resolvers."""
    from apps.incidents.warroom_linkage import resolve_warroom_policy
    from apps.notifications.card_spec import resolve_card_policy

    ws_settings = workspace.settings if isinstance(workspace.settings, dict) else {}
    return {
        "im_card_policy": resolve_card_policy(ws_settings),
        "warroom_policy": resolve_warroom_policy(ws_settings),
    }


def update_workspace_im_collab_policy(
    workspace: Workspace,
    incoming: Any,
    *,
    actor,
) -> tuple[Workspace, dict[str, Any]]:
    """Validate and atomically update `im_card_policy` and/or `warroom_policy` under row lock (S19-07)."""
    from apps.incidents.warroom_linkage import resolve_warroom_policy
    from apps.notifications.card_spec import resolve_card_policy

    if not has_workspace_role(actor, workspace.id, WorkspaceRole.ADMIN):
        raise WorkspaceCommandError("仅空间管理员可修改 IM 协作与作战室策略。", status_code=403)
    if not isinstance(incoming, dict):
        raise WorkspaceCommandError("策略配置必须为 JSON 对象。", status_code=400)

    has_card = "im_card_policy" in incoming
    has_warroom = "warroom_policy" in incoming
    if not has_card and not has_warroom:
        raise WorkspaceCommandError("请至少提供 im_card_policy 或 warroom_policy 配置项。", status_code=400)

    card_patch = _validate_im_card_policy_patch(incoming["im_card_policy"]) if has_card else None
    warroom_patch = _validate_warroom_policy_patch(incoming["warroom_policy"]) if has_warroom else None

    with transaction.atomic():
        locked_ws = Workspace.objects.select_for_update().filter(pk=workspace.pk).first()
        if locked_ws is None:
            raise WorkspaceCommandError("目标协作空间不存在或已被删除。", status_code=404)
        settings_obj = dict(locked_ws.settings) if isinstance(locked_ws.settings, dict) else {}

        if card_patch is not None:
            cur_card = resolve_card_policy(settings_obj)
            merged_card = {**cur_card, **card_patch}
            settings_obj["im_card_policy"] = resolve_card_policy({"im_card_policy": merged_card})
        if warroom_patch is not None:
            cur_wr = resolve_warroom_policy(settings_obj)
            merged_wr = {**cur_wr, **warroom_patch}
            settings_obj["warroom_policy"] = resolve_warroom_policy({"warroom_policy": merged_wr})

        locked_ws.settings = settings_obj
        locked_ws.save(update_fields=["settings", "updated_at"])
        workspace.settings = locked_ws.settings

    return locked_ws, get_workspace_im_collab_policy(locked_ws)


def update_workspace_rbac_grants(
    workspace: Workspace,
    raw_grants: Any,
    *,
    actor,
) -> tuple[Workspace, list[dict[str, Any]]]:
    """Validate and atomically replace `workspace.settings['rbac_grants']` under row lock."""
    if not has_workspace_role(actor, workspace.id, WorkspaceRole.ADMIN):
        raise WorkspaceCommandError("仅空间管理员可配置 RBAC 自动授权规则。", status_code=403)

    normalized = normalize_rbac_grants(raw_grants)
    with transaction.atomic():
        locked_ws = Workspace.objects.select_for_update().get(pk=workspace.pk)
        settings_obj = dict(locked_ws.settings) if isinstance(locked_ws.settings, dict) else {}
        settings_obj["rbac_grants"] = normalized
        locked_ws.settings = settings_obj
        locked_ws.save(update_fields=["settings", "updated_at"])
        workspace.settings = locked_ws.settings
    return locked_ws, normalized


def batch_import_workspace_members(
    workspace: Workspace,
    *,
    dept_ids: list[Any],
    role_ids: list[Any],
    user_ids: list[Any],
    role_code: str,
    actor,
) -> dict[str, int]:
    """Batch-import active users from RBAC Depts/Roles/Users into a Workspace with role-hierarchy enforcement."""
    if not has_workspace_role(actor, workspace.id, WorkspaceRole.ADMIN):
        raise WorkspaceCommandError("仅空间管理员可批量引入成员。", status_code=403)
    if role_code not in WorkspaceRole.values:
        raise WorkspaceCommandError("无效的空间角色", status_code=400)
    if role_code == WorkspaceRole.OWNER and not can_manage_workspace_owner_role(actor, workspace.id):
        raise WorkspaceCommandError("仅空间所有者或超级管理员可批量授予空间所有者角色。", status_code=403)

    clean_user_ids = [int(u) for u in (user_ids or []) if str(u).isdigit()]
    target_users: dict[int, Any] = {}
    for u in resolve_users_by_dept_ids(dept_ids or []):
        target_users[u.id] = u
    for u in resolve_users_by_role_ids(role_ids or []):
        target_users[u.id] = u
    if clean_user_ids:
        for u in User.objects.filter(id__in=clean_user_ids, is_active=True):
            target_users[u.id] = u

    added = 0
    skipped = 0
    with transaction.atomic():
        for uid in sorted(target_users):
            _, created = WorkspaceMember.objects.get_or_create(
                workspace=workspace,
                user_id=uid,
                defaults={"role_code": role_code},
            )
            if created:
                added += 1
            else:
                skipped += 1

    return {"added": added, "skipped": skipped, "total_matched": len(target_users)}
