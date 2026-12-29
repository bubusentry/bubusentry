"""
Round 6 Code Review Comprehensive Fault-Injection & Concurrency Regression Suite (#01–#11).
Covers EVERY Round 6 finding from docs/code-review-2026-12-13-round-6.md:
  - #01: Workflow execution detail out-of-order race + workspace switch during confirm modal (Node behavioral test).
  - #02: Workflow recovery scanner locks & re-reads before writing so an active worker completing step A
         is NEVER clobbered; reconcile_workflow_execution rejects missing in_flight_step_json / mismatched head step.
  - #03: Final-attempt crash -> operator approval (confirm_succeeded / skip_step / retry_step) with broker outage
         resets step_attempt_count=0 so Beat recovers cleanly instead of exhausting the execution.
  - #04: StatusSubscriberDelivery unique lease_token prevents stale worker A from overwriting worker B's active
         lease even after retry resets attempt_count; delivery revision + PENDING guard blocks concurrent operator race.
  - #05: Mid-batch disabled subscriber is skipped before claim; live target/secret update takes effect immediately.
  - #06: Second crash on the same workflow step increments review_version; replaying prior retry_step returns 409.
  - #07: Direct initial dispatch 3rd-attempt snooze refunds unused attempt so waking incident resumes ONLY unsent ch2.
  - #08: StatusNotice add-update uses strict DRF Serializer: parses "false" as False, rejects invalid expected_revision
         with 400, and preserves locked DB status when status is omitted.
  - #09: StatusPage scheduled maintenance update preserves 'scheduled' status & shows truthful notification toast.
  - #10: Workflow create_status_draft with use_ai_polish=True & no active AI provider fails BOTH Dry-Run & live
         execution (never falls back to hardcoded copy/impact) unless user configured explicit fallback templates.
  - #11: Governance report lease_token fencing prevents stale worker A from overwriting taken-over worker B's
         succeeded/running GovernanceScheduledExecution, GovernanceReportRun, or GovernanceReportSubscription.
"""
from __future__ import annotations

