"""Regression tests for Code Review Round 2 Batch 3 (P2: R09, R11, R13, R14 & liveness/readiness probes)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.broadcaster import subscribe_workspace_events
from apps.alerts.models import RawEvent, RawEventStatus
from apps.analytics.models import GovernanceReportRun, GovernanceReportSubscription, ReportPeriod
from apps.analytics.sla import send_governance_report
from apps.analytics.tasks import dispatch_due_governance_reports
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import NotificationChannel, NotificationChannelType
from apps.openplatform.models import OutboundConnector
from apps.statuspage.models import (
    NoticeImpact,
    NoticeStatus,
    StatusNotice,
    StatusPage,
    StatusSubscriber,
    StatusSubscriberDelivery,
    SubscriberChannelType,
    SubscriberDeliveryStatus,
)
from apps.statuspage.services import execute_status_subscriber_deliveries
from apps.workflows.engine import execute_workflow
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def r2b3_env(db):
    admin = User.objects.create_user(username="r2b3_admin", password="Password123!", name="R2B3管理员")
    ws = Workspace.objects.create(name="R2B3 Space", slug="r2b3-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    integ = Integration.objects.create(workspace=ws, name="Prom-R2B3", adapter_type=AdapterType.PROMETHEUS)

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    return {"admin": admin, "ws": ws, "integ": integ, "client": client}


@pytest.mark.django_db
class TestReviewR2Batch3:
    # -------------------------------------------------------------------------
    # R09: SSE Redis degradation signals transport_degraded, reconnects & emits resync_required
    # -------------------------------------------------------------------------
    def test_r09_sse_broadcaster_emits_degraded_and_resync_on_redis_recovery(self):
        attempt = {"n": 0}

        def fake_from_url(url, **kwargs):
            attempt["n"] += 1
            cli = MagicMock()
            cli.close = AsyncMock()
            ps = MagicMock()
            ps.unsubscribe = AsyncMock()
            ps.close = AsyncMock()
            if attempt["n"] == 1:
                ps.subscribe = AsyncMock(side_effect=ConnectionError("redis down"))
            else:
                ps.subscribe = AsyncMock(return_value=None)
                ps.get_message = AsyncMock(return_value=None)
            cli.pubsub.return_value = ps
            return cli

        async def collect_frames():
            frames = []
            gen = subscribe_workspace_events(workspace_id=42, heartbeat_seconds=1, reconnect_interval_seconds=0.01)
            try:
                for _ in range(3):
                    frames.append(await anext(gen))
            finally:
                await gen.aclose()
            return frames

        with override_settings(REDIS_URL="redis://fake-sse:6379/0"), patch(
            "redis.asyncio.from_url", side_effect=fake_from_url
        ):
            frames = asyncio.run(collect_frames())

        assert attempt["n"] == 2
        assert "event: transport_degraded" in frames[0]
        assert "event: connected" in frames[1] and '"resync_required": true' in frames[1]
        assert "event: resync_required" in frames[2]

    # -------------------------------------------------------------------------
    # R11: Trigger-vs-action contract consistency & Outbound Dry-Run build_request validation
    # -------------------------------------------------------------------------
    def test_r11_workflow_trigger_action_contract_and_outbound_dryrun_validation(self, r2b3_env):
        client, ws = r2b3_env["client"], r2b3_env["ws"]
        page = StatusPage.objects.create(workspace=ws, name="SP-R11", slug="sp-r11", title="SP 11")

        # 1. Save rejects incompatible alert.ingested + create_status_draft with 400
        r_save = client.post(
            "/api/v1/workflows/",
            {
                "name": "Invalid Trigger Action",
                "trigger_event": "alert.ingested",
                "match_all": True,
                "steps_json": [
                    {"id": "s1", "type": "create_status_draft", "config": {"status_page_id": page.id}}
                ],
            },
            format="json",
        )
        assert r_save.status_code == 400

        # 2. Draft Dry-Run also rejects incompatible pair with 400
        r_draft = client.post(
            "/api/v1/workflows/dry-run-draft/",
            {
                "trigger_event": "alert.ingested",
                "match_all": True,
                "steps_json": [
                    {"id": "s1", "type": "create_status_draft", "config": {"status_page_id": page.id}}
                ],
                "sample": {"title": "Alert"},
            },
            format="json",
        )
        assert r_draft.status_code == 400

        # 3. Direct execute_workflow(is_dry_run=True) fails consistently (NEVER returns simulated!)
        log_bad = execute_workflow(
            None,
            workspace_id=ws.id,
            trigger_event="alert.ingested",
            match_all=True,
            steps=[{"id": "s1", "type": "create_status_draft", "config": {"status_page_id": page.id}}],
            sample={"title": "Alert"},
            is_dry_run=True,
        )
        assert log_bad.status == "failed"
        assert log_bad.step_results_json[0]["status"] == "failed"

        # 4. Outbound Dry-Run calls plugin.build_request (fails on broken config; succeeds with zero HTTP on valid)
        bad_conn = OutboundConnector.objects.create(
            workspace=ws,
            name="Missing URL Hook",
            plugin_type="generic_webhook",
            config={},  # missing url -> build_request raises ValueError!
            is_active=True,
        )
        log_out_bad = execute_workflow(
            None,
            workspace_id=ws.id,
            trigger_event="incident.created",
            match_all=True,
            steps=[{"id": "o1", "type": "dispatch_outbound", "config": {"connector_id": bad_conn.id}}],
            sample={"title": "Inc"},
            is_dry_run=True,
        )
        assert log_out_bad.status == "failed"
        assert "构造请求失败" in log_out_bad.step_results_json[0]["error"]

        good_conn = OutboundConnector.objects.create(
            workspace=ws,
            name="Valid Hook",
            plugin_type="generic_webhook",
            config={"url": "https://hooks.example.com/events"},
            is_active=True,
        )
        with patch("apps.openplatform.dispatcher.requests.request") as mock_http:
            log_out_ok = execute_workflow(
                None,
                workspace_id=ws.id,
                trigger_event="incident.created",
                match_all=True,
                steps=[{"id": "o1", "type": "dispatch_outbound", "config": {"connector_id": good_conn.id}}],
                sample={"title": "Inc"},
                is_dry_run=True,
            )
        assert log_out_ok.status == "succeeded"
        assert log_out_ok.step_results_json[0]["status"] == "simulated"
        assert "hooks.example.com" in log_out_ok.step_results_json[0]["summary"]
        assert mock_http.call_count == 0

    # -------------------------------------------------------------------------
    # R13: Async StatusPage subscriber deliveries with publish-version deduplication
    # -------------------------------------------------------------------------
    def test_r13_statuspage_async_subscriber_delivery_and_partial_retry_dedup(
        self, r2b3_env, django_capture_on_commit_callbacks
    ):
        client, ws = r2b3_env["client"], r2b3_env["ws"]
        page = StatusPage.objects.create(workspace=ws, name="SP-R13", slug="sp-r13", title="SP 13")
        sub1 = StatusSubscriber.objects.create(
            workspace=ws,
            status_page=page,
            channel_type=SubscriberChannelType.WEBHOOK,
            target="https://sub1.example.invalid/hook",
            is_active=True,
        )
        sub2 = StatusSubscriber.objects.create(
            workspace=ws,
            status_page=page,
            channel_type=SubscriberChannelType.WEBHOOK,
            target="https://sub2.example.invalid/hook",
            is_active=True,
        )

        # 1. Publishing enqueues PENDING deliveries without blocking inside HTTP view before commit
        sent_targets_attempt1: list[str] = []

        def fake_post_partial(url, **kwargs):
            sent_targets_attempt1.append(url)
            if "sub1" in url:
                return MagicMock(status_code=200)
            return MagicMock(status_code=503)

        with patch("apps.statuspage.services.requests.post", side_effect=fake_post_partial):
            with django_capture_on_commit_callbacks(execute=True):
                r_pub = client.post(
                    "/api/v1/status-pages/notices/",
                    {
                        "status_page": page.id,
                        "title": "Async Publish Test",
                        "status": NoticeStatus.INVESTIGATING,
                        "impact": NoticeImpact.MINOR,
                        "initial_message": "Investigating issue",
                        "is_published": True,
                        "notify_subscribers": True,
                    },
                    format="json",
                )
        assert r_pub.status_code == 201
        notice = StatusNotice.objects.get(pk=r_pub.data["id"])
        assert notice.publish_version == 1
        assert set(sent_targets_attempt1) == {sub1.target, sub2.target}

        d1 = StatusSubscriberDelivery.objects.get(notice=notice, publish_version=1, subscriber=sub1)
        d2 = StatusSubscriberDelivery.objects.get(notice=notice, publish_version=1, subscriber=sub2)
        assert d1.status == SubscriberDeliveryStatus.SUCCESS
        assert d2.status == SubscriberDeliveryStatus.FAILED

        # 2. Retry same version -> skips sub1 (NO duplicate POST!), delivers ONLY to sub2!
        sent_targets_attempt2: list[str] = []

        def fake_post_ok(url, **kwargs):
            sent_targets_attempt2.append(url)
            return MagicMock(status_code=200)

        with patch("apps.statuspage.services.requests.post", side_effect=fake_post_ok):
            retry_res = execute_status_subscriber_deliveries(notice.id, 1)
        assert retry_res["sent"] == 1
        assert retry_res["failed"] == 0
        assert retry_res["skipped"] == 1
        assert sent_targets_attempt2 == [sub2.target]
        d2.refresh_from_db()
        assert d2.status == SubscriberDeliveryStatus.SUCCESS

    # -------------------------------------------------------------------------
    # R14: Atomic per-period governance report claim (manual != scheduled, retry failed)
    # -------------------------------------------------------------------------
    def test_r14_governance_report_atomic_period_claim_and_manual_isolation(self, r2b3_env):
        ws, admin = r2b3_env["ws"], r2b3_env["admin"]
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="Report Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"webhook_url": "https://hooks.example.invalid/report"},
            is_active=True,
        )
        # Monday 09:00 Asia/Shanghai
        due_dt = datetime(2026, 12, 14, 9, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
        sub = GovernanceReportSubscription.objects.create(
            workspace=ws,
            name="Weekly SRE Report",
            period=ReportPeriod.WEEKLY,
            schedule_day=1,  # Monday
            schedule_hour=9,
            timezone_name="Asia/Shanghai",
            channel=ch,
            is_active=True,
        )

        # 1. Manual send right before scheduled window MUST NOT suppress scheduled delivery!
        fake_plugin = MagicMock()
        fake_plugin.send.return_value = MagicMock(success=True, error="")
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            manual_run = send_governance_report(sub, actor=admin, trigger_mode="manual")
        assert manual_run.status == "succeeded"
        assert manual_run.trigger_mode == "manual"
        sub.refresh_from_db()
        assert sub.last_manual_sent_at is not None
        assert sub.last_succeeded_at is None

        # 2. First scheduled attempt FAILS -> records failed run, does NOT set last_succeeded_at
        fake_plugin.send.return_value = MagicMock(success=False, error="503 unavailable")
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            r1 = dispatch_due_governance_reports(now_override=due_dt)
        assert r1["sent"] == 0 and r1["failed"] == 1 and r1["skipped"] == 0
        sub.refresh_from_db()
        assert sub.last_attempted_at is not None
        assert sub.last_succeeded_at is None

        # 3. Retry in the SAME cycle (past retry cooldown) recovers the failed run & succeeds
        fake_plugin.send.return_value = MagicMock(success=True, error="")
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            r2 = dispatch_due_governance_reports(now_override=due_dt + timedelta(minutes=6))
        assert r2["sent"] == 1 and r2["failed"] == 0
        sub.refresh_from_db()
        assert sub.last_succeeded_at is not None

        # 4. Duplicate scheduled run in the same cycle is skipped atomically (0 extra sends!)
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            r3 = dispatch_due_governance_reports(now_override=due_dt)
        assert r3["sent"] == 0 and r3["failed"] == 0 and r3["skipped"] == 1
        assert GovernanceReportRun.objects.filter(subscription=sub, trigger_mode="scheduled").count() == 1

    # -------------------------------------------------------------------------
    # Probes Split: /livez (process) vs /healthz (deps) vs /readyz (deps + backlog)
    # -------------------------------------------------------------------------
    def test_liveness_and_readiness_probes_split(self, r2b3_env):
        ws, integ = r2b3_env["ws"], r2b3_env["integ"]
        c = Client()

        r_live = c.get("/livez")
        assert r_live.status_code == 200
        assert r_live.json()["probe"] == "liveness"

        r_ready = c.get("/readyz")
        assert r_ready.status_code == 200
        body = r_ready.json()
        assert body["probe"] == "readiness"
        assert body["pipeline"]["ok"] is True

        # Old pending RawEvent exceeding configured readiness threshold returns 503
        ev = RawEvent.objects.create(workspace=ws, integration=integ, payload={}, process_status=RawEventStatus.PENDING)
        RawEvent.objects.filter(pk=ev.pk).update(received_at=timezone.now() - timedelta(seconds=600))
        with override_settings(BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS=60):
            r_degraded = c.get("/readyz")
        assert r_degraded.status_code == 503
        assert r_degraded.json()["pipeline"]["ok"] is False
        assert r_degraded.json()["pipeline"]["oldest_pending_age_seconds"] >= 590
