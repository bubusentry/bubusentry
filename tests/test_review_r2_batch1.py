"""Regression tests for Code Review Round 2 Batch 1 (P1: R01, R07, R08)."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus, RawEvent
from apps.incidents.models import Incident, IncidentStatus, RoutingRule, RoutingTargetType
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import NotificationChannel, NotificationChannelType, NotificationLog, NotificationLogStatus
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.openplatform.dispatcher import execute_outbound_delivery
from apps.openplatform.models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus
from apps.openplatform.tasks import deliver_outbound_event_task
from apps.pipeline.tasks import cleanup_historical_data, dispatch_incident_group_summary
from apps.statuspage.models import (
    ComponentStatus,
    NoticeImpact,
    NoticeStatus,
    StatusComponent,
    StatusPage,
    StatusPageAccessMode,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
from apps.workspace.policy import normalize_alert_policy

User = get_user_model()


@pytest.fixture
def r2b1_env(db):
    admin = User.objects.create_user(username="r2b1_admin", password="Password123!", name="R2B1管理员")
    ws = Workspace.objects.create(name="R2B1 Space", slug="r2b1-space")
    WorkspaceMember.objects.create(workspace=ws, user=admin, role_code=WorkspaceRole.OWNER)
    integ = Integration.objects.create(workspace=ws, name="Prom-R2B1", adapter_type=AdapterType.PROMETHEUS)

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    return {"admin": admin, "ws": ws, "integ": integ, "client": client}


@pytest.mark.django_db
class TestReviewR2Batch1:
    # -------------------------------------------------------------------------
    # R01: Strict retention validation, explicit manual cleanup & dry-run preview
    # -------------------------------------------------------------------------
    def test_r01_retention_strict_validation_and_zero_implicit_defaults(self, r2b1_env):
        client, ws, integ = r2b1_env["client"], r2b1_env["ws"], r2b1_env["integ"]

        # 1. Defensive policy normalization never turns "false" into True or 1.99 into 1
        norm = normalize_alert_policy(
            {
                "retention": {
                    "enabled": "false",
                    "raw_event_days": 1.99,
                    "notification_log_days": True,
                    "closed_alert_days": -5,
                }
            }
        )
        assert norm["retention"]["enabled"] is False
        assert norm["retention"]["raw_event_days"] is None
        assert norm["retention"]["notification_log_days"] is None
        assert norm["retention"]["closed_alert_days"] is None

        # 2. Workspace alert-policy PATCH rejects ambiguous bool / float / bool-as-int with 400
        for bad_ret in [
            {"enabled": "false"},
            {"enabled": 1},
            {"enabled": True, "raw_event_days": 1.99},
            {"enabled": True, "notification_log_days": True},
            {"enabled": True, "closed_alert_days": 0},
        ]:
            resp = client.patch(
                f"/api/v1/workspaces/{ws.id}/alert-policy/",
                {"policy": {"retention": bad_ret}},
                format="json",
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_ret}, got {resp.status_code}"

        # Seed expired data of ALL 3 types (200 days old)
        old_ts = timezone.now() - timedelta(days=200)
        raw = RawEvent.objects.create(workspace=ws, integration=integ, payload={})
        RawEvent.objects.filter(pk=raw.pk).update(received_at=old_ts)

        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="R01 Hook",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/r01"},
        )
        nlog = NotificationLog.objects.create(
            workspace=ws,
            channel=ch,
            channel_type=ch.channel_type,
            status=NotificationLogStatus.SUCCESS,
        )
        NotificationLog.objects.filter(pk=nlog.pk).update(created_at=old_ts)

        closed_alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="fp-r01-closed",
            title="Old Closed Alert",
            severity="P3",
            status=AlertStatus.RESOLVED,
            handling_status=AlertHandlingStatus.CLOSED,
            first_fired_at=old_ts,
            last_fired_at=old_ts,
            closed_at=old_ts,
        )

        # 3. Tampered DB string "false" must delete 0 rows during scheduled Beat run
        ws.settings = {"alert_policy": {"retention": {"enabled": "false", "raw_event_days": 1.99}}}
        ws.save(update_fields=["settings"])
        sched_res = cleanup_historical_data()
        assert sched_res["skipped"] is True
        assert RawEvent.objects.filter(pk=raw.pk).exists()
        assert NotificationLog.objects.filter(pk=nlog.pk).exists()
        assert Alert.objects.filter(pk=closed_alert.pk).exists()

        # 4. Manual cleanup rejects empty body, float, and non-bool dry_run
        assert client.post("/api/v1/analytics/cleanup/", {}, format="json").status_code == 400
        assert client.post("/api/v1/analytics/cleanup/", {"raw_event_days": 1.99}, format="json").status_code == 400
        assert (
            client.post("/api/v1/analytics/cleanup/", {"raw_event_days": 30, "dry_run": "true"}, format="json").status_code
            == 400
        )

        # 5. Dry-run preview reports candidate counts & cutoffs without deleting anything
        r_prev = client.post(
            "/api/v1/analytics/cleanup/",
            {"raw_event_days": 30, "dry_run": True},
            format="json",
        )
        assert r_prev.status_code == 200
        assert r_prev.data["dry_run"] is True
        assert r_prev.data["raw_events_candidates"] == 1
        assert r_prev.data["notification_logs_candidates"] == 0
        assert r_prev.data["closed_alerts_candidates"] == 0
        assert r_prev.data["cutoffs"]["raw_events_before"] is not None
        assert r_prev.data["cutoffs"]["notification_logs_before"] is None
        assert RawEvent.objects.filter(pk=raw.pk).exists()

        # 6. Manual cleanup with ONLY raw_event_days deletes ONLY RawEvent; NotificationLog & Alert remain untouched!
        r_run = client.post(
            "/api/v1/analytics/cleanup/",
            {"raw_event_days": 30},
            format="json",
        )
        assert r_run.status_code == 200
        assert r_run.data["raw_events_deleted"] == 1
        assert r_run.data["notification_logs_deleted"] == 0
        assert r_run.data["closed_alerts_deleted"] == 0
        assert not RawEvent.objects.filter(pk=raw.pk).exists()
        assert NotificationLog.objects.filter(pk=nlog.pk).exists()
        assert Alert.objects.filter(pk=closed_alert.pk).exists()

    # -------------------------------------------------------------------------
    # R07: Group summary respects inactive policy; outbound respects SUCCESS & inactive connector
    # -------------------------------------------------------------------------
    def test_r07_group_summary_excludes_inactive_escalation_policy_keeps_routing_channel(self, r2b1_env):
        ws, admin = r2b1_env["ws"], r2b1_env["admin"]
        ch_route = NotificationChannel.objects.create(
            workspace=ws,
            name="Routing Direct Channel",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/route"},
            is_active=True,
        )
        ch_esc = NotificationChannel.objects.create(
            workspace=ws,
            name="Disabled Policy L1 Channel",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"url": "https://example.invalid/esc"},
            is_active=True,
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="Inactive Policy", is_active=False)
        EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
            notify_channel_ids=[ch_esc.id],
        )
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="Active Route",
            matchers=[],
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=pol,
            notify_channel_ids=[ch_route.id],
            group_interval_seconds=0,
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-R07-SUM",
            title="Group Summary Test",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
            routing_rule=rule,
            escalation_policy=pol,
            pending_group_alerts=3,
        )

        called_channel_ids: list[int] = []

        def fake_dispatch(channel, **kwargs):
            called_channel_ids.append(channel.id)
            return MagicMock(status="sent")

        with patch("apps.pipeline.tasks.dispatch_channel_notification", side_effect=fake_dispatch):
            res = dispatch_incident_group_summary(inc.id)

        assert res["sent_count"] == 1
        assert called_channel_ids == [ch_route.id]
        assert ch_esc.id not in called_channel_ids

    def test_r07_outbound_delivery_immutable_success_and_disabled_connector_skip(self, r2b1_env):
        client, ws = r2b1_env["client"], r2b1_env["ws"]
        conn = OutboundConnector.objects.create(
            workspace=ws,
            name="Disabled Webhook",
            plugin_type="generic_webhook",
            config={"url": "https://example.invalid/out"},
            is_active=False,
        )

        # 1. Historical SUCCESS delivery on an inactive connector MUST stay SUCCESS and NEVER invoke plugin
        done_delivery = OutboundDelivery.objects.create(
            workspace=ws,
            connector=conn,
            event_id="evt_success_immutable",
            event_type="incident.created",
            resource_type="incident",
            resource_id=1,
            status=OutboundDeliveryStatus.SUCCESS,
            http_status=200,
            attempt_count=1,
            context_snapshot={"incident": {"title": "OK"}},
        )
        fake_plugin = MagicMock()
        fake_plugin.build_request.side_effect = RuntimeError("should never be called")
        with patch("apps.openplatform.dispatcher.outbound_plugin_registry.get", return_value=fake_plugin):
            res_done = execute_outbound_delivery(done_delivery.id)
        done_delivery.refresh_from_db()
        assert res_done.status == OutboundDeliveryStatus.SUCCESS
        assert done_delivery.status == OutboundDeliveryStatus.SUCCESS
        assert done_delivery.attempt_count == 1
        assert not fake_plugin.build_request.called

        # 2. Queued PENDING delivery whose connector was disabled -> SKIPPED without calling plugin or retrying
        queued_delivery = OutboundDelivery.objects.create(
            workspace=ws,
            connector=conn,
            event_id="evt_queued_disabled",
            event_type="incident.created",
            resource_type="incident",
            resource_id=2,
            status=OutboundDeliveryStatus.PENDING,
            context_snapshot={"incident": {"title": "Queued"}},
        )
        with patch("apps.openplatform.dispatcher.outbound_plugin_registry.get", return_value=fake_plugin):
            task_res = deliver_outbound_event_task.run(queued_delivery.id)
        queued_delivery.refresh_from_db()
        assert task_res["status"] == OutboundDeliveryStatus.SKIPPED
        assert queued_delivery.status == OutboundDeliveryStatus.SKIPPED
        assert not fake_plugin.build_request.called

        # 3. Manual replay rejects inactive connector with 400; when re-enabled, creates a NEW record
        r_bad_replay = client.post(f"/api/v1/openplatform/deliveries/{done_delivery.id}/replay/")
        assert r_bad_replay.status_code == 400

        conn.is_active = True
        conn.save(update_fields=["is_active"])
        mock_resp = MagicMock(status_code=200, text='{"ok": true}')
        with patch("apps.openplatform.dispatcher.requests.request", return_value=mock_resp):
            r_replay = client.post(f"/api/v1/openplatform/deliveries/{done_delivery.id}/replay/")
        assert r_replay.status_code == 200
        assert r_replay.data["id"] != done_delivery.id
        assert r_replay.data["status"] == OutboundDeliveryStatus.SUCCESS

    # -------------------------------------------------------------------------
    # R08: StatusPage draft revision isolation, explicit final publish & RSS/subscriber sync
    # -------------------------------------------------------------------------
    def test_r08_statuspage_draft_revisions_never_leak_on_publish_and_preserve_published_history(self, r2b1_env):
        client, ws = r2b1_env["client"], r2b1_env["ws"]
        page = StatusPage.objects.create(
            workspace=ws,
            name="SP-R08",
            slug="sp-r08",
            title="R08 Public Status",
            access_mode=StatusPageAccessMode.PUBLIC,
            rss_enabled=True,
        )
        comp = StatusComponent.objects.create(
            workspace=ws,
            status_page=page,
            group_name="Core",
            name="Checkout",
            status=ComponentStatus.OPERATIONAL,
        )

        # 1. Save draft v1 (contains internal wording we later discard)
        r_v1 = client.post(
            "/api/v1/status-pages/notices/",
            {
                "status_page": page.id,
                "title": "Checkout Latency",
                "status": NoticeStatus.INVESTIGATING,
                "impact": NoticeImpact.MAJOR,
                "affected_component_ids": [comp.id],
                "initial_message": "INTERNAL DRAFT V1 - DO NOT SHOW TO CUSTOMERS",
                "is_published": False,
            },
            format="json",
        )
        assert r_v1.status_code == 201
        notice_id = r_v1.data["id"]

        # 2. Edit draft to v2 (still unpublished)
        r_v2 = client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {
                "initial_message": "DRAFT V2 - CLEAN EXTERNAL COPY",
                "is_published": False,
            },
            format="json",
        )
        assert r_v2.status_code == 200
        assert len(r_v2.data["updates"]) == 2
        assert all(u["is_public"] is False for u in r_v2.data["updates"])
        assert r_v2.data["public_updates"] == []

        # 3. Publish notice by explicitly selecting draft v2 revision ID -> promotes ONLY v2; v1 stays hidden!
        v2_id = next(u["id"] for u in r_v2.data["updates"] if u["message"] == "DRAFT V2 - CLEAN EXTERNAL COPY")
        notified_messages: list[str] = []
        with patch(
            "apps.statuspage.commands.notify_status_subscribers",
            side_effect=lambda p, n, msg: notified_messages.append(msg) or {"sent": 1, "failed": 0},
        ):
            r_pub = client.patch(
                f"/api/v1/status-pages/notices/{notice_id}/",
                {"is_published": True, "publish_update_id": v2_id, "notify_subscribers": True},
                format="json",
            )
        assert r_pub.status_code == 200
        assert notified_messages == ["DRAFT V2 - CLEAN EXTERNAL COPY"]

        # Public detail API MUST only contain v2 (NEVER v1)
        r_public = client.get(f"/api/v1/public/status/{page.slug}/")
        assert r_public.status_code == 200
        pub_updates = r_public.data["active_notices"][0]["updates"]
        assert [u["message"] for u in pub_updates] == ["DRAFT V2 - CLEAN EXTERNAL COPY"]

        # RSS feed MUST contain v2 and NOT v1
        r_rss = client.get(f"/api/v1/public/status/{page.slug}/rss/")
        assert r_rss.status_code == 200
        rss_xml = r_rss.content.decode("utf-8")
        assert "DRAFT V2 - CLEAN EXTERNAL COPY" in rss_xml
        assert "INTERNAL DRAFT V1" not in rss_xml

        # 4. Retract to draft, write an internal note v3, then re-publish with final v4:
        #    -> v2 (previously published) + v4 (new final) are visible; v1 & v3 stay hidden!
        client.patch(f"/api/v1/status-pages/notices/{notice_id}/", {"is_published": False}, format="json")
        client.patch(
            f"/api/v1/status-pages/notices/{notice_id}/",
            {"is_published": False, "initial_message": "INTERNAL RETRACTED NOTE V3"},
            format="json",
        )
        with patch("apps.statuspage.commands.notify_status_subscribers", return_value={"sent": 1, "failed": 0}):
            client.patch(
                f"/api/v1/status-pages/notices/{notice_id}/",
                {
                    "is_published": True,
                    "status": NoticeStatus.MONITORING,
                    "initial_message": "FINAL V4 - SERVICE STABILIZING",
                },
                format="json",
            )

        r_public2 = client.get(f"/api/v1/public/status/{page.slug}/")
        pub_msgs2 = [u["message"] for u in r_public2.data["active_notices"][0]["updates"]]
        assert "FINAL V4 - SERVICE STABILIZING" in pub_msgs2
        assert "DRAFT V2 - CLEAN EXTERNAL COPY" in pub_msgs2
        assert "INTERNAL DRAFT V1 - DO NOT SHOW TO CUSTOMERS" not in pub_msgs2
        assert "INTERNAL RETRACTED NOTE V3" not in pub_msgs2