import os
import subprocess
import uuid
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analytics.models import (
    GovernanceReportRun,
    GovernanceReportSubscription,
    GovernanceScheduledExecution,
    ReportPeriod,
)
from apps.analytics.tasks import (
    _claim_new_scheduled_report_run,
    _execute_claimed_governance_report,
    _reclaim_existing_scheduled_execution,
    compute_report_period_key,
)
from apps.incidents.models import (
    EscalationExecutionStatus,
    Incident,
    IncidentEscalationExecution,
    IncidentStatus,
    RoutingRule,
)
from apps.incidents.service import snooze_incident, wake_incident
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLogStatus,
)
from apps.pipeline.tasks import dispatch_incident_initial, recover_due_escalations
from apps.statuspage.models import (
    NoticeImpact,
    NoticeStatus,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberChannelType,
    SubscriberDeliveryStatus,
)
from apps.statuspage.services import execute_status_subscriber_deliveries
from apps.workflows.engine import (
    execute_deferred_workflow_log,
    execute_workflow,
    reconcile_workflow_execution,
)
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
def r6_env(db):
    owner = User.objects.create_user(
        username="r6_owner",
        password="Password123!",
        email="r6_owner@example.com",
        name="R6负责人",
    )
    ws = Workspace.objects.create(name="R6 QA Space", slug="r6-qa-space")
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)

    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    return {"owner": owner, "ws": ws, "client": client}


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
        "incident_no": f"INC-R6-{uuid.uuid4().hex[:8].upper()}",
        "title": title,
        "severity": "P0",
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
# #01 & #09 Frontend controlled-Promise behavioral tests
# ---------------------------------------------------------------------------
def test_01_and_09_frontend_r6_behavioral_suite():
    if os.environ.get("SKIP_FRONTEND_SUBPROCESS_IN_PYTEST") == "1":
        pytest.skip("Frontend behavioral suite runs in dedicated frontend-guardrails-build CI job")
    script_path = REPO_ROOT / "tests" / "test_frontend_r4_behavior.mjs"
    res = subprocess.run(["node", str(script_path)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Frontend R6 tests failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "ALL FRONTEND R6 BEHAVIOR TESTS PASSED" in res.stdout


# ---------------------------------------------------------------------------
# #02 Recovery scanner locks & re-reads active worker; reconcile validates head step
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_02_workflow_recovery_scanner_does_not_clobber_active_worker_or_drop_step_b(r6_env):
    ws = r6_env["ws"]
    owner = r6_env["owner"]
    ch_a = _make_channel(ws, "r6_02_a")
    ch_b = _make_channel(ws, "r6_02_b")
    inc = _make_incident(ws, owner, "R6-02步骤防丢失")

    step_a = {"id": "step_a", "type": "send_notification", "name": "通知A", "config": {"channel_id": ch_a.id}}
    step_b = {"id": "step_b", "type": "send_notification", "name": "通知B", "config": {"channel_id": ch_b.id}}

    # Log starts with expired lease on step A
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="AB通知流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        target_label=inc.incident_no,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=1,
        step_attempt_count=1,
        lease_token="tok-worker-a",
        lease_expires_at=timezone.now() - timedelta(seconds=10),
        pending_steps_json=[step_a, step_b],
        in_flight_step_json={
            "idempotency_key": "wf:r6:s0",
            "id": "step_a",
            "type": "send_notification",
            "name": "通知A",
            "step": step_a,
            "idempotent_safe": False,
        },
        step_results_json=[],
    )

    # Interleave: right BEFORE recover_pending_workflows locks the row, worker A completes step A,
    # clears in_flight_step_json, advances pending_steps_json=[step_b], and renews lease!
    real_s4u = WorkflowExecutionLog.objects.select_for_update
    interleaved = {"done": False}

    def _interleaved_s4u(*args, **kwargs):
        if not interleaved["done"]:
            interleaved["done"] = True
            WorkflowExecutionLog.objects.filter(pk=log.pk).update(
                in_flight_step_json=None,
                step_results_json=[{"id": "step_a", "type": "send_notification", "name": "通知A", "status": "succeeded"}],
                pending_steps_json=[step_b],
                step_attempt_count=0,
                lease_expires_at=timezone.now() + timedelta(seconds=60),
            )
        return real_s4u(*args, **kwargs)

    with patch.object(WorkflowExecutionLog.objects, "select_for_update", side_effect=_interleaved_s4u):
        rec = recover_pending_workflows()
    assert rec["needs_review"] == 0
    assert rec["enqueued"] == 0

    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.RUNNING
    assert len(log.pending_steps_json) == 1
    assert log.pending_steps_json[0]["id"] == "step_b"

    # Also verify reconcile_workflow_execution rejects corrupted NEEDS_REVIEW with missing in_flight_step_json
    WorkflowExecutionLog.objects.filter(pk=log.pk).update(
        status=WorkflowExecutionStatus.NEEDS_REVIEW,
        in_flight_step_json=None,
        pending_steps_json=[step_b],
    )
    _, outcome, _ = reconcile_workflow_execution(log.id, "confirm_succeeded", actor=owner)
    assert outcome == "conflict"
    log.refresh_from_db()
    assert len(log.pending_steps_json) == 1 and log.pending_steps_json[0]["id"] == "step_b"

    # Also verify reconcile rejects mismatched head step (in_flight=step_a while pending head=step_b)
    WorkflowExecutionLog.objects.filter(pk=log.pk).update(
        in_flight_step_json={"idempotency_key": "wf:r6:s0", "step": step_a, "idempotent_safe": False},
        pending_steps_json=[step_b],
    )
    _, outcome2, _ = reconcile_workflow_execution(log.id, "confirm_succeeded", actor=owner)
    assert outcome2 == "conflict"
    log.refresh_from_db()
    assert len(log.pending_steps_json) == 1 and log.pending_steps_json[0]["id"] == "step_b"


# ---------------------------------------------------------------------------
# #03 Final-attempt crash -> operator approval -> broker down -> Beat recovers
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("decision", ["confirm_succeeded", "skip_step", "retry_step"])
def test_03_final_attempt_review_broker_outage_recovers_all_three_decisions(r6_env, decision):
    ws = r6_env["ws"]
    owner = r6_env["owner"]
    client = r6_env["client"]
    ch_a = _make_channel(ws, f"r6_03_a_{decision}")
    ch_b = _make_channel(ws, f"r6_03_b_{decision}")
    inc = _make_incident(ws, owner, f"R6-03末次核对-{decision}")

    step_a = {"id": "step_a", "type": "send_notification", "name": "通知A", "config": {"channel_id": ch_a.id}}
    step_b = {"id": "step_b", "type": "send_notification", "name": "通知B", "config": {"channel_id": ch_b.id}}

    # Attempt 3 crashed in-flight on step A -> recover_pending_workflows puts it in NEEDS_REVIEW
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="末次核对队列故障流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        target_label=inc.incident_no,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=3,
        step_attempt_count=3,
        lease_token="tok-final",
        lease_expires_at=timezone.now() - timedelta(minutes=2),
        pending_steps_json=[step_a, step_b],
        in_flight_step_json={
            "idempotency_key": f"wf:03:{decision}:s0",
            "id": "step_a",
            "type": "send_notification",
            "name": "通知A",
            "step": step_a,
            "idempotent_safe": False,
        },
        step_results_json=[],
    )
    rec1 = recover_pending_workflows(max_attempts=3)
    assert rec1["needs_review"] == 1 and rec1["exhausted"] == 0
    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.NEEDS_REVIEW
    assert log.review_version == 1

    # Operator approves while broker is DOWN -> returns 200, status=pending, enqueued=False, step_attempt_count=0
    with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay", side_effect=RuntimeError("broker down")):
        r = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {
                "action": decision,
                "expected_step_key": f"wf:03:{decision}:s0",
                "expected_review_version": 1,
            },
            format="json",
        )
        assert r.status_code == 200
        assert r.data["status"] == WorkflowExecutionStatus.PENDING
        assert r.data["enqueued"] is False

    # Broker recovers -> Beat scan MUST enqueue (exhausted == 0!) and run exact expected channels
    sent = []

    def _fake_notify(ch, *args, **kwargs):
        sent.append(ch.id)
        return _make_fake_log(len(sent))

    with (
        patch(
            "apps.workflows.tasks.execute_deferred_workflow_task.delay",
            side_effect=lambda lid: execute_deferred_workflow_log(lid),
        ),
        patch("apps.notifications.dispatcher.dispatch_channel_notification", side_effect=_fake_notify),
    ):
        rec2 = recover_pending_workflows(max_attempts=3)
        assert rec2["exhausted"] == 0
        assert rec2["enqueued"] == 1

    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.SUCCEEDED
    assert log.pending_steps_json == []
    if decision == "retry_step":
        assert sent == [ch_a.id, ch_b.id]
    else:
        assert sent == [ch_b.id]


