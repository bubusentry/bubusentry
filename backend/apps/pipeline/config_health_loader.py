"""Batched O(1) loaders & helpers for Workspace Configuration Health Check (S20-02)."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from django.contrib.auth import get_user_model
from django.db.models import Count, Max, Q

from apps.alerts.models import RawEvent, RawEventStatus
from apps.integrations.models import Integration
from apps.notifications.models import (
    LEGACY_IDENTITY_COLUMN_MAP,
    NotificationChannel,
    UserExternalIdentity,
    UserNotificationProfile,
)
from apps.workspace.models import Team, TeamMember
from core.system.models import Dept, Role

User = get_user_model()

MAX_CHANNEL_NAMES = 3


def clean_int_ids(raw: list | None) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for item in raw or []:
        if str(item).isdigit():
            val = int(item)
            if val not in seen:
                seen.add(val)
                out.append(val)
    return out


def user_display_name(user) -> str:
    if not user:
        return ""
    return (getattr(user, "name", "") or "").strip() or (getattr(user, "username", "") or "").strip() or f"#{user.id}"


def make_health_issue(
    *,
    check: str,
    domain: str,
    severity: str,
    code: str,
    resource_type: str,
    resource_id: int,
    resource_name: str,
    route_path: str,
    route_query: dict[str, str] | None = None,
    details: dict[str, Any] | None = None,
    message: str = "",
) -> dict[str, Any]:
    return {
        "id": f"{code}:{resource_type}:{resource_id}",
        "check": check,
        "domain": domain,
        "severity": severity,
        "code": code,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "resource_name": resource_name,
        "route_path": route_path,
        "route_query": dict(route_query or {}),
        "details": dict(details or {}),
        "message": message,
    }


class BatchOrgResolver:
    """O(1) batched resolver mirroring `apps.workspace.org_resolver` active user semantics."""

    def __init__(
        self,
        *,
        workspace_id: int,
        team_ids: set[int],
        dept_ids: set[int],
        role_ids: set[int],
        direct_user_ids: set[int],
    ) -> None:
        self.teams_by_id: dict[int, Team] = {}
        self._team_member_uids: dict[int, set[int]] = defaultdict(set)
        self._dept_children: dict[int | None, list[int]] = defaultdict(list)
        self._active_dept_ids: set[int] = set()
        self._dept_active_uids: dict[int, set[int]] = defaultdict(set)
        self._active_role_ids: set[int] = set()
        self._role_active_uids: dict[int, set[int]] = defaultdict(set)
        self.users_by_id: dict[int, Any] = {}

        all_dept_seeds = set(dept_ids)
        all_role_seeds = set(role_ids)

        if team_ids:
            for team in Team.objects.filter(workspace_id=workspace_id, id__in=team_ids):
                self.teams_by_id[team.id] = team
                all_dept_seeds.update(clean_int_ids(team.linked_dept_ids))
                all_role_seeds.update(clean_int_ids(team.linked_role_ids))

            if self.teams_by_id:
                for tid, uid in TeamMember.objects.filter(
                    team_id__in=list(self.teams_by_id.keys()),
                    user__is_active=True,
                ).values_list("team_id", "user_id"):
                    self._team_member_uids[tid].add(uid)

        if all_dept_seeds:
            for row in Dept.objects.filter(status=True).values("id", "parent_id"):
                did = row["id"]
                self._active_dept_ids.add(did)
                self._dept_children[row["parent_id"]].append(did)
            all_expanded_depts = self._expand_depts(all_dept_seeds)
            if all_expanded_depts:
                for did, uid in User.objects.filter(
                    is_active=True, dept_id__in=list(all_expanded_depts)
                ).values_list("dept_id", "id"):
                    self._dept_active_uids[did].add(uid)

        if all_role_seeds:
            self._active_role_ids = set(
                Role.objects.filter(id__in=list(all_role_seeds), status=True).values_list("id", flat=True)
            )
            if self._active_role_ids:
                for rid, uid in User.objects.filter(
                    is_active=True, role__id__in=list(self._active_role_ids)
                ).values_list("role__id", "id"):
                    self._role_active_uids[rid].add(uid)

        all_uids_to_load: set[int] = set(direct_user_ids)
        for s in self._team_member_uids.values():
            all_uids_to_load.update(s)
        for s in self._dept_active_uids.values():
            all_uids_to_load.update(s)
        for s in self._role_active_uids.values():
            all_uids_to_load.update(s)

        if all_uids_to_load:
            for u in User.objects.filter(id__in=list(all_uids_to_load)).only("id", "username", "name", "is_active"):
                self.users_by_id[u.id] = u

    def _expand_depts(self, seed_ids: set[int] | list[int]) -> set[int]:
        expanded: set[int] = set()
        stack = [did for did in seed_ids if did in self._active_dept_ids]
        while stack:
            cur = stack.pop()
            if cur in expanded:
                continue
            expanded.add(cur)
            for child in self._dept_children.get(cur, ()):
                if child not in expanded:
                    stack.append(child)
        return expanded

    def resolve_dept_active_uids(self, dept_ids: list | None) -> set[int]:
        clean = clean_int_ids(dept_ids)
        if not clean:
            return set()
        out: set[int] = set()
        for did in self._expand_depts(clean):
            out.update(self._dept_active_uids.get(did, ()))
        return out

    def resolve_role_active_uids(self, role_ids: list | None) -> set[int]:
        clean = clean_int_ids(role_ids)
        if not clean:
            return set()
        out: set[int] = set()
        for rid in clean:
            if rid in self._active_role_ids:
                out.update(self._role_active_uids.get(rid, ()))
        return out

    def resolve_direct_active_uids(self, user_ids: list | None) -> set[int]:
        out: set[int] = set()
        for uid in clean_int_ids(user_ids):
            u = self.users_by_id.get(uid)
            if u is not None and getattr(u, "is_active", False):
                out.add(uid)
        return out

    def resolve_team_active_uids(self, team_id: int | None) -> set[int]:
        if not team_id or team_id not in self.teams_by_id:
            return set()
        team = self.teams_by_id[team_id]
        out = set(self._team_member_uids.get(team_id, ()))
        out.update(self.resolve_dept_active_uids(team.linked_dept_ids))
        out.update(self.resolve_role_active_uids(team.linked_role_ids))
        return out


def inspect_invalid_channels(
    raw_channel_ids: list | None,
    all_channels_by_id: dict[int, NotificationChannel],
    active_channel_ids: set[int],
) -> tuple[int, list[str]]:
    """Return `(invalid_count, preview_names)` for deleted, disabled, or cross-workspace channel IDs."""
    invalid_ids = [cid for cid in clean_int_ids(raw_channel_ids) if cid not in active_channel_ids]
    if not invalid_ids:
        return 0, []
    names: list[str] = []
    for cid in invalid_ids[:MAX_CHANNEL_NAMES]:
        ch = all_channels_by_id.get(cid)
        names.append(ch.name if ch is not None else f"#{cid}")
    return len(invalid_ids), names


def batch_load_bound_identities(user_ids: set[int], providers: set[str]) -> set[tuple[int, str]]:
    """Return set of `(user_id, provider)` pairs bound in authoritative table or legacy profile columns."""
    if not user_ids or not providers:
        return set()
    bound: set[tuple[int, str]] = set()
    uid_list = list(user_ids)
    prov_list = list(providers)

    for uid, prov, ext_val in UserExternalIdentity.objects.filter(
        user_id__in=uid_list, provider__in=prov_list
    ).values_list("user_id", "provider", "external_user_id"):
        if str(ext_val or "").strip():
            bound.add((uid, prov))

    uids_with_missing = [
        uid for uid in uid_list if any((uid, p) not in bound for p in prov_list)
    ]
    if uids_with_missing:
        for prof in UserNotificationProfile.objects.filter(user_id__in=uids_with_missing).only(
            "user_id", "wecom_userid", "dingtalk_userid", "feishu_userid", "external_identities"
        ):
            ext_map = prof.external_identities if isinstance(prof.external_identities, dict) else {}
            for prov in prov_list:
                if (prof.user_id, prov) in bound:
                    continue
                col = LEGACY_IDENTITY_COLUMN_MAP.get(prov)
                val = str(getattr(prof, col, "") or "").strip() if col else ""
                if not val:
                    val = str(ext_map.get(prov) or "").strip()
                if val:
                    bound.add((prof.user_id, prov))
    return bound


INTEGRATION_FAILURE_WINDOW_HOURS = 24


def check_integrations_health(workspace_id: int, now: datetime) -> tuple[list[dict[str, Any]], int]:
    """
    Check enabled integrations for real 24h `RawEventStatus.FAILED` failures, separating
    payload/mapping parse failures from worker task-recovery/lock exhaustion (S20-H02).
    """
    active_integrations = list(
        Integration.objects.filter(workspace_id=workspace_id, is_active=True)
        .only("id", "name", "adapter_type")
        .order_by("id")
    )
    if not active_integrations:
        return [], 0

    since_24h = now - timedelta(hours=INTEGRATION_FAILURE_WINDOW_HOURS)
    integ_by_id = {i.id: i for i in active_integrations}
    recovery_q = Q(error_msg__startswith="max_recovery_attempts_exceeded") | Q(
        error_msg__startswith="lock_retry_exhausted:"
    )
    fail_rows = (
        RawEvent.objects.filter(
            workspace_id=workspace_id,
            integration_id__in=list(integ_by_id.keys()),
            process_status=RawEventStatus.FAILED,
            received_at__gte=since_24h,
        )
        .values("integration_id")
        .annotate(
            parse_failed_count=Count("id", filter=~recovery_q),
            parse_latest_failed_at=Max("received_at", filter=~recovery_q),
            recovery_failed_count=Count("id", filter=recovery_q),
            recovery_latest_failed_at=Max("received_at", filter=recovery_q),
        )
    )
    found: list[dict[str, Any]] = []
    for row in fail_rows:
        integ = integ_by_id.get(row["integration_id"])
        if integ is None:
            continue
        parse_cnt = int(row.get("parse_failed_count") or 0)
        rec_cnt = int(row.get("recovery_failed_count") or 0)
        parse_latest = row.get("parse_latest_failed_at")
        rec_latest = row.get("recovery_latest_failed_at")
        if parse_cnt > 0:
            found.append(
                make_health_issue(
                    check="integration",
                    domain="integrations",
                    severity="warning",
                    code="integration_recent_failures",
                    resource_type="integration",
                    resource_id=integ.id,
                    resource_name=integ.name,
                    route_path="/bubusentry/integrations",
                    details={
                        "adapter_type": integ.adapter_type,
                        "failed_count_24h": parse_cnt,
                        "latest_failed_at": parse_latest.isoformat() if parse_latest else None,
                        "window_hours": INTEGRATION_FAILURE_WINDOW_HOURS,
                    },
                    message=f"接入源「{integ.name}」近 {INTEGRATION_FAILURE_WINDOW_HOURS} 小时有 {parse_cnt} 条告警事件处理失败。",
                )
            )
        if rec_cnt > 0:
            found.append(
                make_health_issue(
                    check="integration",
                    domain="integrations",
                    severity="warning",
                    code="integration_task_recovery_failures",
                    resource_type="integration",
                    resource_id=integ.id,
                    resource_name=integ.name,
                    route_path="/bubusentry/integrations",
                    details={
                        "adapter_type": integ.adapter_type,
                        "failed_count_24h": rec_cnt,
                        "latest_failed_at": rec_latest.isoformat() if rec_latest else None,
                        "window_hours": INTEGRATION_FAILURE_WINDOW_HOURS,
                    },
                    message=f"接入源「{integ.name}」近 {INTEGRATION_FAILURE_WINDOW_HOURS} 小时有 {rec_cnt} 条异步事件任务恢复重试耗尽。",
                )
            )
    return found, len(active_integrations)
