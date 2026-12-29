"""Sprint 17 regression suite:
- S17-01: Fixed-time reachability simulation (schedule + override + service calendar + quiet hours + escalation)
          & stale-epoch concurrency protection on manual reassignment
- S17-02: Unified delivery evidence states (accepted / success / skipped / unknown / failed),
          no blind retry on ambiguous read-timeout, and manual verification workflow
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.decision_trace import build_alert_decision_trace
from apps.alerts.models import Alert, AlertStatus
from apps.incidents.models import Incident, IncidentStatus, IncidentTimeline, RoutingRule, RoutingTargetType
from apps.incidents.service import reassign_incident
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.dispatcher import build_incident_notification_context, dispatch_channel_notification
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.oncall.models import (
    EscalationPolicy,
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    RotationType,
    ServiceCalendar,
)
from apps.pipeline.tasks import dispatch_incident_initial, execute_escalation_step
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s17_env(db):
    cache.clear()
    admin = User.objects.create_user(username="s17_admin", password="Password123!", name="S17管理员")
    alice = User.objects.create_user(username="s17_alice", password="Password123!", name="值班Alice")
    bob = User.objects.create_user(username="s17_bob", password="Password123!", name="替班Bob")
    charlie = User.objects.create_user(username="s17_charlie", password="Password123!", name="二线Charlie")

    ws = Workspace.objects.create(name="S17 空间A", slug="s17-ws-a")
    ws_b = Workspace.objects.create(name="S17 空间B", slug="s17-ws-b")

    for u, role in (
        (admin, WorkspaceRole.OWNER),
        (alice, WorkspaceRole.MEMBER),
        (bob, WorkspaceRole.MEMBER),
        (charlie, WorkspaceRole.MEMBER),
    ):
        WorkspaceMember.objects.create(workspace=ws, user=u, role_code=role)
    WorkspaceMember.objects.create(workspace=ws_b, user=admin, role_code=WorkspaceRole.OWNER)

    team = Team.objects.create(workspace=ws, name="核心值班组")
    TeamMember.objects.create(team=team, user=alice, is_leader=True)
    TeamMember.objects.create(team=team, user=bob)

    ch_im = NotificationChannel.objects.create(
        workspace=ws,
        name="企微值班群",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": "https://example.invalid/wecom"},
        is_active=True,
    )
    ch_email = NotificationChannel.objects.create(
        workspace=ws,
        name="邮件通道",
        channel_type=NotificationChannelType.EMAIL,
        config={"host": "smtp.invalid", "port": 25, "from_addr": "ops@example.invalid"},
        is_active=True,
    )

    integ = Integration(
        workspace=ws,
        name="Prom-S17",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ.rotate_secret(save=False)
    integ.save()

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "charlie": charlie,
        "ws": ws,
        "ws_b": ws_b,
        "team": team,
        "ch_im": ch_im,
        "ch_email": ch_email,
        "integ": integ,
        "client": client,
    }


# ---------------------------------------------------------------------------
# S17-01: Fixed-Time Simulation & Reassign Concurrency Epoch Guard
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_s17_01_fixed_time_simulation_override_calendar_and_dnd(s17_env):
    ws = s17_env["ws"]
    sh = ZoneInfo("Asia/Shanghai")
    # Monday 2026-12-21 02:30 Asia/Shanghai (off-hours & inside quiet hours)
    sim_dt = datetime(2026, 12, 21, 2, 30, 0, tzinfo=sh)

    sched = OnCallSchedule.objects.create(
        workspace=ws,
        name="主值班表",
        team=s17_env["team"],
        timezone_name="Asia/Shanghai",
        notify_channel_ids=[s17_env["ch_im"].id],
        is_active=True,
    )
    OnCallLayer.objects.create(
        schedule=sched,
        name="日常轮班层",
        priority=1,
        rotation_type=RotationType.DAILY,
        rotation_interval=1,
        handoff_hour=9,
        start_time=datetime(2026, 12, 1, 9, 0, 0, tzinfo=sh),
        user_ids=[s17_env["alice"].id],
    )
    OnCallOverride.objects.create(
        schedule=sched,
        user=s17_env["bob"],
        starts_at=datetime(2026, 12, 21, 1, 0, 0, tzinfo=sh),
        ends_at=datetime(2026, 12, 21, 5, 0, 0, tzinfo=sh),
        reason="夜间临时替班",
    )

    # Charlie has quiet hours 23:00~08:00 bypassing only P0
    UserNotificationProfile.objects.create(
        user=s17_env["charlie"],
        preferences_json={
            "quiet_hours_enabled": True,
            "quiet_start_time": "23:00",
            "quiet_end_time": "08:00",
            "timezone_name": "Asia/Shanghai",
            "quiet_bypass_severities": ["P0"],
            "quiet_skip_when_oncall": True,
        },
    )

    cal = ServiceCalendar.objects.create(
        workspace=ws,
        name="工作日白班",
        timezone_name="Asia/Shanghai",
        work_days=[1, 2, 3, 4, 5],
        time_windows=[{"start": "09:00", "end": "18:00"}],
        is_active=True,
    )
    cal_b = ServiceCalendar.objects.create(
        workspace=s17_env["ws_b"],
        name="B空间日历",
        timezone_name="Asia/Shanghai",
        is_active=True,
    )

    pol = EscalationPolicy.objects.create(
        workspace=ws,
        name="核心支付二级升级",
        team=s17_env["team"],
        is_active=True,
    )
    EscalationStep.objects.create(
        policy=pol,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.SCHEDULE,
        schedule=sched,
        notify_channel_ids=[s17_env["ch_im"].id],
    )
    EscalationStep.objects.create(
        policy=pol,
        step_order=2,
        delay_minutes=15,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[s17_env["charlie"].id],
        notify_channel_ids=[s17_env["ch_email"].id],
    )

    # 1) P2 at 02:30 off_hours -> L1 hits Bob (override), L2 skips Charlie (quiet hours)
    res_p2 = s17_env["client"].post(
        f"/api/v1/oncall/escalation-policies/{pol.id}/simulate/",
        {
            "at_time": sim_dt.isoformat(),
            "severity": "P2",
            "calendar_id": cal.id,
            "calendar_match_mode": "off_hours",
        },
        format="json",
    )
    assert res_p2.status_code == 200, res_p2.data
    body = res_p2.data
    assert body["dry_run"] is True
    assert body["calendar_check"]["in_hours"] is False
    assert body["calendar_check"]["matched"] is True
    assert len(body["steps"]) == 2

    step1, step2 = body["steps"]
    assert step1["resolution_source"] == "override"
    assert [u["id"] for u in step1["resolved_users"]] == [s17_env["bob"].id]
    assert step1["will_notify_any"] is True

    assert [u["id"] for u in step2["resolved_users"]] == [s17_env["charlie"].id]
    assert step2["will_notify_any"] is False
    assert "免打扰" in step2["channel_deliveries"][0]["skip_reason"]

    # 2) Same timestamp with P0 -> Charlie bypasses quiet hours and IS reachable
    res_p0 = s17_env["client"].post(
        f"/api/v1/oncall/escalation-policies/{pol.id}/simulate/",
        {"at_time": sim_dt.isoformat(), "severity": "P0"},
        format="json",
    )
    assert res_p0.status_code == 200
    assert res_p0.data["steps"][1]["will_notify_any"] is True
    assert res_p0.data["reachable_steps"] == 2

    # 3) Cross-workspace calendar must be rejected with 400
    res_cross = s17_env["client"].post(
        f"/api/v1/oncall/escalation-policies/{pol.id}/simulate/",
        {"at_time": sim_dt.isoformat(), "calendar_id": cal_b.id},
        format="json",
    )
    assert res_cross.status_code == 400
    assert "calendar_id" in res_cross.data


@pytest.mark.django_db
def test_s17_01_reassign_bumps_epoch_and_blocks_stale_in_flight_dispatch(s17_env):
    ws = s17_env["ws"]
    pol = EscalationPolicy.objects.create(workspace=ws, name="策略1", team=s17_env["team"], is_active=True)
    EscalationStep.objects.create(
        policy=pol,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[s17_env["alice"].id],
        notify_channel_ids=[s17_env["ch_im"].id],
    )
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="规则1",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "order"}],
        target_type=RoutingTargetType.ESCALATION_POLICY,
        escalation_policy=pol,
        notify_channel_ids=[s17_env["ch_im"].id],
        is_active=True,
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S17-REASSIGN-1",
        group_key="gk-s17-1",
        routing_rule=rule,
        title="订单超时",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        team=s17_env["team"],
        assignee=s17_env["alice"],
        escalation_policy=pol,
        escalation_epoch=1,
        triggered_at=timezone.now(),
    )

    # Manually reassign while TRIGGERED -> must bump escalation_epoch from 1 -> 2
    updated = reassign_incident(inc, actor=s17_env["admin"], assignee=s17_env["bob"], comment="改派给 Bob")
    assert updated.assignee_id == s17_env["bob"].id
    assert updated.escalation_epoch == 2
    assert IncidentTimeline.objects.filter(
        incident=inc, meta__stale_escalation_invalidated=True, meta__escalation_epoch=2
    ).exists()

    # Stale epoch=1 in-flight tasks must abort cleanly with ZERO dispatches & preserve Bob as owner
    with patch("apps.pipeline.tasks.dispatch_channel_notification") as mock_disp:
        r1 = dispatch_incident_initial(inc.id, epoch=1)
        r2 = execute_escalation_step(inc.id, step_order=1, repeat_round=0, epoch=1)
        assert r1["status"] == "stale_epoch"
        assert r2["status"] == "stale_epoch"
        assert mock_disp.call_count == 0

    inc.refresh_from_db()
    assert inc.assignee_id == s17_env["bob"].id


# ---------------------------------------------------------------------------
# S17-02: Unified Delivery Evidence States & Manual Verification Workflow
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_s17_02_dnd_skip_recorded_as_skipped_not_success_and_traced(s17_env):
    ws = s17_env["ws"]
    UserNotificationProfile.objects.create(
        user=s17_env["charlie"],
        preferences_json={
            "quiet_hours_enabled": True,
            "quiet_start_time": "00:00",
            "quiet_end_time": "23:59",
            "timezone_name": "Asia/Shanghai",
            "quiet_bypass_severities": ["P0"],
            "quiet_skip_when_oncall": False,
        },
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S17-DND-1",
        group_key="gk-s17-dnd",
        title="非紧急磁盘预警",
        severity="P3",
        status=IncidentStatus.TRIGGERED,
        assignee=s17_env["charlie"],
        triggered_at=timezone.now(),
    )
    alert = Alert.objects.create(
        workspace=ws,
        integration=s17_env["integ"],
        incident=inc,
        fingerprint="fp-s17-dnd",
        title="非紧急磁盘预警",
        severity="P3",
        status=AlertStatus.FIRING,
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )

    ctx = build_incident_notification_context(inc)
    log = dispatch_channel_notification(
        s17_env["ch_email"],
        context=ctx,
        recipients=[s17_env["charlie"]],
        incident=inc,
        schedule_retry=True,
    )
    assert log.status == NotificationLogStatus.SKIPPED
    assert log.next_retry_at is None
    assert log.delivery_evidence_json["source"] == "user_preferences_or_dnd"

    # Decision trace Stage 7 must distinguish SKIPPED from SUCCESS
    trace = build_alert_decision_trace(alert)
    stages = {s["key"]: s for s in trace["stages"]}
    assert stages["notification"]["outcome"] == "skipped"
    assert "免打扰" in trace["no_notification_reason"]


@pytest.mark.django_db
def test_s17_02_read_timeout_unknown_no_blind_retry_and_manual_verify_api(s17_env):
    ws = s17_env["ws"]
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S17-UNK-1",
        group_key="gk-s17-unk",
        title="核心网关 502",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=s17_env["alice"],
        triggered_at=timezone.now(),
    )
    ctx = build_incident_notification_context(inc)

    class _TimeoutPlugin:
        def send(self, **kwargs):
            return NotificationResult(
                success=False,
                recipient="alice",
                error="HTTPSConnectionPool(host='qyapi.invalid'): Read timed out. (read timeout=10)",
            )

    class _OkPlugin:
        def send(self, **kwargs):
            return NotificationResult(
                success=True,
                recipient="alice",
                response_body='{"errcode":0,"msgid":"msg-ok-1"}',
                external_message_id="msg-ok-1",
            )

    with patch("apps.notifications.dispatcher.channel_plugin_registry.get", return_value=_TimeoutPlugin()):
        unk_log1 = dispatch_channel_notification(
            s17_env["ch_im"],
            context=ctx,
            recipients=[s17_env["alice"]],
            incident=inc,
            schedule_retry=True,
        )
        unk_log2 = dispatch_channel_notification(
            s17_env["ch_im"],
            context=ctx,
            recipients=[s17_env["alice"]],
            incident=inc,
            schedule_retry=True,
        )

    # Ambiguous read-timeout must be UNKNOWN with ZERO auto-retry scheduled
    assert unk_log1.status == NotificationLogStatus.UNKNOWN
    assert unk_log1.next_retry_at is None
    assert unk_log1.delivery_evidence_json.get("manual_verification_required") is True

    # Blind retry endpoint must refuse UNKNOWN unless verified or forced
    refuse_res = s17_env["client"].post(f"/api/v1/notifications/logs/{unk_log1.id}/retry/", {}, format="json")
    assert refuse_res.status_code == 400
    assert "结果未知" in str(refuse_res.data.get("detail", ""))

    # Verify log #1 as delivered -> transitions UNKNOWN -> SUCCESS + timeline audit
    ver_ok = s17_env["client"].post(
        f"/api/v1/notifications/logs/{unk_log1.id}/verify/",
        {"outcome": "delivered", "note": "已在企微群确认收到卡片"},
        format="json",
    )
    assert ver_ok.status_code == 200, ver_ok.data
    assert ver_ok.data["log"]["status"] == NotificationLogStatus.SUCCESS
    assert ver_ok.data["log"]["verified_by_name"] == "S17管理员"
    assert ver_ok.data["retried_log"] is None
    assert IncidentTimeline.objects.filter(
        incident=inc, meta__notification_log_id=unk_log1.id, meta__to_status=NotificationLogStatus.SUCCESS
    ).exists()

    # Verify log #2 as failed WITH trigger_retry=True -> marks FAILED + safely sends 1 retry
    with patch("apps.notifications.dispatcher.channel_plugin_registry.get", return_value=_OkPlugin()):
        ver_retry = s17_env["client"].post(
            f"/api/v1/notifications/logs/{unk_log2.id}/verify/",
            {"outcome": "failed", "note": "核实未收到，触发重发", "trigger_retry": True},
            format="json",
        )
    assert ver_retry.status_code == 200, ver_retry.data
    assert ver_retry.data["log"]["status"] == NotificationLogStatus.FAILED
    assert ver_retry.data["retried_log"] is not None
    assert ver_retry.data["retried_log"]["status"] == NotificationLogStatus.SUCCESS
    assert ver_retry.data["retried_log"]["external_message_id"] == "msg-ok-1"


@pytest.mark.django_db
def test_s17_02_accepted_status_preserved_and_traced(s17_env):
    ws = s17_env["ws"]
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-S17-ACC-1",
        group_key="gk-s17-acc",
        title="核心数据库主从延迟",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=s17_env["alice"],
        triggered_at=timezone.now(),
    )
    alert = Alert.objects.create(
        workspace=ws,
        integration=s17_env["integ"],
        incident=inc,
        fingerprint="fp-s17-acc",
        title="核心数据库主从延迟",
        severity="P1",
        status=AlertStatus.FIRING,
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )

    class _AcceptedPlugin:
        def send(self, **kwargs):
            return NotificationResult(
                success=True,
                recipient="alice",
                response_body='{"code":"OK","biz_id":"sms-20261220-001"}',
                delivery_status="accepted",
                external_message_id="sms-20261220-001",
                evidence={"provider": "aliyun_sms"},
            )

    with patch("apps.notifications.dispatcher.channel_plugin_registry.get", return_value=_AcceptedPlugin()):
        log = dispatch_channel_notification(
            s17_env["ch_im"],
            context=build_incident_notification_context(inc),
            recipients=[s17_env["alice"]],
            incident=inc,
            schedule_retry=False,
        )

    assert log.status == NotificationLogStatus.ACCEPTED
    assert log.external_message_id == "sms-20261220-001"

    list_res = s17_env["client"].get("/api/v1/notifications/logs/?status=accepted")
    assert list_res.status_code == 200
    assert list_res.data["count"] == 1
    assert list_res.data["results"][0]["can_verify"] is True
    assert list_res.data["results"][0]["status_label"] == "外部已受理"

    trace = build_alert_decision_trace(alert)
    stages = {s["key"]: s for s in trace["stages"]}
    assert stages["notification"]["outcome"] == "passed"
    assert "外部已受理" in stages["notification"]["outcome_label"]