# ---------------------------------------------------------------------------
# #04 StatusPage delivery lease_token & concurrent operator decision protection
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_04_statuspage_retry_lease_token_blocks_stale_worker_and_concurrent_operator_decisions(r6_env):
    ws = r6_env["ws"]
    client = r6_env["client"]

    page = StatusPage.objects.create(workspace=ws, name="R6令牌状态页", slug="r6-token", title="状态页")
    sub = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://tok.example.test/h"
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="令牌防护通报",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MAJOR,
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
        status=SubscriberDeliveryStatus.PENDING,
        attempt_count=0,
    )

    # Interleaving: Worker A claims (attempt=1, tok_A) -> inside A's HTTP call, A's lease expires,
    # operator clicks retry (resets attempt=0), Worker B claims (attempt=1, tok_B, active lease).
    # Then Worker A returns HTTP 500 failure -> MUST NOT clobber Worker B's active SENDING lease!
    calls = {"n": 0}

    def _interleaved_post(url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # Expire Worker A's lease, operator retries, Worker B claims a fresh active lease!
            StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
                lease_expires_at=timezone.now() - timedelta(seconds=10)
            )
            with patch("apps.statuspage.commands.schedule_status_delivery_task", return_value=(True, "")):
                r_retry = client.post(
                    f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
                    {"delivery_id": delivery.id, "action": "retry"},
                    format="json",
                )
                assert r_retry.status_code == 200
            # Worker B claims the retried row (attempt_count becomes 1 AGAIN, but with a brand-new lease_token!)
            StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
                status=SubscriberDeliveryStatus.SENDING,
                attempt_count=1,
                lease_token="worker-b-fresh-token",
                lease_expires_at=timezone.now() + timedelta(minutes=5),
                error_msg="",
            )
            # Worker A returns failure
            resp = MagicMock()
            resp.status_code = 500
            resp.text = "error from stale worker A"
            return resp
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    with patch("apps.statuspage.services.requests.post", side_effect=_interleaved_post):
        execute_status_subscriber_deliveries(notice.id, 1, delivery_id=delivery.id)

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.SENDING
    assert delivery.lease_token == "worker-b-fresh-token"
    assert delivery.error_msg == ""

    # Concurrent operator decision race on UNKNOWN row:
    # Op 1 submits retry -> 200 (row becomes PENDING, revision increments).
    # Op 2 submits confirm_sent (with OR without expected_revision) -> 409 Conflict!
    StatusSubscriberDelivery.objects.filter(pk=delivery.pk).update(
        status=SubscriberDeliveryStatus.UNKNOWN,
        lease_token="",
        lease_expires_at=None,
        revision=5,
    )
    with patch("apps.statuspage.commands.schedule_status_delivery_task", return_value=(True, "")):
        r1 = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": delivery.id, "action": "retry", "expected_revision": 5},
            format="json",
        )
        assert r1.status_code == 200
        assert r1.data["status"] == SubscriberDeliveryStatus.PENDING
        assert r1.data["revision"] == 6

        r2_stale_rev = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": delivery.id, "action": "confirm_sent", "expected_revision": 5},
            format="json",
        )
        assert r2_stale_rev.status_code == 409

        r2_no_rev = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/resolve-delivery/",
            {"delivery_id": delivery.id, "action": "confirm_sent"},
            format="json",
        )
        assert r2_no_rev.status_code == 409

    delivery.refresh_from_db()
    assert delivery.status == SubscriberDeliveryStatus.PENDING


