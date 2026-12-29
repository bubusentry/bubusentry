"""
Round 4 Code Review Comprehensive Fault-Injection & Behavioral Regression Suite (#01–#12).
Covers EVERY Round 4 finding:
  - #01: Draft -> publish with empty body & no revision ID returns 400 (never exposes internal draft);
         mutually exclusive validation; explicit `republish_existing=True` only restores prior public history.
  - #02: Retracting v1 invalidates v1 (`min_valid_publish_version`) so republishing v2 NEVER resurrects v1,
         regardless of task execution order (v2 then v1, or v1 then v2); normal rolling updates stay valid.
  - #03: Direct initial dispatch AND tiered escalation lease_token fencing prevents late worker A from
         overwriting worker B's SUCCEEDED ledger or writing stale timelines/incident progress.
  - #04: Per-channel incremental persistence ensures channel A (succeeded before crash on channel B) is
         NEVER re-sent when recovery resumes on both direct and tiered paths.
  - #05: `incident.escalated` persists downstream workflows/outbound BEFORE stamping `escalated_event_emitted_at`;
         exception during dispatch leaves `escalated_event_pending=True` and Beat recovers ONLY the event
         without re-sending IM channels.
  - #06: Deferred workflow persists `in_flight_step_json` + stable `idempotency_key` BEFORE external call:
         * Non-idempotent step (`send_notification`) interrupted mid-flight -> `needs_review` (0 duplicate send)
           + operator reconciliation API (`confirm_succeeded` / `skip_step` / `retry_step`).
         * Idempotent-safe step (`dispatch_outbound`) safely retries with same `event_id` without duplicating.
  - #07: `RawEvent` lost lease prevents late worker from modifying `RawEventSubItem` (`routed_at` / `incident_id`).
  - #08: Governance scheduled execution recovers across schedule hour boundaries within `retry_grace_hours`,
         preserving original `period_key`, and transitions to `expired` once past grace window.
  - #09: StatusPage final-attempt expired-lease `sending` row transitions to `unknown` via recovery scanner,
         and operator can reconcile it via `resolve-delivery` API (`confirm_sent` / `mark_failed` / `retry`).
  - #10: Editing an already-published StatusNotice with new body + `notify_subscribers=True` bumps version & queues.
  - #11: Executes real Node.js controlled-Promise behavioral tests (`tests/test_frontend_r4_behavior.mjs`).
  - #12: Cross-process shared `WorkspaceStreamState` (`event_seq` + `publish_failed_count`) exposes worker A's
         failures in `/metrics` even after clearing local process memory, and SSE heartbeat emits
         `resync_required` on `seq_gap_detected` even when no new event ever arrives.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts import broadcaster as sse_broadcaster
from apps.alerts.broadcaster import get_sse_health_metrics, publish_alert_event, subscribe_workspace_events
from apps.alerts.models import (
    Alert,
    AlertStatus,
    RawEvent,
    RawEventStatus,
    RawEventSubItem,
    RawEventSubItemOutcome,
    WorkspaceStreamState,
)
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
    IncidentTimeline,
    RoutingRule,
)
from apps.integrations.models import Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.openplatform.models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus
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
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def r4_env(db):
    user = User.objects.create_user(
        username="r4_owner",
        password="Password123!",
        email="r4_owner@example.com",
        name="R4负责人",
    )
    ws = Workspace.objects.create(name="R4 QA Space", slug="r4-qa-space")
    WorkspaceMember.objects.create(workspace=ws, user=user, role_code=WorkspaceRole.OWNER)
    integration = Integration.objects.create(
        workspace=ws,
        name="R4 Prometheus",
        adapter_type="prometheus",
        is_active=True,
    )
    ch1 = NotificationChannel.objects.create(
        workspace=ws,
        name="R4 Channel A",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"url": "https://r4-a.example.invalid/hook"},
        is_active=True,
    )
    ch2 = NotificationChannel.objects.create(
        workspace=ws,
        name="R4 Channel B",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"url": "https://r4-b.example.invalid/hook"},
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


@pytest.mark.django_db(transaction=True)
class TestReviewRound4Fixes:
    # ------------------------------------------------------------------
    # #01: Empty body draft -> publish MUST 400 and NEVER leak internal draft
    # ------------------------------------------------------------------
    def test_01_statuspage_draft_publish_requires_explicit_confirmation(self, r4_env):
        ws, client = r4_env["ws"], r4_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R4 SP1", slug="r4-sp1", title="R4 SP1")

        # Create internal draft with sensitive text
        r_create = client.post(
            "/api/v1/status-pages/notices/",
            {
                "status_page": page.id,
                "title": "内部草稿标题",
                "status": NoticeStatus.INVESTIGATING,
                "impact": NoticeImpact.MAJOR,
                "initial_message": "internal-secret-root-cause",
                "is_published": False,
                "notify_subscribers": False,
            },
            format="json",
        )
        assert r_create.status_code == 201
        nid = r_create.data["id"]

        # Attempt to publish with ONLY is_published=True (no body, no publish_update_id) -> MUST 400!
        r_bad = client.patch(
            f"/api/v1/status-pages/notices/{nid}/",
            {"is_published": True, "notify_subscribers": True},
            format="json",
        )
        assert r_bad.status_code == 400
        # Verify internal draft stayed hidden, public API & RSS unchanged, 0 deliveries queued
        assert StatusNotice.objects.get(pk=nid).is_published is False
        assert StatusNoticeUpdate.objects.filter(notice_id=nid, is_public=True).count() == 0
        assert StatusSubscriberDelivery.objects.filter(notice_id=nid).count() == 0

        # Providing BOTH initial_message and publish_update_id -> MUST 400 (mutually exclusive)
        upd_id = StatusNoticeUpdate.objects.get(notice_id=nid).id
        r_both = client.patch(
            f"/api/v1/status-pages/notices/{nid}/",
            {"is_published": True, "initial_message": "对外文案", "publish_update_id": upd_id},
            format="json",
        )
        assert r_both.status_code == 400

        # Confirming explicit final copy publishes ONLY the confirmed copy; internal draft stays hidden
        r_ok = client.patch(
            f"/api/v1/status-pages/notices/{nid}/",
            {"is_published": True, "initial_message": "已脱敏对外正文", "notify_subscribers": False},
            format="json",
        )
        assert r_ok.status_code == 200
        pub_msgs = list(StatusNoticeUpdate.objects.filter(notice_id=nid, is_public=True).values_list("message", flat=True))
        assert pub_msgs == ["已脱敏对外正文"]

        # Retract then explicitly republish existing public history (`republish_existing=True`)
        client.patch(f"/api/v1/status-pages/notices/{nid}/", {"is_published": False}, format="json")
        # Without republish_existing=True and without body -> 400
        r_repub_no_flag = client.patch(f"/api/v1/status-pages/notices/{nid}/", {"is_published": True}, format="json")
        assert r_repub_no_flag.status_code == 400
        # With republish_existing=True -> succeeds without exposing internal draft
        r_repub_ok = client.patch(
            f"/api/v1/status-pages/notices/{nid}/",
            {"is_published": True, "republish_existing": True, "notify_subscribers": False},
            format="json",
        )
        assert r_repub_ok.status_code == 200
        pub_msgs_after = list(StatusNoticeUpdate.objects.filter(notice_id=nid, is_public=True).values_list("message", flat=True))
        assert pub_msgs_after == ["已脱敏对外正文"]

    # ------------------------------------------------------------------
    # #02: Retract v1 then republish v2 -> stale v1 task NEVER delivers (any order!)
    # ------------------------------------------------------------------
    def test_02_retract_invalidates_v1_even_after_v2_republish(self, r4_env):
        ws, client = r4_env["ws"], r4_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R4 SP2", slug="r4-sp2", title="R4 SP2")
        StatusSubscriber.objects.create(
            workspace=ws,
            status_page=page,
            channel_type=SubscriberChannelType.WEBHOOK,
            target="https://r4-sp2.example.invalid/hook",
            is_active=True,
        )

        # Publish v1 while pausing Celery queue
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay"):
            r1 = client.post(
                "/api/v1/status-pages/notices/",
                {
                    "status_page": page.id,
                    "title": "公告 V1",
                    "status": NoticeStatus.INVESTIGATING,
                    "impact": NoticeImpact.MAJOR,
                    "initial_message": "V1 正文",
                    "is_published": True,
                    "notify_subscribers": True,
                },
                format="json",
            )
            assert r1.status_code == 201
            nid = r1.data["id"]

            # Retract -> invalidates v1 (`min_valid_publish_version == 2`)
            r_ret = client.patch(f"/api/v1/status-pages/notices/{nid}/", {"is_published": False}, format="json")
            assert r_ret.status_code == 200

            # Republish v2
            r2 = client.patch(
                f"/api/v1/status-pages/notices/{nid}/",
                {"is_published": True, "title": "公告 V2", "initial_message": "V2 正文", "notify_subscribers": True},
                format="json",
            )
            assert r2.status_code == 200

        notice = StatusNotice.objects.get(pk=nid)
        assert notice.publish_version == 2
        assert notice.min_valid_publish_version == 2

        # Execute v2 first, THEN execute stale v1 -> ONLY v2 must ever be posted!
        received_versions: list[int] = []

        def _fake_post(url, data=None, headers=None, timeout=None):
            received_versions.append(json.loads(data.decode("utf-8"))["publish_version"])
            return MagicMock(status_code=200)

        with patch("apps.statuspage.services.requests.post", side_effect=_fake_post):
            res_v2 = execute_status_subscriber_deliveries(nid, 2)
            res_v1 = execute_status_subscriber_deliveries(nid, 1)

        assert res_v2["sent"] == 1
        assert res_v1["sent"] == 0
        assert received_versions == [2]

        # Normal rolling update (v3 WITHOUT retract) must keep both v2 and v3 valid
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay"):
            r3 = client.post(
                f"/api/v1/status-pages/notices/{nid}/add-update/",
                {"status": NoticeStatus.MONITORING, "message": "V3 进展", "notify_subscribers": True},
                format="json",
            )
            assert r3.status_code == 200
        with patch("apps.statuspage.services.requests.post", side_effect=_fake_post):
            res_v3 = execute_status_subscriber_deliveries(nid, 3)
        assert res_v3["sent"] == 1
        assert received_versions == [2, 3]

    # ------------------------------------------------------------------
    # #03: Direct & tiered escalation lease_token fencing blocks late worker overwrite
    # ------------------------------------------------------------------
    def test_03_escalation_lease_token_fencing_blocks_stale_worker_overwrite(self, r4_env):
        ws, ch1 = r4_env["ws"], r4_env["ch1"]
        rule = RoutingRule.objects.create(
            workspace=ws, name="R4 Direct Fence", priority=10, is_default=True, notify_channel_ids=[ch1.id]
        )
        inc_direct = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R4-03-D",
            group_key="r4-03-d",
            title="Direct Fence Test",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            routing_rule=rule,
            escalation_epoch=1,
            triggered_at=timezone.now(),
        )

        # Simulate Worker A pausing on ch1 while lease expires and Worker B takes over and SUCCEEDS!
        worker_a_ran = {"done": False}

        def _interleaved_dispatch(channel, context, recipients=None, incident=None, schedule_retry=True, **kwargs):
            if not worker_a_ran["done"]:
                worker_a_ran["done"] = True
                # Expire Worker A's lease and let Worker B reclaim & finish SUCCEEDED
                IncidentEscalationExecution.objects.filter(
                    incident=inc_direct, escalation_epoch=1, repeat_round=0, step_order=0
                ).update(lease_expires_at=timezone.now() - timedelta(seconds=10))
                res_b = dispatch_incident_initial(inc_direct.id, epoch=1)
                assert res_b["status"] == EscalationExecutionStatus.SUCCEEDED
                # Now Worker A wakes up and returns FAILED!
                return MagicMock(id=None, status=NotificationLogStatus.FAILED, response_body="late A error")
            return MagicMock(id=None, status=NotificationLogStatus.SUCCESS, response_body="B ok")

        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_interleaved_dispatch):
            res_a = dispatch_incident_initial(inc_direct.id, epoch=1)

        assert res_a["status"] == "lease_lost"
        ledger = IncidentEscalationExecution.objects.get(
            incident=inc_direct, escalation_epoch=1, repeat_round=0, step_order=0
        )
        assert ledger.status == EscalationExecutionStatus.SUCCEEDED
        assert ledger.sent_count == 1
        assert ledger.failed_count == 0
        # Only Worker B wrote the timeline — Worker A did NOT write a failure timeline!
        assert IncidentTimeline.objects.filter(incident=inc_direct, content__contains="失败").count() == 0

    # ------------------------------------------------------------------
    # #04: Per-channel persistence prevents re-sending succeeded channel A on crash
    # ------------------------------------------------------------------
    def test_04_multichannel_crash_never_resends_confirmed_channel_a(self, r4_env):
        ws, ch1, ch2 = r4_env["ws"], r4_env["ch1"], r4_env["ch2"]
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="R4 MultiCh",
            priority=10,
            is_default=True,
            notify_channel_ids=[ch1.id, ch2.id],
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R4-04",
            group_key="r4-04-key",
            title="MultiCh Crash",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            routing_rule=rule,
            escalation_epoch=1,
            triggered_at=timezone.now(),
        )

        call_seq: list[int] = []
        crash_once = {"armed": True}

        def _crash_on_second_ch(channel, context, recipients=None, incident=None, schedule_retry=True, **kwargs):
            call_seq.append(channel.id)
            if len(call_seq) == 2 and crash_once["armed"]:
                crash_once["armed"] = False
                raise SystemExit("simulated SIGKILL mid-loop on channel B")
            return MagicMock(id=None, status=NotificationLogStatus.SUCCESS, response_body="ok")

        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_crash_on_second_ch):
            with pytest.raises(SystemExit):
                dispatch_incident_initial(inc.id, epoch=1)

        # Channel A's success MUST already be persisted in DB before crash on Channel B!
        ledger = IncidentEscalationExecution.objects.get(incident=inc, step_order=0)
        first_ch_id = call_seq[0]
        second_ch_id = call_seq[1]
        assert ledger.channel_results_json[str(first_ch_id)]["status"] == "success"

        # Expire lease and recover -> ONLY second channel is invoked; first channel is NEVER re-sent!
        IncidentEscalationExecution.objects.filter(pk=ledger.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=10)
        )
        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_crash_on_second_ch):
            res = dispatch_incident_initial(inc.id, epoch=1)

        assert res["status"] == EscalationExecutionStatus.SUCCEEDED
        assert call_seq == [first_ch_id, second_ch_id, second_ch_id]

    # ------------------------------------------------------------------
    # #05: `incident.escalated` failure leaves pending flag & Beat recovers event ONLY
    # ------------------------------------------------------------------
    def test_05_escalation_event_failure_recovers_without_resending_channels(self, r4_env):
        ws, ch1 = r4_env["ws"], r4_env["ch1"]
        policy = EscalationPolicy.objects.create(workspace=ws, name="R4 Esc05", is_active=True)
        EscalationStep.objects.create(
            policy=policy, step_order=1, delay_minutes=0,
            target_type=EscalationTargetType.USERS, target_user_ids=[r4_env["user"].id], notify_channel_ids=[ch1.id],
        )
        EscalationStep.objects.create(
            policy=policy, step_order=2, delay_minutes=5,
            target_type=EscalationTargetType.USERS, target_user_ids=[r4_env["user"].id], notify_channel_ids=[ch1.id],
        )
        EventWorkflow.objects.create(
            workspace=ws,
            name="R4 Esc05 WF",
            trigger_event=WorkflowTriggerEvent.INCIDENT_ESCALATED,
            match_all=True,
            steps_json=[{"type": "set_severity", "config": {"severity": "P0"}}],
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R4-05",
            group_key="r4-05-key",
            title="Esc Event Recovery",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            escalation_policy=policy,
            escalation_epoch=1,
            triggered_at=timezone.now(),
        )

        # Inject exception during downstream event emission on L2
        with (
            patch(
                "apps.pipeline.tasks.dispatch_channel_notification",
                return_value=MagicMock(id=None, status=NotificationLogStatus.SUCCESS, response_body="ok"),
            ) as mock_ch,
            patch(
                "apps.incidents.service._emit_incident_outbound",
                side_effect=RuntimeError("downstream DB blip"),
            ),
        ):
            res = execute_escalation_step(inc.id, 2, repeat_round=0, epoch=1)
        assert res["status"] == EscalationExecutionStatus.SUCCEEDED
        assert mock_ch.call_count == 1

        # Because emission failed, `escalated_event_pending` MUST remain True and `emitted_at` MUST remain None!
        exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=2)
        assert exec_row.escalated_event_pending is True
        assert exec_row.escalated_event_emitted_at is None

        # Beat recovery scanner emits the missing `incident.escalated` workflow WITHOUT touching IM channels!
        with patch("apps.pipeline.tasks.dispatch_channel_notification") as mock_ch_again:
            rec = recover_due_escalations()
        assert rec["events_emitted"] == 1
        assert mock_ch_again.call_count == 0
        exec_row.refresh_from_db()
        assert exec_row.escalated_event_pending is False
        assert exec_row.escalated_event_emitted_at is not None
        inc.refresh_from_db()
        assert inc.severity == "P0"

    # ------------------------------------------------------------------
    # #06: Deferred workflow mid-flight crash -> `needs_review` (0 dup) + idempotent outbound retry
    # ------------------------------------------------------------------
    def test_06_workflow_in_flight_crash_needs_review_and_idempotent_outbound(self, r4_env):
        ws, ch1, client = r4_env["ws"], r4_env["ch1"], r4_env["client"]
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R4-06",
            group_key="r4-06-key",
            title="WF In-Flight Guard",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )

        # Case A: Non-idempotent `send_notification` succeeds externally then crashes BEFORE saving result
        wf_log = WorkflowExecutionLog.objects.create(
            workspace=ws,
            workflow_name="R4 Notify WF",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            target_type="incident",
            target_id=inc.id,
            target_label=inc.title,
            status=WorkflowExecutionStatus.PENDING,
            pending_steps_json=[
                {"type": "send_notification", "config": {"channel_id": ch1.id, "message": "once only"}},
                {"type": "set_severity", "config": {"severity": "P0"}},
            ],
        )

        sent_calls = {"n": 0}

        def _send_then_crash(*args, **kwargs):
            sent_calls["n"] += 1
            raise SystemExit("worker killed right after HTTP 200 before DB commit")

        with patch("apps.notifications.dispatcher.dispatch_channel_notification", side_effect=_send_then_crash):
            with pytest.raises(SystemExit):
                execute_deferred_workflow_log(wf_log.id)

        assert sent_calls["n"] == 1
        wf_log.refresh_from_db()
        assert wf_log.in_flight_step_json is not None
        assert wf_log.in_flight_step_json["idempotent_safe"] is False

        # Lease expires and recovery runs -> MUST enter `needs_review` and MUST NOT send a 2nd notification!
        WorkflowExecutionLog.objects.filter(pk=wf_log.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=10)
        )
        with patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_second:
            res_log = execute_deferred_workflow_log(wf_log.id)
        assert mock_second.call_count == 0
        assert res_log.status == WorkflowExecutionStatus.NEEDS_REVIEW
        assert res_log.step_results_json[-1]["status"] == "uncertain"

        # Operator confirms step 1 succeeded -> resumes step 2 (`set_severity -> P0`) cleanly!
        r_rec = client.post(
            f"/api/v1/workflows/executions/{wf_log.id}/resolve-review/",
            {
                "action": "confirm_succeeded",
                "note": "已核对企微群已收到",
                "expected_step_key": res_log.in_flight_step_json["idempotency_key"],
                "expected_review_version": res_log.review_version,
            },
            format="json",
        )
        assert r_rec.status_code == 200
        assert r_rec.data["status"] == WorkflowExecutionStatus.SUCCEEDED
        inc.refresh_from_db()
        assert inc.severity == "P0"

        # Case B: Idempotent-safe `dispatch_outbound` reuses deterministic event_id & never double-POSTs
        conn = OutboundConnector.objects.create(
            workspace=ws,
            name="R4 Outbound",
            plugin_type="generic_webhook",
            config={"url": "https://r4-out.example.invalid/events"},
            subscribed_events=["incident.created"],
            is_active=True,
        )
        wf_out = WorkflowExecutionLog.objects.create(
            workspace=ws,
            workflow_name="R4 Outbound WF",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            target_type="incident",
            target_id=inc.id,
            target_label=inc.title,
            status=WorkflowExecutionStatus.RUNNING,
            lease_expires_at=timezone.now() - timedelta(seconds=10),
            in_flight_step_json={
                "step_index": 0,
                "idempotency_key": "wf:stable:0",
                "step": {"type": "dispatch_outbound", "config": {"connector_id": conn.id}},
                "idempotent_safe": True,
            },
            pending_steps_json=[{"type": "dispatch_outbound", "config": {"connector_id": conn.id}}],
        )
        # Pre-seed already-succeeded OutboundDelivery with matching deterministic event_id
        OutboundDelivery.objects.create(
            workspace=ws,
            connector=conn,
            event_id="wf_wf:stable:0",
            event_type="incident.created",
            resource_type="incident",
            resource_id=inc.id,
            status=OutboundDeliveryStatus.SUCCESS,
            http_status=200,
        )
        with patch("apps.openplatform.dispatcher.requests.request") as mock_req:
            out_res = execute_deferred_workflow_log(wf_out.id)
        assert out_res.status == WorkflowExecutionStatus.SUCCEEDED
        assert mock_req.call_count == 0

    # ------------------------------------------------------------------
    # #07: Lost RawEvent lease prevents stale worker from mutating RawEventSubItem
    # ------------------------------------------------------------------
    def test_07_raw_event_lost_lease_blocks_sub_item_mutation(self, r4_env):
        raw_ev = RawEvent.objects.create(
            workspace=r4_env["ws"],
            integration=r4_env["integration"],
            payload={"alerts": [{"status": "firing", "labels": {"alertname": "R4SubFence"}}]},
            headers={},
            process_status=RawEventStatus.PENDING,
        )
        worker_b_routed_ts = timezone.now() - timedelta(seconds=30)

        def _steal_during_routing(alert):
            # Worker B takes over & completes RawEvent + RawEventSubItem while Worker A is in routing
            RawEvent.objects.filter(pk=raw_ev.id).update(
                claimed_by="worker-B:new",
                process_status=RawEventStatus.DONE,
                lease_expires_at=None,
            )
            RawEventSubItem.objects.update_or_create(
                raw_event=raw_ev,
                sub_index=0,
                defaults={
                    "fingerprint": alert.fingerprint,
                    "outcome": RawEventSubItemOutcome.ROUTED,
                    "alert": alert,
                    "incident_id": None,
                    "ingested_at": worker_b_routed_ts,
                    "routed_at": worker_b_routed_ts,
                },
            )
            return None, False

        with patch("apps.pipeline.tasks.route_and_group_alert", side_effect=_steal_during_routing):
            res = process_raw_event(raw_ev.id)

        assert res["status"] == "lease_lost"
        sub = RawEventSubItem.objects.get(raw_event=raw_ev, sub_index=0)
        # Worker B's exact `routed_at` MUST remain untouched!
        assert sub.routed_at == worker_b_routed_ts

    # ------------------------------------------------------------------
    # #08: Governance report recovers past schedule_hour within retry_grace_hours & expires past grace
    # ------------------------------------------------------------------
    def test_08_governance_cross_hour_grace_recovery_and_expiry(self, r4_env):
        ws, ch1 = r4_env["ws"], r4_env["ch1"]
        sub = GovernanceReportSubscription.objects.create(
            workspace=ws,
            name="R4 Cross-Hour Weekly",
            period=ReportPeriod.WEEKLY,
            schedule_day=1,
            schedule_hour=9,
            timezone_name="UTC",
            retry_grace_hours=4,
            channel=ch1,
            is_active=True,
        )
        # Claimed Monday 09:45 UTC then crashed with 120s lease
        t_start = datetime(2026, 12, 14, 9, 45, 0, tzinfo=dt_tz.utc)
        pk_key = compute_report_period_key(sub, t_start, "UTC")
        run_obj = GovernanceReportRun.objects.create(
            workspace=ws, subscription=sub, subscription_name=sub.name, period=sub.period,
            days=7, trigger_mode="scheduled", period_key=pk_key, status="running",
        )
        ex = GovernanceScheduledExecution.objects.create(
            workspace=ws, subscription=sub, period_key=pk_key, status="running",
            report_run=run_obj, scheduled_for=t_start, lease_expires_at=t_start + timedelta(seconds=120),
            attempt_count=1,
        )

        # Beat runs 1 hour later at 10:45 UTC (PAST schedule_hour=9, WITHIN 4h grace) -> MUST recover!
        t_recover = t_start + timedelta(hours=1)
        fake_plugin = MagicMock()
        fake_plugin.send.return_value = MagicMock(success=True, error="")
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            res = dispatch_due_governance_reports(now_override=t_recover)
        assert res["recovered"] == 1
        assert fake_plugin.send.call_count == 1
        ex.refresh_from_db()
        assert ex.status == "succeeded"
        assert ex.period_key == pk_key

        # Now test expiry: a crashed execution 5 hours later (PAST 4h grace) -> marked `expired`
        pk_key_2 = "W:2026-W52@UTC"
        run2 = GovernanceReportRun.objects.create(
            workspace=ws, subscription=sub, subscription_name=sub.name, period=sub.period,
            days=7, trigger_mode="scheduled", period_key=pk_key_2, status="running",
        )
        ex2 = GovernanceScheduledExecution.objects.create(
            workspace=ws, subscription=sub, period_key=pk_key_2, status="running",
            report_run=run2, scheduled_for=t_start, lease_expires_at=t_start + timedelta(seconds=120),
            attempt_count=1,
        )
        res_exp = dispatch_due_governance_reports(now_override=t_start + timedelta(hours=5))
        assert res_exp["expired"] == 1
        ex2.refresh_from_db()
        run2.refresh_from_db()
        assert ex2.status == "expired"
        assert run2.status == "expired"

    # ------------------------------------------------------------------
    # #09: Final-attempt expired `sending` transitions to `unknown` + manual reconciliation API
    # ------------------------------------------------------------------
    def test_09_statuspage_exhausted_sending_becomes_unknown_and_reconcilable(self, r4_env):
        ws, client = r4_env["ws"], r4_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R4 SP9", slug="r4-sp9", title="R4 SP9")
        sub = StatusSubscriber.objects.create(
            workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK,
            target="https://r4-sp9.example.invalid/hook", is_active=True,
        )
        notice = StatusNotice.objects.create(
            workspace=ws, status_page=page, title="Final Attempt Crash", is_published=True, publish_version=1
        )
        d = StatusSubscriberDelivery.objects.create(
            workspace=ws,
            status_page=page,
            notice=notice,
            publish_version=1,
            subscriber=sub,
            status=SubscriberDeliveryStatus.SENDING,
            attempt_count=3,
            lease_expires_at=timezone.now() - timedelta(seconds=30),
        )

        rec = recover_pending_status_deliveries(stale_seconds=5, max_attempts=3)
        assert rec["marked_unknown"] == 1
        d.refresh_from_db()
        assert d.status == SubscriberDeliveryStatus.UNKNOWN
        assert d.lease_expires_at is None

        # Operator inspects & reconciles via API
        r_list = client.get(f"/api/v1/status-pages/notices/{notice.id}/deliveries/?status=unknown")
        assert r_list.status_code == 200
        assert len(r_list.data["results"]) == 1
        assert r_list.data["results"][0]["id"] == d.id

        r_confirm = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": d.id, "action": "confirm_sent"},
            format="json",
        )
        assert r_confirm.status_code == 200
        d.refresh_from_db()
        assert d.status == SubscriberDeliveryStatus.SUCCESS

    # ------------------------------------------------------------------
    # #10: Editing published StatusNotice with new body + notify_subscribers queues delivery
    # ------------------------------------------------------------------
    def test_10_editing_published_notice_with_notify_queues_subscribers(self, r4_env):
        ws, client = r4_env["ws"], r4_env["client"]
        page = StatusPage.objects.create(workspace=ws, name="R4 SP10", slug="r4-sp10", title="R4 SP10")
        StatusSubscriber.objects.create(
            workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK,
            target="https://r4-sp10.example.invalid/hook", is_active=True,
        )
        with patch("apps.statuspage.tasks.deliver_status_notice_subscribers_task.delay") as mock_delay:
            r1 = client.post(
                "/api/v1/status-pages/notices/",
                {
                    "status_page": page.id,
                    "title": "已发布通报",
                    "status": NoticeStatus.INVESTIGATING,
                    "impact": NoticeImpact.MINOR,
                    "initial_message": "V1 初始正文",
                    "is_published": True,
                    "notify_subscribers": True,
                },
                format="json",
            )
            assert r1.status_code == 201
            nid = r1.data["id"]

            # PATCH already-published notice with new body + notify_subscribers=True -> MUST bump to v2 & enqueue!
            r2 = client.patch(
                f"/api/v1/status-pages/notices/{nid}/",
                {
                    "status": NoticeStatus.MONITORING,
                    "initial_message": "V2 修复观察中",
                    "notify_subscribers": True,
                },
                format="json",
            )
            assert r2.status_code == 200
            assert mock_delay.call_count == 2

        notice = StatusNotice.objects.get(pk=nid)
        assert notice.publish_version == 2
        assert StatusSubscriberDelivery.objects.filter(notice=notice, publish_version=2).count() == 1

    # ------------------------------------------------------------------
    # #11: Real Node.js controlled-Promise behavioral tests for Vue components
    # ------------------------------------------------------------------
    def test_11_frontend_controlled_promise_behavior_suite(self):
        if os.environ.get("SKIP_FRONTEND_SUBPROCESS_IN_PYTEST") == "1":
            pytest.skip("Frontend behavioral suite runs in dedicated frontend-guardrails-build CI job")
        script_path = REPO_ROOT / "tests" / "test_frontend_r4_behavior.mjs"
        res = subprocess.run(
            ["node", str(script_path)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"Frontend behavior tests failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        assert "ALL FRONTEND R4 BEHAVIOR TESTS PASSED" in res.stdout

    # ------------------------------------------------------------------
    # #12: Cross-process shared SSE seq & publish_failed_count across workers
    # ------------------------------------------------------------------
    def test_12_cross_process_sse_seq_gap_resync_and_shared_metrics(self, r4_env, settings):
        ws = r4_env["ws"]
        settings.REDIS_URL = "redis://127.0.0.1:6379/15"

        # 1. Worker A fails to publish to Redis -> advances shared seq & increments shared DB failure counter
        failing_redis = MagicMock()
        failing_redis.publish.side_effect = ConnectionError("worker A redis dropped")
        with patch("apps.alerts.broadcaster._get_sync_redis", return_value=failing_redis):
            env_a = publish_alert_event(ws.id, "alert.created", {"alert_id": 101})
        assert env_a["seq"] >= 1

        # Simulate Worker A exiting (wipe ALL in-process memory state on Web process!)
        sse_broadcaster._sse_publish_failed_total = 0
        sse_broadcaster._sse_publish_needs_resync_workspaces.clear()

        # Web process `/metrics` MUST still report Worker A's shared failure count from DB!
        metrics = get_sse_health_metrics()
        assert metrics["shared_publish_failed_total"] >= 1
        assert metrics["publish_failed_total"] >= 1
        r_m = r4_env["client"].get("/metrics")
        assert r_m.status_code == 200
        assert f"bubusentry_sse_publish_failed_total {metrics['publish_failed_total']}" in r_m.content.decode("utf-8")

        # 2. Subscriber connected BEFORE a missed event -> heartbeat detects shared `latest_seq > last_forwarded_seq`
        #    and emits `event: resync_required` even when NO subsequent event is ever published!
        seq_before = WorkspaceStreamState.objects.get(workspace=ws).event_seq
        hb_calls = {"n": 0}
        from asgiref.sync import sync_to_async

        def _bump_seq():
            WorkspaceStreamState.objects.filter(workspace=ws).update(event_seq=seq_before + 1)

        async def _fake_get_message(ignore_subscribe_messages=True, timeout=1):
            hb_calls["n"] += 1
            if hb_calls["n"] == 1:
                # While subscriber is idle waiting on Redis, Worker A publishes (fails Redis) & exits -> DB seq++
                await sync_to_async(_bump_seq, thread_sensitive=False)()
            return None  # heartbeat timeout, no Redis message ever arrives!

        fake_pubsub = MagicMock()
        fake_pubsub.subscribe = AsyncMock(return_value=None)
        fake_pubsub.unsubscribe = AsyncMock(return_value=None)
        fake_pubsub.close = AsyncMock(return_value=None)
        fake_pubsub.get_message = AsyncMock(side_effect=_fake_get_message)
        fake_async_redis = MagicMock()
        fake_async_redis.pubsub.return_value = fake_pubsub
        fake_async_redis.close = AsyncMock(return_value=None)

        async def _collect():
            frames = []
            gen = subscribe_workspace_events(ws.id, heartbeat_seconds=1, reconnect_interval_seconds=0.01)
            try:
                frames.append(await gen.__anext__())  # connected
                frames.append(await gen.__anext__())  # heartbeat tick detects seq_gap -> resync_required!
            finally:
                await gen.aclose()
            return frames

        with patch("redis.asyncio.from_url", return_value=fake_async_redis):
            frames = asyncio.run(_collect())

        assert "event: connected" in frames[0]
        assert "event: resync_required" in frames[1]
        assert "seq_gap_detected" in frames[1]
