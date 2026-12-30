"""
Sprint 19-07 Regression Suite: IM Collaboration Policy API, Card Receipt Visibility & Manual Sync.

Covers:
  1. `GET/PATCH /api/v1/workspaces/{id}/im-collab-policy/`:
     - RBAC: VIEWER/MEMBER can read (`can_configure=False`) and receive 403 on PATCH;
       ADMIN/OWNER can read (`can_configure=True`) and persist partial/full updates;
       outsiders receive 403 on both GET and PATCH.
     - Strict pre-transaction validation: rejects bool-as-int (`change_window_minutes=True`,
       `auto_archive_after_days=True`), out-of-range integers, unknown `enabled_actions`,
       empty `resolved_name_prefix`, or missing top-level keys without mutating DB.
  2. Live runtime effect: persisted `im_card_policy` governs `build_incident_card_spec`, and
     persisted `warroom_policy` governs `handle_incident_resolved_warroom_linkage`.
  3. `GET /api/v1/incidents/{id}/warroom/`:
     - Returns `card_receipts` even when `exists=False` (no warroom launched yet);
     - Exposes `scheduled_archive_at` on active warrooms with delayed archive scheduled;
     - Strict whitelist projection: NEVER leaks `IncidentMessageReceipt.meta` / `response_code`
       or other workspace receipts.
  4. `POST /api/v1/incidents/{id}/warroom/sync-cards/`:
     - Enforces `MEMBER+` (`VIEWER` receives 403);
     - Syncs active/failed receipts via plugin `update_incident_card`, respects `EXPIRED`
       stop-loss (zero remote calls for expired rows), and returns updated `summary` + `card_receipts`.
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.incidents.models import (
    ChangeEvent,
    Incident,
    IncidentStatus,
    IncidentWarRoom,
    WarRoomStatus,
)
from apps.incidents.warroom_linkage import handle_incident_resolved_warroom_linkage
from apps.notifications.card_spec import ALLOWED_CARD_ACTIONS, build_incident_card_spec
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    CardSyncStatus,
    IncidentMessageReceipt,
    NotificationChannel,
    NotificationChannelType,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


def _authed(user, workspace_id: int | None = None) -> APIClient:
    cli = APIClient()
    cli.force_authenticate(user=user)
    if workspace_id is not None:
        cli.credentials(HTTP_X_WORKSPACE_ID=str(workspace_id))
    return cli


@pytest.fixture
def s1907_env(db):
    ws = Workspace.objects.create(name="S1907 Ops", slug="s1907-ops")
    ws_other = Workspace.objects.create(name="S1907 Other", slug="s1907-other")

    admin = User.objects.create_user(username="s1907_admin", password="pwd")
    member = User.objects.create_user(username="s1907_member", password="pwd")
    viewer = User.objects.create_user(username="s1907_viewer", password="pwd")
    outsider = User.objects.create_user(username="s1907_outsider", password="pwd")

    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.ADMIN)
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_other, user=outsider, role_code=WorkspaceRole.OWNER)

    return {
        "ws": ws,
        "ws_other": ws_other,
        "admin": admin,
        "member": member,
        "viewer": viewer,
        "outsider": outsider,
    }


@pytest.mark.django_db
def test_s1907_im_collab_policy_rbac_validation_and_persistence(s1907_env):
    ws = s1907_env["ws"]
    url = f"/api/v1/workspaces/{ws.id}/im-collab-policy/"

    # Outsider denied both GET and PATCH
    out_cli = _authed(s1907_env["outsider"])
    assert out_cli.get(url).status_code == 403
    assert out_cli.patch(url, {"im_card_policy": {"show_ai_summary": False}}, format="json").status_code == 403

    # VIEWER & MEMBER can read (can_configure=False) and are blocked on PATCH (403)
    for role_key in ("viewer", "member"):
        cli = _authed(s1907_env[role_key])
        res_get = cli.get(url)
        assert res_get.status_code == 200
        assert res_get.data["workspace_id"] == ws.id
        assert res_get.data["capabilities"]["can_configure"] is False
        assert res_get.data["im_card_policy"]["show_cmdb_summary"] is True
        assert res_get.data["warroom_policy"]["auto_archive_after_days"] == 0
        assert res_get.data["allowed_card_actions"] == list(ALLOWED_CARD_ACTIONS)

        res_patch = cli.patch(url, {"warroom_policy": {"auto_archive_after_days": 7}}, format="json")
        assert res_patch.status_code == 403

    # ADMIN can read (can_configure=True) and strict validation rejects bad payloads
    admin_cli = _authed(s1907_env["admin"])
    res_admin = admin_cli.get(url)
    assert res_admin.status_code == 200
    assert res_admin.data["capabilities"]["can_configure"] is True

    bad_payloads = [
        {},
        {"im_card_policy": {"change_window_minutes": True}},
        {"im_card_policy": {"change_window_minutes": 0}},
        {"im_card_policy": {"change_window_minutes": 2000}},
        {"im_card_policy": {"show_ai_summary": "false"}},
        {"im_card_policy": {"enabled_actions": ["ack", "nuke_prod"]}},
        {"warroom_policy": {"auto_archive_after_days": True}},
        {"warroom_policy": {"auto_archive_after_days": 91}},
        {"warroom_policy": {"resolved_name_prefix": "   "}},
        {"warroom_policy": {"resolved_name_prefix": "x" * 33}},
    ]
    for bad in bad_payloads:
        r = admin_cli.patch(url, bad, format="json")
        assert r.status_code == 400, f"Expected 400 for {bad}, got {r.status_code}"

    ws.refresh_from_db()
    assert "im_card_policy" not in (ws.settings or {})
    assert "warroom_policy" not in (ws.settings or {})

    # Partial PATCH updates im_card_policy only, preserving defaults for warroom_policy
    res_upd1 = admin_cli.patch(
        url,
        {
            "im_card_policy": {
                "show_cmdb_summary": False,
                "show_recent_change": True,
                "change_window_minutes": 45,
                "enabled_actions": ["ack", "resolve", "snooze"],
            }
        },
        format="json",
    )
    assert res_upd1.status_code == 200
    assert res_upd1.data["im_card_policy"]["show_cmdb_summary"] is False
    assert res_upd1.data["im_card_policy"]["change_window_minutes"] == 45
    assert res_upd1.data["im_card_policy"]["enabled_actions"] == ["ack", "resolve", "snooze"]
    assert res_upd1.data["warroom_policy"]["rename_on_resolve"] is False

    # Second partial PATCH updates warroom_policy without clobbering im_card_policy
    res_upd2 = admin_cli.patch(
        url,
        {
            "warroom_policy": {
                "rename_on_resolve": True,
                "resolved_name_prefix": "[Done] ",
                "auto_archive_after_days": 14,
            }
        },
        format="json",
    )
    assert res_upd2.status_code == 200
    assert res_upd2.data["im_card_policy"]["change_window_minutes"] == 45
    assert res_upd2.data["im_card_policy"]["enabled_actions"] == ["ack", "resolve", "snooze"]
    assert res_upd2.data["warroom_policy"]["rename_on_resolve"] is True
    assert res_upd2.data["warroom_policy"]["resolved_name_prefix"] == "[Done] "
    assert res_upd2.data["warroom_policy"]["auto_archive_after_days"] == 14


@pytest.mark.django_db
def test_s1907_persisted_policies_govern_card_spec_and_warroom_linkage(s1907_env):
    ws = s1907_env["ws"]
    admin_cli = _authed(s1907_env["admin"])
    res = admin_cli.patch(
        f"/api/v1/workspaces/{ws.id}/im-collab-policy/",
        {
            "im_card_policy": {
                "show_cmdb_summary": False,
                "show_recent_change": False,
                "show_ai_summary": False,
                "show_warroom_link": False,
                "enabled_actions": ["ack", "resolve"],
            },
            "warroom_policy": {
                "rename_on_resolve": True,
                "resolved_name_prefix": "[Solved] ",
                "auto_archive_after_days": 7,
            },
        },
        format="json",
    )
    assert res.status_code == 200
    ws.refresh_from_db()

    now = timezone.now()
    ChangeEvent.objects.create(
        workspace=ws,
        title="Release v2.1",
        service="checkout-api",
        env="prod",
        occurred_at=now - timedelta(minutes=5),
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S1907-0001",
        group_key="gk-s1907-1",
        title="Checkout latency spike",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        labels_json={"service": "checkout-api", "env": "prod", "cmdb_owner": "sre-a"},
        triggered_at=now,
    )

    spec = build_incident_card_spec(inc)
    assert spec.cmdb_summary == {}
    assert spec.recent_change is None
    assert spec.ai_summary is None
    assert spec.warroom is None
    assert [a.action_type for a in spec.allowed_actions] == ["ack", "resolve"]

    # Resolved incident with configured warroom_policy schedules auto-archive in 7 days
    inc.status = IncidentStatus.RESOLVED
    inc.resolved_at = now
    inc.save(update_fields=["status", "resolved_at"])
    wr = IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        platform="in_app",
        chat_id="wr_s1907_1",
        chat_name="INC-S1907-0001 Checkout",
        status=WarRoomStatus.ACTIVE,
    )
    outcome = handle_incident_resolved_warroom_linkage(inc.id)
    assert outcome["scheduled_archive_at"]
    wr.refresh_from_db()
    assert wr.scheduled_archive_at is not None
    assert wr.scheduled_archive_at > now + timedelta(days=6)


@pytest.mark.django_db
def test_s1907_warroom_receipts_projection_redacts_meta_and_supports_manual_sync(s1907_env):
    ws = s1907_env["ws"]
    ws_other = s1907_env["ws_other"]

    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S1907-0002",
        group_key="gk-s1907-2",
        title="API 5xx surge",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )
    inc_other = Incident.objects.create(
        workspace=ws_other,
        incident_no="INC-S1907-OTHER",
        group_key="gk-s1907-other",
        title="Other workspace incident",
        severity="P2",
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )

    ch_slack = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack Prod",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config(
            {
                "bot_token": "xoxb_s1907_secret",
                "signing_secret": "s1907_sign",
                "channel_id": "C_S1907",
                "api_base": "https://slack.com/api",
            }
        ),
        is_active=True,
    )
    ch_other = NotificationChannel.objects.create(
        workspace=ws_other,
        name="Other Slack",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_other", "channel_id": "C_OTHER"}),
        is_active=True,
    )

    r_active = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_slack,
        platform="slack",
        target_kind="channel",
        chat_id="C_S1907",
        external_message_id="1700000000.000101",
        sync_status=CardSyncStatus.ACTIVE,
        meta={"response_code": "SECRET_SINGLE_USE_TOKEN_999", "slack_channel": "C_S1907", "slack_ts": "1700000000.000101"},
    )
    r_expired = IncidentMessageReceipt.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_slack,
        platform="slack",
        target_kind="channel",
        chat_id="C_S1907",
        external_message_id="1700000000.000102",
        sync_status=CardSyncStatus.EXPIRED,
        last_sync_error="message_not_found",
        meta={"response_code": "SECRET_EXPIRED_TOKEN_888"},
    )
    IncidentMessageReceipt.objects.create(
        workspace=ws_other,
        incident=inc_other,
        channel=ch_other,
        platform="slack",
        target_kind="channel",
        chat_id="C_OTHER",
        external_message_id="1700000000.000999",
        sync_status=CardSyncStatus.ACTIVE,
    )

    # 1) GET /warroom/ returns card_receipts even before any War Room exists, and NEVER leaks meta/response_code
    viewer_cli = _authed(s1907_env["viewer"], ws.id)
    res_no_wr = viewer_cli.get(f"/api/v1/incidents/{inc.id}/warroom/")
    assert res_no_wr.status_code == 200
    assert res_no_wr.data["exists"] is False
    assert res_no_wr.data["warroom"] is None
    receipts = res_no_wr.data["card_receipts"]
    assert len(receipts) == 2
    raw_dump = str(res_no_wr.data)
    assert "SECRET_SINGLE_USE_TOKEN_999" not in raw_dump
    assert "SECRET_EXPIRED_TOKEN_888" not in raw_dump
    assert "C_OTHER" not in raw_dump
    for row in receipts:
        assert "meta" not in row
        assert "receipt_meta" not in row
        assert "response_code" not in row

    # 2) Active warroom exposes `scheduled_archive_at`
    sched_time = timezone.now() + timedelta(days=3)
    IncidentWarRoom.objects.create(
        workspace=ws,
        incident=inc,
        channel=ch_slack,
        platform="slack",
        chat_id="C_S1907_WR",
        chat_name="inc-s1907-0002",
        status=WarRoomStatus.ACTIVE,
        scheduled_archive_at=sched_time,
    )
    res_wr = viewer_cli.get(f"/api/v1/incidents/{inc.id}/warroom/")
    assert res_wr.status_code == 200
    assert res_wr.data["exists"] is True
    assert res_wr.data["warroom"]["scheduled_archive_at"] is not None

    # 3) POST /warroom/sync-cards/ requires MEMBER+ (VIEWER gets 403)
    assert viewer_cli.post(f"/api/v1/incidents/{inc.id}/warroom/sync-cards/", {}, format="json").status_code == 403

    # 4) MEMBER manual sync refreshes ACTIVE receipt via Slack chat.update and skips EXPIRED receipt
    member_cli = _authed(s1907_env["member"], ws.id)
    called_ts: list[str] = []

    def _fake_slack_update(url, *args, **kwargs):
        body = kwargs.get("json") or {}
        called_ts.append(str(body.get("ts") or ""))
        resp = MagicMock()
        resp.status_code = 200
        resp.text = '{"ok":true,"channel":"C_S1907","ts":"1700000000.000101"}'
        resp.content = resp.text.encode("utf-8")
        resp.json.return_value = {"ok": True, "channel": "C_S1907", "ts": "1700000000.000101"}
        resp.headers = {}
        return resp

    with patch("apps.notifications.plugins.slack_api.requests.post", side_effect=_fake_slack_update):
        res_sync = member_cli.post(f"/api/v1/incidents/{inc.id}/warroom/sync-cards/", {}, format="json")

    assert res_sync.status_code == 200
    assert res_sync.data["ok"] is True
    assert res_sync.data["summary"]["synced"] == 1
    assert called_ts == ["1700000000.000101"]

    r_active.refresh_from_db()
    r_expired.refresh_from_db()
    assert r_active.sync_status == CardSyncStatus.SYNCED
    assert r_expired.sync_status == CardSyncStatus.EXPIRED
    by_id = {row["id"]: row for row in res_sync.data["card_receipts"]}
    assert by_id[r_active.id]["sync_status"] == "synced"
    assert by_id[r_expired.id]["sync_status"] == "expired"
    assert by_id[r_expired.id]["last_sync_error"] == "message_not_found"