# ---------------------------------------------------------------------------
# #05 Mid-batch disabled subscriber is skipped & live target change takes effect
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_05_statuspage_batch_delivery_skips_mid_batch_disabled_subscriber_and_uses_live_target(r6_env):
    ws = r6_env["ws"]

    page = StatusPage.objects.create(workspace=ws, name="R6停用订阅测试页", slug="r6-sub-live", title="状态页")
    sub1 = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://s1.example.test/h"
    )
    sub2 = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://s2.example.test/h"
    )
    sub3 = StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://s3-old.example.test/h"
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="批量订阅状态重查",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=True,
        publish_version=1,
        min_valid_publish_version=1,
    )
    d1 = StatusSubscriberDelivery.objects.create(
        workspace=ws, status_page=page, notice=notice, subscriber=sub1, publish_version=1
    )
    d2 = StatusSubscriberDelivery.objects.create(
        workspace=ws, status_page=page, notice=notice, subscriber=sub2, publish_version=1
    )
    d3 = StatusSubscriberDelivery.objects.create(
        workspace=ws, status_page=page, notice=notice, subscriber=sub3, publish_version=1
    )

    called_urls = []

    def _on_post(url, **kwargs):
        called_urls.append(url)
        if url == "https://s1.example.test/h":
            # Disable sub2 AND update sub3 target mid-batch!
            StatusSubscriber.objects.filter(pk=sub2.pk).update(is_active=False)
            StatusSubscriber.objects.filter(pk=sub3.pk).update(target="https://s3-new.example.test/h")
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    with patch("apps.statuspage.services.requests.post", side_effect=_on_post):
        res = execute_status_subscriber_deliveries(notice.id, 1)

    d1.refresh_from_db()
    d2.refresh_from_db()
    d3.refresh_from_db()
    assert res["sent"] == 2
    assert res["skipped"] == 1
    assert called_urls == ["https://s1.example.test/h", "https://s3-new.example.test/h"]
    assert d1.status == SubscriberDeliveryStatus.SUCCESS
    assert d2.status == SubscriberDeliveryStatus.SKIPPED
    assert d3.status == SubscriberDeliveryStatus.SUCCESS


