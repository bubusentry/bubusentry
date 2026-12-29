"""
Round 5 Code Review Comprehensive Fault-Injection & Concurrency Regression Suite (#01–#11).
Covers EVERY Round 5 finding from docs/code-review-2026-12-13-round-5.md:
  - #01: Stale StatusNotice edit cannot resurrect retracted notice or reset min_valid_publish_version;
         expected_revision mismatch returns 409; concurrent public edits allocate distinct publish_versions
         and independent subscriber deliveries.
  - #02: Inner workflow execution exception propagates to outer escalation event emission so
         escalated_event_pending stays True; recovery creates missing logs without re-sending IM channels.
  - #03: Concurrent workflow resolve-review confirmations are guarded by CAS on (id, NEEDS_REVIEW, step_key);
         stale/duplicate confirm returns 409 and downstream notification executes at most once.
  - #04: StatusPage resolve-delivery rejects terminal SUCCESS/SKIPPED, active-lease SENDING, and retracted
         versions with 409; single-row retry dispatches ONLY the targeted delivery_id.
  - #05: Incident resolve / ack / snooze / reopen mid-dispatch halts remaining unsent channels cleanly
         on both direct initial and tiered escalation paths.
  - #06: Workflow final-attempt expired-lease crash with non-idempotent in_flight_step_json transitions
         to NEEDS_REVIEW (not FAILED) with 0 auto-resend and allows operator reconciliation.
  - #07: Workflow create_status_draft requires explicit template & impact when use_ai_polish=False,
         persists notice + update atomically in one transaction, and matches strictly by source_idempotency_key.
  - #08: Governance report single Beat scan attempts any (subscription, period_key) at most once even
         when recovery fails inside the same schedule hour, honoring next_retry_at cooldown.
  - #09: SSE seq=0 -> 2 missed first event triggers resync_required; duplicate/out-of-order frames drop
         and trigger resync_required; _advance_workspace_seq atomically allocates strictly unique seqs.
  - #10: StatusPage deliveries paginate past 200 items (205 rows across 3 pages); VIEWER receives 403
         on resolve-delivery & resolve-review; GovernanceReportSubscription persists retry_grace_hours=0.
  - #11: StatusPage resolve-delivery retry returns structured HTTP 200 (enqueued=False) on broker outage
         instead of HTTP 500, and Beat recovers delivery exactly once when broker returns.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone as dt_tz
from unittest.mock import MagicMock, patch

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from apps.alerts import broadcaster as sse_broadcaster
from apps.alerts.broadcaster import _advance_workspace_seq, subscribe_workspace_events
from apps.alerts.models import WorkspaceStreamState
from apps.analytics.models import (
    GovernanceReportSubscription,
    GovernanceScheduledExecution,
    ReportPeriod,
)
from apps.analytics.tasks import compute_report_period_key, dispatch_due_governance_reports
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    RoutingRule,
)
from apps.incidents.service import ack_incident, reopen_incident, resolve_incident, snooze_incident
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.pipeline.tasks import (
    dispatch_incident_initial,
    execute_escalation_step,
    recover_due_escalations,
)
from apps.statuspage.models import (
    NoticeImpact,
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberChannelType,
    SubscriberDeliveryStatus,
)
from apps.statuspage.services import execute_status_subscriber_deliveries
from apps.statuspage.tasks import recover_pending_status_deliveries
from apps.statuspage.views import NoticeRevisionConflictError, StatusNoticeSerializer
from apps.workflows.engine import execute_deferred_workflow_log, execute_workflow
from apps.workflows.models import (
    EventWorkflow,
    WorkflowExecutionLog,
    WorkflowExecutionStatus,
    WorkflowTriggerEvent,
)
from apps.workflows.tasks import recover_pending_workflows
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def r5_env(db):
    owner = User.objects.create_user(
        username="r5_owner",
        password="Password123!",
        email="r5_owner@example.com",
        name="R5负责人",
    )
    viewer = User.objects.create_user(
        username="r5_viewer",
        password="Password123!",
        email="r5_viewer@example.com",
        name="R5只读成员",
    )
    ws = Workspace.objects.create(name="R5 QA Space", slug="r5-qa-space")
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)

    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    viewer_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "owner": owner,
        "viewer": viewer,
        "ws": ws,
        "client": client,
        "viewer_client": viewer_client,
    }


def _make_channel(ws, name: str) -> NotificationChannel:
    return NotificationChannel.objects.create(
        workspace=ws,
        name=name,
        channel_type=NotificationChannelType.WEBHOOK,
        config={"url": f"https://hook.example.test/{name}"},
        is_active=True,
    )


def _make_incident(ws, owner, title: str, **extra) -> Incident:
    defaults = {
        "workspace": ws,
        "incident_no": f"INC-R5-{uuid.uuid4().hex[:8].upper()}",
        "title": title,
        "severity": "P1",
        "status": IncidentStatus.TRIGGERED,
        "assignee": owner,
        "triggered_at": timezone.now(),
    }
    defaults.update(extra)
    return Incident.objects.create(**defaults)


def _make_fake_log(log_id: int = 1, status: str = NotificationLogStatus.SUCCESS):
    obj = MagicMock()
    obj.id = log_id
    obj.status = status
    obj.response_body = "ok"
    return obj


# ---------------------------------------------------------------------------
# #01 StatusPage optimistic concurrency & distinct versions on concurrent edits
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_01_statuspage_stale_edit_cannot_resurrect_retracted_and_concurrent_updates_distinct_versions(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]
    client = r5_env["client"]

    page = StatusPage.objects.create(workspace=ws, name="核心支付状态页", slug="r5-pay", title="支付状态")
    StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.WEBHOOK,
        target="https://sub.example.test/hook",
        is_active=True,
    )

    with patch("apps.statuspage.services.schedule_status_delivery_task", return_value=(True, "")):
        r_create = client.post(
            "/api/v1/status-pages/notices/",
            {
                "status_page": page.id,
                "title": "初始通报",
                "status": NoticeStatus.INVESTIGATING,
                "impact": NoticeImpact.MAJOR,
                "initial_message": "正在排查支付延迟",
                "is_published": True,
                "notify_subscribers": True,
            },
            format="json",
        )
        assert r_create.status_code == 201
        notice_id = r_create.data["id"]
        assert r_create.data["revision"] == 1
        assert r_create.data["publish_version"] == 1

        # Request A reads published v1 BEFORE retract
        stale_notice_a1 = StatusNotice.objects.get(pk=notice_id)
        stale_notice_a2 = StatusNotice.objects.get(pk=notice_id)
        req = APIRequestFactory().patch(f"/api/v1/status-pages/notices/{notice_id}/")
        req.user = owner
        req.workspace = ws
        req.workspace_id = ws.id

        # 1a: Serializer WITH expected_revision=1 validated before retract -> fails 409 after retract
        ser_with_rev = StatusNoticeSerializer(
            instance=stale_notice_a1,
            data={"title": "标题修改A1", "expected_revision": 1},
            partial=True,
            context={"request": req},
        )
        assert ser_with_rev.is_valid(), ser_with_rev.errors

        # 1b: Legacy serializer WITHOUT expected_revision validated before retract
        ser_no_rev = StatusNoticeSerializer(
            instance=stale_notice_a2,
            data={"title": "标题修改A2"},
            partial=True,
            context={"request": req},
        )
        assert ser_no_rev.is_valid(), ser_no_rev.errors

        # Request B retracts via API
        r_retract = client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {"is_published": False, "expected_revision": 1},
            format="json",
        )
        assert r_retract.status_code == 200
        db_after_retract = StatusNotice.objects.get(pk=notice_id)
        assert db_after_retract.is_published is False
        assert db_after_retract.min_valid_publish_version == 2
        assert db_after_retract.revision == 2

        # Saving ser_with_rev raises 409 conflict
        with pytest.raises(NoticeRevisionConflictError):
            ser_with_rev.save()

        # Saving ser_no_rev must NOT resurrect is_published or reset min_valid_publish_version
        ser_no_rev.save()
        db_after_stale = StatusNotice.objects.get(pk=notice_id)
        assert db_after_stale.title == "标题修改A2"
        assert db_after_stale.is_published is False
        assert db_after_stale.min_valid_publish_version == 2
        assert db_after_stale.revision == 3

        # Re-publish cleanly to test concurrent public edits
        r_repub = client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {
                "is_published": True,
                "initial_message": "重新公开正文",
                "notify_subscribers": True,
                "expected_revision": 3,
            },
            format="json",
        )
        assert r_repub.status_code == 200
        cur_ver = r_repub.data["publish_version"]
        cur_rev = r_repub.data["revision"]

        # Two edits both read the same snapshot before either saves
        snap_alpha = StatusNotice.objects.get(pk=notice_id)
        snap_beta = StatusNotice.objects.get(pk=notice_id)
        ser_alpha = StatusNoticeSerializer(
            instance=snap_alpha,
            data={"initial_message": "公开进展 alpha", "notify_subscribers": True},
            partial=True,
            context={"request": req},
        )
        ser_beta = StatusNoticeSerializer(
            instance=snap_beta,
            data={"initial_message": "公开进展 beta", "notify_subscribers": True},
            partial=True,
            context={"request": req},
        )
        assert ser_alpha.is_valid(), ser_alpha.errors
        assert ser_beta.is_valid(), ser_beta.errors

        ser_alpha.save()
        ser_beta.save()

        final_notice = StatusNotice.objects.get(pk=notice_id)
        assert final_notice.publish_version == cur_ver + 2
        assert final_notice.revision == cur_rev + 2
        pub_msgs = list(
            StatusNoticeUpdate.objects.filter(notice=final_notice, is_public=True).values_list("message", flat=True)
        )
        assert "公开进展 alpha" in pub_msgs
        assert "公开进展 beta" in pub_msgs
        # Distinct deliveries exist for BOTH alpha's version and beta's version
        assert StatusSubscriberDelivery.objects.filter(
            notice=final_notice, publish_version=cur_ver + 1
        ).count() == 1
        assert StatusSubscriberDelivery.objects.filter(
            notice=final_notice, publish_version=cur_ver + 2
        ).count() == 1

        # add-update with stale expected_revision returns 409 Conflict
        r_stale_add = client.post(
            f"/api/v1/status-pages/notices/{notice_id}/add-update/",
            {"status": NoticeStatus.MONITORING, "message": "观察中", "expected_revision": cur_rev},
            format="json",
        )
        assert r_stale_add.status_code == 409


# ---------------------------------------------------------------------------
# #02 Inner workflow exception propagates & preserves escalated_event_pending
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_02_inner_workflow_exception_propagates_and_preserves_escalated_event_pending(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]

    ch_l2 = _make_channel(ws, "r5_l2_ch")
    policy = EscalationPolicy.objects.create(workspace=ws, name="R5升级策略", is_active=True)
    EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[owner.id],
        notify_channel_ids=[ch_l2.id],
    )
    EscalationStep.objects.create(
        policy=policy,
        step_order=2,
        delay_minutes=5,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[owner.id],
        notify_channel_ids=[ch_l2.id],
    )
    inc = _make_incident(ws, owner, "R5升级测试故障", escalation_policy=policy)

    wf1 = EventWorkflow.objects.create(
        workspace=ws,
        name="L2升级工作流1",
        trigger_event=WorkflowTriggerEvent.INCIDENT_ESCALATED,
        priority=10,
        match_all=True,
        matchers=[],
        steps_json=[{"id": "s1", "type": "add_timeline_note", "name": "记录1", "config": {"content": "wf1 ok"}}],
        is_active=True,
    )
    wf2 = EventWorkflow.objects.create(
        workspace=ws,
        name="L2升级工作流2",
        trigger_event=WorkflowTriggerEvent.INCIDENT_ESCALATED,
        priority=20,
        match_all=True,
        matchers=[],
        steps_json=[{"id": "s1", "type": "add_timeline_note", "name": "记录2", "config": {"content": "wf2 ok"}}],
        is_active=True,
    )

    channel_calls = []

    def _fake_channel_dispatch(ch, **kwargs):
        channel_calls.append(ch.id)
        return _make_fake_log(len(channel_calls))

    real_execute_workflow = execute_workflow
    fail_second = {"active": True}

    def _flaky_execute_workflow(workflow, *args, **kwargs):
        if fail_second["active"] and workflow is not None and workflow.id == wf2.id:
            raise RuntimeError("injected inner workflow failure on wf2")
        return real_execute_workflow(workflow, *args, **kwargs)

    with (
        patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_fake_channel_dispatch),
        patch("apps.workflows.engine.execute_workflow", side_effect=_flaky_execute_workflow),
    ):
        res = execute_escalation_step(inc.id, step_order=2, repeat_round=0, epoch=inc.escalation_epoch)
        assert res["sent_count"] == 1

    exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=2, repeat_round=0)
    assert exec_row.escalated_event_pending is True
    assert exec_row.escalated_event_emitted_at is None
    # Because emit_pending_escalation_event wraps dispatch inside transaction.atomic(),
    # wf2's failure rolled back the partial emission cleanly (0 orphaned logs).
    assert WorkflowExecutionLog.objects.filter(workflow=wf1).count() == 0
    assert WorkflowExecutionLog.objects.filter(workflow=wf2).count() == 0

    # Now remove fault and run Beat recovery -> wf2 runs, wf1 is NOT duplicated, IM channel is NOT re-sent
    fail_second["active"] = False
    with (
        patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_fake_channel_dispatch),
        patch("apps.workflows.engine.execute_workflow", side_effect=_flaky_execute_workflow),
    ):
        rec = recover_due_escalations()
        assert rec["events_emitted"] == 1

    exec_row.refresh_from_db()
    assert exec_row.escalated_event_pending is False
    assert exec_row.escalated_event_emitted_at is not None
    assert WorkflowExecutionLog.objects.filter(workflow=wf1).count() == 1
    assert WorkflowExecutionLog.objects.filter(workflow=wf2).count() == 1
    assert len(channel_calls) == 1


# ---------------------------------------------------------------------------
# #03 Concurrent workflow resolve-review runs next notification at most once
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_03_concurrent_workflow_review_confirmation_runs_next_notification_once(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]
    client = r5_env["client"]

    ch_a = _make_channel(ws, "r5_wf_ch_a")
    ch_b = _make_channel(ws, "r5_wf_ch_b")
    inc = _make_incident(ws, owner, "R5工作流核对并发测试", severity="P0")
    wf = EventWorkflow.objects.create(
        workspace=ws,
        name="双通知工作流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {"id": "step_a", "type": "send_notification", "name": "通知A", "config": {"channel_id": ch_a.id}},
            {"id": "step_b", "type": "send_notification", "name": "通知B", "config": {"channel_id": ch_b.id}},
        ],
        is_active=True,
    )
    step_key = f"wflog:test:step_a:send_notification"
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow=wf,
        workflow_name=wf.name,
        trigger_event=wf.trigger_event,
        target_type="incident",
        target_id=inc.id,
        target_label=inc.incident_no,
        matched=True,
        status=WorkflowExecutionStatus.NEEDS_REVIEW,
        pending_steps_json=wf.steps_json,
        step_results_json=[
            {
                "id": "step_a",
                "type": "send_notification",
                "name": "通知A",
                "status": "uncertain",
                "summary": "",
                "error": "进程中断",
                "duration_ms": 0,
                "idempotency_key": step_key,
            }
        ],
        in_flight_step_json={
            "id": "step_a",
            "type": "send_notification",
            "name": "通知A",
            "idempotency_key": step_key,
            "idempotent": False,
        },
        context_meta_json={"incident_id": inc.id},
    )

    sent_channels = []

    def _fake_notify(ch, *args, **kwargs):
        sent_channels.append(ch.id)
        return _make_fake_log(len(sent_channels))

    queued_ids = []

    def _fake_delay(log_id):
        queued_ids.append(log_id)
        execute_deferred_workflow_log(log_id)

    with (
        patch("apps.workflows.tasks.execute_deferred_workflow_task.delay", side_effect=_fake_delay),
        patch("apps.notifications.dispatcher.dispatch_channel_notification", side_effect=_fake_notify),
    ):
        # Caller A confirms -> 200 OK, enqueues once, step B executes once
        r1 = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {
                "action": "confirm_succeeded",
                "note": "A确认",
                "expected_step_key": step_key,
                "expected_review_version": log.review_version,
            },
            format="json",
        )
        assert r1.status_code == 200
        assert r1.data["enqueued"] is True

        # Caller B submits stale duplicate confirmation -> 409 Conflict, 0 extra sends
        r2 = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {
                "action": "confirm_succeeded",
                "note": "B重复确认",
                "expected_step_key": step_key,
                "expected_review_version": log.review_version,
            },
            format="json",
        )
        assert r2.status_code == 409

        # Caller C submits conflicting retry_step -> 409 Conflict
        r3 = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {
                "action": "retry_step",
                "expected_step_key": step_key,
                "expected_review_version": log.review_version,
            },
            format="json",
        )
        assert r3.status_code == 409

    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.SUCCEEDED
    assert queued_ids == [log.id]
    assert sent_channels == [ch_b.id]
    assert len(log.context_meta_json.get("reconciliations", [])) == 1


# ---------------------------------------------------------------------------
# #04 StatusPage resolve-delivery terminal/lease guards & single delivery_id retry
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_04_statuspage_resolve_delivery_blocks_terminal_active_sending_and_retries_only_target_row(r5_env):
    ws = r5_env["ws"]
    client = r5_env["client"]

    page = StatusPage.objects.create(workspace=ws, name="R5投递页", slug="r5-deliv", title="状态")
    sub_a = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://a.example.test/hook"
    )
    sub_b = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://b.example.test/hook"
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="投递保护测试",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=True,
        publish_version=1,
        min_valid_publish_version=1,
    )
    StatusNoticeUpdate.objects.create(notice=notice, status=NoticeStatus.INVESTIGATING, message="正文", is_public=True)

    del_a = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        notice=notice,
        subscriber=sub_a,
        publish_version=1,
        status=SubscriberDeliveryStatus.UNKNOWN,
        attempt_count=3,
    )
    del_b = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        notice=notice,
        subscriber=sub_b,
        publish_version=1,
        status=SubscriberDeliveryStatus.FAILED,
        attempt_count=2,
        error_msg="502",
    )

    # 1. Confirm del_a as sent -> SUCCESS, then trying to retry del_a returns 409
    r_confirm = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {"delivery_id": del_a.id, "action": "confirm_sent"},
        format="json",
    )
    assert r_confirm.status_code == 200
    r_retry_terminal = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {"delivery_id": del_a.id, "action": "retry"},
        format="json",
    )
    assert r_retry_terminal.status_code == 409

    # 2. Active-lease SENDING row cannot be reconciled or retried -> 409
    StatusSubscriberDelivery.objects.filter(pk=del_a.pk).update(
        status=SubscriberDeliveryStatus.SENDING,
        lease_expires_at=timezone.now() + timedelta(minutes=5),
    )
    r_active = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {"delivery_id": del_a.id, "action": "retry"},
        format="json",
    )
    assert r_active.status_code == 409

    # 3. Retrying FAILED del_a dispatches ONLY sub_a; FAILED del_b remains completely untouched
    StatusSubscriberDelivery.objects.filter(pk=del_a.pk).update(
        status=SubscriberDeliveryStatus.FAILED,
        attempt_count=2,
        lease_expires_at=None,
    )
    dispatched_targets = []

    def _fake_schedule(notice_id, publish_version, *, delivery_id=None):
        assert delivery_id == del_a.id
        execute_status_subscriber_deliveries(notice_id, publish_version, delivery_id=delivery_id)
        return True, ""

    def _fake_post(url, **kwargs):
        dispatched_targets.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    with (
        patch("apps.statuspage.commands.schedule_status_delivery_task", side_effect=_fake_schedule),
        patch("apps.statuspage.services.requests.post", side_effect=_fake_post),
    ):
        r_single = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": del_a.id, "action": "retry"},
            format="json",
        )
        assert r_single.status_code == 200
        assert r_single.data["enqueued"] is True

    del_a.refresh_from_db()
    del_b.refresh_from_db()
    assert dispatched_targets == ["https://a.example.test/hook"]
    assert del_a.status == SubscriberDeliveryStatus.SUCCESS
    assert del_b.status == SubscriberDeliveryStatus.FAILED
    assert del_b.attempt_count == 2

    # 4. Retracted notice blocks retry on del_b -> 409
    StatusNotice.objects.filter(pk=notice.pk).update(is_published=False, min_valid_publish_version=2)
    r_retracted = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {"delivery_id": del_b.id, "action": "retry"},
        format="json",
    )
    assert r_retracted.status_code == 409


# ---------------------------------------------------------------------------
# #05 Incident resolve / ack / snooze / reopen mid-dispatch stops remaining channels
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_05_incident_resolved_acked_snoozed_reopened_stops_remaining_channels(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]

    ch1 = _make_channel(ws, "r5_stop_ch1")
    ch2 = _make_channel(ws, "r5_stop_ch2")
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="双渠道直发路由",
        matchers=[],
        notify_channel_ids=[ch1.id, ch2.id],
        is_active=True,
    )

    # Case A: Resolve incident inside ch1 callback -> ch2 NEVER called
    inc_a = _make_incident(ws, owner, "解决停派", routing_rule=rule)
    called_a = []

    def _on_ch_resolve(ch, **kwargs):
        called_a.append(ch.id)
        if len(called_a) == 1:
            resolve_incident(inc_a, actor=owner, comment="已人工恢复")
        return _make_fake_log(len(called_a))

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_on_ch_resolve):
        res_a = dispatch_incident_initial(inc_a.id, epoch=inc_a.escalation_epoch)
    assert res_a["status"] == "incident_handled"
    assert res_a["sent_count"] == 1
    assert len(called_a) == 1

    # Case B: Tiered escalation + Acknowledge inside ch1 callback -> ch2 NEVER called & L2 NOT enqueued
    policy = EscalationPolicy.objects.create(workspace=ws, name="双渠道升级", is_active=True)
    EscalationStep.objects.create(
        policy=policy,
        step_order=1,
        delay_minutes=0,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[owner.id],
        notify_channel_ids=[ch1.id, ch2.id],
    )
    EscalationStep.objects.create(
        policy=policy,
        step_order=2,
        delay_minutes=5,
        target_type=EscalationTargetType.USERS,
        target_user_ids=[owner.id],
        notify_channel_ids=[ch2.id],
    )
    inc_b = _make_incident(ws, owner, "认领停派", escalation_policy=policy)
    called_b = []

    def _on_ch_ack(ch, **kwargs):
        called_b.append(ch.id)
        if len(called_b) == 1:
            ack_incident(inc_b, actor=owner)
        return _make_fake_log(len(called_b))

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_on_ch_ack):
        res_b = execute_escalation_step(inc_b.id, step_order=1, repeat_round=0, epoch=inc_b.escalation_epoch)
    assert res_b["status"] == "incident_handled"
    assert res_b["sent_count"] == 1
    assert res_b["next_enqueued"] is False
    assert len(called_b) == 1

    # Case C: Snooze inside ch1 callback -> ch2 pauses as PARTIAL, resumes ONLY ch2 after snooze ends
    inc_c = _make_incident(ws, owner, "暂缓停派", routing_rule=rule)
    called_c = []

    def _on_ch_snooze(ch, **kwargs):
        called_c.append(ch.id)
        if len(called_c) == 1:
            snooze_incident(inc_c, actor=owner, minutes=30)
        return _make_fake_log(len(called_c))

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_on_ch_snooze):
        res_c1 = dispatch_incident_initial(inc_c.id, epoch=inc_c.escalation_epoch)
    assert res_c1["status"] == "snoozed"
    assert res_c1["sent_count"] == 1
    assert len(called_c) == 1
    exec_c = IncidentEscalationExecution.objects.get(incident=inc_c, step_order=0)
    assert exec_c.status == EscalationExecutionStatus.PARTIAL

    # Clear snooze -> resume sends ONLY remaining channel (total 2 calls across both runs, no duplicate ch1!)
    Incident.objects.filter(pk=inc_c.pk).update(snoozed_until=timezone.now() - timedelta(seconds=5))
    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_on_ch_snooze):
        res_c2 = dispatch_incident_initial(inc_c.id, epoch=inc_c.escalation_epoch)
    assert res_c2["status"] == EscalationExecutionStatus.SUCCEEDED
    assert res_c2["sent_count"] == 2
    assert len(called_c) == 2
    assert len(set(called_c)) == 2

    # Case D: Resolve + Reopen (epoch bump) inside ch1 callback -> stale epoch stops before ch2
    inc_d = _make_incident(ws, owner, "重开代次停派", routing_rule=rule)
    orig_epoch = inc_d.escalation_epoch
    called_d = []

    def _on_ch_reopen(ch, **kwargs):
        called_d.append(ch.id)
        if len(called_d) == 1:
            resolve_incident(inc_d, actor=owner, comment="临时恢复")
            inc_d.refresh_from_db()
            reopen_incident(inc_d, actor=owner, comment="复发重开")
        return _make_fake_log(len(called_d))

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_on_ch_reopen):
        res_d = dispatch_incident_initial(inc_d.id, epoch=orig_epoch)
    assert res_d["status"] in ("stale_epoch", "lease_lost")
    assert len(called_d) == 1


# ---------------------------------------------------------------------------
# #06 Workflow final-attempt expired-lease crash enters NEEDS_REVIEW (not FAILED)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_06_workflow_final_attempt_in_flight_crash_enters_needs_review_not_failed(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]
    client = r5_env["client"]

    ch = _make_channel(ws, "r5_final_crash_ch")
    inc = _make_incident(ws, owner, "末次崩溃核对", severity="P0")
    step_key = "wflog:final:step_1:send_notification"
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow=None,
        workflow_name="末次尝试工作流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        target_label=inc.incident_no,
        matched=True,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=3,
        lease_expires_at=timezone.now() - timedelta(minutes=5),
        pending_steps_json=[
            {"id": "step_1", "type": "send_notification", "name": "关键通知", "config": {"channel_id": ch.id}}
        ],
        step_results_json=[],
        in_flight_step_json={
            "id": "step_1",
            "type": "send_notification",
            "name": "关键通知",
            "idempotency_key": step_key,
            "idempotent": False,
        },
        context_meta_json={"incident_id": inc.id},
    )

    with patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_notify:
        rec = recover_pending_workflows(max_attempts=3)
        assert rec["needs_review"] == 1
        assert rec["exhausted"] == 0
        assert rec["enqueued"] == 0
        assert mock_notify.call_count == 0

    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.NEEDS_REVIEW
    assert log.step_results_json[-1]["status"] == "uncertain"

    # Operator can reconcile via API
    with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay", return_value=None):
        r = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {
                "action": "skip_step",
                "note": "已人工核实无需发送",
                "expected_step_key": step_key,
                "expected_review_version": log.review_version,
            },
            format="json",
        )
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# #07 create_status_draft atomic tx, config-first without AI, strict key match
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_07_create_status_draft_atomic_and_requires_config_without_ai(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]

    page = StatusPage.objects.create(workspace=ws, name="R5草稿状态页", slug="r5-draft", title="状态页")
    inc = _make_incident(ws, owner, "数据库连接超时", severity="P0")

    # 1. Missing template/impact with use_ai_polish=False fails cleanly (Configuration-First)
    wf_missing = EventWorkflow.objects.create(
        workspace=ws,
        name="未配模板草稿流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {
                "id": "draft_1",
                "type": "create_status_draft",
                "name": "草稿",
                "config": {"status_page_id": page.id, "use_ai_polish": False},
            }
        ],
        is_active=True,
    )
    log_missing = execute_workflow(
        wf_missing, workspace_id=ws.id, trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED, incident=inc
    )
    assert log_missing.status == WorkflowExecutionStatus.FAILED
    assert StatusNotice.objects.filter(status_page=page).count() == 0

    # 2. Crash between StatusNotice and StatusNoticeUpdate rolls back StatusNotice atomically (0 orphan notice!)
    wf_ok = EventWorkflow.objects.create(
        workspace=ws,
        name="完整配置草稿流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {
                "id": "draft_atomic",
                "type": "create_status_draft",
                "name": "创建原子草稿",
                "config": {
                    "status_page_id": page.id,
                    "use_ai_polish": False,
                    "title_template": "服务异常：{title}",
                    "message_template": "故障 {incident_no}（{severity}）正在紧急处理中。",
                    "impact": NoticeImpact.MAJOR,
                },
            }
        ],
        is_active=True,
    )
    with patch("apps.statuspage.models.StatusNoticeUpdate.objects.create", side_effect=RuntimeError("simulated crash")):
        log_crash = execute_workflow(
            wf_ok, workspace_id=ws.id, trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED, incident=inc
        )
    assert log_crash.status == WorkflowExecutionStatus.FAILED
    assert StatusNotice.objects.filter(status_page=page).count() == 0

    # 3. Existing manual draft on same incident is NOT reused; workflow creates its own keyed draft
    manual_draft = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        linked_incident=inc,
        title="人工手写草稿",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=False,
    )
    StatusNoticeUpdate.objects.create(
        notice=manual_draft, status=NoticeStatus.INVESTIGATING, message="人工正文", is_public=False
    )

    log_ok = execute_workflow(
        wf_ok,
        workspace_id=ws.id,
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        incident=inc,
    )
    assert log_ok.status == WorkflowExecutionStatus.SUCCEEDED
    assert StatusNotice.objects.filter(status_page=page, linked_incident=inc).count() == 2
    wf_draft = StatusNotice.objects.filter(status_page=page, linked_incident=inc).exclude(pk=manual_draft.pk).get()
    assert wf_draft.source_idempotency_key != ""
    assert wf_draft.updates.count() == 1
    assert wf_draft.impact == NoticeImpact.MAJOR


# ---------------------------------------------------------------------------
# #08 Governance single scan attempts same cycle at most once + next_retry_at
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_08_governance_single_scan_attempts_same_cycle_at_most_once(r5_env):
    ws = r5_env["ws"]
    ch = _make_channel(ws, "r5_gov_ch")

    sub = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="周一治理周报",
        period=ReportPeriod.WEEKLY,
        schedule_day=1,  # Monday
        schedule_hour=9,
        retry_grace_hours=24,
        timezone_name="UTC",
        channel=ch,
        is_active=True,
    )
    mon_0905 = datetime(2026, 12, 14, 9, 5, 0, tzinfo=dt_tz.utc)
    mon_0920 = datetime(2026, 12, 14, 9, 20, 0, tzinfo=dt_tz.utc)
    mon_0935 = datetime(2026, 12, 14, 9, 35, 0, tzinfo=dt_tz.utc)
    period_key = compute_report_period_key(sub, mon_0905, "UTC")

    # Claimed at 09:05, lease expired at 09:20
    exec_row = GovernanceScheduledExecution.objects.create(
        workspace=ws,
        subscription=sub,
        period_key=period_key,
        scheduled_for=mon_0905,
        status="running",
        attempt_count=1,
        lease_expires_at=mon_0920,
    )

    send_calls = []

    def _timeout_send(s, **kwargs):
        send_calls.append(s.id)
        raise TimeoutError("simulated webhook timeout")

    with patch("apps.analytics.tasks.send_governance_report", side_effect=_timeout_send):
        res1 = dispatch_due_governance_reports(now_override=mon_0935)
        assert len(send_calls) == 1
        assert res1["failed"] == 1

        exec_row.refresh_from_db()
        assert exec_row.status == "failed"
        assert exec_row.next_retry_at is not None
        assert exec_row.next_retry_at > mon_0935

        # Scan 1 minute later (before next_retry_at) does NOT retry yet
        res2 = dispatch_due_governance_reports(now_override=mon_0935 + timedelta(minutes=1))
        assert len(send_calls) == 1
        assert res2["failed"] == 0

        # Scan after cooldown retries once
        res3 = dispatch_due_governance_reports(now_override=mon_0935 + timedelta(minutes=6))
        assert len(send_calls) == 2
        assert res3["failed"] == 1


# ---------------------------------------------------------------------------
# #09 SSE seq=0 missed first event triggers resync; out-of-order dropped; atomic seq
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_09_sse_seq_zero_missed_first_event_resync_and_concurrent_seq_unique(r5_env, settings):
    ws = r5_env["ws"]
    settings.REDIS_URL = "redis://127.0.0.1:6379/15"
    WorkspaceStreamState.objects.update_or_create(workspace_id=ws.id, defaults={"event_seq": 0})

    # 1. Atomic sequence allocation returns strictly unique consecutive ints
    WorkspaceStreamState.objects.filter(workspace_id=ws.id).update(event_seq=9)
    s1 = _advance_workspace_seq(ws.id)
    s2 = _advance_workspace_seq(ws.id)
    assert (s1, s2) == (10, 11)

    # 2. Connected at seq=0, miss seq=1, receive seq=2 -> resync_required; then stale seq=1 -> resync_required & dropped
    WorkspaceStreamState.objects.filter(workspace_id=ws.id).update(event_seq=0)
    queue_msgs = [
        {"type": "message", "data": json.dumps({"type": "alert.created", "seq": 2, "data": {"id": 2}})},
        {"type": "message", "data": json.dumps({"type": "alert.created", "seq": 1, "data": {"id": 1}})},
    ]

    class _FakePubSub:
        async def subscribe(self, channel):
            return None

        async def get_message(self, ignore_subscribe_messages=True, timeout=1.0):
            if queue_msgs:
                return queue_msgs.pop(0)
            return None

        async def unsubscribe(self, channel):
            return None

        async def close(self):
            return None

    class _FakeRedis:
        def pubsub(self):
            return _FakePubSub()

        async def close(self):
            return None

    async def _collect():
        frames = []
        with patch("redis.asyncio.from_url", return_value=_FakeRedis()):
            gen = subscribe_workspace_events(ws.id, heartbeat_seconds=0.05)
            async for raw in gen:
                frames.append(raw)
                if len(frames) >= 4:
                    break
            await gen.aclose()
        return frames

    frames = asyncio.run(_collect())
    assert "event: connected" in frames[0]
    assert '"latest_seq": 0' in frames[0]
    assert "event: resync_required" in frames[1]
    assert '"last_seen_seq": 0' in frames[1]
    assert '"latest_seq": 2' in frames[1]
    assert "event: alert.created" in frames[2]
    assert '"seq": 2' in frames[2]
    # Stale seq=1 must trigger seq_out_of_order resync and NOT be forwarded as alert.created
    assert "event: resync_required" in frames[3]
    assert "seq_out_of_order" in frames[3]
    assert all('"id": 1' not in f for f in frames)


# ---------------------------------------------------------------------------
# #10 Pagination past 200 deliveries + VIEWER RBAC 403 + retry_grace_hours=0
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_10_statuspage_deliveries_pagination_201_items_rbac_and_grace_zero(r5_env):
    ws = r5_env["ws"]
    owner = r5_env["owner"]
    client = r5_env["client"]
    viewer_client = r5_env["viewer_client"]

    page = StatusPage.objects.create(workspace=ws, name="分页状态页", slug="r5-page-205", title="分页测试")
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="大规模订阅通报",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=True,
        publish_version=1,
    )
    StatusSubscriber.objects.bulk_create(
        [
            StatusSubscriber(
                workspace=ws,
                status_page=page,
                channel_type=SubscriberChannelType.WEBHOOK,
                target=f"https://sub-{i}.example.test/hook",
            )
            for i in range(205)
        ]
    )
    subs = list(StatusSubscriber.objects.filter(status_page=page).order_by("id"))
    StatusSubscriberDelivery.objects.bulk_create(
        [
            StatusSubscriberDelivery(
                workspace=ws,
                status_page=page,
                notice=notice,
                subscriber=subs[i],
                publish_version=1,
                status=SubscriberDeliveryStatus.UNKNOWN if i == 204 else SubscriberDeliveryStatus.SUCCESS,
            )
            for i in range(205)
        ]
    )
    target_205 = StatusSubscriberDelivery.objects.get(
        notice=notice,
        status=SubscriberDeliveryStatus.UNKNOWN,
    )

    # Paginate across 3 pages (page_size=100) and confirm 205th record is reachable
    p1 = client.get(f"/api/v1/status-pages/notices/{notice.id}/deliveries/?page=1&page_size=100")
    p2 = client.get(f"/api/v1/status-pages/notices/{notice.id}/deliveries/?page=2&page_size=100")
    p3 = client.get(f"/api/v1/status-pages/notices/{notice.id}/deliveries/?page=3&page_size=100")
    assert p1.status_code == 200 and p1.data["count"] == 205 and len(p1.data["results"]) == 100
    assert p2.status_code == 200 and len(p2.data["results"]) == 100
    assert p3.status_code == 200 and len(p3.data["results"]) == 5
    assert any(row["id"] == target_205.id and row["status"] == "unknown" for row in p3.data["results"])

    # VIEWER can read deliveries (200) but gets 403 on resolve-delivery and workflow resolve-review
    r_v_read = viewer_client.get(f"/api/v1/status-pages/notices/{notice.id}/deliveries/")
    assert r_v_read.status_code == 200
    r_v_deliv = viewer_client.post(
        f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
        {"delivery_id": target_205.id, "action": "confirm_sent"},
        format="json",
    )
    assert r_v_deliv.status_code == 403

    wf_log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="权限测试流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        status=WorkflowExecutionStatus.NEEDS_REVIEW,
    )
    r_v_wf = viewer_client.post(
        f"/api/v1/workflows/executions/{wf_log.id}/resolve-review/",
        {"action": "skip_step"},
        format="json",
    )
    assert r_v_wf.status_code == 403

    # GovernanceReportSubscription saves and returns retry_grace_hours=0 cleanly
    ch = _make_channel(ws, "r5_grace_zero_ch")
    r_sub = client.post(
        "/api/v1/analytics/report-subscriptions/",
        {
            "name": "零宽限周报",
            "period": ReportPeriod.WEEKLY,
            "schedule_day": 1,
            "schedule_hour": 9,
            "retry_grace_hours": 0,
            "timezone_name": "Asia/Shanghai",
            "channel": ch.id,
        },
        format="json",
    )
    assert r_sub.status_code == 201
    assert r_sub.data["retry_grace_hours"] == 0
    sub_obj = GovernanceReportSubscription.objects.get(pk=r_sub.data["id"])
    assert sub_obj.retry_grace_hours == 0


# ---------------------------------------------------------------------------
# #11 StatusPage resolve-delivery broker outage returns 200 & recovers once
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_11_statuspage_resolve_delivery_broker_outage_returns_200_and_recovers_once(r5_env):
    ws = r5_env["ws"]
    client = r5_env["client"]

    page = StatusPage.objects.create(workspace=ws, name="队列容错页", slug="r5-broker-down", title="队列测试")
    sub = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://q.example.test/hook"
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="入队容错通报",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=True,
        publish_version=1,
        min_valid_publish_version=1,
    )
    StatusNoticeUpdate.objects.create(notice=notice, status=NoticeStatus.INVESTIGATING, message="正文", is_public=True)
    delivery = StatusSubscriberDelivery.objects.create(
        workspace=ws,
        status_page=page,
        notice=notice,
        subscriber=sub,
        publish_version=1,
        status=SubscriberDeliveryStatus.UNKNOWN,
        attempt_count=3,
    )
    StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
        created_at=timezone.now() - timedelta(minutes=2)
    )

    with patch(
        "apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay",
        side_effect=RuntimeError("redis broker connection refused"),
    ):
        r = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": delivery.id, "action": "retry"},
            format="json",
        )
        assert r.status_code == 200
        assert r.data["status"] == SubscriberDeliveryStatus.PENDING
        assert r.data["enqueued"] is False
        assert "redis" in (r.data["enqueue_error"] or "").lower()

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.PENDING
    assert delivery.attempt_count == 0

    # Broker returns -> Beat scanner delivers ONCE
    sent_calls = []

    def _ok_post(url, **kwargs):
        sent_calls.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    with (
        patch(
            "apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay",
            side_effect=lambda nid, ver, delivery_id=None: execute_status_subscriber_deliveries(
                nid, ver, delivery_id=delivery_id
            ),
        ),
        patch("apps.statuspage.services.requests.post", side_effect=_ok_post),
    ):
        rec = recover_pending_status_deliveries()
        assert rec["enqueued"] == 1

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.SUCCESS
    assert sent_calls == ["https://q.example.test/hook"]
