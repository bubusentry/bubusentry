"""Workspace-level RBAC helpers and DRF permission classes."""
from typing import Optional

from rest_framework import permissions

from .grants import resolve_user_workspace_role, resolve_user_workspace_roles_map
from .models import WORKSPACE_ROLE_RANK, Workspace, WorkspaceMember, WorkspaceRole


def is_effective_superuser(user) -> bool:
    """Return True iff `user` is an authenticated superuser NOT authenticated via a scoped Workspace API Key (AGENTS Rule 7)."""
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_superuser", False)
        and getattr(user, "_bubusentry_api_key", None) is None
    )


class IsPlatformSuperuser(permissions.BasePermission):
    """
    Unified platform-level admin permission (Sprint 18.5 Decision #1):
    strictly requires `is_effective_superuser(user)` — excludes Workspace API Keys,
    `is_staff`, org `admin` role, and workspace-level owners/admins.
    """

    message = "仅平台超级管理员可执行此操作。"

    def has_permission(self, request, view) -> bool:
        return is_effective_superuser(getattr(request, "user", None))

    def has_object_permission(self, request, view, obj) -> bool:
        return is_effective_superuser(getattr(request, "user", None))


class IsAuthenticatedHuman(permissions.BasePermission):
    """Authenticated human user session (strictly excludes Workspace API Keys)."""

    message = "请使用登录用户会话访问此接口。"

    def has_permission(self, request, view) -> bool:
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "_bubusentry_api_key", None) is None
        )


def resolve_workspace_id(request, view=None) -> Optional[int]:
    """
    Resolve target workspace_id from URL kwargs, X-Workspace-Id header,
    query params, or request payload (in priority order).
    """
    raw = None
    if view is not None:
        raw = view.kwargs.get("workspace_id")
    if raw is None:
        raw = request.headers.get("X-Workspace-Id")
    if raw is None:
        raw = request.query_params.get("workspace_id")
    if raw is None and request.method in ("POST", "PUT", "PATCH"):
        data = getattr(request, "data", None)
        if isinstance(data, dict):
            raw = data.get("workspace") or data.get("workspace_id")

    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def get_user_workspace_role(user, workspace_id: int) -> Optional[str]:
    """Return user's effective role_code in the given workspace (direct membership + RBAC grants)."""
    return resolve_user_workspace_role(user, workspace_id)


def has_workspace_role(user, workspace_id: int, min_role: str) -> bool:
    """Check whether user has at least `min_role` in `workspace_id`."""
    role = get_user_workspace_role(user, workspace_id)
    if not role:
        return False
    return WORKSPACE_ROLE_RANK.get(role, 0) >= WORKSPACE_ROLE_RANK.get(min_role, 999)


def get_accessible_workspace_ids(user, min_role: str = WorkspaceRole.VIEWER) -> list[int]:
    """Return all workspace IDs where user holds at least `min_role` (direct + RBAC grants)."""
    if not user or not user.is_authenticated:
        return []
    min_rank = WORKSPACE_ROLE_RANK.get(min_role, 0)
    roles_map = resolve_user_workspace_roles_map(user)
    return [
        ws_id
        for ws_id, info in roles_map.items()
        if WORKSPACE_ROLE_RANK.get(info["role_code"], 0) >= min_rank
    ]


def resolve_object_workspace_id(obj) -> Optional[int]:
    """Resolve owning workspace_id for a Workspace or any workspace-scoped / nested child object."""
    if isinstance(obj, Workspace):
        return obj.id
    workspace_id = getattr(obj, "workspace_id", None)
    if workspace_id is not None:
        return workspace_id
    for parent_attr in ("team", "source", "schedule", "calendar", "incident", "alert", "policy"):
        parent = getattr(obj, parent_attr, None)
        if parent is not None:
            ws_id = getattr(parent, "workspace_id", None)
            if ws_id is not None:
                return ws_id
    return None


class WorkspaceRolePermission(permissions.BasePermission):
    """
    Enforce workspace membership & role hierarchy for workspace-scoped views.

    Views can configure:
      - `workspace_read_role` (default: viewer)
      - `workspace_write_role` (default: admin)
      - `require_workspace_header` (default: False for list, True for create)
    """

    read_role = WorkspaceRole.VIEWER
    write_role = WorkspaceRole.ADMIN

    def _required_role(self, request, view) -> str:
        action = getattr(view, "action", None)
        action_roles = getattr(view, "workspace_action_roles", None)
        if action and isinstance(action_roles, dict) and action in action_roles:
            return action_roles[action]
        if request.method in permissions.SAFE_METHODS:
            return getattr(view, "workspace_read_role", self.read_role)
        return getattr(view, "workspace_write_role", self.write_role)

    def has_permission(self, request, view) -> bool:
        if not request.user or not request.user.is_authenticated:
            return False

        workspace_id = resolve_workspace_id(request, view)
        if workspace_id is None:
            # Object-level routes (GET/PATCH/DELETE /<pk>/) will be checked in has_object_permission;
            # list routes will be filtered to accessible workspaces by WorkspaceScopedMixin.
            if request.method == "POST":
                return False
            return True

        required = self._required_role(request, view)
        return has_workspace_role(request.user, workspace_id, required)

    def has_object_permission(self, request, view, obj) -> bool:
        if not request.user or not request.user.is_authenticated:
            return False
        workspace_id = resolve_object_workspace_id(obj)
        if workspace_id is None:
            return False
        required = self._required_role(request, view)
        return has_workspace_role(request.user, workspace_id, required)


class IsWorkspaceViewer(WorkspaceRolePermission):
    read_role = WorkspaceRole.VIEWER
    write_role = WorkspaceRole.VIEWER


class IsWorkspaceMember(WorkspaceRolePermission):
    read_role = WorkspaceRole.VIEWER
    write_role = WorkspaceRole.MEMBER


class IsWorkspaceAdmin(WorkspaceRolePermission):
    read_role = WorkspaceRole.VIEWER
    write_role = WorkspaceRole.ADMIN


class IsWorkspaceOwner(WorkspaceRolePermission):
    read_role = WorkspaceRole.VIEWER
    write_role = WorkspaceRole.OWNER