# ---------------------------------------------------------------------------
# #06 Second crash on same step bumps review_version blocking replayed retry_step
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_06_workflow_second_crash_bumps_review_version_blocking_replayed_decision(r6_env):
    ws = r6_env["ws"]
    owner = r6_env["owner"]
    client = r6_env["client"]
    ch = _make_channel(ws, "r6_06_ch")
    inc = _make_incident(ws, owner, "R6-06二次中断重放")
    step_a = {"id": "step_a", "type": "send_notification", "name": "通知A", "config": {"channel_id": ch.id}}
    idem_key = "wf:06:s0"

    # First crash -> review_version = 1
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="二次中断流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        target_label=inc.incident_no,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=1,
        step_attempt_count=1,
        lease_token="tok-1",
        lease_expires_at=timezone.now() - timedelta(minutes=2),
        pending_steps_json=[step_a],
        in_flight_step_json={"idempotency_key": idem_key, "step": step_a, "idempotent_safe": False},
    )
    recover_pending_workflows()
    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.NEEDS_REVIEW
    assert log.review_version == 1

    # First retry_step with expected_review_version=1 succeeds (200)
    with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay", return_value=None):
        r1 = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {"action": "retry_step", "expected_step_key": idem_key, "expected_review_version": 1},
            format="json",
        )
        assert r1.status_code == 200

    # Simulate step A crashing AGAIN with the SAME step idempotency key -> review_version becomes 2!
    WorkflowExecutionLog.objects.filter(pk=log.pk).update(
        status=WorkflowExecutionStatus.RUNNING,
        lease_token="tok-2",
        lease_expires_at=timezone.now() - timedelta(minutes=2),
        in_flight_step_json={"idempotency_key": idem_key, "step": step_a, "idempotent_safe": False},
    )
    recover_pending_workflows()
    log.refresh_from_db()
    assert log.status == WorkflowExecutionStatus.NEEDS_REVIEW
    assert log.review_version == 2

    # Replaying the exact old request (expected_review_version=1, same step_key) MUST return 409!
    with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay") as mock_delay:
        r_replay = client.post(
            f"/api/v1/workflows/executions/{log.id}/resolve-review/",
            {"action": "retry_step", "expected_step_key": idem_key, "expected_review_version": 1},
            format="json",
        )
        assert r_replay.status_code == 409
        assert mock_delay.call_count == 0


# ---------------------------------------------------------------------------
# #07 Direct 3rd-attempt snooze resumes ONLY remaining unsent channel on wake
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_07_direct_dispatch_third_attempt_snooze_resumes_remaining_channel_on_wake(r6_env):
    ws = r6_env["ws"]
    owner = r6_env["owner"]
    ch1 = _make_channel(ws, "r6_07_ch1")
    ch2 = _make_channel(ws, "r6_07_ch2")
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="R6双渠道暂缓测试",
        matchers=[],
        notify_channel_ids=[ch1.id, ch2.id],
        is_active=True,
    )
    inc = _make_incident(ws, owner, "R6-07三次暂缓恢复", routing_rule=rule)

    # First 2 attempts fail on both channels -> attempt_count = 2
    fail_log = _make_fake_log(1, status=NotificationLogStatus.FAILED)
    with patch("apps.pipeline.tasks.dispatch_channel_notification", return_value=fail_log):
        dispatch_incident_initial(inc.id, epoch=inc.escalation_epoch)
        dispatch_incident_initial(inc.id, epoch=inc.escalation_epoch)
    exec_row = IncidentEscalationExecution.objects.get(incident=inc, step_order=0)
    assert exec_row.attempt_count == 2
    assert exec_row.status == EscalationExecutionStatus.FAILED

    # 3rd attempt: ch1 succeeds, then incident is snoozed BEFORE ch2 runs!
    sent_on_3rd = []

    def _ch1_then_snooze(ch, **kwargs):
        sent_on_3rd.append(ch.id)
        if len(sent_on_3rd) == 1:
            snooze_incident(inc, actor=owner, minutes=30)
        return _make_fake_log(100 + len(sent_on_3rd), status=NotificationLogStatus.SUCCESS)

    with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_ch1_then_snooze):
        res_snooze = dispatch_incident_initial(inc.id, epoch=inc.escalation_epoch)
    assert res_snooze["status"] == "snoozed"
    assert len(sent_on_3rd) == 1
    exec_row.refresh_from_db()
    assert exec_row.status == EscalationExecutionStatus.PARTIAL
    assert exec_row.attempt_count == 2  # Interrupted attempt refunded so ch2 still has its 3rd attempt!

    # Wake incident -> Beat recovery MUST pick it up and dispatch ONLY the remaining unsent channel!
    inc.refresh_from_db()
    wake_incident(inc, actor=owner)

    sent_after_wake = []

    def _wake_send(ch, **kwargs):
        sent_after_wake.append(ch.id)
        return _make_fake_log(200 + len(sent_after_wake), status=NotificationLogStatus.SUCCESS)

    with (
        patch(
            "apps.pipeline.tasks.dispatch_incident_initial.apply_async",
            side_effect=lambda args, countdown=0: dispatch_incident_initial(*args),
        ),
        patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=_wake_send),
    ):
        rec = recover_due_escalations(max_retry_attempts=3)
        assert rec["retried"] == 1

    exec_row.refresh_from_db()
    assert exec_row.status == EscalationExecutionStatus.SUCCEEDED
    assert exec_row.sent_count == 2
    assert len(sent_after_wake) == 1
    assert sent_after_wake[0] != sent_on_3rd[0]


