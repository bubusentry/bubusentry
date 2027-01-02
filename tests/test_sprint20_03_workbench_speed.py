"""Comprehensive test suite for S20-03: Bulk Snooze/Reassign & Saved Filter Views."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.incidents.models import Incident, IncidentStatus, TimelineEventType
from apps.openplatform.models import WorkspaceApiKey
from apps.workspace.models import (
    SavedFilterView,
    SavedViewPageType,
    SavedViewScope,
    Team,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)

User = get_user_model()

BATCH_ACTION_URL = "/api/v1/incidents/batch-action/"
SAVED_VIEWS_URL = "/api/v1/workspaces/saved-views/"


def _make_user(username: str, *, is_active: bool = True):
    u = User.objects.create_user(username=username, password="Password123!", name=f"User {username}")
    if u.is_active != is_active:
        u.is_active = is_active
        u.save(update_fields=["is_active"])
    return u


def _make_workspace(slug: str, owner, *, members=None):
    ws = Workspace.objects.create(name=f"WS {slug}", slug=slug)
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
    for user, role in members or []:
        WorkspaceMember.objects.create(workspace=ws, user=user, role_code=role)
    return ws


def _auth_client(user, ws_id: int) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_X_WORKSPACE_ID=str(ws_id))
    return c


def _make_incident(ws: Workspace, no: str, *, status: str = IncidentStatus.TRIGGERED, assignee=None) -> Incident:
    return Incident.objects.create(
        workspace=ws,
        incident_no=no,
        group_key=f"gk-{no}",
        title=f"Incident {no}",
        severity="P1",
        status=status,
        assignee=assignee,
        triggered_at=timezone.now(),
    )


@pytest.mark.django_db
class TestIncidentBulkSnoozeAndReassign:
    def test_bulk_snooze_skips_resolved_and_links_timeline_and_cards(self):
        owner = _make_user("s2003_sn_owner")
        member = _make_user("s2003_sn_member")
        viewer = _make_user("s2003_sn_viewer")
        ws = _make_workspace(
            "s2003-snooze",
            owner,
            members=[(member, WorkspaceRole.MEMBER), (viewer, WorkspaceRole.VIEWER)],
        )
        ws_other = _make_workspace("s2003-snooze-other", owner)

        inc_trig = _make_incident(ws, "INC-S2003-01", status=IncidentStatus.TRIGGERED)
        inc_ack = _make_incident(ws, "INC-S2003-02", status=IncidentStatus.ACKNOWLEDGED, assignee=member)
        inc_res = _make_incident(ws, "INC-S2003-03", status=IncidentStatus.RESOLVED)
        inc_foreign = _make_incident(ws_other, "INC-S2003-FOREIGN", status=IncidentStatus.TRIGGERED)

        # VIEWER forbidden (403)
        c_viewer = _auth_client(viewer, ws.id)
        assert (
            c_viewer.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "snooze", "minutes": 60},
                format="json",
            ).status_code
            == 403
        )

        # Invalid minutes rejected (400): 0, negative, bool, float, > 10080
        c_member = _auth_client(member, ws.id)
        for bad_minutes in (0, -10, 10081, True, 1.5, "abc"):
            resp_bad = c_member.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "snooze", "minutes": bad_minutes},
                format="json",
            )
            assert resp_bad.status_code == 400, f"minutes={bad_minutes!r} should be rejected"

        # Valid bulk snooze processes open incidents, skips resolved, ignores foreign workspace
        with patch("apps.incidents.commands._enqueue_card_sync") as mock_card_sync:
            resp = c_member.post(
                BATCH_ACTION_URL,
                {
                    "incident_ids": [inc_trig.id, inc_ack.id, inc_res.id, inc_foreign.id],
                    "action": "snooze",
                    "minutes": 90,
                    "comment": "Maintenance window in progress",
                },
                format="json",
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["processed_count"] == 2
        assert set(body["processed_ids"]) == {inc_trig.id, inc_ack.id}
        assert set(body["incident_ids"]) == {inc_trig.id, inc_ack.id}
        assert body["skipped_count"] == 1
        assert body["skipped_ids"] == [inc_res.id]
        assert body["skipped_reasons"] == {str(inc_res.id): "already_resolved"}

        inc_trig.refresh_from_db()
        inc_ack.refresh_from_db()
        inc_res.refresh_from_db()
        inc_foreign.refresh_from_db()
        assert inc_trig.snoozed_until is not None
        assert inc_ack.snoozed_until is not None
        assert inc_res.snoozed_until is None
        assert inc_foreign.snoozed_until is None
        assert mock_card_sync.call_count == 2
        assert inc_trig.timelines.filter(event_type=TimelineEventType.SNOOZED).exists()

    def test_bulk_reassign_validates_targets_skips_resolved_and_triggers_linkage(self):
        owner = _make_user("s2003_ra_owner")
        member_a = _make_user("s2003_ra_a")
        member_b = _make_user("s2003_ra_b")
        viewer = _make_user("s2003_ra_viewer")
        inactive_m = _make_user("s2003_ra_inactive", is_active=False)
        ws = _make_workspace(
            "s2003-reassign",
            owner,
            members=[
                (member_a, WorkspaceRole.MEMBER),
                (member_b, WorkspaceRole.MEMBER),
                (viewer, WorkspaceRole.VIEWER),
                (inactive_m, WorkspaceRole.MEMBER),
            ],
        )
        ws_other = _make_workspace("s2003-reassign-other", owner)
        team_ok = Team.objects.create(workspace=ws, name="SRE Core")
        team_foreign = Team.objects.create(workspace=ws_other, name="Foreign Team")

        inc_trig = _make_incident(ws, "INC-S2003-R1", status=IncidentStatus.TRIGGERED, assignee=member_a)
        inc_ack = _make_incident(ws, "INC-S2003-R2", status=IncidentStatus.ACKNOWLEDGED, assignee=member_a)
        inc_res = _make_incident(ws, "INC-S2003-R3", status=IncidentStatus.RESOLVED, assignee=member_a)
        orig_epoch = inc_trig.escalation_epoch

        c_member = _auth_client(member_a, ws.id)

        # Missing both assignee_id & team_id -> 400
        assert (
            c_member.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "reassign"},
                format="json",
            ).status_code
            == 400
        )
        # VIEWER assignee -> 400
        assert (
            c_member.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "reassign", "assignee_id": viewer.id},
                format="json",
            ).status_code
            == 400
        )
        # Inactive member -> 400
        assert (
            c_member.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "reassign", "assignee_id": inactive_m.id},
                format="json",
            ).status_code
            == 400
        )
        # Cross-workspace team -> 400
        assert (
            c_member.post(
                BATCH_ACTION_URL,
                {"incident_ids": [inc_trig.id], "action": "reassign", "team_id": team_foreign.id},
                format="json",
            ).status_code
            == 400
        )

        with (
            patch("apps.incidents.commands._enqueue_card_sync") as mock_card_sync,
            patch("apps.incidents.warroom_linkage.enqueue_warroom_member_sync") as mock_wr_sync,
        ):
            resp = c_member.post(
                BATCH_ACTION_URL,
                {
                    "incident_ids": [inc_trig.id, inc_ack.id, inc_res.id],
                    "action": "reassign",
                    "assignee_id": member_b.id,
                    "team_id": team_ok.id,
                    "comment": "Handoff to SRE Core",
                },
                format="json",
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["processed_count"] == 2
        assert set(body["processed_ids"]) == {inc_trig.id, inc_ack.id}
        assert body["skipped_count"] == 1
        assert body["skipped_ids"] == [inc_res.id]

        inc_trig.refresh_from_db()
        inc_ack.refresh_from_db()
        inc_res.refresh_from_db()
        assert inc_trig.assignee_id == member_b.id
        assert inc_trig.team_id == team_ok.id
        assert inc_trig.escalation_epoch == orig_epoch + 1
        assert inc_ack.assignee_id == member_b.id
        assert inc_res.assignee_id == member_a.id
        assert mock_card_sync.call_count == 2
        assert mock_wr_sync.call_count == 2
        assert inc_trig.timelines.filter(event_type=TimelineEventType.REASSIGNED).exists()


@pytest.mark.django_db
class TestSavedFilterViewsAPI:
    def test_viewer_personal_views_admin_workspace_views_and_strict_isolation(self):
        admin = _make_user("s2003_sv_admin")
        member = _make_user("s2003_sv_member")
        viewer = _make_user("s2003_sv_viewer")
        outsider = _make_user("s2003_sv_outsider")

        ws_a = _make_workspace(
            "s2003-sv-a",
            admin,
            members=[(member, WorkspaceRole.MEMBER), (viewer, WorkspaceRole.VIEWER)],
        )
        ws_b = _make_workspace("s2003-sv-b", outsider)

        c_admin = _auth_client(admin, ws_a.id)
        c_member = _auth_client(member, ws_a.id)
        c_viewer = _auth_client(viewer, ws_a.id)
        c_outsider_b = _auth_client(outsider, ws_b.id)

        # 1. VIEWER CAN create, edit, and delete own personal view (per user decision #1)
        r_v_create = c_viewer.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.ALERTS,
                "scope": SavedViewScope.PERSONAL,
                "name": "My P0 Firing",
                "filters_json": {
                    "severities": ["P0", "INVALID"],
                    "statuses": ["firing"],
                    "labels": ["env:prod", "badlabel"],
                    "unknown_evil_key": "strip_me",
                },
                "is_pinned": True,
            },
            format="json",
        )
        assert r_v_create.status_code == 201
        v_view = r_v_create.json()
        assert v_view["scope"] == "personal"
        assert v_view["can_edit"] is True
        assert v_view["filters_json"] == {
            "severities": ["P0"],
            "statuses": ["firing"],
            "labels": ["env:prod"],
        }

        # Duplicate name in same (workspace, page_type, scope, owner) -> 400
        r_dup = c_viewer.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.ALERTS,
                "scope": SavedViewScope.PERSONAL,
                "name": "My P0 Firing",
                "filters_json": {},
            },
            format="json",
        )
        assert r_dup.status_code == 400

        # Another user CAN use the same personal view name, and CANNOT see/edit/delete viewer's personal view!
        r_m_same = c_member.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.ALERTS,
                "scope": SavedViewScope.PERSONAL,
                "name": "My P0 Firing",
                "filters_json": {"only_flapping": True},
            },
            format="json",
        )
        assert r_m_same.status_code == 201
        assert c_member.get(f"{SAVED_VIEWS_URL}{v_view['id']}/").status_code == 404
        assert c_member.patch(f"{SAVED_VIEWS_URL}{v_view['id']}/", {"name": "Hacked"}, format="json").status_code == 404
        assert c_member.delete(f"{SAVED_VIEWS_URL}{v_view['id']}/").status_code == 404

        # 2. VIEWER and MEMBER CANNOT create workspace shared views (403)
        for cli in (c_viewer, c_member):
            r_forbid = cli.post(
                SAVED_VIEWS_URL,
                {
                    "page_type": SavedViewPageType.INCIDENTS,
                    "scope": SavedViewScope.WORKSPACE,
                    "name": "Team P0",
                    "filters_json": {"severity": "P0"},
                },
                format="json",
            )
            assert r_forbid.status_code == 403

        # VIEWER CANNOT promote own personal view to workspace scope (403)
        assert (
            c_viewer.patch(
                f"{SAVED_VIEWS_URL}{v_view['id']}/",
                {"scope": SavedViewScope.WORKSPACE},
                format="json",
            ).status_code
            == 403
        )

        # 3. ADMIN creates workspace shared view -> visible to VIEWER/MEMBER with can_edit=False
        r_ws_view = c_admin.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.INCIDENTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "WarRoom Active",
                "filters_json": {"scope": "unclaimed", "severity": "P0", "only_warroom": True},
                "is_pinned": True,
            },
            format="json",
        )
        assert r_ws_view.status_code == 201
        ws_view_id = r_ws_view.json()["id"]
        assert r_ws_view.json()["filters_json"] == {
            "scope": "unclaimed",
            "severity": "P0",
            "only_warroom": True,
        }

        # R02: Incidents "all statuses" (`status=""` or `status="all"`) must persist as `"all"`,
        # while omitted `status` stays omitted (so frontend defaults to active statuses).
        r_all_empty = c_admin.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.INCIDENTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "All Incidents EmptyStatus",
                "filters_json": {"scope": "all", "status": ""},
            },
            format="json",
        )
        assert r_all_empty.status_code == 201
        assert r_all_empty.json()["filters_json"] == {"scope": "all", "status": "all"}

        r_all_explicit = c_admin.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.INCIDENTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "All Incidents Explicit",
                "filters_json": {"scope": "mine", "status": "all"},
            },
            format="json",
        )
        assert r_all_explicit.status_code == 201
        assert r_all_explicit.json()["filters_json"] == {"scope": "mine", "status": "all"}

        # List filtering by page_type
        r_inc_list = c_viewer.get(f"{SAVED_VIEWS_URL}?page_type=incidents")
        assert r_inc_list.status_code == 200
        inc_items = r_inc_list.json()
        assert len(inc_items) == 3
        assert inc_items[0]["id"] == ws_view_id
        assert inc_items[0]["can_edit"] is False

        # VIEWER/MEMBER cannot edit or delete workspace view (403)
        assert c_viewer.patch(f"{SAVED_VIEWS_URL}{ws_view_id}/", {"name": "Rename"}, format="json").status_code == 403
        assert c_member.delete(f"{SAVED_VIEWS_URL}{ws_view_id}/").status_code == 403

        # 4. Cross-workspace isolation: WS B cannot see or touch WS A views
        r_b_create = c_outsider_b.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.INCIDENTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "WS-B Secret View",
                "filters_json": {"severity": "P1"},
            },
            format="json",
        )
        assert r_b_create.status_code == 201
        ws_b_view_id = r_b_create.json()["id"]
        assert c_admin.get(f"{SAVED_VIEWS_URL}{ws_b_view_id}/").status_code == 404
        assert all(it["id"] != ws_b_view_id for it in c_admin.get(SAVED_VIEWS_URL).json())

        # VIEWER edits & deletes own personal view cleanly
        r_v_patch = c_viewer.patch(
            f"{SAVED_VIEWS_URL}{v_view['id']}/",
            {"name": "My P0 Renamed", "is_pinned": False},
            format="json",
        )
        assert r_v_patch.status_code == 200
        assert r_v_patch.json()["name"] == "My P0 Renamed"
        assert c_viewer.delete(f"{SAVED_VIEWS_URL}{v_view['id']}/").status_code == 204
        assert not SavedFilterView.objects.filter(pk=v_view["id"]).exists()

    def test_saved_views_api_key_scope_and_personal_restriction(self):
        owner = _make_user("s2003_ak_owner")
        ws = _make_workspace("s2003-ak", owner)
        SavedFilterView.objects.create(
            workspace=ws,
            page_type=SavedViewPageType.ALERTS,
            scope=SavedViewScope.PERSONAL,
            owner=owner,
            scope_owner_key=str(owner.id),
            name="Owner Private",
        )
        SavedFilterView.objects.create(
            workspace=ws,
            page_type=SavedViewPageType.ALERTS,
            scope=SavedViewScope.WORKSPACE,
            owner=owner,
            scope_owner_key="workspace",
            name="WS Shared",
        )

        ak_read = WorkspaceApiKey.objects.create(
            workspace=ws, name="Cfg Read", scopes=["config:read"], created_by=owner
        )
        raw_read = ak_read.rotate_key()
        ak_write_member = WorkspaceApiKey.objects.create(
            workspace=ws,
            name="Cfg Write Member",
            scopes=["config:write"],
            workspace_role=WorkspaceRole.MEMBER,
            created_by=owner,
        )
        raw_write_member = ak_write_member.rotate_key()
        ak_write_admin = WorkspaceApiKey.objects.create(
            workspace=ws,
            name="Cfg Write Admin",
            scopes=["config:write"],
            workspace_role=WorkspaceRole.ADMIN,
            created_by=owner,
        )
        raw_write_admin = ak_write_admin.rotate_key()
        ak_alerts = WorkspaceApiKey.objects.create(
            workspace=ws, name="Alerts Only", scopes=["alerts:read"], created_by=owner
        )
        raw_alerts = ak_alerts.rotate_key()

        c_alerts = APIClient()
        c_alerts.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_alerts, HTTP_X_WORKSPACE_ID=str(ws.id))
        assert c_alerts.get(SAVED_VIEWS_URL).status_code == 403

        # config:read sees ONLY workspace shared views (never personal views)
        c_read = APIClient()
        c_read.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_read, HTTP_X_WORKSPACE_ID=str(ws.id))
        r_list = c_read.get(SAVED_VIEWS_URL)
        assert r_list.status_code == 200
        assert [it["name"] for it in r_list.json()] == ["WS Shared"]

        # MEMBER-capped config:write AK still cannot create workspace shared view (ADMIN role required)
        c_write_member = APIClient()
        c_write_member.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_write_member, HTTP_X_WORKSPACE_ID=str(ws.id))
        assert (
            c_write_member.post(
                SAVED_VIEWS_URL,
                {
                    "page_type": SavedViewPageType.ALERTS,
                    "scope": SavedViewScope.WORKSPACE,
                    "name": "AK Member Attempt",
                    "filters_json": {},
                },
                format="json",
            ).status_code
            == 403
        )

        # ADMIN-role config:write AK cannot create personal view (403), CAN create workspace view (201)
        c_write = APIClient()
        c_write.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_write_admin, HTTP_X_WORKSPACE_ID=str(ws.id))
        assert (
            c_write.post(
                SAVED_VIEWS_URL,
                {
                    "page_type": SavedViewPageType.ALERTS,
                    "scope": SavedViewScope.PERSONAL,
                    "name": "AK Personal",
                    "filters_json": {},
                },
                format="json",
            ).status_code
            == 403
        )
        assert (
            c_write.post(
                SAVED_VIEWS_URL,
                {
                    "page_type": SavedViewPageType.ALERTS,
                    "scope": SavedViewScope.WORKSPACE,
                    "name": "AK Workspace View",
                    "filters_json": {
                        "severities": ["P0"],
                        "starts_from": "2026-12-20T02:00:00.000Z",
                        "ends_at": "2026-12-20T03:00:00.000Z",
                    },
                },
                format="json",
            ).status_code
            == 201
        )
        # R05: Valid alert time range persists cleanly; invalid calendar / naive-aware mismatch returns 400 (never 500)
        r_valid_tr = c_read.get(f"{SAVED_VIEWS_URL}?page_type=alerts")
        tr_item = next(it for it in r_valid_tr.json() if it["name"] == "AK Workspace View")
        assert tr_item["filters_json"]["starts_from"] == "2026-12-20T02:00:00.000Z"
        assert tr_item["filters_json"]["ends_at"] == "2026-12-20T03:00:00.000Z"

        r_bad_cal = c_write.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.ALERTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "Bad Calendar View",
                "filters_json": {
                    "starts_from": "2026-02-01T10:00:00Z",
                    "ends_at": "2026-02-30T11:00:00Z",
                },
            },
            format="json",
        )
        assert r_bad_cal.status_code == 400

        r_mixed_tz = c_write.post(
            SAVED_VIEWS_URL,
            {
                "page_type": SavedViewPageType.ALERTS,
                "scope": SavedViewScope.WORKSPACE,
                "name": "Mixed TZ View",
                "filters_json": {
                    "starts_from": "2026-02-01T10:00:00Z",
                    "ends_at": "2026-02-01T11:00:00",
                },
            },
            format="json",
        )
        assert r_mixed_tz.status_code == 201

    def test_saved_views_shared_list_query_count_is_constant(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        owner = _make_user("s2003_qcount_owner")
        ws = _make_workspace("s2003-qcount", owner)
        c_owner = _auth_client(owner, ws.id)

        def _count_queries(expected_len: int) -> int:
            with CaptureQueriesContext(connection) as ctx:
                r = c_owner.get(f"{SAVED_VIEWS_URL}?page_type=alerts")
            assert r.status_code == 200 and len(r.json()) == expected_len
            assert all(it["can_edit"] is True for it in r.json())
            return len(ctx)

        SavedFilterView.objects.create(
            workspace=ws,
            page_type=SavedViewPageType.ALERTS,
            scope=SavedViewScope.WORKSPACE,
            owner=owner,
            scope_owner_key="workspace",
            name="Shared-0",
        )
        _count_queries(1)  # warm up
        q1 = _count_queries(1)
        for idx in range(1, 10):
            SavedFilterView.objects.create(
                workspace=ws,
                page_type=SavedViewPageType.ALERTS,
                scope=SavedViewScope.WORKSPACE,
                owner=owner,
                scope_owner_key="workspace",
                name=f"Shared-{idx}",
            )
        q10 = _count_queries(10)
        assert q10 <= q1, f"Expected O(1) query count for shared saved views, got 1->{q1} vs 10->{q10}"
