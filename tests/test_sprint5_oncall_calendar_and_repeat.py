"""Tests for Sprint 5 Module 2: ServiceCalendar, Calendar-Aware Routing, Escalation repeat_times Loop, My On-Call & ICS."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from apps.incidents.models import CalendarMatchMode, Incident, IncidentStatus, IncidentTimeline, RoutingRule
from apps.incidents.service import match_routing_rule
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import NotificationChannel, NotificationChannelType
from apps.oncall.calendar_engine import is_within_service_calendar
from apps.oncall.models import (
    CalendarExceptionType,
    EscalationPolicy,
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallSchedule,
    RotationType,
    ServiceCalendar,
    ServiceCalendarException,
)
from apps.pipeline.tasks import execute_escalation_step


def _mock_http_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b'{"errcode": 0}'
    resp.text = '{"errcode": 0}'
    resp.json.return_value = {"errcode": 0}
    return resp


@pytest.mark.django_db(transaction=True)
def test_service_calendar_crud_exceptions_and_routing_split(workspace_a, alice, bob, client_for):
    client = client_for(alice, workspace_a.id)

    # 1. Create workday ServiceCalendar via API
    cal_resp = client.post(
        "/api/v1/oncall/calendars/",
        {
            "name": "工作日 09:00-18:00",
            "timezone_name": "Asia/Shanghai",
            "work_days": [1, 2, 3, 4, 5],
            "time_windows": [{"start": "09:00", "end": "18:00"}],
        },
        format="json",
    )
    assert cal_resp.status_code == 201
    cal_id = cal_resp.data["id"]

    # Add holiday (Thursday 2026-10-01 off) and makeup workday (Saturday 2026-10-10 work)
    ex1 = client.post(
        f"/api/v1/oncall/calendars/{cal_id}/exceptions/",
        {"date": "2026-10-01", "exception_type": "off", "name": "国庆放假"},
        format="json",
    )
    assert ex1.status_code == 201
    ex2 = client.post(
        f"/api/v1/oncall/calendars/{cal_id}/exceptions/",
        {"date": "2026-10-10", "exception_type": "work", "name": "调休补班"},
        format="json",
    )
    assert ex2.status_code == 201

    sh_tz = ZoneInfo("Asia/Shanghai")
    # Normal Wednesday 10:30 -> in_hours
    wed_in = datetime(2026, 9, 30, 10, 30, tzinfo=sh_tz)
    # Normal Wednesday 21:00 -> off_hours
    wed_off = datetime(2026, 9, 30, 21, 0, tzinfo=sh_tz)
    # Holiday Thursday 2026-10-01 10:30 -> off_hours
    holiday_dt = datetime(2026, 10, 1, 10, 30, tzinfo=sh_tz)
    # Makeup workday Saturday 2026-10-10 14:00 -> in_hours
    makeup_dt = datetime(2026, 10, 10, 14, 0, tzinfo=sh_tz)

    cal = ServiceCalendar.objects.get(pk=cal_id)
    assert is_within_service_calendar(cal, at_time=wed_in)["matched"] is True
    assert is_within_service_calendar(cal, at_time=wed_off)["matched"] is False
    assert is_within_service_calendar(cal, at_time=holiday_dt)["matched"] is False
    assert is_within_service_calendar(cal, at_time=makeup_dt)["matched"] is True

    # Dry-Run check API
    chk = client.get(f"/api/v1/oncall/calendars/{cal_id}/check/", {"at": holiday_dt.isoformat()})
    assert chk.status_code == 200
    assert chk.data["matched"] is False
    assert "国庆放假" in chk.data["reason"]

    # Overnight window check (22:00 - 08:00 on Mon-Fri)
    night_cal = ServiceCalendar.objects.create(
        workspace=workspace_a,
        name="夜间保障",
        timezone_name="Asia/Shanghai",
        work_days=[1, 2, 3, 4, 5],
        time_windows=[{"start": "22:00", "end": "08:00"}],
    )
    assert is_within_service_calendar(night_cal, at_time=datetime(2026, 9, 30, 23, 15, tzinfo=sh_tz))["matched"] is True
    # Thursday 02:00 continues Wednesday's overnight window
    assert is_within_service_calendar(night_cal, at_time=datetime(2026, 10, 1, 2, 0, tzinfo=sh_tz))["matched"] is True
    # Thursday 12:00 is outside 22:00-08:00
    assert is_within_service_calendar(night_cal, at_time=datetime(2026, 10, 1, 12, 0, tzinfo=sh_tz))["matched"] is False

    # 2. Calendar-aware RoutingRule split (daytime vs off-hours)
    day_rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="白天研发路由",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "payment"}],
        target_type="users",
        target_user_ids=[alice.id],
        service_calendar=cal,
        calendar_match_mode=CalendarMatchMode.IN_HOURS,
    )
    night_rule = RoutingRule.objects.create(
        workspace=workspace_a,
        name="非工作时段 SRE 路由",
        priority=20,
        matchers=[{"key": "service", "op": "=", "value": "payment"}],
        target_type="users",
        target_user_ids=[bob.id],
        service_calendar=cal,
        calendar_match_mode=CalendarMatchMode.OFF_HOURS,
    )

    ev = {"title": "Pay latency", "severity": "P1", "labels": {"service": "payment"}}
    assert match_routing_rule(workspace_a.id, ev, at_time=wed_in).id == day_rule.id
    assert match_routing_rule(workspace_a.id, ev, at_time=wed_off).id == night_rule.id
    assert match_routing_rule(workspace_a.id, ev, at_time=holiday_dt).id == night_rule.id
    assert match_routing_rule(workspace_a.id, ev, at_time=makeup_dt).id == day_rule.id


@pytest.mark.django_db(transaction=True)
def test_escalation_repeat_times_loop_and_idempotency(workspace_a, alice, bob):
    ch = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="Test Webhook",
        channel_type=NotificationChannelType.WEBHOOK,
        config=encrypt_channel_config({"webhook_url": "https://example.com/hook"}),
        is_active=True,
    )
    policy = EscalationPolicy.objects.create(
        workspace=workspace_a,
        name="P0 2轮循环升级",
        repeat_times=2,
        repeat_interval_minutes=10,
    )
    EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[alice.id],
        notify_channel_ids=[ch.id],
    )
    EscalationStep.objects.create(
        policy=policy,
        step_order=2,
        delay_minutes=5,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[bob.id],
        notify_channel_ids=[ch.id],
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-REPEAT-001",
        group_key="grp-repeat-1",
        title="Core DB Down",
        severity="P0",
        status=IncidentStatus.TRIGGERED,
        escalation_policy=policy,
        triggered_at=timezone.now(),
    )

    with patch("apps.notifications.notifiers.providers.requests.request", return_value=_mock_http_ok()):
        # Round 0: L1 -> L2
        r0_l1 = execute_escalation_step(inc.id, 1, 0)
        assert r0_l1["sent_count"] == 1
        # Duplicate execution of (0, 1) must be skipped idempotently
        dup = execute_escalation_step(inc.id, 1, 0)
        assert dup["status"] == "already_executed"

        # Round 0 L2 executes and schedules Round 1 L1 (verify via apply_async mock in non-eager mode)
        with patch.object(execute_escalation_step, "apply_async") as mock_async:
            with patch("apps.pipeline.tasks.settings.CELERY_TASK_ALWAYS_EAGER", False):
                r0_l2 = execute_escalation_step(inc.id, 2, 0)
                assert r0_l2["sent_count"] == 1
                mock_async.assert_called_once_with(args=[inc.id, 1, 1, inc.escalation_epoch], countdown=600)

        # Round 1 L1 executes cleanly and updates escalation_repeat_count=1
        r1_l1 = execute_escalation_step(inc.id, 1, 1)
        assert r1_l1["repeat_round"] == 1
        assert r1_l1["sent_count"] == 1
        inc.refresh_from_db()
        assert inc.escalation_repeat_count == 1
        assert inc.current_escalation_level == 1
        assert IncidentTimeline.objects.filter(incident=inc, content__icontains="第 2 轮循环").exists()

        # Once acknowledged, further loop steps abort
        inc.status = IncidentStatus.ACKNOWLEDGED
        inc.save(update_fields=["status"])
        aborted = execute_escalation_step(inc.id, 2, 1)
        assert aborted["status"] == "already_handled"


@pytest.mark.django_db(transaction=True)
def test_my_oncall_shifts_aggregation_and_ics_export(workspace_a, alice, bob, client_for):
    client = client_for(alice, workspace_a.id)
    now = timezone.now()
    start_anchor = now - timedelta(days=1)

    sched1 = OnCallSchedule.objects.create(workspace=workspace_a, name="主站 SRE 一线")
    OnCallLayer.objects.create(
        schedule=sched1,
        name="主值班",
        priority=1,
        rotation_type=RotationType.WEEKLY,
        rotation_interval=1,
        handoff_hour=9,
        start_time=start_anchor,
        user_ids=[alice.id, bob.id],
    )
    sched2 = OnCallSchedule.objects.create(workspace=workspace_a, name="数据库二线")
    OnCallLayer.objects.create(
        schedule=sched2,
        name="主值班",
        priority=1,
        rotation_type=RotationType.DAILY,
        rotation_interval=2,
        handoff_hour=9,
        start_time=start_anchor,
        user_ids=[bob.id, alice.id],
    )

    resp = client.get("/api/v1/oncall/schedules/my-shifts/", {"days": 14})
    assert resp.status_code == 200
    assert resp.data["summary"]["active_schedule_count"] >= 1
    assert resp.data["summary"]["primary_days"] > 0
    assert len(resp.data["shifts"]) >= 2

    ics_resp = client.get("/api/v1/oncall/schedules/my-shifts-ics/", {"days": 14})
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp["Content-Type"]
    body = ics_resp.content.decode("utf-8")
    assert "BEGIN:VCALENDAR" in body
    assert "BEGIN:VEVENT" in body
    assert "END:VCALENDAR" in body
