"""Regression tests for Code Review Batch 1 (P1 #01-#09 & #22 Docker isolation)."""
from __future__ import annotations

import pathlib
import threading
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import Alert, AlertStatus, RawEvent
from apps.analytics.models import GovernanceReportSubscription
from apps.analytics.sla import send_governance_report
from apps.incidents.models import Incident, IncidentStatus, RoutingRule, RoutingTargetType
from apps.incidents.service import (
    _create_incident_with_unique_no,
    preview_routing_decision,
    reopen_incident,
    route_and_group_alert,
)
from apps.integrations.models import AdapterType, Integration
from apps.notifications.models import NotificationChannel, NotificationChannelType
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.openplatform.models import OutboundConnector, OutboundDelivery
from apps.pipeline.dedup import upsert_alert_from_event
from apps.pipeline.locks import LockAcquisitionError, _get_local_lock, fingerprint_lock
from apps.pipeline.tasks import (
    cleanup_historical_data,
    dispatch_incident_initial,
    execute_escalation_step,
)
from apps.workflows.engine import WorkflowGraphError, compile_steps_from_graph, dispatch_event_workflows
from apps.workflows.models import EventWorkflow
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def p1_env(db):
    admin = User.objects.create_user(username="p1_admin", password="Password123!", name="P1管理员")
    ws_a = Workspace.objects.create(name="P1 Space A", slug="p1-space-a")
    ws_b = Workspace.objects.create(name="P1 Space B", slug="p1-space-b")
    WorkspaceMember.objects.create(workspace=ws_a, user=admin, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws_b, user=admin, role_code=WorkspaceRole.OWNER)

    integ_a = Integration.objects.create(workspace=ws_a, name="Prom-A", adapter_type=AdapterType.PROMETHEUS)
    integ_b = Integration.objects.create(workspace=ws_b, name="Prom-B", adapter_type=AdapterType.PROMETHEUS)

    client_a = APIClient()
    client_a.force_authenticate(user=admin)
    client_a.credentials(HTTP_X_WORKSPACE_ID=str(ws_a.id))

    return {
        "admin": admin,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "integ_a": integ_a,
        "integ_b": integ_b,
        "client_a": client_a,
    }