# ---------------------------------------------------------------------------
# #08 StatusNotice add-update strict serializer ("false", invalid revision, omitted status)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_08_statuspage_add_update_strict_serializer(r6_env):
    ws = r6_env["ws"]
    client = r6_env["client"]
    page = StatusPage.objects.create(workspace=ws, name="R6参数校验页", slug="r6-addupd", title="状态页")
    StatusSubscriber.objects.create(
        workspace=ws, status_page=page, channel_type=SubscriberChannelType.WEBHOOK, target="https://u.example.test/h"
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="计划维护",
        status=NoticeStatus.SCHEDULED,
        impact=NoticeImpact.MAINTENANCE,
        is_published=True,
        revision=2,
        publish_version=1,
    )

    # 1. Invalid expected_revision returns 400 (NOT silently ignored!)
    r_bad_rev = client.post(
        f"/api/v1/status-pages/notices/{notice.id}/add-update/",
        {"message": "测试", "expected_revision": "not-a-number"},
        format="json",
    )
    assert r_bad_rev.status_code == 400
    assert StatusSubscriberDelivery.objects.filter(notice=notice).count() == 0

    # 2. String "false" for notify_subscribers is parsed as False -> 0 deliveries!
    #    And omitted status preserves locked DB status ('scheduled').
    with patch("apps.statuspage.services.schedule_status_delivery_task") as mock_sched:
        r_ok = client.post(
            f"/api/v1/status-pages/notices/{notice.id}/add-update/",
            {
                "message": "维护进度同步",
                "notify_subscribers": "false",
                "sync_component_status": "false",
                "expected_revision": 2,
            },
            format="json",
        )
        assert r_ok.status_code == 200
        assert mock_sched.call_count == 0
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.SCHEDULED
    assert StatusSubscriberDelivery.objects.filter(notice=notice).count() == 0


# ---------------------------------------------------------------------------
# #10 Workflow create_status_draft AI readiness guard (zero hardcoded fallback)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_10_workflow_create_status_draft_ai_without_provider_rejects_hardcoded_fallback(r6_env):
    ws = r6_env["ws"]
    owner = r6_env["owner"]
    page = StatusPage.objects.create(workspace=ws, name="R6 AI草稿页", slug="r6-ai-draft", title="状态页")
    inc = _make_incident(ws, owner, "核心网关超时", severity="P0")

    # 1. use_ai_polish=True, NO AI provider configured, NO fallback template -> BOTH Dry-Run & live FAIL!
    wf_no_fallback = EventWorkflow.objects.create(
        workspace=ws,
        name="无模型无备用模板流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {
                "id": "s1",
                "type": "create_status_draft",
                "name": "AI状态页草稿",
                "config": {"status_page_id": page.id, "use_ai_polish": True},
            }
        ],
        is_active=True,
    )
    dry_log = execute_workflow(
        wf_no_fallback,
        workspace_id=ws.id,
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        incident=inc,
        is_dry_run=True,
    )
    assert dry_log.status == WorkflowExecutionStatus.FAILED
    assert "AI 主模型" in (dry_log.step_results_json[0]["error"] or "")

    live_log = execute_workflow(
        wf_no_fallback,
        workspace_id=ws.id,
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        incident=inc,
        is_dry_run=False,
    )
    assert live_log.status == WorkflowExecutionStatus.FAILED
    assert StatusNotice.objects.filter(status_page=page).count() == 0

    # 2. With user's EXPLICIT fallback templates + impact -> uses ONLY user config (NEVER built-in copy!)
    wf_with_fallback = EventWorkflow.objects.create(
        workspace=ws,
        name="显式备用模板流",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {
                "id": "s1",
                "type": "create_status_draft",
                "name": "AI状态页草稿含备用",
                "config": {
                    "status_page_id": page.id,
                    "use_ai_polish": True,
                    "title_template": "自定义标题：{title}",
                    "message_template": "自定义正文：{incident_no}",
                    "impact": NoticeImpact.MINOR,
                },
            }
        ],
        is_active=True,
    )
    live_ok = execute_workflow(
        wf_with_fallback,
        workspace_id=ws.id,
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        incident=inc,
        is_dry_run=False,
    )
    assert live_ok.status == WorkflowExecutionStatus.SUCCEEDED
    draft = StatusNotice.objects.get(status_page=page)
    assert draft.title == "自定义标题：核心网关超时"
    assert draft.impact == NoticeImpact.MINOR


