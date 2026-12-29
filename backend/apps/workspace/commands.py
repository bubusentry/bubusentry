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