@pytest.mark.django_db
class TestReviewP1Batch1:
    def test_01_scheduled_cleanup_is_strictly_opt_in_per_workspace(self, p1_env):
        ws_a, ws_b = p1_env["ws_a"], p1_env["ws_b"]
        old_ts = timezone.now() - timedelta(days=31)
        ev_a = RawEvent.objects.create(workspace=ws_a, integration=p1_env["integ_a"], payload={})
        ev_b = RawEvent.objects.create(workspace=ws_b, integration=p1_env["integ_b"], payload={})
        RawEvent.objects.filter(pk__in=[ev_a.pk, ev_b.pk]).update(received_at=old_ts)

        # 1. Default Beat call deletes NOTHING when no workspace opted in
        res0 = cleanup_historical_data()
        assert res0["skipped"] is True
        assert res0["raw_events_deleted"] == 0
        assert RawEvent.objects.filter(pk=ev_a.pk).exists()
        assert RawEvent.objects.filter(pk=ev_b.pk).exists()

        # 2. Enable retention ONLY on Workspace A -> only Workspace A expired record is deleted
        ws_a.settings = {"alert_policy": {"retention": {"enabled": True, "raw_event_days": 30}}}
        ws_a.save(update_fields=["settings"])
        res1 = cleanup_historical_data()
        assert res1["skipped"] is False
        assert res1["workspaces_processed"] == 1
        assert res1["raw_events_deleted"] == 1
        assert not RawEvent.objects.filter(pk=ev_a.pk).exists()
        assert RawEvent.objects.filter(pk=ev_b.pk).exists()

    def test_02_governance_report_fk_validation_and_inactive_channel_blocked(self, p1_env):
        ws_a, ws_b, client_a = p1_env["ws_a"], p1_env["ws_b"], p1_env["client_a"]
        ch_b = NotificationChannel.objects.create(
            workspace=ws_b,
            name="Space B Hook",
            channel_type=NotificationChannelType.WECOM_BOT,
            config={"webhook_url": "https://example.invalid/b"},
            is_active=True,
        )
        ch_a_off = NotificationChannel.objects.create(
            workspace=ws_a,
            name="Space A Disabled",
            channel_type=NotificationChannelType.WECOM_BOT,
            config={"webhook_url": "https://example.invalid/a"},
            is_active=False,
        )

        # Cross-workspace FK rejected on API create (400)
        r_cross = client_a.post(
            "/api/v1/analytics/report-subscriptions/",
            {"name": "跨空间测试", "period": "weekly", "schedule_day": 1, "schedule_hour": 9, "channel": ch_b.id},
            format="json",
        )
        assert r_cross.status_code == 400 and "channel" in r_cross.data

        # Disabled channel rejected on API create (400)
        r_off = client_a.post(
            "/api/v1/analytics/report-subscriptions/",
            {"name": "停用渠道测试", "period": "weekly", "schedule_day": 1, "schedule_hour": 9, "channel": ch_a_off.id},
            format="json",
        )
        assert r_off.status_code == 400 and "channel" in r_off.data

        # Pre-existing subscription pointing to disabled or cross-workspace channel must NEVER invoke plugin
        sub_off = GovernanceReportSubscription.objects.create(workspace=ws_a, name="存量停用", channel=ch_a_off)
        sub_cross = GovernanceReportSubscription.objects.create(workspace=ws_a, name="存量跨空间", channel=ch_b)
        fake_plugin = MagicMock()
        with patch("apps.analytics.sla.channel_plugin_registry.get", return_value=fake_plugin):
            run_off = send_governance_report(sub_off)
            run_cross = send_governance_report(sub_cross)
        assert fake_plugin.send.call_count == 0
        assert run_off.status == "failed" and "停用" in run_off.error_msg
        assert run_cross.status == "failed" and "不属于当前协作空间" in run_cross.error_msg

    def test_03_fingerprint_lock_fail_closed_and_business_exception_preserved(self):
        # 1. Simulated Redis acquire() returning False -> raises LockAcquisitionError, never enters body
        fake_lock = MagicMock()
        fake_lock.acquire.return_value = False
        fake_redis = MagicMock()
        fake_redis.lock.return_value = fake_lock

        entered = False
        with patch("apps.pipeline.locks.get_redis_client", return_value=fake_redis):
            with pytest.raises(LockAcquisitionError):
                with fingerprint_lock(1, "fp-redis-contend", wait_timeout=0.05):
                    entered = True
        assert entered is False
        assert fake_lock.release.call_count == 0

        # 2. Business exception inside Redis lock propagates untouched (not masked by RuntimeError!)
        fake_lock_ok = MagicMock()
        fake_lock_ok.acquire.return_value = True
        fake_redis.lock.return_value = fake_lock_ok
        with patch("apps.pipeline.locks.get_redis_client", return_value=fake_redis):
            with pytest.raises(ValueError, match="boom-biz"):
                with fingerprint_lock(1, "fp-biz-exc"):
                    raise ValueError("boom-biz")
        assert fake_lock_ok.release.call_count == 1

        # 3. Local lock contention: raises LockAcquisitionError, never enters body, never releases holder's lock
        lock_key = "lock:fp:999:fp-local-contend"
        held = _get_local_lock(lock_key)
        assert held.acquire(blocking=False) is True
        try:
            entered_local = False
            with patch("apps.pipeline.locks.get_redis_client", return_value=None):
                with pytest.raises(LockAcquisitionError):
                    with fingerprint_lock(999, "fp-local-contend", wait_timeout=0.02):
                        entered_local = True
            assert entered_local is False
            # Holder's lock MUST still be locked!
            assert held.locked() is True
        finally:
            held.release()

    def test_04_incident_no_collision_retried_cleanly_in_savepoint(self, p1_env):
        ws = p1_env["ws_a"]
        existing = Incident.objects.create(
            workspace=ws,
            incident_no="INC-COLLIDE-0001",
            group_key="gk-col-0",
            title="Existing",
            severity="P2",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        seq = iter(["INC-COLLIDE-0001", "INC-COLLIDE-0001", "INC-COLLIDE-UNIQUE"])
        with patch("apps.incidents.service.generate_incident_no", side_effect=lambda force_random=False: next(seq)):
            created = _create_incident_with_unique_no(
                workspace_id=ws.id,
                group_key="gk-col-1",
                title="Concurrent",
                severity="P1",
                status=IncidentStatus.TRIGGERED,
                triggered_at=timezone.now(),
            )
        assert created.incident_no == "INC-COLLIDE-UNIQUE"
        assert existing.incident_no == "INC-COLLIDE-0001"

    def test_05_reopen_resets_repeat_count_and_discards_stale_epoch(self, p1_env):
        ws, admin = p1_env["ws_a"], p1_env["admin"]
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="企微通道",
            channel_type=NotificationChannelType.WECOM_BOT,
            config={"webhook_url": "https://example.invalid/hook"},
        )
        policy = EscalationPolicy.objects.create(workspace=ws, name="循环升级策略", repeat_times=2, is_active=True)
        EscalationStep.objects.create(
            policy=policy,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
            notify_channel_ids=[ch.id],
        )
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="重开路由",
            priority=10,
            is_default=True,
            group_by_keys=["service"],
            reopen_window_minutes=60,
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=policy,
        )

        # Resolved incident that previously looped to repeat round 1
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-REOPEN-01",
            group_key="gk-reopen-test",
            routing_rule=rule,
            escalation_policy=policy,
            title="主库抖动",
            severity="P1",
            status=IncidentStatus.RESOLVED,
            current_escalation_level=1,
            escalation_repeat_count=1,
            escalation_epoch=1,
            triggered_at=timezone.now() - timedelta(minutes=20),
            resolved_at=timezone.now() - timedelta(minutes=5),
        )

        # Manual reopen resets BOTH level & repeat_count and bumps epoch
        reopen_incident(inc, actor=admin, comment="再次触发")
        inc.refresh_from_db()
        assert inc.current_escalation_level == 0
        assert inc.escalation_repeat_count == 0
        assert inc.escalation_epoch == 2

        # Old epoch delayed task is discarded
        stale_res = execute_escalation_step(inc.id, step_order=1, repeat_round=0, epoch=1)
        assert stale_res["status"] == "stale_epoch"

        # New epoch initial dispatch succeeds (NOT already_executed!)
        with patch("apps.pipeline.tasks.dispatch_channel_notification") as mock_send:
            live_res = dispatch_incident_initial(inc.id, epoch=2)
        assert live_res.get("sent_count") == 1
        assert mock_send.call_count == 1

    def test_06_inactive_escalation_policy_blocks_dispatch_and_preview_warns(self, p1_env):
        ws, admin = p1_env["ws_a"], p1_env["admin"]
        ch = NotificationChannel.objects.create(
            workspace=ws,
            name="企微通道6",
            channel_type=NotificationChannelType.WECOM_BOT,
            config={"webhook_url": "https://example.invalid/hook6"},
        )
        policy = EscalationPolicy.objects.create(workspace=ws, name="停用策略", is_active=False)
        EscalationStep.objects.create(
            policy=policy,
            step_order=1,
            delay_minutes=0,
            target_type=EscalationTargetType.USERS,
            target_user_ids=[admin.id],
            notify_channel_ids=[ch.id],
        )
        rule = RoutingRule.objects.create(
            workspace=ws,
            name="绑定停用策略",
            priority=10,
            is_default=True,
            target_type=RoutingTargetType.ESCALATION_POLICY,
            escalation_policy=policy,
            notify_channel_ids=[ch.id],
        )

        prev = preview_routing_decision(ws.id, {"title": "CPU High", "severity": "P1", "labels": {}})
        assert prev is not None
        assert prev["escalation_policy_active"] is False
        assert "已停用" in prev["warning"]

        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-INACT-01",
            group_key="gk-inact-1",
            routing_rule=rule,
            escalation_policy=policy,
            title="停用策略测试",
            severity="P1",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        with patch("apps.pipeline.tasks.dispatch_channel_notification") as mock_send:
            res = dispatch_incident_initial(inc.id, epoch=inc.escalation_epoch)
        assert res["status"] == "policy_inactive"
        assert mock_send.call_count == 0

    def test_07_workflow_graph_topological_order_reachability_cycles_and_edge_patch(self, p1_env):
        client_a = p1_env["client_a"]
        nodes = [
            {"id": "trigger", "position": {"x": 0, "y": 0}, "data": {"kind": "trigger"}},
            {"id": "condition", "position": {"x": 100, "y": 0}, "data": {"kind": "condition"}},
            {"id": "A", "position": {"x": 200, "y": 0}, "data": {"kind": "action", "action_type": "set_severity", "label": "A", "config": {"severity": "P1"}}},
            {"id": "B", "position": {"x": 300, "y": 0}, "data": {"kind": "action", "action_type": "set_labels", "label": "B", "config": {"labels": {"b": "1"}}}},
            {"id": "C", "position": {"x": 250, "y": 100}, "data": {"kind": "action", "action_type": "set_labels", "label": "C", "config": {"labels": {"c": "1"}}}},
            {"id": "D", "position": {"x": 50, "y": 200}, "data": {"kind": "action", "action_type": "set_labels", "label": "D", "config": {"labels": {"d": "1"}}}},
        ]
        # A->B, A->C, C->B, D disconnected -> must compile strictly to [A, C, B] (no D, B waits for C!)
        edges = [
            {"id": "e0", "source": "trigger", "target": "condition"},
            {"id": "e1", "source": "condition", "target": "A"},
            {"id": "e2", "source": "A", "target": "B"},
            {"id": "e3", "source": "A", "target": "C"},
            {"id": "e4", "source": "C", "target": "B"},
        ]
        compiled = compile_steps_from_graph(nodes, edges)
        assert [s["id"] for s in compiled] == ["A", "C", "B"]

        # Cycle detection raises WorkflowGraphError
        cyclic_edges = edges + [{"id": "ec", "source": "B", "target": "A"}]
        with pytest.raises(WorkflowGraphError):
            compile_steps_from_graph(nodes, cyclic_edges)

        # Create workflow via API, then PATCH ONLY edges_json to disconnect C & B -> steps_json updates to [A]
        r_create = client_a.post(
            "/api/v1/workflows/",
            {
                "name": "拓扑测试流",
                "trigger_event": "incident.created",
                "matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "nodes_json": nodes,
                "edges_json": edges,
            },
            format="json",
        )
        assert r_create.status_code == 201
        wf_id = r_create.data["id"]
        assert [s["id"] for s in r_create.data["steps_json"]] == ["A", "C", "B"]

        r_patch = client_a.patch(
            f"/api/v1/workflows/{wf_id}/",
            {"edges_json": [{"id": "e0", "source": "trigger", "target": "condition"}, {"id": "e1", "source": "condition", "target": "A"}]},
            format="json",
        )
        assert r_patch.status_code == 200
        assert [s["id"] for s in r_patch.data["steps_json"]] == ["A"]

        # Cyclic edges PATCH returns 400
        r_cyc = client_a.patch(f"/api/v1/workflows/{wf_id}/", {"edges_json": cyclic_edges}, format="json")
        assert r_cyc.status_code == 400

    def test_08_workflow_outbound_action_writes_context_snapshot_and_real_event_type(self, p1_env):
        ws, admin = p1_env["ws_a"], p1_env["admin"]
        conn = OutboundConnector.objects.create(
            workspace=ws,
            name="Mock Webhook",
            plugin_type="generic_webhook",
            config={"url": "https://example.invalid/out"},
            subscribed_events=["incident.resolved"],
            is_active=True,
        )
        EventWorkflow.objects.create(
            workspace=ws,
            name="解决后出站回推",
            trigger_event="incident.resolved",
            matchers=[{"key": "severity", "op": "=", "value": "P0"}],
            steps_json=[{"id": "act1", "type": "dispatch_outbound", "name": "回推", "config": {"connector_id": conn.id}}],
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-OUT-01",
            group_key="gk-out-1",
            title="支付恢复",
            severity="P0",
            status=IncidentStatus.RESOLVED,
            triggered_at=timezone.now(),
        )

        with patch("apps.openplatform.dispatcher.execute_outbound_delivery") as mock_exec:
            def _fake_exec(delivery_id):
                d = OutboundDelivery.objects.get(pk=delivery_id)
                d.status = "success"
                d.http_status = 200
                d.save(update_fields=["status", "http_status"])
                return d

            mock_exec.side_effect = _fake_exec
            logs = dispatch_event_workflows(ws.id, "incident.resolved", incident=inc, actor=admin)

        assert len(logs) == 1 and logs[0].status == "succeeded"
        assert mock_exec.call_count == 1
        delivery = OutboundDelivery.objects.filter(connector=conn).first()
        assert delivery is not None
        assert delivery.event_type == "incident.resolved"
        assert delivery.context_snapshot["incident"]["incident_no"] == "INC-OUT-01"

    def test_09_sse_alert_created_reflects_post_workflow_severity_and_labels(
        self, p1_env, django_capture_on_commit_callbacks
    ):
        ws, integ = p1_env["ws_a"], p1_env["integ_a"]
        EventWorkflow.objects.create(
            workspace=ws,
            name="支付关键词自动提级P0",
            trigger_event="alert.ingested",
            matchers=[{"key": "title", "op": "contains", "value": "支付"}],
            steps_json=[
                {"id": "s1", "type": "set_severity", "name": "升P0", "config": {"severity": "P0"}},
                {"id": "s2", "type": "set_labels", "name": "打标", "config": {"labels": {"wf_upgraded": "true"}}},
            ],
            is_active=True,
        )

        published = []
        with patch(
            "apps.pipeline.dedup.publish_alert_event",
            side_effect=lambda wid, et, payload: published.append((wid, et, payload)),
        ):
            with django_capture_on_commit_callbacks(execute=True):
                alert, ev_name = upsert_alert_from_event(
                    integ,
                    None,
                    {
                        "fingerprint": "fp-sse-wf-1",
                        "title": "支付网关延迟升高",
                        "severity": "P2",
                        "status": AlertStatus.FIRING,
                        "labels": {"service": "pay"},
                    },
                )

        assert ev_name == "alert.created"
        assert alert.severity == "P0"
        assert alert.labels_json.get("wf_upgraded") == "true"
        assert len(published) == 1
        _, ev_type, payload = published[0]
        assert ev_type == "alert.created"
        assert payload["alert"]["severity"] == "P0"
        assert payload["alert"]["labels_json"]["wf_upgraded"] == "true"

    def test_22_dockerignore_excludes_local_runtime_data(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        ignore_file = root / ".dockerignore"
        assert ignore_file.exists()
        text = ignore_file.read_text(encoding="utf-8")
        for pattern in ("*.sqlite3", "*.bak", "backend/logs/", "backend/media/", "backend/.env"):
            assert pattern in text