# ---------------------------------------------------------------------------
# #11 Governance report lease_token prevents stale worker clobbering run/sub
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_11_governance_report_stale_worker_cannot_clobber_taken_over_run_or_subscription(r6_env):
    ws = r6_env["ws"]
    ch = _make_channel(ws, "r6_11_gov_ch")
    sub = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="R6周报租约防护",
        period=ReportPeriod.WEEKLY,
        schedule_day=1,
        schedule_hour=9,
        retry_grace_hours=24,
        timezone_name="UTC",
        channel=ch,
        is_active=True,
    )
    t0 = datetime(2026, 12, 14, 9, 5, 0, tzinfo=dt_tz.utc)
    period_key = compute_report_period_key(sub, t0, "UTC")

    # Worker A claims cycle
    claim_a = _claim_new_scheduled_report_run(sub, period_key, now_utc=t0, lease_seconds=60)
    assert claim_a is not None
    exec_a, run_a, tok_a = claim_a

    # Interleaving 1: During A's slow send, A's lease expires -> B reclaims & SUCCEEDS -> A late-throws!
    def _a_slow_then_crash(s, **kwargs):
        # Expire A's lease and let Worker B reclaim & complete cleanly
        GovernanceScheduledExecution.objects.filter(pk=exec_a.pk).update(
            lease_expires_at=t0 - timedelta(seconds=5)
        )
        claim_b = _reclaim_existing_scheduled_execution(exec_a, sub, now_utc=t0 + timedelta(minutes=3))
        assert claim_b is not None
        exec_b, run_b, tok_b = claim_b
        assert tok_b != tok_a

        fake_ok_run = GovernanceReportRun(
            id=run_b.id, status="succeeded", error_msg="", summary_json={"ok": True}, markdown_body="# ok", channel_name=ch.name
        )
        with patch("apps.analytics.tasks.send_governance_report", return_value=fake_ok_run):
            out_b = _execute_claimed_governance_report(sub, exec_b, run_b, tok_b, now_utc=t0 + timedelta(minutes=3))
        assert out_b == "succeeded"

        # Now stale Worker A raises a late timeout error!
        raise TimeoutError("stale worker A timed out")

    with patch("apps.analytics.tasks.send_governance_report", side_effect=_a_slow_then_crash):
        out_a = _execute_claimed_governance_report(sub, exec_a, run_a, tok_a, now_utc=t0)
    assert out_a == "lease_lost"

    exec_a.refresh_from_db()
    run_a.refresh_from_db()
    sub.refresh_from_db()
    assert exec_a.status == "succeeded"
    assert run_a.status == "succeeded"
    assert sub.last_status == "succeeded"

    # Interleaving 2: Reverse direction — B is still RUNNING when stale A finishes with failure -> B stays RUNNING!
    t1 = datetime(2026, 12, 21, 9, 5, 0, tzinfo=dt_tz.utc)
    pk2 = compute_report_period_key(sub, t1, "UTC")
    exec_2a, run_2a, tok_2a = _claim_new_scheduled_report_run(sub, pk2, now_utc=t1, lease_seconds=60)
    GovernanceScheduledExecution.objects.filter(pk=exec_2a.pk).update(lease_expires_at=t1 - timedelta(seconds=5))
    exec_2b, run_2b, tok_2b = _reclaim_existing_scheduled_execution(exec_2a, sub, now_utc=t1 + timedelta(minutes=3))

    stale_fail = GovernanceReportRun(id=run_2a.id, status="failed", error_msg="stale A fail")
    with patch("apps.analytics.tasks.send_governance_report", return_value=stale_fail):
        out_2a = _execute_claimed_governance_report(sub, exec_2a, run_2a, tok_2a, now_utc=t1)
    assert out_2a == "lease_lost"

    exec_2b.refresh_from_db()
    run_2b.refresh_from_db()
    assert exec_2b.status == "running"
    assert exec_2b.lease_token == tok_2b
    assert run_2b.status == "running"
