"""Sprint 14 regression suite: S14-01 (AI auto-triage unification), S14-02 (ordered response automation),
S14-03 (multi-entry trigger ownership & conflict detection), S14-04 (routing preview with topology correlation).
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from apps.aiops.engine import maybe_trigger_auto_diagnosis_for_alert, maybe_trigger_auto_diagnosis_for_incident
from apps.aiops.models import (
    AiDiagnosisRun,
    AiProvider,
    AiRunStatus,
    AiScenario,
    AiTargetType,
    AiTriggerMode,
    WorkspaceAiSettings,
)
from apps.alerts.models import Alert, AlertStatus
from apps.incidents.models import (
    Incident,
    IncidentStatus,
    IncidentTimeline,
    IncidentWarRoom,
    RoutingRule,
    RoutingTargetType,
    TopologyEdge,
    TopologyGraph,
)
from apps.incidents.service import (
    route_and_group_alert,
    preview_routing_decision,
    reassign_incident,
)
from apps.incidents.warroom import create_incident_warroom
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.openplatform.models import OutboundConnector, OutboundDelivery
from apps.workflows.engine import execute_deferred_workflow_log, execute_workflow
from apps.workflows.models import EventWorkflow, WorkflowExecutionLog, WorkflowExecutionStatus, WorkflowTriggerEvent
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s14_env(db):
    cache.clear()
    admin = User.objects.create_user(username="s14_admin", password="Password123!", name="S14管理员")
    dba = User.objects.create_user(username="s14_dba", password="Password123!", name="DBA负责人")
    api_owner = User.objects.create_user(username="s14_api", password="Password123!", name="API负责人")
    ws = Workspace.objects.create(name="S14 空间A", slug="s14-ws-a")
    ws_b = Workspace.objects.create(name="S14 空间B", slug="s14-ws-b")

    for u, role in ((admin, WorkspaceRole.OWNER), (dba, WorkspaceRole.MEMBER), (api_owner, WorkspaceRole.MEMBER)):
        WorkspaceMember.objects.create(workspace=ws, user=u, role_code=role)
    WorkspaceMember.objects.create(workspace=ws_b, user=admin, role_code=WorkspaceRole.OWNER)

    team_dba = Team.objects.create(workspace=ws, name="数据库团队")
    team_api = Team.objects.create(workspace=ws, name="API团队")
    TeamMember.objects.create(team=team_dba, user=dba, is_leader=True)
    TeamMember.objects.create(team=team_api, user=api_owner, is_leader=True)

    integ = Integration(
        workspace=ws,
        name="Prom-S14",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ.rotate_secret(save=False)
    integ.save()

    ch1 = NotificationChannel.objects.create(
        workspace=ws,
        name="企微作战群1",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": "https://example.invalid/wecom-1"},
        is_active=True,
    )
    ch2 = NotificationChannel.objects.create(
        workspace=ws,
        name="飞书作战群2",
        channel_type=NotificationChannelType.FEISHU,
        config={"webhook_url": "https://example.invalid/feishu-2"},
        is_active=True,
    )

    provider = AiProvider.objects.create(
        workspace=ws,
        name="S14-LLM",
        plugin_type="openai_compatible",
        config={"base_url": "https://llm.invalid/v1", "model": "mock-gpt", "api_key": "sk-test"},
        is_default=True,
        is_active=True,
    )
    provider_b = AiProvider.objects.create(
        workspace=ws_b,
        name="S14-LLM-B",
        plugin_type="openai_compatible",
        config={"base_url": "https://llm.invalid/v1", "model": "mock-gpt", "api_key": "sk-test-b"},
        is_default=True,
        is_active=True,
    )

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "admin": admin,
        "dba": dba,
        "api_owner": api_owner,
        "ws": ws,
        "ws_b": ws_b,
        "team_dba": team_dba,
        "team_api": team_api,
        "integ": integ,
        "ch1": ch1,
        "ch2": ch2,
        "provider": provider,
        "provider_b": provider_b,
        "client": client,
    }


def _fake_ai_invoke(*args, **kwargs):
    from apps.aiops.plugins.base import AiInvokeResult

    return AiInvokeResult(
        content="## 模拟研判结论\n- 根因：数据库连接池耗尽",
        model="mock-gpt",
        usage={"prompt_tokens": 20, "completion_tokens": 30, "total_tokens": 50},
        latency_ms=42,
    )


# =============================================================================
# S14-01: Unified AI Auto-Triage Source, Quota & Cooldown
# =============================================================================
@pytest.mark.django_db
class TestS1401UnifiedAiAutoTriage:
    def test_auto_policy_and_automation_share_quota_cooldown_and_never_record_manual(
        self, s14_env, django_capture_on_commit_callbacks
    ):
        ws = s14_env["ws"]
        provider = s14_env["provider"]
        integ = s14_env["integ"]

        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws,
            defaults={
                "incident_primary_provider": provider,
                "auto_incident_enabled": True,
                "auto_incident_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 1,
                "auto_cooldown_minutes": 30,
            },
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="P0 路由",
            priority=10,
            matchers=[{"key": "severity", "op": "=", "value": "P0"}],
            group_by_keys=["host"],
            target_type=RoutingTargetType.TEAM,
            target_team=s14_env["team_dba"],
            is_active=True,
        )
        wf = EventWorkflow.objects.create(
            workspace=ws,
            name="P0 响应自动化AI研判",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            match_all=False,
            matchers=[{"key": "severity", "op": "=", "value": "P0"}],
            steps_json=[
                {
                    "id": "ai_step",
                    "type": "trigger_ai_diagnosis",
                    "name": "自动触发 AI 研判",
                    "config": {"provider_id": provider.id},
                    "continue_on_error": True,
                }
            ],
            is_active=True,
        )

        alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s14-01-p0-fp",
            title="主库连接打满",
            severity="P0",
            host="db-01",
            status=AlertStatus.FIRING,
            labels_json={"service": "db"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )

        enqueued_ai_runs: list[int] = []
        deferred_wf_ids: list[int] = []

        with (
            patch("apps.aiops.tasks.run_ai_diagnosis_task.delay", side_effect=lambda rid, pid=None: enqueued_ai_runs.append(rid)),
            patch("apps.workflows.tasks.execute_deferred_workflow_task.delay", side_effect=lambda lid: deferred_wf_ids.append(lid)),
            patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"),
            patch("apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke", side_effect=_fake_ai_invoke),
        ):
            with django_capture_on_commit_callbacks(execute=True):
                inc, created = route_and_group_alert(alert)
            assert created is True
            # Execute the deferred automation workflow now (after auto_policy already reserved the quota!)
            for lid in deferred_wf_ids:
                execute_deferred_workflow_log(lid)

        all_runs = list(AiDiagnosisRun.objects.filter(workspace=ws).order_by("id"))
        non_skipped = [r for r in all_runs if r.status != AiRunStatus.SKIPPED]
        skipped = [r for r in all_runs if r.status == AiRunStatus.SKIPPED]

        # At most ONE automatic diagnosis is admitted across auto_policy + automation!
        assert len(non_skipped) == 1
        assert all(r.trigger_mode != AiTriggerMode.MANUAL for r in all_runs)
        assert len(skipped) == 1
        assert skipped[0].trigger_mode == AiTriggerMode.AUTOMATION
        assert skipped[0].trigger_rule_id == wf.id
        assert skipped[0].skip_reason

        # API serialization check for auto_policy & automation runs with created_by=None (GA-BUG-018)
        runs_api = s14_env["client"].get("/api/v1/aiops/runs/?page_size=20")
        assert runs_api.status_code == 200
        names_by_mode = {r["trigger_mode"]: r["created_by_name"] for r in runs_api.data["results"]}
        assert "响应自动化" in names_by_mode.get("automation", "")
        assert names_by_mode.get("auto_policy")

        # Reverse order: automation runs FIRST, then auto_policy runs -> still at most ONE admitted
        ws_b = s14_env["ws_b"]
        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws_b,
            defaults={
                "incident_primary_provider": s14_env["provider_b"],
                "auto_incident_enabled": True,
                "auto_incident_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 1,
                "auto_cooldown_minutes": 30,
            },
        )
        inc_b = Incident.objects.create(
            workspace=ws_b,
            incident_no="INC-S14-REV-1",
            group_key="rev-1",
            title="空间B P0故障",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        wf_b = EventWorkflow.objects.create(
            workspace=ws_b,
            name="空间B 自动化",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            match_all=True,
            steps_json=[
                {
                    "id": "s1",
                    "type": "trigger_ai_diagnosis",
                    "name": "自动AI",
                    "config": {"provider_id": s14_env["provider_b"].id},
                    "continue_on_error": True,
                }
            ],
            is_active=True,
        )
        with (
            patch("apps.aiops.tasks.run_ai_diagnosis_task.delay"),
            patch("apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke", side_effect=_fake_ai_invoke),
        ):
            execute_workflow(wf_b, incident=inc_b, defer_external=False)
            maybe_trigger_auto_diagnosis_for_incident(inc_b)

        b_runs = list(AiDiagnosisRun.objects.filter(workspace=ws_b).order_by("id"))
        b_non_skipped = [r for r in b_runs if r.status != AiRunStatus.SKIPPED]
        b_skipped = [r for r in b_runs if r.status == AiRunStatus.SKIPPED]
        assert len(b_non_skipped) == 1
        assert b_non_skipped[0].trigger_mode == AiTriggerMode.AUTOMATION
        assert len(b_skipped) == 1
        assert b_skipped[0].trigger_mode == AiTriggerMode.AUTO_POLICY
        assert b_skipped[0].skip_reason

    def test_manual_trigger_and_cooldown_expiry_and_no_provider_fail_safe(
        self, s14_env, django_capture_on_commit_callbacks
    ):
        ws = s14_env["ws"]
        provider = s14_env["provider"]
        client = s14_env["client"]

        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws,
            defaults={
                "incident_primary_provider": provider,
                "auto_incident_enabled": True,
                "auto_incident_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 2,
                "auto_cooldown_minutes": 10,
            },
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S14-CD-1",
            group_key="cd-1",
            title="冷却测试故障",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        with (
            patch("apps.aiops.tasks.run_ai_diagnosis_task.delay"),
            patch("apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke", side_effect=_fake_ai_invoke),
        ):
            r1 = maybe_trigger_auto_diagnosis_for_incident(inc)
            assert r1 is not None and r1.status == AiRunStatus.PENDING

            # Within cooldown -> skipped
            r2 = maybe_trigger_auto_diagnosis_for_incident(inc)
            assert r2 is not None and r2.status == AiRunStatus.SKIPPED
            assert "冷却" in r2.skip_reason

            # Manual trigger bypasses auto quota/cooldown and records MANUAL
            resp = client.post(
                "/api/v1/aiops/runs/run/",
                {"target_type": "incident", "target_id": inc.id, "provider_id": provider.id},
                format="json",
            )
            assert resp.status_code == 201, resp.data
            assert resp.data["trigger_mode"] == AiTriggerMode.MANUAL

            # After cooldown expires -> auto trigger allowed again (daily_quota=2)
            AiDiagnosisRun.objects.filter(pk=r1.id).update(created_at=timezone.now() - timedelta(minutes=15))
            r3 = maybe_trigger_auto_diagnosis_for_incident(inc)
            assert r3 is not None and r3.status == AiRunStatus.PENDING

        # Core routing/notification works even when workspace has NO active AI provider
        AiProvider.objects.filter(workspace=ws).update(is_active=False)
        RoutingRule.objects.create(
            workspace=ws,
            name="无AI兜底路由",
            priority=5,
            matchers=[{"key": "host", "op": "=", "value": "no-ai-host"}],
            group_by_keys=["host"],
            target_type=RoutingTargetType.TEAM,
            target_team=s14_env["team_api"],
            is_active=True,
        )
        alert = Alert.objects.create(
            workspace=ws,
            integration=s14_env["integ"],
            fingerprint="no-ai-fp",
            title="无AI模型测试",
            severity="P0",
            host="no-ai-host",
            status=AlertStatus.FIRING,
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        with patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async") as mock_dispatch:
            with django_capture_on_commit_callbacks(execute=True):
                inc_no_ai, created = route_and_group_alert(alert)
            assert created is True
            assert inc_no_ai.team_id == s14_env["team_api"].id
            assert mock_dispatch.called


# =============================================================================
# S14-02: Explicit Ordered Steps Replace Vue Flow Coordinate Compilation
# =============================================================================
@pytest.mark.django_db
class TestS1402ExplicitOrderedSteps:
    def test_explicit_steps_order_overrides_layout_and_returns_execution_plan(self, s14_env):
        client = s14_env["client"]
        provider = s14_env["provider"]

        # Deliberately pass conflicting legacy canvas positions (x reversed) alongside explicit steps_json:
        # steps_json MUST be the sole source of truth!
        payload = {
            "name": "显式顺序自动化",
            "trigger_event": WorkflowTriggerEvent.INCIDENT_CREATED,
            "match_all": True,
            "steps_json": [
                {
                    "id": "step_label",
                    "type": "set_labels",
                    "name": "先打标签",
                    "config": {"labels": {"tier": "core"}},
                    "continue_on_error": True,
                },
                {
                    "id": "step_ai",
                    "type": "trigger_ai_diagnosis",
                    "name": "再做AI研判",
                    "config": {"provider_id": provider.id},
                    "continue_on_error": True,
                },
                {
                    "id": "step_sev",
                    "type": "set_severity",
                    "name": "外部动作后改级别",
                    "config": {"severity": "P0"},
                    "continue_on_error": True,
                },
            ],
            "nodes_json": [
                {"id": "trigger", "position": {"x": 0, "y": 0}, "data": {"kind": "trigger"}},
                {
                    "id": "step_label",
                    "position": {"x": 900, "y": 0},
                    "data": {"kind": "action", "action_type": "set_labels", "config": {"labels": {"tier": "core"}}},
                },
                {
                    "id": "step_ai",
                    "position": {"x": 100, "y": 0},
                    "data": {"kind": "action", "action_type": "trigger_ai_diagnosis", "config": {"provider_id": provider.id}},
                },
            ],
            "edges_json": [
                {"id": "e1", "source": "trigger", "target": "step_label"},
                {"id": "e2", "source": "trigger", "target": "step_ai"},
            ],
        }
        r_create = client.post("/api/v1/workflows/", payload, format="json")
        assert r_create.status_code == 201, r_create.data
        assert [s["type"] for s in r_create.data["steps_json"]] == [
            "set_labels",
            "trigger_ai_diagnosis",
            "set_severity",
        ]
        # Verify execution_plan distinguishes inline (leading local mutations) vs deferred (from first external action)
        plan = r_create.data.get("execution_plan")
        assert isinstance(plan, list) and len(plan) == 3
        assert [p["phase"] for p in plan] == ["inline", "deferred", "deferred"]

        # Draft dry-run and saved dry-run share exact order & produce zero side effects
        r_draft = client.post(
            "/api/v1/workflows/dry-run-draft/",
            {
                "name": "草稿演练",
                "trigger_event": WorkflowTriggerEvent.INCIDENT_CREATED,
                "match_all": True,
                "steps_json": payload["steps_json"],
                "sample": {"title": "测试故障", "severity": "P1", "labels": {}},
            },
            format="json",
        )
        assert r_draft.status_code == 200, r_draft.data
        assert [s["type"] for s in r_draft.data["step_results_json"]] == [
            "set_labels",
            "trigger_ai_diagnosis",
            "set_severity",
        ]
        assert AiDiagnosisRun.objects.count() == 0


# =============================================================================
# S14-03: Multi-Entry Ownership, Idempotency & Conflict Detection
# =============================================================================
@pytest.mark.django_db
class TestS1403OwnershipAndConflicts:
    def test_warroom_idempotent_same_channel_and_reassign_idempotent_same_owner(self, s14_env):
        ws = s14_env["ws"]
        ch1 = s14_env["ch1"]
        ch2 = s14_env["ch2"]
        dba = s14_env["dba"]
        team_dba = s14_env["team_dba"]

        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S14-WR-1",
            group_key="wr-1",
            title="作战室幂等验证",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            team=team_dba,
            assignee=dba,
            triggered_at=timezone.now(),
        )

        # Same owner reassign must be a no-op (no duplicate timeline, no duplicate notification)
        tl_before = IncidentTimeline.objects.filter(incident=inc).count()
        with patch("apps.incidents.service._dispatch_lifecycle_notification") as mock_notify:
            reassign_incident(inc, actor=None, assignee=dba, team=team_dba, comment="重复指派")
            assert IncidentTimeline.objects.filter(incident=inc).count() == tl_before
            assert not mock_notify.called

        # Warroom launch on same channel twice -> single IM welcome announcement
        with patch("apps.incidents.warroom._dispatch_warroom_im_announcement", return_value=(True, "")) as mock_wr_push:
            wr1, created1 = create_incident_warroom(inc, channel=ch1)
            wr2, created2 = create_incident_warroom(inc, channel=ch1)
            assert created1 is True
            assert created2 is False
            assert wr1.id == wr2.id
            assert mock_wr_push.call_count == 1

            # Explicit switch to different channel ch2 -> pushes once to ch2 and records timeline
            wr3, created3 = create_incident_warroom(inc, channel=ch2)
            assert created3 is False
            assert wr3.channel_id == ch2.id
            assert mock_wr_push.call_count == 2

    def test_conflict_check_endpoint_detects_overlapping_entries(self, s14_env):
        ws = s14_env["ws"]
        client = s14_env["client"]
        ch1 = s14_env["ch1"]

        conn = OutboundConnector.objects.create(
            workspace=ws,
            name="Jira 自动建单连接器",
            plugin_type="generic_webhook",
            subscribed_events=["incident.created"],
            config={"url": "https://jira.invalid/hook"},
            is_active=True,
        )
        RoutingRule.objects.create(
            workspace=ws,
            name="自动拉群路由",
            priority=10,
            matchers=[{"key": "severity", "op": "=", "value": "P0"}],
            target_type=RoutingTargetType.TEAM,
            target_team=s14_env["team_dba"],
            auto_warroom_enabled=True,
            auto_warroom_channel=ch1,
            is_active=True,
        )
        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws,
            defaults={"auto_incident_enabled": True, "auto_daily_quota": 5, "auto_cooldown_minutes": 30},
        )
        pol = EscalationPolicy.objects.create(workspace=ws, name="核心升级策略", is_active=True)
        EscalationStep.objects.create(
            policy=pol,
            step_order=1,
            target_type=EscalationTargetType.TEAM,
            target_team=s14_env["team_dba"],
            notify_channel_ids=[ch1.id],
        )

        resp = client.post(
            "/api/v1/workflows/check-conflicts/",
            {
                "trigger_event": WorkflowTriggerEvent.INCIDENT_CREATED,
                "steps_json": [
                    {"id": "s1", "type": "assign_owner", "config": {"team_id": s14_env["team_api"].id}},
                    {"id": "s2", "type": "launch_warroom", "config": {"channel_id": ch1.id}},
                    {"id": "s3", "type": "trigger_ai_diagnosis", "config": {}},
                    {"id": "s4", "type": "dispatch_outbound", "config": {"connector_id": conn.id}},
                    {"id": "s5", "type": "send_notification", "config": {"channel_id": ch1.id}},
                ],
            },
            format="json",
        )
        assert resp.status_code == 200, resp.data
        conflicts = resp.data.get("conflicts") or []
        codes = {c["code"] for c in conflicts}
        assert "outbound_subscription_overlap" in codes
        assert "warroom_routing_overlap" in codes
        assert "ai_auto_policy_overlap" in codes
        assert "assign_owner_after_routing" in codes
        assert "notification_escalation_overlap" in codes


# =============================================================================
# S14-04: Routing Preview Explains Topology-Correlated Merge & Effective Owner
# =============================================================================
@pytest.mark.django_db
class TestS1404RoutingPreviewTopologyOwnership:
    def test_preview_matches_actual_routing_when_topology_correlation_toggled(self, s14_env):
        ws = s14_env["ws"]
        integ = s14_env["integ"]

        # Setup dependency graph: service:db --> service:api
        graph = TopologyGraph.objects.create(workspace=ws, name="核心交易链路", is_active=True)
        TopologyEdge.objects.create(
            workspace=ws,
            graph=graph,
            upstream_key="service",
            upstream_value="db",
            downstream_key="service",
            downstream_value="api",
            relation_type="depends_on",
            is_active=True,
        )

        RoutingRule.objects.create(
            workspace=ws,
            name="DB 路由",
            priority=10,
            matchers=[{"key": "service", "op": "=", "value": "db"}],
            group_by_keys=["service"],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s14_env["dba"].id],
            is_active=True,
        )
        api_rule = RoutingRule.objects.create(
            workspace=ws,
            name="API 路由",
            priority=20,
            matchers=[{"key": "service", "op": "=", "value": "api"}],
            group_by_keys=["service"],
            target_type=RoutingTargetType.USERS,
            target_user_ids=[s14_env["api_owner"].id],
            topology_correlate_enabled=False,
            topology_max_hops=2,
            topology_window_minutes=30,
            is_active=True,
        )

        # Create active DB incident first
        db_alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s14-04-db-fp",
            title="MySQL 主库响应超时",
            severity="P1",
            host="db-01",
            status=AlertStatus.FIRING,
            labels_json={"service": "db"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        with patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"):
            db_inc, created = route_and_group_alert(db_alert)
            assert created is True
            assert db_inc.assignee_id == s14_env["dba"].id

        api_event = {
            "title": "订单 API 500 飙升",
            "severity": "P1",
            "status": "firing",
            "host": "api-01",
            "labels": {"service": "api"},
        }

        # Case 1: topology_correlate_enabled = False -> preview & actual both create new API incident owned by API
        prev_off = preview_routing_decision(ws.id, api_event)
        assert prev_off is not None
        assert prev_off["predicted_action"] == "create_new"
        assert prev_off["rule_selected"]["primary_assignee"] == "API负责人"
        assert prev_off["effective_assignee"] == "API负责人"
        assert prev_off["owner_changed_by_merge"] is False
        assert prev_off["topology_correlation"]["enabled"] is False

        # Case 2: topology_correlate_enabled = True -> preview predicts merge into DB incident owned by DBA!
        api_rule.topology_correlate_enabled = True
        api_rule.save(update_fields=["topology_correlate_enabled"])

        prev_on = preview_routing_decision(ws.id, api_event)
        assert prev_on is not None
        assert prev_on["predicted_action"] == "merge_by_topology"
        assert prev_on["rule_selected"]["primary_assignee"] == "API负责人"
        assert prev_on["effective_assignee"] == "DBA负责人"
        assert prev_on["owner_changed_by_merge"] is True
        assert prev_on["target_incident"]["incident_no"] == db_inc.incident_no
        assert prev_on["topology_correlation"]["matched"] is True
        assert "service:db" in prev_on["topology_correlation"]["path"]

        # Verify live routing produces the EXACT same result as preview
        api_alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s14-04-api-fp",
            title=api_event["title"],
            severity="P1",
            host="api-01",
            status=AlertStatus.FIRING,
            labels_json={"service": "api"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        with patch("apps.pipeline.tasks.dispatch_incident_initial.apply_async"):
            merged_inc, api_created = route_and_group_alert(api_alert)
            assert api_created is False
            assert merged_inc.id == db_inc.id
            assert merged_inc.assignee_id == s14_env["dba"].id

        # Case 3: Unmatched event -> preview returns None (no implicit incident creation)
        assert preview_routing_decision(ws.id, {"title": "未知", "severity": "P3", "labels": {"service": "unknown"}}) is None

        # Case 4: HTTP preview API explains missing nodes, unmatched route, and workspace isolation
        client = s14_env["client"]
        r_unmatched = client.post(
            "/api/v1/routing-rules/preview/",
            {"title": "未命中事件", "severity": "P3", "labels": {"service": "unknown"}},
            format="json",
        )
        assert r_unmatched.status_code == 200
        assert r_unmatched.data["matched"] is False
        assert r_unmatched.data["routing_preview"] is None
        assert "不会自动创建故障单" in r_unmatched.data["reason"]

        # Unrelated label node when topology correlation is enabled explains missing topology node
        TopologyEdge.objects.filter(workspace=ws).update(is_active=False)
        r_no_edges = client.post(
            "/api/v1/routing-rules/preview/",
            {"title": "无拓扑边预览", "severity": "P1", "labels": {"service": "api"}},
            format="json",
        )
        assert r_no_edges.status_code == 200
        assert r_no_edges.data["matched"] is True
        rp = r_no_edges.data["routing_preview"]
        assert rp["predicted_action"] == "create_new"
        assert rp["topology_correlation"]["checked"] is True
        assert rp["topology_correlation"]["matched"] is False
        assert "暂无" in rp["topology_correlation"]["reason"] or "尚未配置" in rp["topology_correlation"]["reason"]

    def test_s14_01_alert_and_escalation_and_cross_workspace_and_summary(self, s14_env):
        ws = s14_env["ws"]
        ws_b = s14_env["ws_b"]
        client = s14_env["client"]
        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws,
            defaults={
                "alert_primary_provider": s14_env["provider"],
                "incident_primary_provider": s14_env["provider"],
                "auto_alert_enabled": True,
                "auto_alert_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 1,
                "auto_cooldown_minutes": 30,
            },
        )
        WorkspaceAiSettings.objects.update_or_create(
            workspace=ws_b,
            defaults={
                "incident_primary_provider": s14_env["provider_b"],
                "auto_incident_enabled": True,
                "auto_incident_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
                "auto_daily_quota": 1,
                "auto_cooldown_minutes": 30,
            },
        )
        alert_a = Alert.objects.create(
            workspace=ws,
            integration=s14_env["integ"],
            fingerprint="s14-alert-auto-fp",
            title="告警自动研判测试",
            severity="P0",
            host="web-01",
            status=AlertStatus.FIRING,
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )
        wf_esc = EventWorkflow.objects.create(
            workspace=ws,
            name="升级自动研判",
            trigger_event=WorkflowTriggerEvent.INCIDENT_ESCALATED,
            match_all=True,
            steps_json=[{"id": "ai_esc", "type": "trigger_ai_diagnosis", "config": {}}],
            is_active=True,
        )
        inc_a = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S14-ESC-1",
            group_key="esc-1",
            title="升级触发配额测试",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        inc_b = Incident.objects.create(
            workspace=ws_b,
            incident_no="INC-S14-WSB-1",
            group_key="wsb-1",
            title="空间B独立配额测试",
            severity="P0",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        with (
            patch("apps.aiops.tasks.run_ai_diagnosis_task.delay"),
            patch("apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke", side_effect=_fake_ai_invoke),
        ):
            r_alert = maybe_trigger_auto_diagnosis_for_alert(alert_a)
            assert r_alert is not None and r_alert.status == AiRunStatus.PENDING
            # Workspace A daily quota (1/1) now exhausted -> escalated automation must skip cleanly
            lg_esc = execute_workflow(wf_esc, incident=inc_a, defer_external=False)
            assert lg_esc.status == WorkflowExecutionStatus.SUCCEEDED
            assert lg_esc.step_results_json[0]["status"] == "skipped"
            # Workspace B has completely independent quota -> admitted!
            r_b = maybe_trigger_auto_diagnosis_for_incident(inc_b)
            assert r_b is not None and r_b.status == AiRunStatus.PENDING

        r_sum = client.get("/api/v1/aiops/runs/summary/")
        assert r_sum.status_code == 200
        assert r_sum.data["today_auto_used"] == 1
        assert r_sum.data["auto_daily_quota"] == 1
        assert r_sum.data["skipped"] == 1
        assert r_sum.data["total"] == 1

    def test_s14_02_mixed_steps_halt_on_error_and_trigger_admissibility(self, s14_env):
        ws = s14_env["ws"]
        client = s14_env["client"]

        # Trigger admissibility enforced uniformly on create & dry-run-draft
        bad_payload = {
            "name": "非法告警动作",
            "trigger_event": WorkflowTriggerEvent.ALERT_INGESTED,
            "match_all": True,
            "steps_json": [{"id": "bad", "type": "launch_warroom", "config": {}}],
        }
        assert client.post("/api/v1/workflows/", bad_payload, format="json").status_code == 400
        assert client.post("/api/v1/workflows/dry-run-draft/", bad_payload, format="json").status_code == 400

        # Mixed steps: leading inline set_labels -> failing external step (continue_on_error=False) -> trailing set_severity halted!
        wf = EventWorkflow.objects.create(
            workspace=ws,
            name="混合步骤失败停止验证",
            trigger_event=WorkflowTriggerEvent.INCIDENT_CREATED,
            match_all=True,
            steps_json=[
                {"id": "s1", "type": "set_labels", "name": "前置打标", "config": {"labels": {"phase": "inline"}}, "continue_on_error": True},
                {"id": "s2", "type": "send_notification", "name": "故意失败通知", "config": {"channel_id": 999999}, "continue_on_error": False},
                {"id": "s3", "type": "set_severity", "name": "不应执行改级", "config": {"severity": "P0"}, "continue_on_error": True},
            ],
            is_active=True,
        )
        inc = Incident.objects.create(
            workspace=ws,
            incident_no="INC-S14-HALT-1",
            group_key="halt-1",
            title="混合步骤验证",
            severity="P3",
            status=IncidentStatus.TRIGGERED,
            triggered_at=timezone.now(),
        )
        log = execute_workflow(wf, incident=inc, defer_external=True)
        assert log.status == WorkflowExecutionStatus.PENDING
        inc.refresh_from_db()
        assert inc.labels_json.get("phase") == "inline"
        assert inc.severity == "P3"

        done_log = execute_deferred_workflow_log(log.id)
        assert done_log.status == WorkflowExecutionStatus.PARTIAL
        assert [s["type"] for s in done_log.step_results_json] == ["set_labels", "send_notification"]
        inc.refresh_from_db()
        # Trailing set_severity did NOT execute because step 2 halted!
        assert inc.severity == "P3"
