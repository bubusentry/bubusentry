"""
Unified Organization & RBAC Resolver bridging core.system (Users / Dept / Role)
with BubuSentry Workspace / Team / OnCall / Escalation / Routing targets.
"""
from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404

from core.system.models import Dept, Role

from .models import Team, TeamMember

User = get_user_model()


def _clean_int_ids(values: list | None) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for v in values or []:
        if str(v).isdigit():
            iv = int(v)
            if iv not in seen:
                seen.add(iv)
                result.append(iv)
    return result


def get_active_role_ids(role_ids: list[int] | None) -> list[int]:
    """Return subset of `role_ids` that exist and are currently enabled (`status=True`)."""
    clean = _clean_int_ids(role_ids)
    if not clean:
        return []
    return list(Role.objects.filter(id__in=clean, status=True).values_list("id", flat=True))


def get_user_active_roles(user) -> list[Role]:
    """
    Single authoritative source for a user's currently enabled (`status=True`) org Role objects.
    Reuses Django's prefetch cache when `role` is already prefetched to stay O(1) in list endpoints.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return []
    if getattr(user, "_bubusentry_api_key", None) is not None:
        return []
    if not getattr(user, "is_active", False):
        return []
    if not hasattr(user, "role"):
        return []
    prefetched = getattr(user, "_prefetched_objects_cache", None)
    if isinstance(prefetched, dict) and "role" in prefetched:
        return [r for r in prefetched["role"] if bool(getattr(r, "status", False))]
    return list(user.role.filter(status=True))


def get_user_active_role_names(user) -> list[str]:
    """Return display names of a user's currently enabled (`status=True`) org Roles."""
    return [r.name for r in get_user_active_roles(user)]


def get_user_active_role_ids(user) -> set[int]:
    """Single authoritative source for a user's currently enabled (`status=True`) org Role IDs."""
    return {r.id for r in get_user_active_roles(user)}


