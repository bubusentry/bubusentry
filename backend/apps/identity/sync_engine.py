"""Enterprise Directory Sync Engine:
- Topologically syncs external departments into `core.system.Dept` via `ExternalDeptMapping`
- Matches / creates / updates `core.system.Users` via configurable `match_priority`
- Automatically populates `UserNotificationProfile` (`wecom_userid` / `feishu_userid` / `dingtalk_userid`)
- Supports Dry-Run diff preview without touching DB, and safe departed-user handling (never physically deletes)
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.notifications.models import UserNotificationProfile
from core.system.models import Dept, Role

from .models import (
    DepartedUserPolicy,
    ExternalDeptMapping,
    ExternalUserMapping,
    IdentityProvider,
    IdentitySyncRun,
    IdentitySyncStatus,
    IdentitySyncTriggerMode,
)
from .plugins.base import ExternalDept, ExternalUser, IdentitySyncData
from .plugins.registry import identity_plugin_registry

logger = logging.getLogger(__name__)
Users = get_user_model()

def _resolve_valid_identity_provider(raw_field: str) -> str:
    """
    Resolve a directory-sync identity target (legacy `*_userid` alias or registered plugin `identity_provider`)
    dynamically against all registered notification plugins (AGENTS.md Rule 11).
    """
    raw = str(raw_field or "").strip()
    if not raw:
        return ""
    from apps.notifications.models import LEGACY_COLUMN_TO_PROVIDER, normalize_identity_provider
    from apps.notifications.plugins.registry import channel_plugin_registry

    prov = LEGACY_COLUMN_TO_PROVIDER.get(raw) or normalize_identity_provider(raw)
    if not prov:
        return ""
    registered = {item["provider"] for item in channel_plugin_registry.list_identity_providers()}
    if prov in registered or prov in LEGACY_COLUMN_TO_PROVIDER.values():
        return prov
    return ""


def resolve_im_profile_field(provider: IdentityProvider, plugin, decrypted_config: dict[str, Any]) -> str:
    override = _resolve_valid_identity_provider(str((decrypted_config or {}).get("im_profile_field_override") or ""))
    if override:
        return override
    return _resolve_valid_identity_provider(str(getattr(plugin, "im_profile_field", "") or ""))


def _toposort_departments(depts: list[ExternalDept]) -> list[ExternalDept]:
    by_id = {d.external_id: d for d in depts if d.external_id}
    ordered: list[ExternalDept] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(ext_id: str):
        if ext_id in visited or ext_id in visiting:
            return
        visiting.add(ext_id)
        dept = by_id[ext_id]
        pid = dept.parent_external_id
        if pid and pid in by_id and pid != ext_id:
            visit(pid)
        visiting.discard(ext_id)
        visited.add(ext_id)
        ordered.append(dept)

    for ext_id in by_id:
        visit(ext_id)
    return ordered


def _make_dept_key(provider_id: int, external_dept_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_]+", "_", external_dept_id).strip("_")
    candidate = f"idp{provider_id}_{safe}"
    if len(candidate) <= 60 and safe:
        return candidate
    digest = hashlib.sha1(f"{provider_id}:{external_dept_id}".encode("utf-8")).hexdigest()[:16]
    return f"idp{provider_id}_{digest}"


def pick_unique_username(ext_user: ExternalUser, provider: IdentityProvider) -> str:
    raw_candidates = [
        (ext_user.username or "").strip(),
        (ext_user.external_id or "").strip(),
        (ext_user.mobile or "").strip(),
    ]
    base = ""
    for c in raw_candidates:
        cleaned = re.sub(r"[^a-zA-Z0-9_.@-]+", "_", c).strip("_")
        if cleaned:
            base = cleaned[:120]
            break
    if not base:
        digest = hashlib.sha1(f"{provider.id}:{ext_user.external_id}".encode("utf-8")).hexdigest()[:10]
        base = f"user_{digest}"

    if not Users.objects.filter(username=base).exists():
        return base
    for i in range(1, 50):
        cand = f"{base}_{i}"[:145]
        if not Users.objects.filter(username=cand).exists():
            return cand
    digest = hashlib.sha1(f"{provider.id}:{ext_user.external_id}:{timezone.now().timestamp()}".encode()).hexdigest()[:8]
    return f"{base[:120]}_{digest}"


def _match_existing_user(
    provider: IdentityProvider,
    ext_user: ExternalUser,
    im_field: str,
    existing_mappings: dict[str, ExternalUserMapping],
) -> tuple[Any | None, str]:
    """Return `(user, match_reason)` or `(None, '')` according to provider.match_priority."""
    mapping = existing_mappings.get(ext_user.external_id)
    if mapping and mapping.user_id:
        return mapping.user, "mapping"

    priorities = provider.match_priority or ["external_uid", "mobile", "email"]
    for rule in priorities:
        if rule == "external_uid":
            if im_field:
                from apps.notifications.models import find_users_by_external_identity

                matched_users = find_users_by_external_identity(im_field, ext_user.external_id)
                if len(matched_users) == 1 and matched_users[0]:
                    return matched_users[0], f"im_profile:{im_field}"
            if ext_user.username:
                u = Users.objects.filter(username=ext_user.username).first()
                if u:
                    return u, "username"
        elif rule == "mobile" and ext_user.mobile:
            matches = list(Users.objects.filter(mobile=ext_user.mobile)[:2])
            if len(matches) == 1:
                return matches[0], "mobile"
        elif rule == "email" and ext_user.email:
            matches = list(Users.objects.filter(email__iexact=ext_user.email)[:2])
            if len(matches) == 1:
                return matches[0], "email"
    return None, ""


def sync_user_im_profile(user, im_field: str, external_user_id: str) -> None:
    if not user or not im_field or not external_user_id:
        return
    provider = _resolve_valid_identity_provider(im_field)
    clean_uid = external_user_id.strip()
    if not provider or not clean_uid:
        return
    from apps.notifications.models import ExternalIdentityConflictError, sync_user_external_identities

    try:
        sync_user_external_identities(user, updates={provider: clean_uid})
    except ExternalIdentityConflictError as exc:
        logger.warning(
            "Skipping duplicate %s=%s sync binding for user #%s (%s)",
            provider,
            clean_uid,
            user.id,
            exc,
        )


def run_directory_sync(
    provider: IdentityProvider,
    *,
    dry_run: bool = False,
    triggered_by=None,
    trigger_mode: str | None = None,
    mock_data: IdentitySyncData | None = None,
) -> IdentitySyncRun:
    """Execute (or Dry-Run preview) directory sync for an IdentityProvider."""
    mode = trigger_mode or (IdentitySyncTriggerMode.DRY_RUN if dry_run else IdentitySyncTriggerMode.MANUAL)
    run = IdentitySyncRun.objects.create(
        provider=provider,
        trigger_mode=mode,
        status=IdentitySyncStatus.RUNNING,
        triggered_by=triggered_by if getattr(triggered_by, "is_authenticated", False) else None,
    )

    try:
        plugin = identity_plugin_registry.get(provider.plugin_type)
        decrypted_cfg = provider.get_decrypted_config()
        im_field = resolve_im_profile_field(provider, plugin, decrypted_cfg)

        sync_data = mock_data if mock_data is not None else plugin.fetch_directory(decrypted_cfg)
        sorted_depts = _toposort_departments(sync_data.departments)
        ext_users = [u for u in sync_data.users if u.external_id]

        existing_dept_map: dict[str, ExternalDeptMapping] = {
            m.external_dept_id: m
            for m in ExternalDeptMapping.objects.select_related("dept").filter(provider=provider)
        }
        existing_user_map: dict[str, ExternalUserMapping] = {
            m.external_user_id: m
            for m in ExternalUserMapping.objects.select_related("user").filter(provider=provider)
        }

        depts_to_create: list[dict[str, Any]] = []
        depts_to_update: list[dict[str, Any]] = []
        users_to_create: list[dict[str, Any]] = []
        users_to_match: list[dict[str, Any]] = []
        users_to_update: list[dict[str, Any]] = []
        users_departed: list[dict[str, Any]] = []
        warnings = list(sync_data.warnings or [])

        # Plan department changes
        for ext_dept in sorted_depts:
            m = existing_dept_map.get(ext_dept.external_id)
            if m is None:
                depts_to_create.append(
                    {
                        "external_id": ext_dept.external_id,
                        "name": ext_dept.name,
                        "parent_external_id": ext_dept.parent_external_id,
                    }
                )
            elif m.dept.name != ext_dept.name or m.external_parent_id != ext_dept.parent_external_id:
                depts_to_update.append(
                    {
                        "external_id": ext_dept.external_id,
                        "dept_id": m.dept_id,
                        "old_name": m.dept.name,
                        "new_name": ext_dept.name,
                    }
                )

        seen_ext_user_ids: set[str] = set()
        planned_user_actions: list[tuple[ExternalUser, Any | None, str]] = []
        for ext_u in ext_users:
            seen_ext_user_ids.add(ext_u.external_id)
            matched_user, reason = _match_existing_user(provider, ext_u, im_field, existing_user_map)
            planned_user_actions.append((ext_u, matched_user, reason))
            if matched_user is None:
                if provider.auto_create_users:
                    users_to_create.append(
                        {
                            "external_id": ext_u.external_id,
                            "name": ext_u.name,
                            "mobile": ext_u.mobile,
                            "email": ext_u.email,
                            "im_field": im_field,
                        }
                    )
            else:
                if reason != "mapping":
                    users_to_match.append(
                        {
                            "external_id": ext_u.external_id,
                            "user_id": matched_user.id,
                            "username": matched_user.username,
                            "name": ext_u.name,
                            "reason": reason,
                        }
                    )
                if provider.auto_update_users:
                    users_to_update.append(
                        {
                            "external_id": ext_u.external_id,
                            "user_id": matched_user.id,
                            "username": matched_user.username,
                            "name": ext_u.name,
                            "active": ext_u.active,
                        }
                    )

        # Departed users: previously mapped in this provider, now missing or marked inactive
        departed_mappings: list[ExternalUserMapping] = []
        for ext_uid, mapping in existing_user_map.items():
            if ext_uid not in seen_ext_user_ids:
                departed_mappings.append(mapping)
                users_departed.append(
                    {
                        "external_id": ext_uid,
                        "user_id": mapping.user_id,
                        "username": mapping.user.username,
                        "name": mapping.user.name,
                        "will_disable": (
                            provider.departed_user_policy == DepartedUserPolicy.DISABLE
                            and not mapping.user.is_superuser
                        ),
                    }
                )

        stats = {
            "source_depts": len(sorted_depts),
            "source_users": len(ext_users),
            "depts_created": len(depts_to_create),
            "depts_updated": len(depts_to_update),
            "users_created": len(users_to_create),
            "users_matched": len(users_to_match),
            "users_updated": len(users_to_update),
            "users_departed": len(users_departed),
            "im_profile_field": im_field,
            "dry_run": dry_run,
        }
        diff_preview = {
            "depts_to_create": depts_to_create[:100],
            "depts_to_update": depts_to_update[:100],
            "users_to_create": users_to_create[:100],
            "users_to_match": users_to_match[:100],
            "users_to_update": users_to_update[:100],
            "users_departed": users_departed[:100],
        }

        if not dry_run:
            with transaction.atomic():
                # 1. Optional anchor root department
                anchor_dept = None
                root_name = (provider.root_dept_name or "").strip()
                if root_name:
                    anchor_key = f"idp{provider.id}_root"
                    anchor_dept, _ = Dept.objects.get_or_create(
                        key=anchor_key,
                        defaults={"name": root_name, "parent": None, "status": True, "sort": 1},
                    )
                    if anchor_dept.name != root_name:
                        anchor_dept.name = root_name
                        anchor_dept.save(update_fields=["name"])

                # 2. Sync Departments in topological order
                ext_id_to_dept: dict[str, Dept] = {}
                for ext_dept in sorted_depts:
                    parent_dept = (
                        ext_id_to_dept.get(ext_dept.parent_external_id)
                        if ext_dept.parent_external_id
                        else anchor_dept
                    )
                    if parent_dept is None and ext_dept.parent_external_id:
                        existing_parent = existing_dept_map.get(ext_dept.parent_external_id)
                        parent_dept = existing_parent.dept if existing_parent else anchor_dept

                    mapping = existing_dept_map.get(ext_dept.external_id)
                    if mapping:
                        dept = mapping.dept
                        dept.name = ext_dept.name[:64]
                        dept.parent = parent_dept
                        dept.sort = ext_dept.sort or 1
                        dept.status = True
                        dept.save(update_fields=["name", "parent", "sort", "status"])
                        mapping.external_parent_id = ext_dept.parent_external_id
                        mapping.raw_name = ext_dept.name[:128]
                        mapping.save(update_fields=["external_parent_id", "raw_name", "synced_at"])
                    else:
                        dept_key = _make_dept_key(provider.id, ext_dept.external_id)
                        dept = Dept.objects.create(
                            name=ext_dept.name[:64],
                            key=dept_key,
                            parent=parent_dept,
                            sort=ext_dept.sort or 1,
                            status=True,
                        )
                        ExternalDeptMapping.objects.create(
                            provider=provider,
                            external_dept_id=ext_dept.external_id,
                            external_parent_id=ext_dept.parent_external_id,
                            raw_name=ext_dept.name[:128],
                            dept=dept,
                        )
                    ext_id_to_dept[ext_dept.external_id] = dept

                default_roles = (
                    list(Role.objects.filter(id__in=provider.default_role_ids, status=True))
                    if provider.default_role_ids
                    else []
                )

                # 3. Sync Users + UserNotificationProfile
                for ext_u, matched_user, _reason in planned_user_actions:
                    primary_dept = None
                    for did in ext_u.dept_external_ids:
                        if did in ext_id_to_dept:
                            primary_dept = ext_id_to_dept[did]
                            break
                    if primary_dept is None and anchor_dept is not None:
                        primary_dept = anchor_dept

                    user_obj = matched_user
                    if user_obj is None:
                        if not provider.auto_create_users:
                            continue
                        username = pick_unique_username(ext_u, provider)
                        user_obj = Users(
                            username=username,
                            name=(ext_u.name or username)[:40],
                            mobile=ext_u.mobile[:255] if ext_u.mobile else "",
                            email=ext_u.email[:255] if ext_u.email else "",
                            avatar=ext_u.avatar[:255] if ext_u.avatar else "",
                            dept=primary_dept,
                            is_active=ext_u.active or provider.departed_user_policy != DepartedUserPolicy.DISABLE,
                            pwd_change_count=1,
                        )
                        user_obj.set_unusable_password()
                        user_obj.save()
                        if primary_dept:
                            user_obj.dept_belong_id = primary_dept.id
                            user_obj.save(update_fields=["dept_belong_id"])
                        if default_roles:
                            user_obj.role.add(*default_roles)
                    elif provider.auto_update_users:
                        dirty_fields: list[str] = []
                        if ext_u.name and user_obj.name != ext_u.name[:40]:
                            user_obj.name = ext_u.name[:40]
                            dirty_fields.append("name")
                        if ext_u.mobile and user_obj.mobile != ext_u.mobile[:255]:
                            user_obj.mobile = ext_u.mobile[:255]
                            dirty_fields.append("mobile")
                        if ext_u.email and user_obj.email != ext_u.email[:255]:
                            user_obj.email = ext_u.email[:255]
                            dirty_fields.append("email")
                        if ext_u.avatar and user_obj.avatar != ext_u.avatar[:255]:
                            user_obj.avatar = ext_u.avatar[:255]
                            dirty_fields.append("avatar")
                        if primary_dept is not None and user_obj.dept_id != primary_dept.id:
                            user_obj.dept = primary_dept
                            user_obj.dept_belong_id = primary_dept.id
                            dirty_fields.extend(["dept", "dept_belong_id"])
                        if not ext_u.active and provider.departed_user_policy == DepartedUserPolicy.DISABLE and not user_obj.is_superuser:
                            if user_obj.is_active:
                                user_obj.is_active = False
                                dirty_fields.append("is_active")
                        elif ext_u.active and not user_obj.is_active:
                            # Reactivate if previously disabled by departed sync
                            prev_m = existing_user_map.get(ext_u.external_id)
                            if prev_m and prev_m.is_departed:
                                user_obj.is_active = True
                                dirty_fields.append("is_active")
                        if dirty_fields:
                            user_obj.save(update_fields=list(dict.fromkeys(dirty_fields)))

                    if user_obj is not None:
                        ExternalUserMapping.objects.update_or_create(
                            provider=provider,
                            external_user_id=ext_u.external_id,
                            defaults={
                                "user": user_obj,
                                "union_id": ext_u.union_id[:255],
                                "is_departed": not ext_u.active,
                                "raw_meta": {
                                    "title": ext_u.title,
                                    "dept_external_ids": ext_u.dept_external_ids,
                                },
                            },
                        )
                        sync_user_im_profile(user_obj, im_field, ext_u.external_id)

                # 4. Handle departed users safely (never physically delete)
                for dep_m in departed_mappings:
                    dep_m.is_departed = True
                    dep_m.save(update_fields=["is_departed", "synced_at"])
                    if (
                        provider.departed_user_policy == DepartedUserPolicy.DISABLE
                        and not dep_m.user.is_superuser
                        and dep_m.user.is_active
                    ):
                        dep_m.user.is_active = False
                        dep_m.user.save(update_fields=["is_active"])

        now = timezone.now()
        run.status = IdentitySyncStatus.SUCCEEDED
        run.stats_json = stats
        run.diff_preview_json = diff_preview
        run.warnings_json = warnings
        run.finished_at = now
        run.save(
            update_fields=[
                "status",
                "stats_json",
                "diff_preview_json",
                "warnings_json",
                "finished_at",
            ]
        )

        if not dry_run:
            provider.last_sync_at = now
            provider.last_sync_status = IdentitySyncStatus.SUCCEEDED
            provider.last_sync_summary = stats
            provider.save(update_fields=["last_sync_at", "last_sync_status", "last_sync_summary", "updated_at"])

    except Exception as exc:
        logger.exception("Directory sync failed for provider %s", provider.id)
        now = timezone.now()
        run.status = IdentitySyncStatus.FAILED
        run.error_message = str(exc)
        run.finished_at = now
        run.save(update_fields=["status", "error_message", "finished_at"])
        if not dry_run:
            provider.last_sync_at = now
            provider.last_sync_status = IdentitySyncStatus.FAILED
            provider.last_sync_summary = {"error": str(exc)[:300]}
            provider.save(update_fields=["last_sync_at", "last_sync_status", "last_sync_summary", "updated_at"])

    return run
