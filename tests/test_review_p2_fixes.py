"""Regression tests for Code Review Batch 2 (P2 #10-#21)."""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.aiops.models import AiDiagnosisRun, AiProvider, AiRunStatus, WorkspaceAiSettings
from apps.alerts.models import Alert, AlertStatus, RawEvent, RawEventStatus
from apps.analytics.sla import build_governance_report_markdown
from apps.incidents.models import (
    ActionItemStatus,
    Incident,
    IncidentPostmortem,
    IncidentStatus,
    PostmortemActionItem,
    RoutingRule,
    RoutingTargetType,
)
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import (
    EscalationPolicy,
    EscalationStep,
    EscalationTargetType,
    OnCallLayer,
    OnCallOverride,
    OnCallSchedule,
    RotationType,
)
from apps.openplatform.mcp_server import _run_mcp_tool
from apps.pipeline.tasks import (
    auto_resolve_stale_alerts,
    execute_escalation_step,
    process_raw_event,
)
from apps.statuspage.models import (
    ComponentStatus,
    NoticeImpact,
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusPage,
    StatusPageAccessMode,
    StatusSubscriber,
    SubscriberChannelType,
)
from apps.statuspage.services import compute_component_90d_uptime, polish_incident_for_status_page
from apps.workflows.engine import dispatch_event_workflows
from apps.workflows.models import EventWorkflow, WorkflowExecutionLog
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def p2_env(db):
    admin = User.objects.create_user(username="p2_admin", password="Password123!", name="P2管理员")
    ws = Workspace.objects.create(name="P2 Space", slug="p2-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    integ = Integration.objects.create(workspace=ws, name="Prom-P2", adapter_type=AdapterType.PROMETHEUS)

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {"admin": admin, "ws": ws, "integ": integ, "client": client}


@pytest.mark.django_db
class TestReviewP2Batch2:
    def test_10_raw_event_idempotency_and_partial_batch_retry(self, p2_env):
        ws, integ = p2_env["ws"], p2_env["integ"]
        payload = {
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "BatchA", "service": "svc-a", "severity": "critical"},
                    "annotations": {"summary": "Batch A firing"},
                },
                {
                    "status": "firing",
                    "labels": {"alertname": "BatchB", "service": "svc-b", "severity": "warning"},
                    "annotations": {"summary": "Batch B firing"},
                },
            ]
        }
        raw = RawEvent.objects.create(workspace=ws, integration=integ, payload=payload)

        # Simulate sub-event 0 succeeding and sub-event 1 crashing on first attempt
        from apps.pipeline.dedup import upsert_alert_from_event as real_upsert

        call_count = {"n": 0}

        def flaky_upsert(*args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise RuntimeError("transient db error on sub-event 1")
            return real_upsert(*args, **kwargs)

        with patch("apps.pipeline.tasks.upsert_alert_from_event", side_effect=flaky_upsert):
            res1 = process_raw_event.run(raw.id)

        raw.refresh_from_db()
        assert res1["status"] == RawEventStatus.FAILED
        assert raw.processed_sub_indices == [0]
        assert raw.process_status == RawEventStatus.FAILED
        alert_a = Alert.objects.get(workspace=ws, title__icontains="Batch A")
        assert alert_a.trigger_count == 1
        assert not Alert.objects.filter(workspace=ws, title__icontains="Batch B").exists()

        # Second attempt succeeds: sub-event 0 is skipped (no double count!), sub-event 1 is processed
        res2 = process_raw_event.run(raw.id)
        raw.refresh_from_db()
        alert_a.refresh_from_db()
        assert res2["status"] == RawEventStatus.DONE
        assert raw.process_status == RawEventStatus.DONE
        assert raw.processed_sub_indices == [0, 1]
        assert alert_a.trigger_count == 1
        assert Alert.objects.filter(workspace=ws, title__icontains="Batch B").count() == 1

        # Duplicate redelivery of an already-DONE RawEvent is skipped cleanly
        res3 = process_raw_event.run(raw.id)
        alert_a.refresh_from_db()
        assert res3.get("skipped_duplicate") is True
        assert alert_a.trigger_count == 1

    def test_11_auto_resolve_stale_alerts_syncs_incident_and_guards_refire(self, p2_env):
        ws, integ = p2_env["ws"], p2_env["integ"]
        integ.auto_resolve_minutes = 30
        integ.save(update_fields=["auto_resolve_minutes"])

        now = timezone.now()
        stale_ts = now - timedelta(minutes=60)
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="AutoResolve Rule",
            matchers=[],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[p2_env["admin"].id],
            auto_resolve_on_alerts_resolved=True,
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-P2-STALE-1",
            title="Stale Incident",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=stale_ts,
            routing_rule=rule,
        )
        stale_alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            incident=inc,
            fingerprint="fp-stale-11",
            title="Stale Alert",
            severity="P1",
            status=AlertStatus.FIRING,
            first_fired_at=stale_ts,
            last_fired_at=stale_ts,
        )
        fresh_alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="fp-fresh-11",
            title="Fresh Alert",
            severity="P2",
            status=AlertStatus.FIRING,
            first_fired_at=now,
            last_fired_at=now,
        )

        res = auto_resolve_stale_alerts()
        stale_alert.refresh_from_db()
        fresh_alert.refresh_from_db()
        inc.refresh_from_db()
        assert res["auto_resolved"] == 1
        assert stale_alert.status == AlertStatus.RESOLVED
        assert fresh_alert.status == AlertStatus.FIRING
        assert inc.status == IncidentStatus.RESOLVED

    def test_12_l2_escalation_emits_incident_escalated_workflow(self, p2_env):
        ws, admin = p2_env["ws"], p2_env["admin"]
        wf = EventWorkflow.objects.create(
            workspace=ws,
            name="Escalation WF",
            trigger_event="incident.escalated",
            matchers=[],
            match_all=True,
            steps_json=[{"id": "s1", "type": "set_labels", "name": "tag", "config": {"labels": {"esc": "1"}}}],
            is_active=True,
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="EscPol", is_active=True)
        EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
        )
        EscalationStep.objects.create(
            policy=pol,
            step_order=2,
            delay_minutes=5,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-P2-ESC-12",
            title="Escalation Test",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
            escalation_policy=pol,
            escalation_epoch=1,
        )

        with patch("apps.pipeline.tasks.dispatch_channel_notification"):
            res = execute_escalation_step(inc.id, 2, 0, 1)

        assert res["step_order"] == 2
        assert WorkflowExecutionLog.objects.filter(workflow=wf, trigger_event="incident.escalated").exists()

    def test_13_steps_only_workflow_preserved_on_patch(self, p2_env):
        client, ws = p2_env["client"], p2_env["ws"]
        wf = EventWorkflow.objects.create(
            workspace=ws,
            name="Steps-Only API WF",
            trigger_event="alert.ingested",
            matchers=[{"key": "service", "op": "=", "value": "pay"}],
            nodes_json=[],
            edges_json=[],
            steps_json=[{"id": "s1", "type": "set_labels", "name": "tag", "config": {"labels": {"tier": "core"}}}],
        )

        # Metadata-only PATCH must NOT erase steps_json
        r1 = client.patch(f"/api/v1/workflows/{wf.id}/", {"name": "Renamed Steps-Only"}, format="json")
        assert r1.status_code == 200
        wf.refresh_from_db()
        assert len(wf.steps_json) == 1 and wf.steps_json[0]["type"] == "set_labels"

        # Empty canvas PATCH without explicit steps_json must ALSO preserve steps_json
        r2 = client.patch(
            f"/api/v1/workflows/{wf.id}/",
            {"nodes_json": [], "edges_json": []},
            format="json",
        )
        assert r2.status_code == 200
        wf.refresh_from_db()
        assert len(wf.steps_json) == 1

    def test_14_workflow_match_all_explicit_guard_consistent_across_save_dryrun_and_exec(self, p2_env):
        client, ws, integ = p2_env["client"], p2_env["ws"], p2_env["integ"]

        # 1. Empty matchers without match_all=True -> 400 on create
        r_bad = client.post(
            "/api/v1/workflows/",
            {
                "name": "Implicit CatchAll",
                "trigger_event": "alert.ingested",
                "matchers": [],
                "steps_json": [{"id": "s1", "type": "set_labels", "config": {"labels": {"k": "v"}}}],
            },
            format="json",
        )
        assert r_bad.status_code == 400

        # 2. Empty matchers without match_all=True -> 400 on draft Dry-Run
        r_dry_bad = client.post(
            "/api/v1/workflows/dry-run-draft/",
            {
                "trigger_event": "alert.ingested",
                "matchers": [],
                "steps_json": [{"id": "s1", "type": "set_labels", "config": {"labels": {"k": "v"}}}],
                "sample": {"title": "CPU High"},
            },
            format="json",
        )
        assert r_dry_bad.status_code == 400

        # 3. Explicit match_all=True -> 201 on create, 200 on Dry-Run, matches live dispatch
        r_ok = client.post(
            "/api/v1/workflows/",
            {
                "name": "Explicit CatchAll",
                "trigger_event": "alert.ingested",
                "matchers": [],
                "match_all": True,
                "steps_json": [{"id": "s1", "type": "set_labels", "config": {"labels": {"matched": "yes"}}}],
            },
            format="json",
        )
        assert r_ok.status_code == 201
        r_dry_ok = client.post(
            "/api/v1/workflows/dry-run-draft/",
            {
                "trigger_event": "alert.ingested",
                "matchers": [],
                "match_all": True,
                "steps_json": [{"id": "s1", "type": "set_labels", "config": {"labels": {"matched": "yes"}}}],
                "sample": {"title": "CPU High"},
            },
            format="json",
        )
        assert r_dry_ok.status_code == 200
        assert r_dry_ok.data["matched"] is True

        now = timezone.now()
        alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="fp-match-all-14",
            title="Test",
            severity="P2",
            status=AlertStatus.FIRING,
            first_fired_at=now,
            last_fired_at=now,
        )
        runs = dispatch_event_workflows(ws.id, "alert.ingested", alert=alert)
        alert.refresh_from_db()
        assert len(runs) == 1
        assert alert.labels_json.get("matched") == "yes"

    def test_15_statuspage_ai_polish_across_console_workflow_and_mcp(self, p2_env):
        ws, admin = p2_env["ws"], p2_env["admin"]
        now = timezone.now()
        page = StatusPage.objects.create(workspace=ws, name="SP15", slug="sp-15", title="SP 15")
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-POLISH-15",
            title="10.0.0.15 db-prod.internal timeout",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=now,
        )
        prov = AiProvider.objects.create(
            workspace=ws,
            name="Test OpenAI",
            plugin_type="openai_compatible",
            config={"api_key": "sk-test-123", "model": "gpt-4o-mini"},
            is_active=True,
        )
        WorkspaceAiSettings.objects.create(workspace=ws, incident_primary_provider=prov)
        fake_plugin = MagicMock()
        fake_plugin.invoke.return_value = MagicMock(
            content='{"title": "支付网关响应波动", "message": "我们正在排查支付网关偶发延迟，请稍候。", "impact": "major"}'
        )

        # 1. Direct console service call (success)
        with patch("apps.aiops.plugins.registry.ai_provider_registry.get", return_value=fake_plugin):
            draft = polish_incident_for_status_page(inc, affected_component_names=["收单网关"])
        assert draft["used_ai"] is True
        assert draft["fallback_reason"] == ""
        assert draft["title"] == "支付网关响应波动"
        assert fake_plugin.invoke.called

        # 2. Workflow create_status_draft with use_ai_polish=True
        EventWorkflow.objects.create(
            workspace=ws,
            name="AI Status Draft WF",
            trigger_event="incident.created",
            matchers=[],
            match_all=True,
            steps_json=[
                {
                    "id": "s1",
                    "type": "create_status_draft",
                    "name": "Draft Notice",
                    "config": {"status_page_id": page.id, "use_ai_polish": True},
                }
            ],
            is_active=True,
        )
        with patch("apps.aiops.plugins.registry.ai_provider_registry.get", return_value=fake_plugin):
            runs = dispatch_event_workflows(ws.id, "incident.created", incident=inc)
        assert len(runs) == 1 and runs[0].status == "succeeded"
        assert StatusNotice.objects.filter(status_page=page, title="支付网关响应波动", is_published=False).exists()

        # 3. MCP create_status_notice_draft with use_ai_polish=True
        with patch("apps.aiops.plugins.registry.ai_provider_registry.get", return_value=fake_plugin):
            mcp_res = _run_mcp_tool(
                "create_status_notice_draft",
                {"incident_id": inc.id, "status_page_id": page.id, "use_ai_polish": True},
                workspace_id=ws.id,
                actor=admin,
            )
        assert mcp_res["title"] == "支付网关响应波动"
        assert mcp_res["used_ai"] is True

        # 4. Failure fallback explicitly reports fallback_reason
        broken_plugin = MagicMock()
        broken_plugin.invoke.side_effect = RuntimeError("upstream timeout")
        with patch("apps.aiops.plugins.registry.ai_provider_registry.get", return_value=broken_plugin):
            fallback = polish_incident_for_status_page(inc, affected_component_names=["收单网关"])
        assert fallback["used_ai"] is False
        assert "upstream timeout" in fallback["fallback_reason"]

    def test_16_workflow_ai_and_notification_failure_propagation(self, p2_env):
        ws, integ = p2_env["ws"], p2_env["integ"]
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-P2-FAIL-16",
            title="AI Fail Test",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Broken Webhook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/hook"},
            is_active=True,
        )

        # 1. AI diagnosis returning FAILED must fail the workflow step & halt subsequent steps
        wf_ai = EventWorkflow.objects.create(
            workspace=ws,
            name="AI Halt WF",
            trigger_event="incident.created",
            matchers=[],
            match_all=True,
            steps_json=[
                {"id": "s1", "type": "trigger_ai_diagnosis", "name": "AI", "continue_on_error": False, "config": {}},
                {"id": "s2", "type": "set_labels", "name": "After", "config": {"labels": {"should_not": "run"}}},
            ],
            is_active=True,
        )
        failed_run = AiDiagnosisRun.objects.create(
            workspace=ws,
            incident=inc,
            status=AiRunStatus.FAILED,
            error_msg="upstream 429 rate limited",
        )
        with patch(
            "apps.aiops.engine.request_auto_diagnosis",
            return_value=(failed_run, {"allowed": True, "run_id": failed_run.id}),
        ):
            runs = dispatch_event_workflows(ws.id, "incident.created", incident=inc)
        assert runs[0].status == "failed"
        assert len(runs[0].step_results_json) == 1
        assert runs[0].step_results_json[0]["status"] == "failed"
        assert "429" in runs[0].step_results_json[0]["error"]

        # 2. send_notification returning FAILED reads log.response_body (no AttributeError)
        wf_ai.is_active = False
        wf_ai.save(update_fields=["is_active"])
        EventWorkflow.objects.create(
            workspace=ws,
            name="Notify Fail WF",
            trigger_event="incident.created",
            matchers=[],
            match_all=True,
            steps_json=[
                {
                    "id": "n1",
                    "type": "send_notification",
                    "name": "Send",
                    "continue_on_error": False,
                    "config": {"channel_id": ch.id, "message": "body"},
                }
            ],
            is_active=True,
        )
        failed_log = NotificationLog.objects.create(
            workspace=ws,
            channel=ch,
            channel_type=ch.channel_type,
            status=NotificationLogStatus.FAILED,
            response_body="HTTP 502 Bad Gateway",
        )
        with patch("apps.notifications.dispatcher.dispatch_channel_notification", return_value=failed_log):
            runs2 = dispatch_event_workflows(ws.id, "incident.created", incident=inc)
        assert runs2[0].status == "failed"
        assert "502 Bad Gateway" in runs2[0].step_results_json[0]["error"]

    def test_17_statuspage_draft_isolation_edit_m2m_clear_and_delete_recompute(self, p2_env):
        client, ws = p2_env["client"], p2_env["ws"]
        page = StatusPage.objects.create(
            workspace=ws, name="SP17", slug="sp-17", title="SP 17", access_mode=StatusPageAccessMode.PUBLIC
        )
        comp = StatusComponent.objects.create(
            workspace=ws, status_page=page, group_name="Core", name="Gateway", status=ComponentStatus.OPERATIONAL
        )

        # 1. Draft notice must NOT degrade component status
        r_draft = client.post(
            "/api/v1/status-pages/notices/",
            {
                "status_page": page.id,
                "title": "Internal Draft",
                "status": NoticeStatus.INVESTIGATING,
                "impact": NoticeImpact.CRITICAL,
                "affected_component_ids": [comp.id],
                "initial_message": "Draft msg",
                "is_published": False,
                "sync_component_status": True,
                "notify_subscribers": False,
            },
            format="json",
        )
        assert r_draft.status_code == 201
        notice_id = r_draft.data["id"]
        comp.refresh_from_db()
        assert comp.status == ComponentStatus.OPERATIONAL

        # 2. Publishing draft with explicitly chosen revision updates component status & triggers notification
        draft_upd_id = r_draft.data["updates"][0]["id"]
        with patch("apps.statuspage.commands.notify_status_subscribers") as mock_notify:
            r_pub = client.patch(
                f"/api/v1/status-pages/notices/{notice_id}/",
                {
                    "is_published": True,
                    "publish_update_id": draft_upd_id,
                    "sync_component_status": True,
                    "notify_subscribers": True,
                },
                format="json",
            )
            assert r_pub.status_code == 200
            assert mock_notify.called
        comp.refresh_from_db()
        assert comp.status == ComponentStatus.MAJOR_OUTAGE

        # 3. Clearing affected_component_ids=[] restores component to OPERATIONAL
        r_clear = client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {"affected_component_ids": [], "sync_component_status": True},
            format="json",
        )
        assert r_clear.status_code == 200
        assert r_clear.data["affected_components_info"] == []
        comp.refresh_from_db()
        assert comp.status == ComponentStatus.OPERATIONAL

        # 4. Re-bind component and delete notice -> component restored to OPERATIONAL
        client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {"affected_component_ids": [comp.id], "sync_component_status": True},
            format="json",
        )
        comp.refresh_from_db()
        assert comp.status == ComponentStatus.MAJOR_OUTAGE

        r_del = client.delete(f"/api/v1/status-pages/notices/{notice_id}/")
        assert r_del.status_code == 204
        comp.refresh_from_db()
        assert comp.status == ComponentStatus.OPERATIONAL

    def test_18_statuspage_overlap_union_and_long_running_active_notices(self, p2_env):
        client, ws = p2_env["client"], p2_env["ws"]
        page = StatusPage.objects.create(
            workspace=ws, name="SP18", slug="sp-18", title="SP 18", access_mode=StatusPageAccessMode.PUBLIC
        )
        comp = StatusComponent.objects.create(
            workspace=ws, status_page=page, group_name="Core", name="API", status=ComponentStatus.OPERATIONAL
        )

        # Exact overlapping intervals: [10:00, 10:40] U [10:20, 11:00] = 60 minutes (NOT 80!)
        now_fixed = timezone.make_aware(datetime(2026, 6, 15, 12, 0, 0), timezone.get_current_timezone())
        n1 = StatusNotice.objects.create(
            workspace=ws,
            status_page=page,
            title="Overlap 1",
            status=NoticeStatus.RESOLVED,
            impact=NoticeImpact.MAJOR,
            is_published=True,
            started_at=now_fixed - timedelta(hours=2),  # 10:00
            resolved_at=now_fixed - timedelta(minutes=80),  # 10:40
        )
        n1.affected_components.add(comp)
        n2 = StatusNotice.objects.create(
            workspace=ws,
            status_page=page,
            title="Overlap 2",
            status=NoticeStatus.RESOLVED,
            impact=NoticeImpact.CRITICAL,
            is_published=True,
            started_at=now_fixed - timedelta(minutes=100),  # 10:20
            resolved_at=now_fixed - timedelta(hours=1),  # 11:00
        )
        n2.affected_components.add(comp)

        up = compute_component_90d_uptime(comp, [n1, n2], days=1, now=now_fixed)
        assert up["bars"][0]["downtime_minutes"] == 60
        assert up["bars"][0]["uptime_pct"] == 91.67

        # Long-running active notice started 95 days ago + 35 newer resolved notices -> STILL in active_notices & 90d uptime
        old_active = StatusNotice.objects.create(
            workspace=ws,
            status_page=page,
            title="Long Running Active Notice",
            status=NoticeStatus.INVESTIGATING,
            impact=NoticeImpact.MINOR,
            is_published=True,
            started_at=timezone.now() - timedelta(days=95),
            resolved_at=None,
        )
        old_active.affected_components.add(comp)
        for i in range(35):
            StatusNotice.objects.create(
                workspace=ws,
                status_page=page,
                title=f"Resolved Recent {i}",
                status=NoticeStatus.RESOLVED,
                impact=NoticeImpact.NONE,
                is_published=True,
                started_at=timezone.now() - timedelta(hours=i + 1),
                resolved_at=timezone.now() - timedelta(hours=i),
            )

        resp = client.get(f"/api/v1/public/status/{page.slug}/")
        assert resp.status_code == 200
        active_titles = [n["title"] for n in resp.data["active_notices"]]
        assert "Long Running Active Notice" in active_titles
        # Because the long-running notice spans the full 90-day window, 90d uptime must be 0.0%
        assert resp.data["components"][0]["uptime_90d_pct"] == 0.0

    def test_19_statuspage_subscriber_full_crud_and_secret_preservation(self, p2_env):
        client, ws = p2_env["client"], p2_env["ws"]
        page = StatusPage.objects.create(workspace=ws, name="SP19", slug="sp-19", title="SP 19")
        r_create = client.post(
            "/api/v1/status-pages/subscribers/",
            {
                "status_page": page.id,
                "channel_type": SubscriberChannelType.WEBHOOK,
                "target": "https://hooks.example.com/status",
                "secret": "super-secret-value-123",
                "is_active": True,
            },
            format="json",
        )
        assert r_create.status_code == 201
        sub_id = r_create.data["id"]
        sub = StatusSubscriber.objects.get(pk=sub_id)
        assert sub.get_secret() == "super-secret-value-123"

        # PATCH with blank secret & toggle is_active -> preserves existing secret!
        r_patch = client.patch(
            f"/api/v1/status-pages/subscribers/{sub_id}/",
            {"is_active": False, "secret": ""},
            format="json",
        )
        assert r_patch.status_code == 200
        sub.refresh_from_db()
        assert sub.is_active is False
        assert sub.get_secret() == "super-secret-value-123"

        # Paginated list returns count & results
        r_list = client.get(f"/api/v1/status-pages/subscribers/?status_page={page.id}&page=1&page_size=10")
        assert r_list.status_code == 200
        assert r_list.data["count"] == 1

    def test_20_governance_report_counts_all_open_and_overdue_actions_before_slicing(self, p2_env):
        ws, admin = p2_env["ws"], p2_env["admin"]
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-PM-20",
            title="PM Inc",
            severity="P1",
            status=IncidentStatus.RESOLVED,
            triggered_at=timezone.now() - timedelta(hours=1),
        )
        pm = IncidentPostmortem.objects.create(workspace=ws, incident=inc, title="PM 20")
        past = timezone.localdate() - timedelta(days=3)
        future = timezone.localdate() + timedelta(days=5)

        for i in range(12):
            PostmortemActionItem.objects.create(
                workspace=ws,
                postmortem=pm,
                title=f"Overdue Action {i}",
                assignee=admin,
                status=ActionItemStatus.OPEN,
                due_date=past,
            )
        for i in range(3):
            PostmortemActionItem.objects.create(
                workspace=ws,
                postmortem=pm,
                title=f"Upcoming Action {i}",
                assignee=admin,
                status=ActionItemStatus.IN_PROGRESS,
                due_date=future,
            )
        # Closed items must NOT be counted
        PostmortemActionItem.objects.create(
            workspace=ws,
            postmortem=pm,
            title="Done Action",
            status=ActionItemStatus.DONE,
            due_date=past,
        )

        md, summary = build_governance_report_markdown(ws, include_sla=False, include_noise_top=False)
        assert summary["open_postmortem_actions"] == 15
        assert summary["overdue_postmortem_actions"] == 12
        assert "共 15 项，逾期 12 项" in md
        assert "其余 7 项" in md

    def test_21_oncall_schedule_list_constant_query_budget_no_n_plus_1(self, p2_env):
        client, ws = p2_env["client"], p2_env["ws"]
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="OnCall Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://hooks.example.com/oncall"},
        )
        users = [
            User.objects.create_user(username=f"oc_u_{i}", password="Password123!", name=f"值班员{i}")
            for i in range(5)
        ]

        def create_schedule(idx: int):
            sched = OnCallSchedule.objects.create(
                workspace=ws,
                name=f"Schedule-{idx}",
                notify_channel_ids=[ch.id],
                is_active=True,
            )
            OnCallLayer.objects.create(
                schedule=sched,
                name=f"Primary-{idx}",
                priority=1,
                rotation_type=RotationType.DAILY,
                rotation_interval=1,
                handoff_hour=9,
                start_time=timezone.now() - timedelta(days=2),
                user_ids=[users[idx % len(users)].id, users[(idx + 1) % len(users)].id],
            )
            if idx % 2 == 0:
                OnCallOverride.objects.create(
                    schedule=sched,
                    user=users[(idx + 2) % len(users)],
                    starts_at=timezone.now() - timedelta(hours=1),
                    ends_at=timezone.now() + timedelta(hours=4),
                    reason="Temp swap",
                )
            return sched

        # Measure with 1 schedule
        create_schedule(0)
        with CaptureQueriesContext(connection) as ctx_1:
            r1 = client.get("/api/v1/oncall/schedules/?page_size=50")
        assert r1.status_code == 200
        assert r1.data["count"] == 1
        assert r1.data["results"][0]["current_oncall"]["source"] == "override"
        assert len(r1.data["results"][0]["notify_channels_info"]) == 1

        # Add 9 more schedules (total 10) — SQL query count MUST remain constant (O(1))
        for i in range(1, 10):
            create_schedule(i)
        with CaptureQueriesContext(connection) as ctx_10:
            r10 = client.get("/api/v1/oncall/schedules/?page_size=50")
        assert r10.status_code == 200
        assert r10.data["count"] == 10
        assert all(item["current_oncall"] is not None for item in r10.data["results"])
        assert all(len(item["notify_channels_info"]) == 1 for item in r10.data["results"])
        assert len(ctx_10) == len(ctx_1), f"N+1 detected: 1 schedule={len(ctx_1)} queries, 10 schedules={len(ctx_10)} queries"
