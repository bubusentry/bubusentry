"""
Phase 2 Architecture Convergence & Compliance Regression Suite.

Verifies every non-G1/G2/G3 architecture convergence item:
  1. Workflow per-step attempt budget isolation & empty pending_steps_json finalization
  2. Workflow resolve-review mandatory expected_step_key & expected_review_version (400 if omitted)
  3. Warroom welcome announcement idempotency across retries
  4. StatusPage post-claim live subscriber verification (disabled mid-flight -> SKIPPED)
  5. Zero hardcoded AI status draft impact mapping (Console, Workflow, MCP)
  6. Governance report live per-claim clock, live is_active re-check, strict IANA timezone validation
  7. Cross-process Redis lock degradation telemetry persisted to RuntimeCounter & exposed in /metrics
  8. Nginx probe Host headers & frontend behavioral convergence suite
"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone as py_tz
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.aiops.models import AiProvider, WorkspaceAiSettings
from apps.alerts.models import AlertSeverity, SilenceRule
from apps.analytics.models import (
    GovernanceReportRun,
    GovernanceReportSubscription,
    GovernanceScheduledExecution,
)
from apps.analytics.tasks import dispatch_due_governance_reports
from apps.common.metrics_store import get_runtime_counter
from apps.incidents.models import Incident, IncidentStatus, IncidentWarRoom
from apps.incidents.warroom import create_incident_warroom
from apps.notifications.models import NotificationChannel, NotificationChannelType
from apps.openplatform.mcp_server import _run_mcp_tool
from apps.pipeline.locks import (
    _invalidate_redis_client,
    get_lock_health_metrics,
    reset_redis_lock_state,
)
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
from apps.statuspage.services import (
    enqueue_status_subscriber_deliveries,
    execute_status_subscriber_deliveries,
    polish_incident_for_status_page,
)
from apps.workflows.engine import dispatch_event_workflows
from apps.workflows.models import (
    EventWorkflow,
    WorkflowExecutionLog,
    WorkflowExecutionStatus,
    WorkflowTriggerEvent,
)
from apps.workflows.tasks import execute_deferred_workflow_log, recover_pending_workflows
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from core.system.models import Users


def _make_conv_env(suffix: str):
    owner = Users.objects.create_user(
        username=f"conv_owner_{suffix}",
        password="StrongPassword!123",
        name="Conv Owner",
    )
    ws = Workspace.objects.create(
        name=f"Conv WS {suffix}",
        slug=f"conv-ws-{suffix}",
    )
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    return owner, ws, client


# ---------------------------------------------------------------------------
# 1 & 2: Workflow per-step attempt budget, empty queue finalization & mandatory review version
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_workflow_step_budget_isolated_from_attempt_count_and_review_requires_version():
    owner, ws, client = _make_conv_env("wf-budget")
    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="WF Notify",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"webhook_url": "https://wf-conv.example.invalid/notify"},
        is_active=True,
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-CONV-WF-01",
        title="Workflow Budget Test",
        severity=AlertSeverity.P1,
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )

    # Step A already completed on attempt 3 (`attempt_count == 3`), then worker crashed BEFORE starting Step B
    # (`step_attempt_count == 0`, `in_flight_step_json is None`, `pending_steps_json == [Step B]`).
    # `recover_pending_workflows(max_attempts=3)` MUST enqueue Step B (exhausted == 0, enqueued == 1)!
    log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="Multi-Step Budget WF",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=3,
        step_attempt_count=0,
        lease_expires_at=timezone.now() - timedelta(seconds=30),
        step_results_json=[{"step_id": "s1", "type": "send_notification", "status": "succeeded", "detail": "step A done"}],
        pending_steps_json=[
            {"id": "s2", "type": "send_notification", "name": "Step B", "config": {"channel_id": ch.id, "message": "B"}}
        ],
        in_flight_step_json=None,
    )

    enqueued_ids: list[int] = []
    with patch(
        "apps.workflows.tasks.execute_deferred_workflow_task.delay",
        side_effect=lambda lid: enqueued_ids.append(lid),
    ):
        stats = recover_pending_workflows(max_attempts=3)

    assert stats["exhausted"] == 0
    assert stats["enqueued"] == 1
    assert enqueued_ids == [log.id]

    sent_msgs: list[str] = []
    with patch(
        "apps.notifications.dispatcher.dispatch_channel_notification",
        side_effect=lambda channel, payload, **kw: sent_msgs.append(str(payload)) or MagicMock(status="success", error_msg=""),
    ):
        finished = execute_deferred_workflow_log(log.id)

    assert finished.status == WorkflowExecutionStatus.SUCCEEDED
    assert len(sent_msgs) == 1  # Only Step B ran; Step A was NEVER re-sent!

    # Empty pending_steps_json with expired RUNNING lease finalizes directly without re-enqueueing
    log_done = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="Finalizing Empty Queue WF",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        status=WorkflowExecutionStatus.RUNNING,
        attempt_count=3,
        step_attempt_count=0,
        lease_expires_at=timezone.now() - timedelta(seconds=30),
        step_results_json=[{"step_id": "s1", "type": "set_severity", "status": "succeeded"}],
        pending_steps_json=[],
        in_flight_step_json=None,
    )
    with patch("apps.workflows.tasks.execute_deferred_workflow_task.delay") as mock_delay:
        stats_empty = recover_pending_workflows(max_attempts=3)
    assert stats_empty["exhausted"] == 0
    assert mock_delay.call_count == 0
    log_done.refresh_from_db()
    assert log_done.status == WorkflowExecutionStatus.SUCCEEDED

    # Mandatory expected_step_key AND expected_review_version on resolve-review -> 400 when omitted!
    review_log = WorkflowExecutionLog.objects.create(
        workspace=ws,
        workflow_name="Review Guard WF",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        target_type="incident",
        target_id=inc.id,
        status=WorkflowExecutionStatus.NEEDS_REVIEW,
        review_version=2,
        in_flight_step_json={
            "idempotency_key": "wf-step-key-99",
            "idempotent_safe": False,
            "step": {"id": "s1", "type": "send_notification", "config": {"channel_id": ch.id}},
        },
        pending_steps_json=[{"id": "s1", "type": "send_notification", "config": {"channel_id": ch.id}}],
    )
    r_no_ver = client.post(
        f"/api/v1/workflows/executions/{review_log.id}/resolve-review/",
        {"action": "skip_step", "expected_step_key": "wf-step-key-99"},
        format="json",
    )
    assert r_no_ver.status_code == 400

    r_no_key = client.post(
        f"/api/v1/workflows/executions/{review_log.id}/resolve-review/",
        {"action": "skip_step", "expected_review_version": 2},
        format="json",
    )
    assert r_no_key.status_code == 400


# ---------------------------------------------------------------------------
# 3: Warroom Welcome Announcement Idempotency
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_warroom_welcome_announcement_idempotent_across_retries():
    owner, ws, _ = _make_conv_env("warroom")
    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="Feishu Warroom",
        channel_type=NotificationChannelType.FEISHU,
        config={"app_id": "cli_test", "app_secret": "sec_test"},
        is_active=True,
    )
    inc = Incident.objects.create(
        workspace=ws,
        incident_no="INC-CONV-WR-01",
        title="Warroom Idempotency Test",
        severity=AlertSeverity.P0,
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )

    create_group_calls = 0
    send_welcome_calls = 0

    def _fake_create_group(channel, chat_name, members):
        nonlocal create_group_calls
        create_group_calls += 1
        return {
            "remote_created": True,
            "chat_id": "oc_warroom_123",
            "chat_url": "https://applink.feishu.cn/client/chat/open?openChatId=oc_warroom_123",
            "error": "",
        }

    def _fake_send_welcome(channel, incident, warroom, **kw):
        nonlocal send_welcome_calls
        send_welcome_calls += 1
        return True, ""

    with (
        patch("apps.incidents.warroom._try_create_remote_im_group", side_effect=_fake_create_group),
        patch("apps.incidents.warroom._dispatch_warroom_im_announcement", side_effect=_fake_send_welcome),
    ):
        wr1, created1 = create_incident_warroom(inc, channel=ch, actor=owner)
        assert created1 is True
        assert wr1.meta.get("im_push_ok") is True
        assert wr1.meta.get("welcome_sent_at")

        # Re-entering create_incident_warroom (e.g. task retry) must NOT create a 2nd group or send a 2nd welcome!
        wr2, created2 = create_incident_warroom(inc, channel=ch, actor=owner)
        assert created2 is False
        assert wr2.id == wr1.id
        assert create_group_calls == 1
        assert send_welcome_calls == 1


# ---------------------------------------------------------------------------
# 4 & 5: StatusPage Post-Claim Live Subscriber & Zero Hardcoded AI Impact Mapping
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_statuspage_disabled_subscriber_post_claim_skipped_and_zero_hardcoded_impact():
    owner, ws, _ = _make_conv_env("sp-conv")
    page = StatusPage.objects.create(
        workspace=ws,
        name="Conv Status",
        slug="conv-status",
        title="Conv Status",
    )
    sub = StatusSubscriber.objects.create(
        workspace=ws,
        status_page=page,
        channel_type=SubscriberChannelType.WEBHOOK,
        target="https://conv-sub.example.invalid/hook",
        is_active=True,
    )
    notice = StatusNotice.objects.create(
        workspace=ws,
        status_page=page,
        title="Mid-flight Unsubscribe Notice",
        status=NoticeStatus.INVESTIGATING,
        impact=NoticeImpact.MINOR,
        is_published=True,
        publish_version=0,
    )
    StatusNoticeUpdate.objects.create(
        notice=notice,
        status=NoticeStatus.INVESTIGATING,
        message="Update 1",
        is_public=True,
    )

    with patch("apps.statuspage.services.schedule_status_delivery_task"):
        enqueue_status_subscriber_deliveries(page, notice, "Update 1")

    # Disable subscriber AFTER enqueue, BEFORE worker claims/sends!
    StatusSubscriber.objects.filter(pk=sub.pk).update(is_active=False)
    with patch("apps.statuspage.services.requests.post") as mock_post:
        stats = execute_status_subscriber_deliveries(notice.id, 1)
    assert stats["sent"] == 0
    assert stats["skipped"] == 1
    assert mock_post.call_count == 0
    delivery = StatusSubscriberDelivery.objects.get(notice=notice, subscriber=sub, publish_version=1)
    assert delivery.status == SubscriberDeliveryStatus.SKIPPED

    # Zero hardcoded severity->impact mapping:
    # 1) No AI provider configured -> suggested_impact is "" (NOT hardcoded critical for P0!)
    inc_p0 = Incident.objects.create(
        workspace=ws,
        incident_no="INC-CONV-P0",
        title="P0 Outage",
        severity=AlertSeverity.P0,
        status=IncidentStatus.TRIGGERED,
        triggered_at=timezone.now(),
    )
    no_ai_draft = polish_incident_for_status_page(inc_p0)
    assert no_ai_draft["used_ai"] is False
    assert no_ai_draft["suggested_impact"] == ""

    # 2) AI returns impact="minor" for a P0 incident -> respected (NOT overwritten with critical!)
    prov = AiProvider.objects.create(
        workspace=ws,
        name="Conv AI",
        plugin_type="openai_compatible",
        config={"api_key": "sk-conv", "model": "gpt-4o-mini"},
        is_active=True,
    )
    WorkspaceAiSettings.objects.create(workspace=ws, incident_primary_provider=prov)
    fake_plugin = MagicMock()
    fake_plugin.invoke.return_value = MagicMock(
        content='{"title": "边缘节点轻微波动", "message": "仅极少数请求偶发慢响应。", "impact": "minor"}'
    )
    with patch("apps.aiops.plugins.registry.ai_provider_registry.get", return_value=fake_plugin):
        ai_draft = polish_incident_for_status_page(inc_p0)
    assert ai_draft["used_ai"] is True
    assert ai_draft["suggested_impact"] == NoticeImpact.MINOR

    # 3) Workflow impact_mapping overrides per workspace configuration
    EventWorkflow.objects.create(
        workspace=ws,
        name="Custom Impact Map WF",
        trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
        match_all=True,
        steps_json=[
            {
                "id": "s1",
                "type": "create_status_draft",
                "name": "Mapped Draft",
                "config": {
                    "status_page_id": page.id,
                    "use_ai_polish": False,
                    "title_template": "自定义标题 {incident_no}",
                    "message_template": "自定义正文 {severity}",
                    "impact_mapping": {"P0": "minor", "P1": "none"},
                },
            }
        ],
        is_active=True,
    )
    runs = dispatch_event_workflows(ws.id, WorkflowTriggerEvent.INCIDENT_CREATED, incident=inc_p0)
    assert len(runs) == 1 and runs[0].status == WorkflowExecutionStatus.SUCCEEDED
    created_notice = StatusNotice.objects.get(title="自定义标题 INC-CONV-P0")
    assert created_notice.impact == NoticeImpact.MINOR

    # 4) MCP create_status_notice_draft without impact or AI uses neutral NONE (never hardcoded P0->critical)
    mcp_res = _run_mcp_tool(
        "create_status_notice_draft",
        {"status_page_id": page.id, "incident_id": inc_p0.id, "use_ai_polish": False},
        workspace_id=ws.id,
        actor=owner,
    )
    mcp_notice = StatusNotice.objects.get(pk=mcp_res["notice_id"])
    assert mcp_notice.impact == NoticeImpact.NONE


# ---------------------------------------------------------------------------
# 6: Governance Report Live Clock, Live is_active & Strict Timezone Validation
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_governance_live_clock_live_active_and_strict_timezone_validation():
    owner, ws, client = _make_conv_env("gov-tz")
    ch = NotificationChannel.objects.create(
        workspace=ws,
        name="Gov Channel",
        channel_type=NotificationChannelType.WEBHOOK,
        config={"webhook_url": "https://gov-conv.example.invalid/hook"},
        is_active=True,
    )

    # Strict timezone validation across APIs (GovernanceReportSubscription, SilenceRule, OnCallSchedule)
    bad_sub = client.post(
        "/api/v1/analytics/report-subscriptions/",
        {
            "name": "Bad TZ Sub",
            "period": "weekly",
            "schedule_day": 1,
            "schedule_hour": 9,
            "timezone_name": "Asia/TypoCity",
            "channel": ch.id,
        },
        format="json",
    )
    assert bad_sub.status_code == 400

    bad_silence = client.post(
        "/api/v1/silences/",
        {
            "name": "Bad TZ Silence",
            "matchers": [{"key": "service", "op": "=", "value": "pay"}],
            "timezone_name": "Not/AZone",
        },
        format="json",
    )
    assert bad_silence.status_code == 400

    bad_oncall = client.post(
        "/api/v1/oncall/schedules/",
        {
            "name": "Bad TZ OnCall",
            "timezone_name": "Invalid/Timezone",
        },
        format="json",
    )
    assert bad_oncall.status_code == 400

    # Live per-claim clock & mid-batch disabled subscription re-check:
    # Monday 2026-12-14 09:05 Asia/Shanghai == 2026-12-14 01:05 UTC
    base_utc = datetime(2026, 12, 14, 1, 5, 0, tzinfo=py_tz.utc)
    clock_state = {"now": base_utc}

    sub1 = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="Slow Report 1",
        period="weekly",
        schedule_day=1,
        schedule_hour=9,
        timezone_name="Asia/Shanghai",
        channel=ch,
        is_active=True,
    )
    sub2 = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="Fast Report 2",
        period="weekly",
        schedule_day=1,
        schedule_hour=9,
        timezone_name="Asia/Shanghai",
        channel=ch,
        is_active=True,
    )
    sub3_disabled_mid = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="Disabled Mid-Batch 3",
        period="weekly",
        schedule_day=1,
        schedule_hour=9,
        timezone_name="Asia/Shanghai",
        channel=ch,
        is_active=True,
    )
    sub4_bad_db_tz = GovernanceReportSubscription.objects.create(
        workspace=ws,
        name="Corrupted DB TZ 4",
        period="weekly",
        schedule_day=1,
        schedule_hour=9,
        timezone_name="Corrupted/Zone",
        channel=ch,
        is_active=True,
    )

    observed_leases: dict[int, datetime] = {}

    def _fake_send_report(sub_obj, **kw):
        if sub_obj.id == sub1.id:
            # Simulate report 1 taking 130 seconds AND operator disabling sub3 mid-batch
            clock_state["now"] = clock_state["now"] + timedelta(seconds=130)
            GovernanceReportSubscription.objects.filter(pk=sub3_disabled_mid.pk).update(is_active=False)
        elif sub_obj.id == sub2.id:
            exec2 = GovernanceScheduledExecution.objects.get(subscription=sub2)
            observed_leases[sub2.id] = exec2.lease_expires_at
        return MagicMock(
            status="succeeded",
            error_msg="",
            summary_json={},
            markdown_body="# Governance Report",
            channel_name=ch.name,
        )

    with patch("apps.analytics.tasks.send_governance_report", side_effect=_fake_send_report):
        stats = dispatch_due_governance_reports(clock=lambda: clock_state["now"])

    assert stats["sent"] == 2  # sub1 + sub2 only; sub3 skipped, sub4 invalid TZ!
    assert stats["failed"] == 1
    assert GovernanceReportRun.objects.filter(subscription=sub3_disabled_mid).count() == 0
    # Verify sub2 got a fresh lease relative to LIVE clock (base_utc + 130s + 120s), NOT already-expired base_utc + 120s!
    assert sub2.id in observed_leases
    assert observed_leases[sub2.id] > clock_state["now"] + timedelta(seconds=60)
    sub4_bad_db_tz.refresh_from_db()
    assert sub4_bad_db_tz.last_status == "failed"


# ---------------------------------------------------------------------------
# 7: Cross-Process Lock Degradation Metrics Persisted & Exposed in /metrics
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_cross_process_lock_degradation_metrics_exposed_in_prometheus():
    _, _, client = _make_conv_env("lock-metrics")
    reset_redis_lock_state()

    _invalidate_redis_client(ConnectionError("simulated redis blip"))
    assert get_runtime_counter("pipeline_lock_degraded_total") == 1

    # Simulate a DIFFERENT web process whose in-process counter is still 0:
    # `get_lock_health_metrics()` MUST still see shared count == 1 from RuntimeCounter!
    import apps.pipeline.locks as locks_mod

    with locks_mod._redis_guard:
        locks_mod._redis_degraded_count = 0

    health = get_lock_health_metrics()
    assert health["degraded_total"] == 1
    assert health["shared_degraded_total"] == 1

    resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "bubusentry_pipeline_lock_degraded_total 1" in body
    assert "bubusentry_outbound_enqueue_failed_total " in body


# ---------------------------------------------------------------------------
# 8: Nginx Probe Host Headers & Frontend Convergence Behavioral Suite
# ---------------------------------------------------------------------------
def test_nginx_probe_host_headers_and_frontend_convergence_suite():
    root = Path(__file__).resolve().parent.parent
    nginx_conf = (root / "docker/nginx/default.conf").read_text(encoding="utf-8")
    for loc in ["/livez", "/healthz", "/readyz", "/readiness"]:
        idx = nginx_conf.find(f"location {loc}")
        assert idx != -1, f"Missing location {loc}"
        block = nginx_conf[idx : nginx_conf.find("}", idx)]
        assert "proxy_set_header Host $http_host;" in block, f"Missing Host header forwarding in {loc}"

    env_prod = (root / "web/.env.production").read_text(encoding="utf-8")
    assert "VITE_PUBLIC_PATH" in env_prod

    if os.environ.get("SKIP_FRONTEND_SUBPROCESS_IN_PYTEST") == "1":
        return

    res = subprocess.run(
        ["node", str(root / "tests/test_frontend_r4_behavior.mjs")],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"Frontend convergence suite failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "ALL FRONTEND CONVERGENCE BEHAVIOR TESTS PASSED" in res.stdout
