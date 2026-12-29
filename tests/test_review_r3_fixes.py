"""
Round 3 Code Review Comprehensive Regression & Fault-Injection Test Suite (#02–#14).
Covers:
  - #02: Durable PENDING initial dispatch outbox survives broker outage + recovers via Beat
  - #03: Incident workflows, outbound deliveries & auto-warroom never fire when DB tx rolls back
  - #04: Escalation partial->succeeded retry emits `incident.escalated` once & disables dual channel retry
  - #05: `recover_due_escalations` SQL pre-filtering prevents starvation under small `limit`
  - #06: RawEvent lease fencing blocks stale worker from overwriting newer owner / DONE state
  - #07: Deferred workflow per-step persistence + expired-lease RUNNING crash recovery
  - #08: StatusPage immutable publish snapshot, atomic claim, retract cancellation & recovery scanner
  - #09: Governance scheduled execution unconditional UNIQUE constraint (MySQL-safe) + running lease recovery
  - #10/#11: Frontend alert workbench & remote selector race/cache hygiene verification
  - #12: StatusPage notice list constant O(1) SQL (no N+1) + lightweight list vs full detail serializer
  - #13: Operational env settings wired in settings/base.py + Nginx `/livez` & `/readyz` proxy blocks
  - #14: SSE publisher-side Redis failure counter in `/metrics` + automatic recovery `resync_required`
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.broadcaster import get_sse_health_metrics, publish_alert_event
from apps.alerts.models import Alert, AlertStatus, RawEvent, RawEventStatus
from apps.analytics.models import (
    GovernanceReportRun,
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
    IncidentWarRoom,
    RoutingRule,
)
from apps.incidents.service import create_manual_incident, reopen_incident, route_and_group_alert
from apps.integrations.models import Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.pipeline.tasks import (
    dispatch_incident_initial,
    execute_escalation_step,
    process_raw_event,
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
from apps.workflows.engine import execute_deferred_workflow_log
from apps.workflows.models import (
    EventWorkflow,
    WorkflowExecutionLog,
    WorkflowExecutionStatus,
    WorkflowTriggerEvent,
)
from apps.workflows.tasks import recover_pending_workflows
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def r3_env(db):
    user = User.objects.create_user(
        username="r3_owner",
        password="Password123!",
        email="r3_owner@example.com",
        name="R3负责人",
    )
    ws = Workspace.objects.create(name="R3 QA Space", slug="r3-qa-space")
    WorkspaceMember.objects.create(workspace=ws, user=user, role_code=WorkspaceRole.OWNER)
    integration = Integration.objects.create(
        workspace=ws,
        name="R3 Prometheus",
        adapter_type="prometheus",
        is_active=True,
    )
    ch1 = NotificationChannel.objects.create(
        workspace=ws,
        name="R3 Webhook 1",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"url": "https://r3-ch1.example.invalid/hook"},
        is_active=True,
    )
    ch2 = NotificationChannel.objects.create(
        workspace=ws,
        name="R3 Webhook 2",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"url": "https://r3-ch2.example.invalid/hook"},
        is_active=True,
    )
    client = APIClient()
    client.force_authenticate(user=user)
    client.defaults["HTTP_X_WORKSPACE_ID"] = str(ws.id)
    return {
        "user": user,
        "ws": ws,
        "integration": integration,
        "ch1": ch1,
        "ch2": ch2,
        "client": client,
    }


def _make_alert(env, fp: str, title: str = "R3 High CPU", severity: str = "P1") -> Alert:
    now = timezone.now()
    return Alert.objects.create(
        workspace=env["ws"],
        integration=env["integration"],
        fingerprint=fp,
        title=title,
        severity=severity,
        status=AlertStatus.FIRING,
        labels_json={"service": "checkout", "env": "prod"},
        first_fired_at=now,
        last_fired_at=now,
    )


@pytest.mark.django_db(transaction=True)
class TestReviewRound3Fixes:
    # ------------------------------------------------------------------
    # #02: Durable PENDING initial dispatch outbox survives broker outage
    # ------------------------------------------------------------------
    def test_02_initial_dispatch_outbox_recovers_after_broker_outage(self, r3_env):
        ws = r3_env["ws"]
        ch1 = r3_env["ch1"]

        # Case A: Policy-less RoutingRule direct initial dispatch
        rule_direct = RoutingRule.objects.create(
            workspace=ws,
            name="R3 Direct Rule",
            priority=10,
            is_default=True,
            notify_channel_ids=[ch1.id],
            group_wait_seconds=0,
            is_active=True,
        )
        alert = _make_alert(r3_env, "r3-02-direct")

        with patch(
            "apps.pipeline.tasks.dispatch_incident_initial.apply_async",
            side_effect=RuntimeError("redis broker down"),
        ):
            inc, created = route_and_group_alert(alert)
        assert created is True
        assert inc is not None

        # Durable PENDING step_order=0 ledger row must be committed even though broker failed
        ledger = IncidentEscalationExecution.objects.get(
            incident=inc, escalation_epoch=1, repeat_round=0, step_order=0
        )
        assert ledger.status == EscalationExecutionStatus.PENDING
        assert ledger.is_initial_dispatch is True
        assert ledger.enqueued_at is None

        # When broker recovers, Beat scanner picks up the PENDING initial row & dispatches it
        enqueued_calls: list[tuple] = []

        def _capture_apply(args=None, countdown=0, **kwargs):
            enqueued_calls.append((tuple(args or ()), countdown))
            return dispatch_incident_initial(*args)

        with (
            patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async", side_effect=_capture_apply),
            patch(
                "apps.pipeline.tasks.dispatch_channel_notification",
                return_value=MagicMock(id=None, status=NotificationLogStatus.SUCCESS),
            ) as mock_send,
        ):
            stats = recover_due_escalations()

        assert stats["initial_enqueued"] == 1
        assert len(enqueued_calls) == 1
        assert mock_send.call_count == 1
        ledger.refresh_from_db()
        assert ledger.status == EscalationExecutionStatus.SUCCEEDED
        assert ledger.sent_count == 1

        # Case B: Reopen persists a new epoch=2 PENDING ledger row even when broker is down
        inc.status = IncidentStatus.RESOLVED
        inc.save(update_fields=["status"])
        with patch(
            "apps.pipeline.tasks.dispatch_incident_initial.apply_async",
            side_effect=RuntimeError("redis broker down on reopen"),
        ):
            reopen_incident(inc, actor=r3_env["user"], comment="reopen test")

        inc.refresh_from_db()
        assert inc.escalation_epoch == 2
        reopen_ledger = IncidentEscalationExecution.objects.get(
            incident=inc, escalation_epoch=2, repeat_round=0, step_order=0
        )
        assert reopen_ledger.status == EscalationExecutionStatus.PENDING
        assert rule_direct.id == inc.routing_rule_id

    # ------------------------------------------------------------------
    # #03: Incident workflows, outbound & auto-warroom never leak on rollback
    # ------------------------------------------------------------------
    def test_03_incident_workflows_and_warroom_never_fire_on_rollback(self, r3_env):
        ws = r3_env["ws"]
        ch1 = r3_env["ch1"]
        EventWorkflow.objects.create(
            workspace=ws,
            name="R3 Rollback Guard WF",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            match_all=True,
            steps_json=[
                {"type": "set_severity", "config": {"severity": "P0"}},
                {"type": "send_notification", "config": {"channel_id": ch1.id, "message": "should not leak"}},
            ],
            is_active=True,
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="R3 Warroom Rule",
            priority=10,
            is_default=True,
            auto_warroom_enabled=True,
            auto_warroom_severities=["P0", "P1"],
            is_active=True,
        )
        from apps.openplatform.models import OutboundConnector, OutboundDelivery

        OutboundConnector.objects.create(
            workspace=ws,
            name="R3 Rollback Outbound",
            plugin_type="generic_webhook",
            config={"url": "https://r3-rollback.example.invalid/events"},
            subscribed_events=["incident.created"],
            is_active=True,
        )
        alert = _make_alert(r3_env, "r3-03-rollback", severity="P1")

        with (
            patch("apps.workflows.tasks.execute_deferred_workflow_task.delay") as mock_wf_delay,
            patch("apps.openplatform.dispatcher._schedule_delivery") as mock_outbound_sched,
            patch("apps.incidents.warroom.create_incident_warroom") as mock_warroom,
            patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async") as mock_init,
        ):
            with pytest.raises(RuntimeError, match="forced_rollback"):
                with transaction.atomic():
                    route_and_group_alert(alert)
                    raise RuntimeError("forced_rollback")

            assert mock_wf_delay.call_count == 0
            assert mock_outbound_sched.call_count == 0
            assert mock_warroom.call_count == 0
            assert mock_init.call_count == 0
            assert Incident.objects.filter(workspace=ws).count() == 0
            assert OutboundDelivery.objects.filter(workspace=ws).count() == 0
            assert WorkflowExecutionLog.objects.filter(workspace=ws).count() == 0
            assert IncidentWarRoom.objects.filter(workspace=ws).count() == 0

        # Without rollback: inline severity mutation applies, outbox row staged atomically & dispatched post-commit
        with (
            patch("apps.workflows.tasks.execute_deferred_workflow_task.delay") as mock_wf_delay2,
            patch("apps.openplatform.dispatcher._schedule_delivery") as mock_outbound_sched2,
            patch("apps.incidents.warroom.create_incident_warroom") as mock_warroom2,
            patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"),
        ):
            inc, created = route_and_group_alert(alert)
            assert created is True
            inc.refresh_from_db()
            assert inc.severity == "P0"
            assert mock_wf_delay2.call_count == 1
            assert OutboundDelivery.objects.filter(workspace=ws).count() == 1
            assert mock_outbound_sched2.call_count == 1
            assert mock_warroom2.call_count == 1

    # ------------------------------------------------------------------
    # #04: Partial escalation retry emits `incident.escalated` once & schedule_retry=False
    # ------------------------------------------------------------------
    def test_04_escalation_partial_retry_dedups_escalated_event_and_disables_channel_retry(self, r3_env):
        ws = r3_env["ws"]
        ch1, ch2 = r3_env["ch1"], r3_env["ch2"]
        policy = EscalationPolicy.objects.create(workspace=ws, name="R3 Esc Policy", is_active=True)
        EscalationStep.objects.create(
            policy=policy,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[r3_env["user"].id],
            notify_channel_ids=[ch1.id],
        )
        EscalationStep.objects.create(
            policy=policy,
            step_order=2,
            delay_minutes=5,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[r3_env["user"].id],
            notify_channel_ids=[ch1.id, ch2.id],
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R3-04",
            group_key="r3-04-key",
            title="R3 Esc Partial Retry",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            escalation_policy=policy,
            escalation_epoch=1,
            triggered_at=timezone.now(),
        )

        schedule_retry_flags: list[bool] = []
        attempt_calls = {"ch2": 0}

        def _fake_dispatch(channel, context, recipients=None, incident=None, schedule_retry=True, **kwargs):
            schedule_retry_flags.append(schedule_retry)
            if channel.id == ch2.id:
                attempt_calls["ch2"] += 1
                if attempt_calls["ch2"] == 1:
                    return MagicMock(id=None, status=NotificationLogStatus.FAILED, response_body="timeout")
            return MagicMock(id=None, status=NotificationLogStatus.SUCCESS, response_body="ok")

        with (
            patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_fake_dispatch),
            patch("apps.incidents.service._emit_incident_outbound") as mock_emit,
        ):
            res1 = execute_escalation_step(inc.id, 2, repeat_round=0, epoch=1)
            assert res1["status"] == EscalationExecutionStatus.PARTIAL
            assert res1["sent_count"] == 1
            assert res1["failed_count"] == 1

            # Retry same step: ch1 skipped (already succeeded), ch2 now succeeds -> SUCCEEDED
            res2 = execute_escalation_step(inc.id, 2, repeat_round=0, epoch=1)
            assert res2["status"] == EscalationExecutionStatus.SUCCEEDED
            assert res2["sent_count"] == 2
            assert res2["failed_count"] == 0

            # `schedule_retry` MUST be False for every escalation dispatch (#04)
            assert schedule_retry_flags == [False, False, False]
            # `incident.escalated` emitted AT MOST ONCE across partial + final retry (#04)
            assert mock_emit.call_count == 1
            exec_row = IncidentEscalationExecution.objects.get(
                incident=inc, escalation_epoch=1, repeat_round=0, step_order=2
            )
            assert exec_row.escalated_event_emitted_at is not None

    # ------------------------------------------------------------------
    # #05: `recover_due_escalations` SQL pre-filtering prevents starvation
    # ------------------------------------------------------------------
    def test_05_recover_due_escalations_does_not_starve_valid_rows(self, r3_env):
        ws = r3_env["ws"]
        active_pol = EscalationPolicy.objects.create(workspace=ws, name="R3 Active Pol", is_active=True)
        inactive_pol = EscalationPolicy.objects.create(workspace=ws, name="R3 Inactive Pol", is_active=False)
        past = timezone.now() - timedelta(minutes=10)

        # Create 4 older INELIGIBLE rows that would previously consume `[:limit=2]`
        # 1) Already has L2 created
        inc_done = Incident.objects.create(
            workspace=ws, incident_no="INC-R3-05-A", group_key="r3-05-a", title="Already L2",
            status=IncidentStatus.TRIGGERED, escalation_policy=active_pol, escalation_epoch=1,
            triggered_at=past,
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_done, escalation_epoch=1, repeat_round=0, step_order=1,
            status=EscalationExecutionStatus.SUCCEEDED, next_step_order=2, next_repeat_round=0,
            next_due_at=past - timedelta(minutes=5),
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_done, escalation_epoch=1, repeat_round=0, step_order=2,
            status=EscalationExecutionStatus.SUCCEEDED,
        )
        # 2) Stale epoch
        inc_stale_ep = Incident.objects.create(
            workspace=ws, incident_no="INC-R3-05-B", group_key="r3-05-b", title="Stale Ep",
            status=IncidentStatus.TRIGGERED, escalation_policy=active_pol, escalation_epoch=2,
            triggered_at=past,
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_stale_ep, escalation_epoch=1, repeat_round=0, step_order=1,
            status=EscalationExecutionStatus.SUCCEEDED, next_step_order=2, next_repeat_round=0,
            next_due_at=past - timedelta(minutes=4),
        )
        # 3) Inactive policy
        inc_inact = Incident.objects.create(
            workspace=ws, incident_no="INC-R3-05-C", group_key="r3-05-c", title="Inactive Pol",
            status=IncidentStatus.TRIGGERED, escalation_policy=inactive_pol, escalation_epoch=1,
            triggered_at=past,
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_inact, escalation_epoch=1, repeat_round=0, step_order=1,
            status=EscalationExecutionStatus.SUCCEEDED, next_step_order=2, next_repeat_round=0,
            next_due_at=past - timedelta(minutes=3),
        )
        # 4) Snoozed incident
        inc_snoozed = Incident.objects.create(
            workspace=ws, incident_no="INC-R3-05-D", group_key="r3-05-d", title="Snoozed",
            status=IncidentStatus.TRIGGERED, escalation_policy=active_pol, escalation_epoch=1,
            snoozed_until=timezone.now() + timedelta(hours=1), triggered_at=past,
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_snoozed, escalation_epoch=1, repeat_round=0, step_order=1,
            status=EscalationExecutionStatus.SUCCEEDED, next_step_order=2, next_repeat_round=0,
            next_due_at=past - timedelta(minutes=2),
        )

        # Now create 1 NEWER valid due row — MUST NOT be starved under limit=2!
        inc_valid = Incident.objects.create(
            workspace=ws, incident_no="INC-R3-05-OK", group_key="r3-05-ok", title="Valid Due",
            status=IncidentStatus.TRIGGERED, escalation_policy=active_pol, escalation_epoch=1,
            triggered_at=past,
        )
        IncidentEscalationExecution.objects.create(
            workspace=ws, incident=inc_valid, escalation_epoch=1, repeat_round=0, step_order=1,
            status=EscalationExecutionStatus.SUCCEEDED, next_step_order=2, next_repeat_round=0,
            next_due_at=past,
        )

        with patch("apps.pipeline.tasks.execute_escalation_step.apply_async") as mock_apply:
            stats = recover_due_escalations(limit=2)
        assert stats["next_enqueued"] == 1
        assert mock_apply.call_count == 1
        assert mock_apply.call_args.kwargs["args"] == [inc_valid.id, 2, 0, 1]

    # ------------------------------------------------------------------
    # #06: RawEvent lease fencing blocks stale worker from overwriting DONE
    # ------------------------------------------------------------------
    def test_06_raw_event_lease_fencing_blocks_stale_worker_overwrite(self, r3_env):
        raw_ev = RawEvent.objects.create(
            workspace=r3_env["ws"],
            integration=r3_env["integration"],
            payload={"alerts": [{"status": "firing", "labels": {"alertname": "FenceTest"}}]},
            headers={},
            process_status=RawEventStatus.PENDING,
        )

        def _steal_lease_then_fail(**kwargs):
            # Simulate worker B taking over expired lease & finishing DONE while worker A is slow
            RawEvent.objects.filter(pk=raw_ev.id).update(
                claimed_by="worker-B:9999:newowner",
                process_status=RawEventStatus.DONE,
                lease_expires_at=None,
                error_msg="",
            )
            raise RuntimeError("late worker A exception after lease lost")

        with patch("apps.pipeline.tasks.run_mapping_pipeline", side_effect=_steal_lease_then_fail):
            res = process_raw_event(raw_ev.id)

        assert res["status"] == "lease_lost"
        raw_ev.refresh_from_db()
        assert raw_ev.process_status == RawEventStatus.DONE
        assert raw_ev.claimed_by == "worker-B:9999:newowner"
        assert raw_ev.error_msg == ""

    # ------------------------------------------------------------------
    # #07: Deferred workflow per-step persistence + expired RUNNING recovery
    # ------------------------------------------------------------------
    def test_07_deferred_workflow_recovers_expired_running_and_resumes_from_next_step(self, r3_env):
        ws = r3_env["ws"]
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R3-07",
            group_key="r3-07-key",
            title="Workflow Crash Resume",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        # Simulate worker crashed AFTER step 1 succeeded and was persisted, leaving expired lease RUNNING
        log = WorkflowExecutionLog.objects.create(
            workspace=ws,
            workflow_name="R3 Two-Step WF",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            target_type="incident",
            target_id=inc.id,
            target_label=inc.title,
            status=WorkflowExecutionStatus.RUNNING,
            lease_expires_at=timezone.now() - timedelta(minutes=2),
            attempt_count=1,
            step_results_json=[
                {"type": "send_notification", "status": "succeeded", "detail": "step1 already done"}
            ],
            pending_steps_json=[
                {"type": "set_severity", "config": {"severity": "P0"}},
            ],
        )

        with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay") as mock_delay:
            rec = recover_pending_workflows(stale_seconds=30, max_attempts=3)
        assert rec["enqueued"] == 1
        mock_delay.assert_called_once_with(log.id)

        # Resume execution: ONLY step 2 (`set_severity`) executes; step 1 is NOT re-run
        with patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_notif:
            res_log = execute_deferred_workflow_log(log.id)

        assert mock_notif.call_count == 0
        assert res_log is not None
        assert res_log.status == WorkflowExecutionStatus.SUCCEEDED
        assert res_log.lease_expires_at is None
        assert res_log.pending_steps_json == []
        assert len(res_log.step_results_json) == 2
        inc.refresh_from_db()
        assert inc.severity == "P0"

    # ------------------------------------------------------------------
    # #08: StatusPage immutable snapshot, atomic claim, retract cancel & recovery
    # ------------------------------------------------------------------
    def test_08_statuspage_immutable_snapshot_atomic_claim_retract_and_recovery(self, r3_env):
        ws = r3_env["ws"]
        client = r3_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R3 SP", slug="r3-sp", title="R3 Status")
        comp = StatusComponent.objects.create(workspace=ws, status_page=page, name="支付网关")
        sub = StatusSubscriber.objects.create(
            workspace=ws,
            status_page=page,
            channel_type=SubscriberChannelType.WEBHOOK,
            target="https://r3-sub.example.invalid/webhook",
            is_active=True,
        )

        # Publish v1 via API while preventing immediate Celery execution so we can mutate title first
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay:
            resp = client.post(
                "/api/v1/status-pages/notices/",
                {
                    "status_page": page.id,
                    "title": "标题 V1 原始快照",
                    "status": NoticeStatus.INVESTIGATING,
                    "impact": NoticeImpact.MAJOR,
                    "affected_component_ids": [comp.id],
                    "initial_message": "正文 V1 原始快照",
                    "is_published": True,
                    "notify_subscribers": True,
                },
                format="json",
            )
            assert resp.status_code == 201
            assert mock_delay.call_count == 1
        notice = StatusNotice.objects.get(pk=resp.data["id"])
        assert notice.publish_version == 1

        # Mutate live notice title & status BEFORE v1 delivery runs
        StatusNotice.objects.filter(pk=notice.id).update(
            title="标题 V2 已修改", status=NoticeStatus.RESOLVED
        )

        posted_payloads: list[dict] = []

        def _fake_post(url, data=None, headers=None, timeout=None):
            posted_payloads.append(json.loads(data.decode("utf-8")))
            return MagicMock(status_code=200)

        # Test concurrent SENDING lease protection first
        delivery = StatusSubscriberDelivery.objects.get(notice=notice, publish_version=1, subscriber=sub)
        assert delivery.snapshot_title == "标题 V1 原始快照"
        assert delivery.snapshot_components_json == ["支付网关"]

        StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
            status=SubscriberDeliveryStatus.SENDING,
            lease_expires_at=timezone.now() + timedelta(seconds=60),
        )
        with patch("apps.statuspage.services.requests.post", side_effect=_fake_post):
            res_busy = execute_status_subscriber_deliveries(notice.id, 1)
        assert res_busy["sent"] == 0
        assert len(posted_payloads) == 0

        # Expire SENDING lease -> G3 requires transitioning ambiguous SENDING to UNKNOWN (never blind auto-resend!)
        StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=10),
        )
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_rec:
            rec_stats = recover_pending_status_deliveries(stale_seconds=5)
        assert rec_stats["marked_unknown"] == 1
        assert rec_stats["enqueued"] == 0
        assert mock_rec.call_count == 0
        delivery.refresh_from_db()
        assert delivery.status == SubscriberDeliveryStatus.UNKNOWN

        # Explicit operator retry resets to PENDING -> recovery/executor sends IMMUTABLE V1 snapshot!
        StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
            status=SubscriberDeliveryStatus.PENDING,
            lease_expires_at=None,
            created_at=timezone.now() - timedelta(seconds=30),
        )
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_rec2:
            rec_stats2 = recover_pending_status_deliveries(stale_seconds=5)
        assert rec_stats2["enqueued"] == 1
        mock_rec2.assert_called_once_with(notice.id, 1)

        with patch("apps.statuspage.services.requests.post", side_effect=_fake_post):
            res_ok = execute_status_subscriber_deliveries(notice.id, 1)
        assert res_ok["sent"] == 1
        assert len(posted_payloads) == 1
        # Must contain immutable V1 title & status, NOT mutated V2!
        assert posted_payloads[0]["notice"]["title"] == "标题 V1 原始快照"
        assert posted_payloads[0]["notice"]["status"] == NoticeStatus.INVESTIGATING
        assert posted_payloads[0]["notice"]["message"] == "正文 V1 原始快照"

        # Retract notice before v2 delivery -> marks SKIPPED & sends 0 requests
        StatusNotice.objects.filter(pk=notice.id).update(is_published=False, publish_version=2)
        d2 = StatusSubscriberDelivery.objects.create(
            workspace=ws,
            status_page=page,
            notice=notice,
            publish_version=2,
            subscriber=sub,
            snapshot_title="撤回测试",
            message="不应发出",
            status=SubscriberDeliveryStatus.PENDING,
        )
        with patch("apps.statuspage.services.requests.post", side_effect=_fake_post):
            res_retract = execute_status_subscriber_deliveries(notice.id, 2)
        assert res_retract["sent"] == 0
        assert res_retract["skipped"] == 1
        assert len(posted_payloads) == 1
        d2.refresh_from_db()
        assert d2.status == SubscriberDeliveryStatus.SKIPPED

    # ------------------------------------------------------------------
    # #09: Governance unconditional UNIQUE constraint (MySQL-safe) + running lease recovery
    # ------------------------------------------------------------------
    def test_09_governance_unconditional_unique_and_expired_running_recovery(self, r3_env):
        # 1. Schema DDL check: GovernanceScheduledExecution has an UNCONDITIONAL UniqueConstraint
        #    (so MySQL's supports_partial_indexes=False NEVER drops it!) and GovernanceReportRun has NO partial constraint.
        sched_uqs = [
            c for c in GovernanceScheduledExecution._meta.constraints
            if getattr(c, "fields", None) == ("subscription", "period_key")
        ]
        assert len(sched_uqs) == 1
        assert sched_uqs[0].condition is None

        run_partial_uqs = [
            c for c in GovernanceReportRun._meta.constraints
            if getattr(c, "condition", None) is not None
        ]
        assert run_partial_uqs == []

        # 2. Simulate crashed worker leaving GovernanceScheduledExecution(status='running') with expired lease
        ws = r3_env["ws"]
        sub = GovernanceReportSubscription.objects.create(
            workspace=ws,
            name="R3 Weekly Report",
            period=ReportPeriod.WEEKLY,
            schedule_day=1,
            schedule_hour=9,
            timezone_name="Asia/Shanghai",
            channel=r3_env["ch1"],
            is_active=True,
        )
        # Monday 09:05 Asia/Shanghai = 01:05 UTC
        fixed_utc = datetime(2026, 12, 14, 1, 5, 0, tzinfo=dt_tz.utc)
        period_key = compute_report_period_key(sub, fixed_utc.astimezone(timezone.get_default_timezone()), "Asia/Shanghai")

        crashed_run = GovernanceReportRun.objects.create(
            workspace=ws,
            subscription=sub,
            subscription_name=sub.name,
            period=sub.period,
            days=7,
            trigger_mode="scheduled",
            period_key=period_key,
            status="running",
        )
        crashed_exec = GovernanceScheduledExecution.objects.create(
            workspace=ws,
            subscription=sub,
            period_key=period_key,
            status="running",
            report_run=crashed_run,
            lease_expires_at=fixed_utc - timedelta(minutes=5),
            attempt_count=1,
        )

        fake_plugin = MagicMock()
        fake_plugin.send.return_value = MagicMock(success=True, error="")
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            res1 = dispatch_due_governance_reports(now_override=fixed_utc)
            # Second call in same cycle must be skipped (already succeeded)
            res2 = dispatch_due_governance_reports(now_override=fixed_utc)

        assert res1["sent"] == 1
        assert res2["skipped"] == 1
        assert fake_plugin.send.call_count == 1
        crashed_exec.refresh_from_db()
        assert crashed_exec.status == "succeeded"
        assert crashed_exec.attempt_count == 2
        assert crashed_exec.lease_expires_at is None

    # ------------------------------------------------------------------
    # #12: StatusPage notice list constant O(1) SQL + lightweight payload
    # ------------------------------------------------------------------
    def test_12_statuspage_notice_list_constant_queries_and_lightweight_serializer(self, r3_env):
        ws = r3_env["ws"]
        client = r3_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R3 N+1 Page", slug="r3-n1-page", title="R3 N+1")
        sub = StatusSubscriber.objects.create(
            workspace=ws,
            status_page=page,
            channel_type=SubscriberChannelType.WEBHOOK,
            target="https://r3-n1.example.invalid/hook",
        )

        def _create_notice(idx: int) -> StatusNotice:
            n = StatusNotice.objects.create(
                workspace=ws,
                status_page=page,
                title=f"Notice #{idx}",
                status=NoticeStatus.INVESTIGATING,
                impact=NoticeImpact.MINOR,
                is_published=True,
                publish_version=1,
            )
            StatusNoticeUpdate.objects.create(
                notice=n, status=NoticeStatus.INVESTIGATING, message=f"Long body #{idx}", is_public=True
            )
            StatusSubscriberDelivery.objects.create(
                workspace=ws,
                status_page=page,
                notice=n,
                publish_version=1,
                subscriber=sub,
                status=SubscriberDeliveryStatus.SUCCESS,
            )
            return n

        first_notice = _create_notice(1)
        with CaptureQueriesContext(connection) as ctx1:
            r1 = client.get(f"/api/v1/status-pages/notices/?status_page={page.id}&page_size=20")
        assert r1.status_code == 200
        q_count_1 = len(ctx1)

        for i in range(2, 11):
            _create_notice(i)

        with CaptureQueriesContext(connection) as ctx10:
            r10 = client.get(f"/api/v1/status-pages/notices/?status_page={page.id}&page_size=20")
        assert r10.status_code == 200
        q_count_10 = len(ctx10)

        # Constant query count: 10 notices MUST execute the EXACT same number of SQL queries as 1 notice!
        assert q_count_10 == q_count_1
        assert len(r10.data["results"]) == 10
        row = r10.data["results"][0]
        assert "updates" not in row
        assert "public_updates" not in row
        assert row["update_count"] == 1
        assert row["delivery_summary"]["success"] == 1

        # Detail endpoint still exposes full `updates` history
        r_detail = client.get(f"/api/v1/status-pages/notices/{first_notice.id}/")
        assert r_detail.status_code == 200
        assert len(r_detail.data["updates"]) == 1

    # ------------------------------------------------------------------
    # #13: Env settings wired in base.py + Nginx proxies /livez & /readyz
    # ------------------------------------------------------------------
    def test_13_env_settings_wired_and_nginx_exposes_livez_readyz(self):
        env = os.environ.copy()
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "application.settings.dev",
                "PYTHONPATH": str(REPO_ROOT / "backend"),
                "BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS": "45",
                "BUBUSENTRY_RAWEVENT_LEASE_SECONDS": "180",
                "BUBUSENTRY_REDIS_CONNECT_TIMEOUT": "3.5",
                "BUBUSENTRY_REDIS_SOCKET_TIMEOUT": "4.5",
                "BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS": "9.0",
                "BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK": "True",
            }
        )
        code = (
            "from django.conf import settings; "
            "import json; "
            "print(json.dumps({"
            "'max_age': settings.BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS, "
            "'lease': settings.BUBUSENTRY_RAWEVENT_LEASE_SECONDS, "
            "'conn_to': settings.BUBUSENTRY_REDIS_CONNECT_TIMEOUT, "
            "'sock_to': settings.BUBUSENTRY_REDIS_SOCKET_TIMEOUT, "
            "'backoff': settings.BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS, "
            "'fallback': settings.BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK"
            "}))"
        )
        out = subprocess.check_output([sys.executable, "-c", code], env=env, text=True).strip().splitlines()[-1]
        parsed = json.loads(out)
        assert parsed == {
            "max_age": 45,
            "lease": 180,
            "conn_to": 3.5,
            "sock_to": 4.5,
            "backoff": 9.0,
            "fallback": True,
        }

        nginx_conf = (REPO_ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
        assert "location /livez" in nginx_conf
        assert "location /readyz" in nginx_conf
        assert "proxy_pass http://backend:8000/livez;" in nginx_conf
        assert "proxy_pass http://backend:8000/readyz;" in nginx_conf

    # ------------------------------------------------------------------
    # #14: SSE publisher-side Redis failure counter + recovery resync_required
    # ------------------------------------------------------------------
    def test_14_sse_publisher_redis_failure_metrics_and_recovery_resync(self, r3_env, settings):
        settings.REDIS_URL = "redis://127.0.0.1:6379/15"
        ws_id = r3_env["ws"].id
        before = get_sse_health_metrics()["publish_failed_total"]

        failing_redis = MagicMock()
        failing_redis.publish.side_effect = ConnectionError("redis publisher down")
        with patch("apps.alerts.broadcaster._get_sync_redis", return_value=failing_redis):
            publish_alert_event(ws_id, "alert.updated", {"alert_id": 1})

        after_fail = get_sse_health_metrics()
        assert after_fail["publish_failed_total"] == before + 1
        assert after_fail["pending_resync_workspaces"] >= 1

        # Verify `/metrics` exposes `bubusentry_sse_publish_failed_total`
        r_metrics = r3_env["client"].get("/metrics")
        assert r_metrics.status_code == 200
        metrics_text = r_metrics.content.decode("utf-8")
        assert f"bubusentry_sse_publish_failed_total {after_fail['publish_failed_total']}" in metrics_text

        # When Redis recovers, publisher emits `resync_required` BEFORE the next event
        published_msgs: list[dict] = []
        healthy_redis = MagicMock()
        healthy_redis.publish.side_effect = lambda ch, raw: published_msgs.append(json.loads(raw))
        with patch("apps.alerts.broadcaster._get_sync_redis", return_value=healthy_redis):
            publish_alert_event(ws_id, "alert.updated", {"alert_id": 2})

        assert len(published_msgs) == 2
        assert published_msgs[0]["type"] == "resync_required"
        assert published_msgs[0]["data"]["reason"] == "publisher_recovered"
        assert published_msgs[1]["type"] == "alert.updated"

    # ------------------------------------------------------------------
    # #10 & #11: Frontend workbench & remote selector race/cache hygiene
    # ------------------------------------------------------------------
    def test_10_11_frontend_race_and_cache_guards_present(self):
        alerts_vue = (REPO_ROOT / "web/src/views/bubusentry/alerts/index.vue").read_text(encoding="utf-8")
        assert "let detailFetchGen = 0;" in alerts_vue
        assert "loadingMore.value = false;" in alerts_vue
        assert "bootstrapWorkspace(wsId ?? null);" in alerts_vue

        sp_vue = (REPO_ROOT / "web/src/views/bubusentry/statuspage/index.vue").read_text(encoding="utf-8")
        sp_notices_vue = (
            REPO_ROOT / "web/src/views/bubusentry/statuspage/StatusPageNoticesTab.vue"
        ).read_text(encoding="utf-8")
        assert "function resetSelectedPageCaches()" in sp_vue
        assert "let compSearchGen = 0;" in sp_vue
        assert "statusPageApi.getNotice(n.id)" in sp_notices_vue

        wf_vue = (REPO_ROOT / "web/src/views/bubusentry/workflows/index.vue").read_text(encoding="utf-8")
        assert "function resetWorkspacePools()" in wf_vue
        assert "let workspacePoolGen = 0;" in wf_vue
        assert "chanSearchGen" in wf_vue
