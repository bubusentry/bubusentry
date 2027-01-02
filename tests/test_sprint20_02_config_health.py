"""Comprehensive test suite for S20-02: Workspace Configuration Health Check & Shared Coverage Gap Analyzer."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_timezone
import json

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import RawEvent, RawEventStatus
from apps.incidents.models import RoutingRule, RoutingTargetType
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import (
    ChannelGatewayState,
    GatewayConnectionStatus,
    NotificationChannel,
    NotificationChannelType,
    sync_user_external_identities,
)
from apps.oncall.engine import find_schedule_coverage_gaps, resolve_oncall_user
from apps.oncall.models import (
    EscalationPolicy,
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    RotationType,
)
from apps.pipeline.config_health import evaluate_workspace_config_health
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Dept, Role

User = get_user_model()

HEALTH_URL = "/api/v1/pipeline/config-health/"


def _make_user(username: str, *, is_active: bool = True, dept=None) -> User:
    u = User.objects.create_user(username=username, password="Password123!", name=f"User {username}")
    changed = []
    if u.is_active != is_active:
        u.is_active = is_active
        changed.append("is_active")
    if dept is not None:
        u.dept = dept
        changed.append("dept")
    if changed:
        u.save(update_fields=changed)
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


@pytest.mark.django_db
class TestOnCallCoverageGapAnalyzer:
    def test_continuous_layer_has_zero_gaps(self):
        now = timezone.now()
        owner = _make_user("s2002_gap_owner")
        ws = _make_workspace("s2002-gap-ok", owner)
        sched = OnCallSchedule.objects.create(workspace=ws, name="Primary 24x7", is_active=True)
        OnCallLayer.objects.create(
            schedule=sched,
            name="L1",
            priority=1,
            rotation_type=RotationType.DAILY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=2),
            user_ids=[owner.id],
        )
        res = find_schedule_coverage_gaps(sched, start_dt=now, days=7)
        assert res["has_gaps"] is False
        assert res["fully_uncovered"] is False
        assert res["total_gap_hours"] == 0.0
        assert res["gap_dates"] == []
        assert res["inactive_user_ids"] == []

    def test_layer_gap_detected_and_closed_by_active_override(self):
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        u1 = _make_user("s2002_gap_u1")
        u2 = _make_user("s2002_gap_u2")
        ws = _make_workspace("s2002-gap-ov", u1)
        sched = OnCallSchedule.objects.create(workspace=ws, name="Partial Schedule", is_active=True)
        # Layer starts 2 days from now -> first 48h uncovered
        OnCallLayer.objects.create(
            schedule=sched,
            name="L1",
            priority=1,
            rotation_type=RotationType.DAILY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now + timedelta(days=2),
            user_ids=[u1.id],
        )

        before = find_schedule_coverage_gaps(sched, start_dt=now, days=7)
        assert before["has_gaps"] is True
        assert before["fully_uncovered"] is False
        assert before["total_gap_hours"] == pytest.approx(48.0, abs=0.2)
        assert before["gap_reasons"] == ["no_shift"]

        # Cover the 48h gap with an active override -> gap disappears
        OnCallOverride.objects.create(
            schedule=sched,
            user=u2,
            starts_at=now,
            ends_at=now + timedelta(days=2),
            reason="Cover initial 2 days",
        )
        after = find_schedule_coverage_gaps(sched, start_dt=now, days=7)
        assert after["has_gaps"] is False
        assert after["total_gap_hours"] == 0.0

    def test_inactive_user_on_primary_creates_gap_and_backup_only_flags_member(self):
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        active_u = _make_user("s2002_active_u", is_active=True)
        inactive_u = _make_user("s2002_inactive_u", is_active=False)
        ws = _make_workspace("s2002-gap-inact", active_u)

        # Schedule 1: primary only has inactive user -> gap + inactive_user_ids
        s1 = OnCallSchedule.objects.create(workspace=ws, name="Inactive Primary", is_active=True)
        OnCallLayer.objects.create(
            schedule=s1,
            name="L1",
            priority=1,
            rotation_type=RotationType.WEEKLY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=1),
            user_ids=[inactive_u.id],
        )
        r1 = find_schedule_coverage_gaps(s1, start_dt=now, days=7)
        assert r1["has_gaps"] is True
        assert r1["fully_uncovered"] is True
        assert r1["gap_reasons"] == ["inactive_user"]
        assert r1["inactive_user_ids"] == [inactive_u.id]

        # Schedule 2: primary active covers 100%, backup has inactive user -> no gap, only inactive_user_ids
        s2 = OnCallSchedule.objects.create(workspace=ws, name="Healthy Primary Backup Inactive", is_active=True)
        OnCallLayer.objects.create(
            schedule=s2,
            name="Primary",
            priority=1,
            rotation_type=RotationType.WEEKLY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=1),
            user_ids=[active_u.id],
        )
        OnCallLayer.objects.create(
            schedule=s2,
            name="Backup",
            priority=2,
            rotation_type=RotationType.WEEKLY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=1),
            user_ids=[inactive_u.id],
        )
        r2 = find_schedule_coverage_gaps(s2, start_dt=now, days=7)
        assert r2["has_gaps"] is False
        assert r2["inactive_user_ids"] == [inactive_u.id]

    def test_dst_transitions_and_deleted_layer1_fallback_parity(self):
        """S20-02-R03: DST spring-forward/fall-back keep covered_ratio==1.0 and deleted Layer1 falls back to Layer2."""
        active_u = _make_user("s2002_dst_u", is_active=True)
        ws = _make_workspace("s2002-dst", active_u)

        # Spring-forward (2027-03-14) & Fall-back (2027-11-07) in America/New_York
        dst_sched = OnCallSchedule.objects.create(
            workspace=ws,
            name="US East DST",
            timezone_name="America/New_York",
            is_active=True,
        )
        OnCallLayer.objects.create(
            schedule=dst_sched,
            name="L1",
            priority=1,
            rotation_type=RotationType.DAILY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=datetime(2027, 3, 1, 14, 0, tzinfo=dt_timezone.utc),
            user_ids=[active_u.id],
        )
        for start_dt in (
            datetime(2027, 3, 12, 12, 0, tzinfo=dt_timezone.utc),
            datetime(2027, 11, 5, 12, 0, tzinfo=dt_timezone.utc),
        ):
            res = find_schedule_coverage_gaps(dst_sched, start_dt=start_dt, days=7)
            assert res["has_gaps"] is False
            assert res["covered_ratio"] == 1.0
            assert res["total_gap_hours"] == 0.0

        # Deleted user in Layer 1 must fall through to Layer 2 (matching resolve_oncall_user)
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        fb_sched = OnCallSchedule.objects.create(workspace=ws, name="Fallback Sched", is_active=True)
        OnCallLayer.objects.create(
            schedule=fb_sched,
            name="Ghost Layer",
            priority=1,
            rotation_type=RotationType.DAILY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=1),
            user_ids=[99999999],
        )
        OnCallLayer.objects.create(
            schedule=fb_sched,
            name="Real Backup",
            priority=2,
            rotation_type=RotationType.DAILY,
            rotation_interval=1,
            handoff_hour=9,
            start_time=now - timedelta(days=1),
            user_ids=[active_u.id],
        )
        resolved = resolve_oncall_user(fb_sched.id, at_time=now)
        assert resolved is not None and resolved["user_id"] == active_u.id
        fb_res = find_schedule_coverage_gaps(fb_sched, start_dt=now, days=7)
        assert fb_res["has_gaps"] is False
        assert fb_res["covered_ratio"] == 1.0
        assert fb_res["missing_user_ids"] == [99999999]


@pytest.mark.django_db
class TestWorkspaceConfigHealthEngineAndAPI:
    def test_clean_empty_and_healthy_workspace_zero_false_positives(self):
        now = timezone.now()
        owner = _make_user("s2002_clean_owner")
        ws = _make_workspace("s2002-clean", owner)

        # Empty workspace -> healthy
        empty_res = evaluate_workspace_config_health(ws, at_time=now)
        assert empty_res["healthy"] is True
        assert empty_res["issues"] == []
        assert empty_res["summary"]["total"] == 0

        # Populate a completely healthy setup (including quiet integration + HTTP-mode Slack App!)
        sync_user_external_identities(owner, updates={"feishu": "ou_clean_owner_123"})
        feishu_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Feishu Prod",
            channel_type=NotificationChannelType.FEISHU_WS,
            config={"app_id": "cli_1", "app_secret": "sec_top_secret_123"},
            is_active=True,
        )
        ChannelGatewayState.objects.create(
            channel=feishu_ch,
            status=GatewayConnectionStatus.CONNECTED,
            last_heartbeat_at=now - timedelta(seconds=10),
        )
        # Slack App in HTTP-only mode (no app_token) MUST NOT be flagged offline
        NotificationChannel.objects.create(
            workspace=ws,
            name="Slack HTTP Mode",
            channel_type=NotificationChannelType.SLACK_APP,
            config={"bot_token": "xoxb-123", "signing_secret": "sig_123"},
            is_active=True,
        )
        sched = OnCallSchedule.objects.create(
            workspace=ws,
            name="Prod OnCall",
            notify_channel_ids=[feishu_ch.id],
            is_active=True,
        )
        OnCallLayer.objects.create(
            schedule=sched,
            name="Primary",
            priority=1,
            start_time=now - timedelta(days=1),
            user_ids=[owner.id],
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="Prod Escalation", is_active=True)
        EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.SCHEDULE,
            schedule=sched,
            notify_channel_ids=[feishu_ch.id],
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Default Route",
            priority=10,
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=pol,
            notify_channel_ids=[feishu_ch.id],
            is_default=True,
            is_active=True,
        )
        # Quiet active integration (0 events in last 24h) MUST NOT be flagged
        quiet_integ = Integration.objects.create(
            workspace=ws,
            name="Quiet Prometheus",
            adapter_type=AdapterType.PROMETHEUS,
            is_active=True,
        )
        # Historical failure > 24h ago MUST NOT be flagged
        old_raw = RawEvent.objects.create(
            workspace=ws,
            integration=quiet_integ,
            payload={"alert": "old"},
            process_status=RawEventStatus.FAILED,
            error_msg="old failure",
        )
        RawEvent.objects.filter(pk=old_raw.pk).update(received_at=now - timedelta(hours=30))

        healthy_res = evaluate_workspace_config_health(ws, at_time=now)
        assert healthy_res["healthy"] is True, f"Unexpected issues: {healthy_res['issues']}"
        assert healthy_res["issues"] == []

    def test_all_six_checks_detect_real_defects_without_secret_or_external_id_leaks(self):
        now = timezone.now()
        owner = _make_user("s2002_all_owner")
        unbound_u = _make_user("s2002_unbound_u")
        inactive_u = _make_user("s2002_inactive_member", is_active=False)
        ws = _make_workspace(
            "s2002-defects",
            owner,
            members=[(unbound_u, WorkspaceRole.MEMBER)],
        )

        # Bind owner on feishu with a sentinel external ID that must NEVER appear in response
        sync_user_external_identities(owner, updates={"feishu": "ou_SECRET_EXT_ID_999"})

        # Disabled channel + active offline gateway channel + active Slack Socket Mode offline channel
        disabled_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Disabled Webhook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/hook"},
            is_active=False,
        )
        offline_feishu = NotificationChannel.objects.create(
            workspace=ws,
            name="Offline Feishu",
            channel_type=NotificationChannelType.FEISHU_WS,
            config={"app_id": "cli_x", "app_secret": "SUPER_SECRET_APP_TOKEN_XYZ"},
            is_active=True,
        )
        ChannelGatewayState.objects.create(
            channel=offline_feishu,
            status=GatewayConnectionStatus.CONNECTED,
            last_heartbeat_at=now - timedelta(seconds=180),
            last_error="wss://internal.secret/?ticket=LEAK_ME_NOT",
        )
        offline_slack = NotificationChannel.objects.create(
            workspace=ws,
            name="Offline Slack Socket",
            channel_type=NotificationChannelType.SLACK_APP,
            config={"bot_token": "xoxb-secret", "app_token": "xapp-secret-socket-123"},
            is_active=True,
        )

        # Schedules: disabled schedule + gap schedule with inactive member + dead default channel
        disabled_sched = OnCallSchedule.objects.create(workspace=ws, name="Disabled Sched", is_active=False)
        gap_sched = OnCallSchedule.objects.create(
            workspace=ws,
            name="Gap Sched",
            notify_channel_ids=[disabled_ch.id, offline_feishu.id],
            is_active=True,
        )
        OnCallLayer.objects.create(
            schedule=gap_sched,
            name="Primary",
            priority=1,
            start_time=now + timedelta(days=3),
            user_ids=[unbound_u.id, inactive_u.id],
        )

        # Escalation policies: disabled policy + empty policy + broken steps policy
        disabled_pol = EscalationPolicy.objects.create(workspace=ws, name="Disabled Pol", is_active=False)
        EscalationPolicy.objects.create(workspace=ws, name="Empty Steps Pol", is_active=True)
        broken_pol = EscalationPolicy.objects.create(workspace=ws, name="Broken Steps Pol", is_active=True)
        EscalationStep.objects.create(
            policy=broken_pol,
            step_order=1,
            target_type=EscalationTargetType.SCHEDULE,
            schedule=disabled_sched,
            notify_channel_ids=[disabled_ch.id],
        )
        EscalationStep.objects.create(
            policy=broken_pol,
            step_order=2,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[inactive_u.id],
            notify_channel_ids=[offline_feishu.id],
        )

        # Routing rules: dead policy + dead channel + dead warroom channel + empty disabled-dept target
        disabled_dept = Dept.objects.create(name="Disabled Dept", status=False)
        _make_user("s2002_dept_user", is_active=True, dept=disabled_dept)
        disabled_role = Role.objects.create(name="Disabled Role", key="s2002_disabled_role", status=False)
        owner.role.add(disabled_role)

        RoutingRule.objects.create(
            workspace=ws,
            name="Route Dead Policy & Channel",
            priority=1,
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=disabled_pol,
            notify_channel_ids=[disabled_ch.id],
            auto_warroom_enabled=True,
            auto_warroom_channel=disabled_ch,
            is_active=True,
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Route Disabled Dept",
            priority=2,
            target_type=RoutingTargetType.DEPT,
            target_dept_ids=[disabled_dept.id],
            is_active=True,
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Route Disabled Role",
            priority=3,
            target_type=RoutingTargetType.ROLE,
            target_role_ids=[disabled_role.id],
            is_active=True,
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Route Unbound User To Feishu",
            priority=4,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[owner.id, unbound_u.id],
            notify_channel_ids=[offline_feishu.id],
            is_active=True,
        )

        # Integration with 2 recent 24h failures + disabled integration with failures (must be ignored)
        failing_integ = Integration.objects.create(
            workspace=ws,
            name="Broken Zabbix",
            adapter_type=AdapterType.ZABBIX,
            is_active=True,
        )
        RawEvent.objects.create(
            workspace=ws,
            integration=failing_integ,
            payload={"secret_payload_marker": "DO_NOT_LEAK_PAYLOAD"},
            process_status=RawEventStatus.FAILED,
            error_msg="DO_NOT_LEAK_RAW_ERROR_TOKEN",
        )
        RawEvent.objects.create(
            workspace=ws,
            integration=failing_integ,
            payload={"a": 2},
            process_status=RawEventStatus.FAILED,
            error_msg="parse err 2",
        )
        disabled_integ = Integration.objects.create(
            workspace=ws,
            name="Disabled Broken Source",
            adapter_type=AdapterType.WEBHOOK,
            is_active=False,
        )
        RawEvent.objects.create(
            workspace=ws,
            integration=disabled_integ,
            payload={},
            process_status=RawEventStatus.FAILED,
            error_msg="ignored",
        )

        res = evaluate_workspace_config_health(ws, at_time=now)
        assert res["healthy"] is False
        codes = {it["code"] for it in res["issues"]}

        # All 6 checks must fire with expected codes
        assert "routing_dead_escalation_policy" in codes
        assert "routing_dead_channel" in codes
        assert "routing_dead_warroom_channel" in codes
        assert "routing_empty_target" in codes
        assert "escalation_no_steps" in codes
        assert "escalation_step_dead_schedule" in codes
        assert "escalation_step_empty_target" in codes
        assert "escalation_step_dead_channel" in codes
        assert "oncall_coverage_gap" in codes
        assert "oncall_inactive_member" in codes
        assert "oncall_dead_channel" in codes
        assert "identity_binding_missing" in codes
        assert "gateway_offline" in codes
        assert "integration_recent_failures" in codes

        # Verify offline_slack (with app_token) is flagged too
        gw_ids = {it["resource_id"] for it in res["issues"] if it["code"] == "gateway_offline"}
        assert gw_ids == {offline_feishu.id, offline_slack.id}

        # Verify disabled integration is NOT flagged
        int_ids = {it["resource_id"] for it in res["issues"] if it["code"] == "integration_recent_failures"}
        assert int_ids == {failing_integ.id}
        int_issue = next(it for it in res["issues"] if it["code"] == "integration_recent_failures")
        assert int_issue["details"]["failed_count_24h"] == 2

        # Verify identity issue flags ONLY unbound_u (not bound owner)
        ident_issue = next(it for it in res["issues"] if it["code"] == "identity_binding_missing")
        assert ident_issue["details"]["missing_count"] == 1
        assert ident_issue["details"]["missing_users"] == [unbound_u.name]

        # Security: ZERO secret / external_user_id / gateway last_error / raw_event payload leaks
        serialized = json.dumps(res, ensure_ascii=False)
        for forbidden in (
            "ou_SECRET_EXT_ID_999",
            "SUPER_SECRET_APP_TOKEN_XYZ",
            "xapp-secret-socket-123",
            "LEAK_ME_NOT",
            "DO_NOT_LEAK_PAYLOAD",
            "DO_NOT_LEAK_RAW_ERROR_TOKEN",
        ):
            assert forbidden not in serialized

        # Ordering: all critical issues appear before all warning issues
        sevs = [it["severity"] for it in res["issues"]]
        assert sevs == sorted(sevs, key=lambda s: 0 if s == "critical" else 1)

        # Domain-scoped notifications check still resolves identity bindings via rules/policies/schedules
        notif_only = evaluate_workspace_config_health(ws, domain="notifications", at_time=now)
        notif_codes = {it["code"] for it in notif_only["issues"]}
        assert notif_codes == {"identity_binding_missing", "gateway_offline"}

    def test_api_rbac_domain_filter_and_tenant_isolation(self):
        owner_a = _make_user("s2002_owner_a")
        viewer_a = _make_user("s2002_viewer_a")
        outsider = _make_user("s2002_outsider")
        ws_a = _make_workspace("s2002-ws-a", owner_a, members=[(viewer_a, WorkspaceRole.VIEWER)])
        ws_b = _make_workspace("s2002-ws-b", outsider)

        # Create a defect in WS B and a different defect in WS A
        EscalationPolicy.objects.create(workspace=ws_b, name="WS-B Empty Policy", is_active=True)
        RoutingRule.objects.create(
            workspace=ws_a,
            name="WS-A Broken Rule",
            target_type=RoutingTargetType.USERS,
            target_user_ids=[],
            is_active=True,
        )

        # VIEWER in WS A gets 200 OK and sees ONLY WS A issues
        c_viewer = _auth_client(viewer_a, ws_a.id)
        resp = c_viewer.get(HEALTH_URL)
        assert resp.status_code == 200
        body = resp.json()
        assert body["workspace_id"] == ws_a.id
        assert {it["code"] for it in body["issues"]} == {"routing_empty_target", "routing_no_notify_channel"}
        assert all(it["resource_name"] == "WS-A Broken Rule" for it in body["issues"])
        assert "WS-B Empty Policy" not in json.dumps(body)

        # Domain filter works
        resp_oncall = c_viewer.get(f"{HEALTH_URL}?domain=oncall")
        assert resp_oncall.status_code == 200
        assert resp_oncall.json()["filtered_domain"] == "oncall"
        assert resp_oncall.json()["healthy"] is True

        resp_routing = c_viewer.get(f"{HEALTH_URL}?domain=routing")
        assert resp_routing.status_code == 200
        assert resp_routing.json()["summary"]["critical"] == 1

        # Invalid domain returns 400
        resp_bad = c_viewer.get(f"{HEALTH_URL}?domain=invalid_xyz")
        assert resp_bad.status_code == 400

        # Outsider gets 403 on WS A
        c_outsider = _auth_client(outsider, ws_a.id)
        assert c_outsider.get(HEALTH_URL).status_code == 403

    def test_identity_includes_current_user_and_gateway_at_time_and_api_key_scope(self):
        """S20-02-R02 & S20-02-R04: includes_current_user flag, gateway at_time parity, and config:read API key scope."""
        from apps.openplatform.models import WorkspaceApiKey

        historical_now = timezone.now() - timedelta(hours=5)
        owner = _make_user("s2002_r02_owner")
        member = _make_user("s2002_r02_member")
        ws = _make_workspace("s2002-r02", owner, members=[(member, WorkspaceRole.MEMBER)])
        sync_user_external_identities(owner, updates={"feishu": "ou_r02_owner"})

        feishu_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Feishu R02",
            channel_type=NotificationChannelType.FEISHU_WS,
            config={"app_id": "cli_r02", "app_secret": "sec_r02"},
            is_active=True,
        )
        ChannelGatewayState.objects.create(
            channel=feishu_ch,
            status=GatewayConnectionStatus.CONNECTED,
            last_heartbeat_at=historical_now - timedelta(seconds=20),
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Rule R02",
            target_type=RoutingTargetType.USERS,
            target_user_ids=[owner.id, member.id],
            notify_channel_ids=[feishu_ch.id],
            is_active=True,
        )

        # S20-02-R04: historical at_time matches historical heartbeat -> gateway is online at that instant
        res_hist = evaluate_workspace_config_health(ws, domain="notifications", at_time=historical_now, current_user_id=owner.id)
        assert {it["code"] for it in res_hist["issues"]} == {"identity_binding_missing"}
        assert res_hist["issues"][0]["details"]["includes_current_user"] is False

        # S20-02-R02: member (unbound) sees includes_current_user=True via HTTP API; owner (bound) sees False
        r_member = _auth_client(member, ws.id).get(f"{HEALTH_URL}?domain=notifications")
        assert r_member.status_code == 200
        ident_member = next(i for i in r_member.json()["issues"] if i["code"] == "identity_binding_missing")
        assert ident_member["details"]["includes_current_user"] is True

        r_owner = _auth_client(owner, ws.id).get(f"{HEALTH_URL}?domain=notifications")
        assert r_owner.status_code == 200
        ident_owner = next(i for i in r_owner.json()["issues"] if i["code"] == "identity_binding_missing")
        assert ident_owner["details"]["includes_current_user"] is False

        # S20-02-R04: Workspace API Key requires config:read (consistent with authentication.py)
        ak_ok = WorkspaceApiKey.objects.create(
            workspace=ws, name="Config Reader", scopes=["config:read"], created_by=owner
        )
        raw_ok = ak_ok.rotate_key()
        ak_bad = WorkspaceApiKey.objects.create(
            workspace=ws, name="Alerts Only", scopes=["alerts:read"], created_by=owner
        )
        raw_bad = ak_bad.rotate_key()
        c_ok = APIClient()
        c_ok.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_ok, HTTP_X_WORKSPACE_ID=str(ws.id))
        resp_ok = c_ok.get(HEALTH_URL)
        assert resp_ok.status_code == 200
        ident_ak = next(i for i in resp_ok.json()["issues"] if i["code"] == "identity_binding_missing")
        assert ident_ak["details"]["includes_current_user"] is False

        c_bad = APIClient()
        c_bad.credentials(HTTP_X_BUBUSENTRY_API_KEY=raw_bad, HTTP_X_WORKSPACE_ID=str(ws.id))
        assert c_bad.get(HEALTH_URL).status_code == 403

    def test_h01_h02_h03_channel_reachability_recovery_separation_and_heartbeat_timeout(self):
        """S20-H01/H02/H03: parity with real dispatch channels, task recovery separation, and heartbeat_timeout status."""
        now = timezone.now()
        u1 = _make_user("s2002_h_u1")
        u2 = _make_user("s2002_h_u2")
        ws = _make_workspace("s2002-h-parity", u1, members=[(u2, WorkspaceRole.MEMBER)])
        sync_user_external_identities(u1, updates={"slack": "U_H01_U1"})
        # u2 intentionally has NO slack identity bound!

        slack_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Slack H01",
            channel_type=NotificationChannelType.SLACK_APP,
            config={"bot_token": "xoxb-h01", "app_token": "xapp-h01"},
            is_active=True,
        )
        # S20-H03: DB status=CONNECTED but heartbeat timed out (>90s)
        ChannelGatewayState.objects.create(
            channel=slack_ch,
            status=GatewayConnectionStatus.CONNECTED,
            last_heartbeat_at=now - timedelta(seconds=240),
        )
        webhook_ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Webhook H01",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/wh"},
            is_active=True,
        )

        # H01-Case 1: Direct routing rule with active user but 0 channels -> ticket-only warning
        RoutingRule.objects.create(
            workspace=ws,
            name="Ticket Only Route",
            priority=1,
            target_type=RoutingTargetType.USERS,
            target_user_ids=[u1.id],
            notify_channel_ids=[],
            is_active=True,
        )

        # H01-Case 2: L1 has Slack, L2 has 0 channels -> L2 flagged escalation_step_no_channel
        pol_l2_empty = EscalationPolicy.objects.create(workspace=ws, name="Pol L2 Empty", is_active=True)
        EscalationStep.objects.create(
            policy=pol_l2_empty,
            step_order=1,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[u1.id],
            notify_channel_ids=[slack_ch.id],
        )
        EscalationStep.objects.create(
            policy=pol_l2_empty,
            step_order=2,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[u2.id],
            notify_channel_ids=[],
        )

        # H01-Case 3: Rule has Slack, L1 (u1 bound) uses Slack, L2 (u2 unbound) ONLY uses Webhook -> NO Slack identity false positive on u2!
        pol_l2_webhook = EscalationPolicy.objects.create(workspace=ws, name="Pol L2 Webhook", is_active=True)
        EscalationStep.objects.create(
            policy=pol_l2_webhook,
            step_order=1,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[u1.id],
            notify_channel_ids=[slack_ch.id],
        )
        EscalationStep.objects.create(
            policy=pol_l2_webhook,
            step_order=2,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[u2.id],
            notify_channel_ids=[webhook_ch.id],
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="Route With L1 Slack And L2 Webhook",
            priority=2,
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=pol_l2_webhook,
            notify_channel_ids=[slack_ch.id],
            is_active=True,
        )

        # H02: Integration with ONLY task recovery exhaustion (must NOT be misdiagnosed as parse failure!)
        rec_integ = Integration.objects.create(
            workspace=ws,
            name="Recovery Exhausted Integ",
            adapter_type=AdapterType.PROMETHEUS,
            is_active=True,
        )
        RawEvent.objects.create(
            workspace=ws,
            integration=rec_integ,
            payload={},
            process_status=RawEventStatus.FAILED,
            error_msg="max_recovery_attempts_exceeded (5)",
        )
        RawEvent.objects.create(
            workspace=ws,
            integration=rec_integ,
            payload={},
            process_status=RawEventStatus.FAILED,
            error_msg="lock_retry_exhausted: database is locked",
        )

        res = evaluate_workspace_config_health(ws, at_time=now)
        by_code = defaultdict(list)
        for it in res["issues"]:
            by_code[it["code"]].append(it)

        # H01 assertions
        assert len(by_code["routing_no_notify_channel"]) == 1
        assert by_code["routing_no_notify_channel"][0]["severity"] == "warning"
        assert by_code["routing_no_notify_channel"][0]["resource_name"] == "Ticket Only Route"

        assert len(by_code["escalation_step_no_channel"]) == 1
        assert by_code["escalation_step_no_channel"][0]["severity"] == "warning"
        assert by_code["escalation_step_no_channel"][0]["resource_name"] == "Pol L2 Empty"
        assert by_code["escalation_step_no_channel"][0]["details"]["step_orders"] == [2]

        # H01-Case 3: u2 on L2 Webhook must NOT be falsely flagged for missing Slack identity!
        assert "identity_binding_missing" not in by_code

        # H02 assertions: recovery exhaustion reported separately, NOT as integration_recent_failures
        assert "integration_recent_failures" not in by_code
        assert len(by_code["integration_task_recovery_failures"]) == 1
        assert by_code["integration_task_recovery_failures"][0]["details"]["failed_count_24h"] == 2

        # H03 assertions: stale CONNECTED gateway reports heartbeat_timeout, NEVER "connected"
        assert len(by_code["gateway_offline"]) == 1
        gw_det = by_code["gateway_offline"][0]["details"]
        assert gw_det["gateway_status"] == "heartbeat_timeout"
        assert gw_det["raw_gateway_status"] == "connected"
        assert gw_det["stale_seconds"] >= 240

    def test_h01_disabled_schedule_parity_no_n_plus_one_and_h02_separate_max_timestamps(self):
        """Regression guard: disabled schedule channel parity, zero N+1 on disabled schedule steps, separate Max timestamps."""
        from apps.incidents.routing_decision import (
            resolve_direct_routing_channel_ids,
            resolve_escalation_step_channel_ids,
        )

        now = timezone.now()
        owner = _make_user("s2002_h_tail_owner")
        ws = _make_workspace("s2002-h-tail", owner)
        wh = NotificationChannel.objects.create(
            workspace=ws,
            name="WH Disabled Sched",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/wh"},
            is_active=True,
        )
        disabled_sched = OnCallSchedule.objects.create(
            workspace=ws,
            name="Disabled With WH",
            notify_channel_ids=[wh.id],
            is_active=False,
        )
        direct_rule = RoutingRule.objects.create(
            workspace=ws,
            name="Direct Disabled Sched",
            target_type=RoutingTargetType.SCHEDULE,
            target_schedule=disabled_sched,
            notify_channel_ids=[],
            is_active=True,
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="Pol Disabled Sched", is_active=True)
        step1 = EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            target_type=EscalationTargetType.SCHEDULE,
            schedule=disabled_sched,
            notify_channel_ids=[],
        )

        # Disabled schedule must NOT inherit channels in EITHER direct routing, escalation step, simulator, OR routing serializer
        from apps.incidents.serializers import RoutingRuleSerializer
        from apps.oncall.engine import simulate_escalation_policy_at_time

        assert resolve_direct_routing_channel_ids(direct_rule) == []
        assert resolve_escalation_step_channel_ids(step1) == []
        sim_res = simulate_escalation_policy_at_time(pol, at_time=now)
        assert sim_res["steps"][0]["channel_deliveries"] == []
        esc_rule = RoutingRule.objects.create(
            workspace=ws,
            name="Escalation Disabled Sched",
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=pol,
            notify_channel_ids=[],
            is_active=True,
        )
        assert RoutingRuleSerializer(direct_rule).data["effective_channel_count"] == 0
        assert RoutingRuleSerializer(esc_rule).data["effective_channel_count"] == 0

        # Scaling disabled-schedule steps from 1 -> 8 must NOT increase SQL query count (zero N+1)
        with CaptureQueriesContext(connection) as ctx_one:
            evaluate_workspace_config_health(ws, domain="oncall", at_time=now)
        for order in range(2, 9):
            EscalationStep.objects.create(
                policy=pol,
                step_order=order,
                target_type=EscalationTargetType.SCHEDULE,
                schedule=disabled_sched,
                notify_channel_ids=[],
            )
        with CaptureQueriesContext(connection) as ctx_eight:
            evaluate_workspace_config_health(ws, domain="oncall", at_time=now)
        assert len(ctx_eight) == len(ctx_one), (
            f"Disabled-schedule steps caused N+1: 1 step={len(ctx_one)}, 8 steps={len(ctx_eight)}"
        )

        # Separate Max(received_at) timestamps when an integration has BOTH failure categories
        integ = Integration.objects.create(
            workspace=ws,
            name="Mixed Fail Source",
            adapter_type=AdapterType.WEBHOOK,
            is_active=True,
        )
        t_parse = (now - timedelta(hours=3)).replace(microsecond=0)
        t_rec = (now - timedelta(hours=1)).replace(microsecond=0)
        ev_parse = RawEvent.objects.create(
            workspace=ws,
            integration=integ,
            payload={},
            process_status=RawEventStatus.FAILED,
            error_msg="ValueError: bad mapping",
        )
        RawEvent.objects.filter(pk=ev_parse.pk).update(received_at=t_parse)
        ev_rec = RawEvent.objects.create(
            workspace=ws,
            integration=integ,
            payload={},
            process_status=RawEventStatus.FAILED,
            error_msg="max_recovery_attempts_exceeded (5)",
        )
        RawEvent.objects.filter(pk=ev_rec.pk).update(received_at=t_rec)

        int_res = evaluate_workspace_config_health(ws, domain="integrations", at_time=now)
        by_code = {it["code"]: it for it in int_res["issues"]}
        assert by_code["integration_recent_failures"]["details"]["latest_failed_at"] == t_parse.isoformat()
        assert by_code["integration_task_recovery_failures"]["details"]["latest_failed_at"] == t_rec.isoformat()

    def test_o1_batched_query_count_does_not_scale_with_entity_count(self):
        """Regression guard proving zero N+1 queries as rules, schedules, policies, channels, and integrations grow."""
        now = timezone.now()
        owner = _make_user("s2002_perf_owner")
        ws = _make_workspace("s2002-perf", owner)

        def _seed_batch(prefix: str, count: int):
            users = [_make_user(f"s2002_p_{prefix}_{i}") for i in range(count)]
            for idx, u in enumerate(users):
                team = Team.objects.create(workspace=ws, name=f"Team {prefix}-{idx}")
                TeamMember.objects.create(team=team, user=u)
                ch = NotificationChannel.objects.create(
                    workspace=ws,
                    name=f"Feishu {prefix}-{idx}",
                    channel_type=NotificationChannelType.FEISHU_WS,
                    config={"app_id": f"app_{idx}", "app_secret": "sec"},
                    is_active=True,
                )
                ChannelGatewayState.objects.create(
                    channel=ch,
                    status=GatewayConnectionStatus.CONNECTED,
                    last_heartbeat_at=now,
                )
                sched = OnCallSchedule.objects.create(
                    workspace=ws,
                    name=f"Sched {prefix}-{idx}",
                    notify_channel_ids=[ch.id],
                    is_active=True,
                )
                OnCallLayer.objects.create(
                    schedule=sched,
                    name="Primary",
                    priority=1,
                    start_time=now - timedelta(days=1),
                    user_ids=[u.id],
                )
                pol = EscalationPolicy.objects.create(workspace=ws, name=f"Pol {prefix}-{idx}", is_active=True)
                EscalationStep.objects.create(
                    policy=pol,
                    step_order=1,
                    target_type=EscalationTargetType.SCHEDULE,
                    schedule=sched,
                    notify_channel_ids=[ch.id],
                )
                RoutingRule.objects.create(
                    workspace=ws,
                    name=f"Rule {prefix}-{idx}",
                    priority=idx + 1,
                    target_type=RoutingTargetType.ESCALATION_POLICY,
                    escalation_policy=pol,
                    notify_channel_ids=[ch.id],
                    is_active=True,
                )
                Integration.objects.create(
                    workspace=ws,
                    name=f"Integ {prefix}-{idx}",
                    adapter_type=AdapterType.PROMETHEUS,
                    is_active=True,
                )

        _seed_batch("a", 2)
        with CaptureQueriesContext(connection) as ctx_small:
            evaluate_workspace_config_health(ws, at_time=now)

        _seed_batch("b", 12)
        with CaptureQueriesContext(connection) as ctx_large:
            evaluate_workspace_config_health(ws, at_time=now)

        assert len(ctx_small) <= 20, f"Unexpectedly high baseline query count: {len(ctx_small)}"
        assert len(ctx_large) == len(ctx_small), (
            f"Query count grew with entity count (N+1 detected!): small={len(ctx_small)}, large={len(ctx_large)}"
        )