def get_user_active_dept_context(user) -> tuple[int | None, set[int]]:
    """
    Single authoritative source for a user's effective org Dept context:
      Returns `(direct_active_dept_id, active_ancestor_dept_ids_including_self)`.

    Semantics (strictly dual to `expand_dept_ids(..., active_only=True)`):
      - If the user's direct dept is disabled (`status=False`), returns `(None, set())`.
      - If the user's direct dept is enabled (`status=True`), walks upward collecting active
        ancestors and stops at the first disabled ancestor. Thus disabling an ancestor revokes
        inherited grants from that ancestor (and above) while preserving independent grants
        explicitly bound to an active descendant department.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return None, set()
    if getattr(user, "_bubusentry_api_key", None) is not None:
        return None, set()
    if not getattr(user, "is_active", False):
        return None, set()
    raw_dept_id = getattr(user, "dept_id", None)
    if not raw_dept_id:
        return None, set()
    dept_meta = {
        row["id"]: (row["parent_id"], bool(row["status"]))
        for row in Dept.objects.values("id", "parent_id", "status")
    }
    direct_dept_id: int | None = None
    ancestor_dept_ids: set[int] = set()
    curr = raw_dept_id
    visited: set[int] = set()
    while curr and curr not in visited:
        visited.add(curr)
        info = dept_meta.get(curr)
        if not info:
            break
        parent_id, is_active = info
        if not is_active:
            if curr == raw_dept_id:
                return None, set()
            break
        if curr == raw_dept_id:
            direct_dept_id = curr
        ancestor_dept_ids.add(curr)
        curr = parent_id
    return direct_dept_id, ancestor_dept_ids


def expand_dept_ids(dept_ids: list[int], include_children: bool = True, active_only: bool = True) -> list[int]:
    """Expand department IDs recursively to include descendant departments (skipping disabled branches by default, B3)."""
    clean = _clean_int_ids(dept_ids)
    if not clean:
        return []
    qs = Dept.objects.filter(status=True) if active_only else Dept.objects.all()
    all_depts = list(qs.values("id", "parent"))
    valid_ids = {d["id"] for d in all_depts}
    seed = [did for did in clean if did in valid_ids]
    if not seed:
        return []
    if not include_children:
        return seed
    expanded: set[int] = set()
    for did in seed:
        expanded.update(Dept.recursion_all_dept(did, dept_all_list=all_depts, dept_list=[did]))
    return list(expanded)


def resolve_users_by_dept_ids(dept_ids: list[int], include_children: bool = True) -> list:
    """Resolve active Users belonging to any of the given active RBAC Dept IDs (recursively)."""
    expanded = expand_dept_ids(dept_ids, include_children=include_children, active_only=True)
    if not expanded:
        return []
    return list(User.objects.filter(is_active=True, dept_id__in=expanded).order_by("id"))


def resolve_users_by_role_ids(role_ids: list[int], active_only: bool = True) -> list:
    """
    Resolve active Users having any of the given RBAC Role IDs.
    When `active_only=True`, the same Role row MUST match both target ID and `status=True`
    (resolved via `get_active_role_ids` first to prevent M2M double-JOIN cross-row matching).
    """
    target_ids = get_active_role_ids(role_ids) if active_only else _clean_int_ids(role_ids)
    if not target_ids:
        return []
    return list(User.objects.filter(is_active=True, role__id__in=target_ids).distinct().order_by("id"))


def resolve_team_effective_users(team: Team) -> list:
    """
    Resolve effective Users for a Team:
      1. Explicit TeamMembers (leaders prioritized first)
      2. Users synced from `team.linked_dept_ids` (recursive sub-depts)
      3. Users synced from `team.linked_role_ids`
    """
    users: list = []
    seen_ids: set[int] = set()

    for tm in (
        TeamMember.objects.select_related("user")
        .filter(team=team, user__is_active=True)
        .order_by("-is_leader", "id")
    ):
        if tm.user_id not in seen_ids:
            seen_ids.add(tm.user_id)
            users.append(tm.user)

    for u in resolve_users_by_dept_ids(team.linked_dept_ids or []):
        if u.id not in seen_ids:
            seen_ids.add(u.id)
            users.append(u)

    for u in resolve_users_by_role_ids(team.linked_role_ids or []):
        if u.id not in seen_ids:
            seen_ids.add(u.id)
            users.append(u)

    return users


def get_dept_name_map(dept_ids: list[int]) -> dict[int, dict[str, Any]]:
    clean = _clean_int_ids(dept_ids)
    if not clean:
        return {}
    depts = Dept.objects.select_related("parent").filter(id__in=clean)
    return {
        d.id: {"id": d.id, "name": d.name, "full_name": Dept.get_region_name(d) or d.name}
        for d in depts
    }


def get_role_name_map(role_ids: list[int]) -> dict[int, dict[str, Any]]:
    clean = _clean_int_ids(role_ids)
    if not clean:
        return {}
    roles = Role.objects.filter(id__in=clean)
    return {r.id: {"id": r.id, "name": r.name, "key": r.key} for r in roles}


def build_org_directory(
    workspace_id: int | None = None,
    *,
    include_contacts: bool = True,
    allowed_user_ids: set[int] | None = None,
) -> dict[str, Any]:
    """
    Build unified RBAC + Workspace organization directory (B2 scoped):
      - `depts`: active RBAC Depts with parent, full_name, user_count, and reverse `linked_teams`
      - `roles`: active RBAC Roles with key, user_count, and reverse `linked_teams`
      - `users`: active Users (optionally filtered to `allowed_user_ids` and with contacts stripped for non-superusers)
      - `teams`: Workspace Teams (when workspace_id provided) with effective member info
    """
    teams_qs = Team.objects.select_related("workspace").all()
    if workspace_id:
        teams_qs = teams_qs.filter(workspace_id=workspace_id)
    teams_list = list(teams_qs.order_by("name"))

    # Reverse index: dept_id / role_id -> linked BubuSentry Teams
    dept_teams_map: dict[int, list[dict[str, Any]]] = {}
    role_teams_map: dict[int, list[dict[str, Any]]] = {}
    for tm in teams_list:
        brief = {
            "id": tm.id,
            "name": tm.name,
            "workspace_id": tm.workspace_id,
            "workspace_name": tm.workspace.name,
        }
        for did in _clean_int_ids(tm.linked_dept_ids):
            dept_teams_map.setdefault(did, []).append(brief)
        for rid in _clean_int_ids(tm.linked_role_ids):
            role_teams_map.setdefault(rid, []).append(brief)

    users_qs = User.objects.select_related("dept").prefetch_related("role").filter(is_active=True).order_by("id")
    if allowed_user_ids is not None:
        users_qs = users_qs.filter(id__in=allowed_user_ids)
    dept_user_counts: dict[int, int] = {}
    role_user_counts: dict[int, int] = {}
    users_data: list[dict[str, Any]] = []

    for u in users_qs:
        r_list = get_user_active_roles(u)
        r_ids = [r.id for r in r_list]
        r_names = [r.name for r in r_list]
        if u.dept_id:
            dept_user_counts[u.dept_id] = dept_user_counts.get(u.dept_id, 0) + 1
        for rid in r_ids:
            role_user_counts[rid] = role_user_counts.get(rid, 0) + 1
        entry = {
            "id": u.id,
            "username": u.username,
            "name": getattr(u, "name", "") or u.username,
            "dept_id": u.dept_id,
            "dept_name": u.dept.name if u.dept and getattr(u.dept, "status", True) else "",
            "role_ids": r_ids,
            "role_names": r_names,
        }
        if include_contacts:
            entry["email"] = getattr(u, "email", "") or ""
            entry["mobile"] = getattr(u, "mobile", "") or ""
        users_data.append(entry)

    all_depts_raw = list(Dept.objects.filter(status=True).values("id", "parent"))
    depts_data = []
    for d in Dept.objects.select_related("parent").filter(status=True).order_by("sort", "id"):
        sub_ids = Dept.recursion_all_dept(d.id, dept_all_list=all_depts_raw, dept_list=[d.id])
        recursive_count = sum(dept_user_counts.get(sid, 0) for sid in sub_ids)
        depts_data.append(
            {
                "id": d.id,
                "name": d.name,
                "key": d.key or "",
                "parent": d.parent_id,
                "full_name": Dept.get_region_name(d) or d.name,
                "user_count": recursive_count,
                "linked_teams": dept_teams_map.get(d.id, []),
            }
        )

    roles_data = [
        {
            "id": r.id,
            "name": r.name,
            "key": r.key,
            "user_count": role_user_counts.get(r.id, 0),
            "linked_teams": role_teams_map.get(r.id, []),
        }
        for r in Role.objects.filter(status=True).order_by("sort", "id")
    ]

    teams_data = [
        {
            "id": tm.id,
            "workspace_id": tm.workspace_id,
            "name": tm.name,
            "linked_dept_ids": _clean_int_ids(tm.linked_dept_ids),
            "linked_role_ids": _clean_int_ids(tm.linked_role_ids),
            "effective_user_ids": [u.id for u in resolve_team_effective_users(tm)],
        }
        for tm in teams_list
    ]

    return {
        "depts": depts_data,
        "roles": roles_data,
        "users": users_data,
        "teams": teams_data,
    }


def serialize_org_subject_members(
    subject_type: str,
    subject_id: int,
    *,
    include_contacts: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    """Serialize active members of a platform RBAC Dept (recursive) or Role."""
    if subject_type == "dept":
        dept = get_object_or_404(Dept, pk=subject_id)
        subject_name = Dept.get_region_name(dept) or dept.name
        expanded_ids = expand_dept_ids([dept.id], include_children=True, active_only=True)
        users_qs = (
            User.objects.select_related("dept")
            .prefetch_related("role")
            .filter(is_active=True, dept_id__in=expanded_ids)
            .order_by("id")
        )
        dept_path_cache: dict[int, str] = {}
        rows: list[dict[str, Any]] = []
        for u in users_qs:
            d_name = ""
            if u.dept_id:
                if u.dept_id not in dept_path_cache:
                    dept_path_cache[u.dept_id] = Dept.get_region_name(u.dept) or u.dept.name
                d_name = dept_path_cache[u.dept_id]
            row: dict[str, Any] = {
                "id": u.id,
                "username": u.username,
                "name": getattr(u, "name", "") or u.username,
                "dept_id": u.dept_id,
                "dept_name": d_name,
                "is_direct": u.dept_id == dept.id,
                "is_superuser": bool(u.is_superuser),
                "role_names": get_user_active_role_names(u),
            }
            if include_contacts:
                row["email"] = getattr(u, "email", "") or ""
                row["mobile"] = getattr(u, "mobile", "") or ""
            rows.append(row)
        rows.sort(key=lambda item: (not item["is_direct"], item["id"]))
        return subject_name, rows

    role = get_object_or_404(Role, pk=subject_id)
    active_users = resolve_users_by_role_ids([role.id])
    if not active_users:
        return role.name, []
    users_qs = (
        User.objects.select_related("dept")
        .prefetch_related("role")
        .filter(id__in=[u.id for u in active_users])
        .order_by("id")
    )
    rows = []
    for u in users_qs:
        row = {
            "id": u.id,
            "username": u.username,
            "name": getattr(u, "name", "") or u.username,
            "dept_id": u.dept_id,
            "dept_name": (Dept.get_region_name(u.dept) or u.dept.name) if u.dept else "",
            "is_direct": True,
            "is_superuser": bool(u.is_superuser),
            "role_names": get_user_active_role_names(u),
        }
        if include_contacts:
            row["email"] = getattr(u, "email", "") or ""
            row["mobile"] = getattr(u, "mobile", "") or ""
        rows.append(row)
    return role.name, rows
