"""Workspace RBAC Role / Department dynamic auto-grant engine (zero hardcoded business rules)."""
from __future__ import annotations

import uuid
from typing import Any, Optional

from django.contrib.auth import get_user_model

from core.system.models import Dept, Role

from .models import WORKSPACE_ROLE_RANK, Workspace, WorkspaceMember, WorkspaceRole
from .org_resolver import (
    get_user_active_dept_context,
    get_user_active_role_ids,
    resolve_users_by_dept_ids,
    resolve_users_by_role_ids,
)

User = get_user_model()

VALID_GRANT_SUBJECT_TYPES = ("role", "dept")
VALID_GRANT_ROLES = (WorkspaceRole.VIEWER, WorkspaceRole.MEMBER, WorkspaceRole.ADMIN)


def normalize_rbac_grants(raw: Any) -> list[dict[str, Any]]:
    """Sanitize and deduplicate Workspace.settings['rbac_grants'] entries."""
    if not isinstance(raw, list):
        return []
    dedup: dict[tuple[str, int], dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        subject_type = str(item.get("subject_type") or "").strip()
        if subject_type not in VALID_GRANT_SUBJECT_TYPES:
            continue
        raw_sid = item.get("subject_id")
        if not str(raw_sid).isdigit():
            continue
        subject_id = int(raw_sid)
        role_code = str(item.get("role_code") or "").strip()
        if role_code not in VALID_GRANT_ROLES:
            continue
        grant_id = str(item.get("id") or "").strip()[:32] or f"g-{uuid.uuid4().hex[:10]}"
        include_children = bool(item.get("include_children", True)) if subject_type == "dept" else False
        note = str(item.get("note") or "").strip()[:200]
        dedup[(subject_type, subject_id)] = {
            "id": grant_id,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "role_code": role_code,
            "include_children": include_children,
            "note": note,
        }
    return list(dedup.values())


def get_workspace_rbac_grants(workspace: Workspace | int) -> list[dict[str, Any]]:
    if isinstance(workspace, int):
        ws = Workspace.objects.filter(pk=workspace).only("id", "settings").first()
    else:
        ws = workspace
    if not ws or not isinstance(ws.settings, dict):
        return []
    return normalize_rbac_grants(ws.settings.get("rbac_grants"))


def enrich_rbac_grants(grants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach live RBAC Role/Dept display names and matched active user counts."""
    role_ids = [g["subject_id"] for g in grants if g["subject_type"] == "role"]
    dept_ids = [g["subject_id"] for g in grants if g["subject_type"] == "dept"]

    role_map = {r.id: r for r in Role.objects.filter(id__in=role_ids)} if role_ids else {}
    dept_map = (
        {d.id: d for d in Dept.objects.select_related("parent").filter(id__in=dept_ids)}
        if dept_ids
        else {}
    )

    enriched: list[dict[str, Any]] = []
    for g in grants:
        item = dict(g)
        sid = g["subject_id"]
        if g["subject_type"] == "role":
            r = role_map.get(sid)
            is_active = bool(r and r.status)
            item["subject_name"] = r.name if r else f"已删除角色 #{sid}"
            item["subject_key"] = r.key if r else ""
            item["is_active"] = is_active
            item["user_count"] = len(resolve_users_by_role_ids([sid])) if is_active else 0
        else:
            d = dept_map.get(sid)
            is_active = bool(d and d.status)
            item["subject_name"] = (Dept.get_region_name(d) or d.name) if d else f"已删除部门 #{sid}"
            item["subject_key"] = d.key if d else ""
            item["is_active"] = is_active
            if is_active:
                item["user_count"] = len(
                    resolve_users_by_dept_ids([sid], include_children=bool(g.get("include_children", True)))
                )
            else:
                item["user_count"] = 0
        enriched.append(item)
    return enriched


def _get_user_rbac_context(user) -> tuple[set[int], Optional[int], set[int]]:
    """
    Return (active_role_ids, active_direct_dept_id, active_ancestor_dept_ids_including_self)
    from the single authoritative org_resolver primitives (B3 / R2).
    """
    role_ids = get_user_active_role_ids(user)
    direct_dept_id, ancestor_dept_ids = get_user_active_dept_context(user)
    return role_ids, direct_dept_id, ancestor_dept_ids


def resolve_workspace_effective_user_ids(workspace_id: int) -> set[int]:
    """
    Single authoritative reverse resolver: return all active user IDs who belong to
    `workspace_id` via direct WorkspaceMember or active `rbac_grants` (strict dual of
    `resolve_user_workspace_role`).
    """
    ids = set(
        WorkspaceMember.objects.filter(workspace_id=workspace_id, user__is_active=True).values_list(
            "user_id", flat=True
        )
    )
    for grant in get_workspace_rbac_grants(workspace_id):
        if grant["subject_type"] == "dept":
            for u in resolve_users_by_dept_ids(
                [grant["subject_id"]], include_children=bool(grant.get("include_children", True))
            ):
                ids.add(u.id)
        elif grant["subject_type"] == "role":
            for u in resolve_users_by_role_ids([grant["subject_id"]]):
                ids.add(u.id)
    return ids


def _match_grants_best_role(
    grants: list[dict[str, Any]],
    role_ids: set[int],
    direct_dept_id: Optional[int],
    ancestor_dept_ids: set[int],
) -> tuple[Optional[str], Optional[str]]:
    best_role: Optional[str] = None
    best_rank = 0
    best_source: Optional[str] = None
    for g in grants:
        matched = False
        src = None
        if g["subject_type"] == "role" and g["subject_id"] in role_ids:
            matched = True
            src = "rbac_role"
        elif g["subject_type"] == "dept" and direct_dept_id:
            if g.get("include_children", True):
                matched = g["subject_id"] in ancestor_dept_ids
            else:
                matched = g["subject_id"] == direct_dept_id
            src = "rbac_dept"
        if matched:
            rank = WORKSPACE_ROLE_RANK.get(g["role_code"], 0)
            if rank > best_rank:
                best_rank = rank
                best_role = g["role_code"]
                best_source = src
    return best_role, best_source


def _resolve_user_workspace_roles_core(
    user, workspace_id: Optional[int] = None
) -> dict[int, dict[str, Any]]:
    """
    Single authoritative workspace role resolution engine (direct + RBAC role/dept grants).
    - When `workspace_id` is provided, scopes queries to that single workspace (O(1) queries).
    - When `workspace_id` is None, resolves all accessible workspaces for `user`.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return {}
    ak = getattr(user, "_bubusentry_api_key", None)
    if ak is not None:
        if not getattr(ak, "is_active", True):
            return {}
        ak_ws_id = int(ak.workspace_id)
        if workspace_id is not None and int(workspace_id) != ak_ws_id:
            return {}
        return {ak_ws_id: {"role_code": ak.workspace_role, "source": "api_key"}}
    if not getattr(user, "is_active", False):
        return {}
    from .permissions import is_effective_superuser

    if is_effective_superuser(user):
        if workspace_id is not None:
            return {int(workspace_id): {"role_code": WorkspaceRole.OWNER, "source": "superuser"}}
        return {
            ws_id: {"role_code": WorkspaceRole.OWNER, "source": "superuser"}
            for ws_id in Workspace.objects.values_list("id", flat=True)
        }

    result: dict[int, dict[str, Any]] = {}
    member_qs = WorkspaceMember.objects.filter(user=user)
    if workspace_id is not None:
        member_qs = member_qs.filter(workspace_id=int(workspace_id))
    for ws_id, role_code in member_qs.values_list("workspace_id", "role_code"):
        result[ws_id] = {"role_code": role_code, "source": "direct"}

    ws_qs = Workspace.objects.only("id", "settings")
    if workspace_id is not None:
        ws_qs = ws_qs.filter(pk=int(workspace_id))

    ws_grants_pairs: list[tuple[int, list[dict[str, Any]]]] = []
    for ws in ws_qs:
        grants = get_workspace_rbac_grants(ws)
        if grants:
            ws_grants_pairs.append((ws.id, grants))

    if ws_grants_pairs:
        role_ids, direct_dept_id, ancestor_dept_ids = _get_user_rbac_context(user)
        if role_ids or direct_dept_id:
            for ws_id, grants in ws_grants_pairs:
                grant_role, grant_src = _match_grants_best_role(
                    grants, role_ids, direct_dept_id, ancestor_dept_ids
                )
                if not grant_role:
                    continue
                curr = result.get(ws_id)
                curr_rank = WORKSPACE_ROLE_RANK.get(curr["role_code"], 0) if curr else 0
                if WORKSPACE_ROLE_RANK.get(grant_role, 0) > curr_rank:
                    result[ws_id] = {"role_code": grant_role, "source": grant_src}

    return result


def resolve_user_workspace_roles_map(user) -> dict[int, dict[str, Any]]:
    """Return `{workspace_id: {'role_code': ..., 'source': ...}}` for all accessible workspaces."""
    return _resolve_user_workspace_roles_core(user, workspace_id=None)


def resolve_user_workspace_role(user, workspace_id: int) -> Optional[str]:
    """Compute user's highest effective WorkspaceRole in `workspace_id` (direct + RBAC grants)."""
    entry = _resolve_user_workspace_roles_core(user, workspace_id=int(workspace_id)).get(int(workspace_id))
    return entry["role_code"] if entry else None
