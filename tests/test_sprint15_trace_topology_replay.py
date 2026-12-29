"""Sprint 15 regression suite:
- S15-01: Alert full-pipeline decision trace (recorded/inferred/missing evidence, unrouted/unnotified/re-routed reasons)
- S15-02: Cross-route / cross-team topology policy (link_only / merge_keep_owner / merge_notify_both) & notification impact preview
- S15-03: Side-effect-free historical rule replay & baseline-vs-proposed what-if diff
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test.utils import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.alerts.models import (
    Alert,
    AlertActionLog,
    AlertActionType,
    AlertStatus,
    RawEvent,
    SilenceRule,
)
from apps.incidents.models import (
    Incident,
    IncidentTimeline,
    RoutingRule,
    RoutingTargetType,
    TimelineEventType,
    TopologyCrossTeamPolicy,
    TopologyEdge,
    TopologyGraph,
    TopologyRelationType,
)
from apps.incidents.service import preview_routing_decision, route_and_group_alert
from apps.integrations.models import AdapterType, AuthMode, Integration
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from apps.oncall.models import EscalationPolicy, EscalationStep, EscalationTargetType
from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture
def s15_env(db):
    cache.clear()
    admin = User.objects.create_user(username="s15_admin", password="Password123!", name="S15管理员")
    viewer = User.objects.create_user(username="s15_viewer", password="Password123!", name="S15只读")
    dba = User.objects.create_user(username="s15_dba", password="Password123!", name="DBA负责人")
    api_owner = User.objects.create_user(username="s15_api", password="Password123!", name="API负责人")

    ws = Workspace.objects.create(name="S15 空间A", slug="s15-ws-a")
    ws_b = Workspace.objects.create(name="S15 空间B", slug="s15-ws-b")

    for u, role in (
        (admin, WorkspaceRole.OWNER),
        (viewer, WorkspaceRole.VIEWER),
        (dba, WorkspaceRole.MEMBER),
        (api_owner, WorkspaceRole.MEMBER),
    ):
        WorkspaceMember.objects.create(workspace=ws, user=u, role_code=role)
    WorkspaceMember.objects.create(workspace=ws_b, user=admin, role_code=WorkspaceRole.OWNER)

    team_dba = Team.objects.create(workspace=ws, name="数据库团队")
    team_api = Team.objects.create(workspace=ws, name="API团队")
    team_b = Team.objects.create(workspace=ws_b, name="B空间团队")
    TeamMember.objects.create(team=team_dba, user=dba, is_leader=True)
    TeamMember.objects.create(team=team_api, user=api_owner, is_leader=True)

    integ = Integration(
        workspace=ws,
        name="Prom-S15",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ.rotate_secret(save=False)
    integ.save()

    ch_dba = NotificationChannel.objects.create(
        workspace=ws,
        name="DBA 告警群",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": "https://example.invalid/dba"},
        is_active=True,
    )
    ch_api = NotificationChannel.objects.create(
        workspace=ws,
        name="API 告警群",
        channel_type=NotificationChannelType.FEISHU,
        config={"webhook_url": "https://example.invalid/api"},
        is_active=True,
    )
    ch_b = NotificationChannel.objects.create(
        workspace=ws_b,
        name="B空间群",
        channel_type=NotificationChannelType.WECOM_BOT,
        config={"webhook_url": "https://example.invalid/wsb"},
        is_active=True,
    )

    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)
    viewer_client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))

    return {
        "admin": admin,
        "viewer": viewer,
        "dba": dba,
        "api_owner": api_owner,
        "ws": ws,
        "ws_b": ws_b,
        "team_dba": team_dba,
        "team_api": team_api,
        "team_b": team_b,
        "integ": integ,
        "ch_dba": ch_dba,
        "ch_api": ch_api,
        "ch_b": ch_b,
        "client": client,
        "viewer_client": viewer_client,
    }


def _make_alert(env, *, fp: str, title: str, service: str, severity: str = "P1", **kwargs) -> Alert:
    now = kwargs.pop("first_fired_at", None) or timezone.now()
    return Alert.objects.create(
        workspace=kwargs.pop("workspace", env["ws"]),
        integration=kwargs.pop("integration", env["integ"]),
        fingerprint=fp,
        title=title,
        severity=severity,
        status=kwargs.pop("status", AlertStatus.FIRING),
        host=kwargs.pop("host", f"{service}-01"),
        labels_json={"service": service, "env": "prod", **(kwargs.pop("extra_labels", {}) or {})},
        first_fired_at=now,
        last_fired_at=now,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# S15-01: Alert Full-Pipeline Decision Trace
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_s15_01_unrouted_and_missing_raw_event_evidence(s15_env):
    alert = _make_alert(s15_env, fp="s15-unrouted-1", title="孤立未路由告警", service="orphan-svc")

    res = s15_env["viewer_client"].get(f"/api/v1/alerts/{alert.id}/decision-trace/")
    assert res.status_code == 200, res.data
    body = res.data

    stages = {s["key"]: s for s in body["stages"]}
    assert set(stages.keys()) == {
        "ingest",
        "enrichment",
        "silence",
        "inhibit",
        "dedup_flapping",
        "routing_grouping",
        "notification",
    }
    assert stages["ingest"]["evidence_status"] == "missing"
    assert stages["routing_grouping"]["outcome"] == "not_routed"
    assert stages["routing_grouping"]["evidence_status"] == "inferred"
    assert "没有匹配此告警的启用路由规则" in body["no_incident_reason"]
    assert body["no_notification_reason"] != ""
    assert body["re_routed_after_recovery"] is False


@pytest.mark.django_db
def test_s15_01_silence_recovery_reroute_and_notification_evidence(s15_env):
    ws = s15_env["ws"]
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="支付核心路由",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "pay-core"}],
        group_by_keys=["service"],
        target_type=RoutingTargetType.TEAM,
        target_team=s15_env["team_api"],
        notify_channel_ids=[s15_env["ch_api"].id],
        is_active=True,
    )
    silence = SilenceRule.objects.create(
        workspace=ws,
        name="发布维护窗",
        matchers=[{"key": "service", "op": "=", "value": "pay-core"}],
        starts_at=timezone.now() - timedelta(hours=2),
        ends_at=timezone.now() - timedelta(minutes=10),
        is_active=True,
    )
    alert = _make_alert(s15_env, fp="s15-sil-rec", title="支付超时", service="pay-core")
    raw = RawEvent.objects.create(
        workspace=ws,
        integration=s15_env["integ"],
        payload={"alertname": "PayTimeout"},
    )
    alert.raw_events.add(raw)
    AlertActionLog.objects.create(
        workspace=ws,
        alert=alert,
        actor_name="system",
        action_type=AlertActionType.SILENCED,
        comment="命中静默规则「发布维护窗」",
        meta={"silence_rule_id": silence.id},
    )
    AlertActionLog.objects.create(
        workspace=ws,
        alert=alert,
        actor_name="system",
        action_type=AlertActionType.UNSILENCED,
        comment="静默窗口到期，自动解除静默并重新路由",
    )

    inc, created = route_and_group_alert(alert)
    assert created and inc is not None
    NotificationLog.objects.create(
        workspace=ws,
        incident=inc,
        channel=s15_env["ch_api"],
        channel_type=s15_env["ch_api"].channel_type,
        status=NotificationLogStatus.SUCCESS,
        recipient="API负责人",
    )

    res = s15_env["client"].get(f"/api/v1/alerts/{alert.id}/decision-trace/")
    assert res.status_code == 200, res.data
    body = res.data
    stages = {s["key"]: s for s in body["stages"]}

    assert stages["ingest"]["evidence_status"] == "recorded"
    assert stages["silence"]["evidence_status"] == "recorded"
    assert stages["routing_grouping"]["outcome"] == "passed"
    assert stages["routing_grouping"]["evidence_status"] == "recorded"
    assert stages["routing_grouping"]["details"]["incident_id"] == inc.id
    assert stages["notification"]["outcome"] == "passed"
    assert stages["notification"]["evidence_status"] == "recorded"
    assert body["no_incident_reason"] == ""
    assert body["no_notification_reason"] == ""
    assert body["re_routed_after_recovery"] is True
    assert any("静默" in r for r in body["re_routed_reasons"])


@pytest.mark.django_db
def test_s15_01_inactive_escalation_policy_explains_no_notification(s15_env):
    ws = s15_env["ws"]
    pol = EscalationPolicy.objects.create(
        workspace=ws, name="已停用升级策略", team=s15_env["team_dba"], is_active=False
    )
    EscalationStep.objects.create(
        policy=pol,
        step_order=1,
        target_type=EscalationTargetType.TEAM,
        target_team=s15_env["team_dba"],
        notify_channel_ids=[s15_env["ch_dba"].id],
    )
    RoutingRule.objects.create(
        workspace=ws,
        name="DBA 规则",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "mysql-core"}],
        group_by_keys=["service"],
        target_type=RoutingTargetType.ESCALATION_POLICY,
        escalation_policy=pol,
        is_active=True,
    )
    alert = _make_alert(s15_env, fp="s15-no-notif", title="MySQL 连接耗尽", service="mysql-core")
    inc, created = route_and_group_alert(alert)
    assert created and inc is not None

    res = s15_env["client"].get(f"/api/v1/alerts/{alert.id}/decision-trace/")
    assert res.status_code == 200
    stages = {s["key"]: s for s in res.data["stages"]}
    assert stages["notification"]["outcome"] == "skipped"
    assert "停用" in res.data["no_notification_reason"]


@pytest.mark.django_db
def test_s15_01_decision_trace_workspace_isolation(s15_env):
    integ_b = Integration(
        workspace=s15_env["ws_b"],
        name="Prom-B",
        adapter_type=AdapterType.PROMETHEUS,
        auth_mode=AuthMode.TOKEN_HEADER,
    )
    integ_b.rotate_secret(save=False)
    integ_b.save()
    alert_b = _make_alert(
        s15_env,
        fp="s15-wsb-1",
        title="B空间告警",
        service="svc-b",
        workspace=s15_env["ws_b"],
        integration=integ_b,
    )
    # Querying B-workspace alert with A-workspace header must return 404
    res = s15_env["client"].get(f"/api/v1/alerts/{alert_b.id}/decision-trace/")
    assert res.status_code == 404


# ---------------------------------------------------------------------------
# S15-02: Cross-Route / Cross-Team Topology Policy & Notification Impact Preview
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_s15_02_dual_route_dba_api_topology_policies_preview_matches_live(
    s15_env, django_capture_on_commit_callbacks
):
    ws = s15_env["ws"]
    graph = TopologyGraph.objects.create(workspace=ws, name="核心支付链路", is_active=True)
    TopologyEdge.objects.create(
        workspace=ws,
        graph=graph,
        upstream_key="service",
        upstream_value="mysql-core",
        downstream_key="service",
        downstream_value="payment-api",
        relation_type=TopologyRelationType.CALLS,
        is_active=True,
    )

    rule_dba = RoutingRule.objects.create(
        workspace=ws,
        name="DBA 路由",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "mysql-core"}],
        group_by_keys=["service"],
        target_type=RoutingTargetType.TEAM,
        target_team=s15_env["team_dba"],
        notify_channel_ids=[s15_env["ch_dba"].id],
        is_active=True,
    )
    rule_api = RoutingRule.objects.create(
        workspace=ws,
        name="API 路由",
        priority=20,
        matchers=[{"key": "service", "op": "=", "value": "payment-api"}],
        group_by_keys=["service"],
        topology_correlate_enabled=False,
        topology_max_hops=2,
        topology_window_minutes=15,
        topology_cross_team_policy=TopologyCrossTeamPolicy.MERGE_KEEP_OWNER,
        target_type=RoutingTargetType.TEAM,
        target_team=s15_env["team_api"],
        notify_channel_ids=[s15_env["ch_api"].id],
        is_active=True,
    )

    # Seed open DBA incident
    dba_alert = _make_alert(s15_env, fp="s15-dba-open", title="MySQL 主库宕机", service="mysql-core")
    dba_inc, created = route_and_group_alert(dba_alert)
    assert created and dba_inc is not None
    assert dba_inc.assignee_id == s15_env["dba"].id

    api_event = {
        "title": "支付接口 500 激增",
        "severity": "P1",
        "status": "firing",
        "host": "payment-api-01",
        "fingerprint": "s15-api-ev",
        "labels": {"service": "payment-api", "env": "prod"},
    }

    # Mode 1: topology_correlate_enabled=False -> create_new for API team
    prev_off = preview_routing_decision(ws.id, api_event)
    assert prev_off is not None
    assert prev_off["predicted_action"] == "create_new"
    assert prev_off["effective_assignee"] == "API负责人"
    assert prev_off["notification_impact"]["will_notify"] is True
    assert "API 告警群" in prev_off["notification_impact"]["notify_channels"]

    # Mode 2: topology ON + link_only -> preview=create_new_linked, live creates independent incident + bilateral timelines
    rule_api.topology_correlate_enabled = True
    rule_api.topology_cross_team_policy = TopologyCrossTeamPolicy.LINK_ONLY
    rule_api.save(update_fields=["topology_correlate_enabled", "topology_cross_team_policy"])

    prev_link = preview_routing_decision(ws.id, api_event)
    assert prev_link is not None
    assert prev_link["predicted_action"] == "create_new_linked"
    assert prev_link["cross_team_detected"] is True
    assert prev_link["linked_incident"]["id"] == dba_inc.id
    assert len(prev_link["topology_candidates"]) == 1
    assert prev_link["effective_assignee"] == "API负责人"
    assert prev_link["notification_impact"]["will_notify"] is True

    api_alert_link = _make_alert(s15_env, fp="s15-api-link", title="支付接口 500（互链）", service="payment-api")
    api_inc_link, api_created = route_and_group_alert(api_alert_link)
    assert api_created and api_inc_link is not None
    assert api_inc_link.id != dba_inc.id
    assert api_inc_link.assignee_id == s15_env["api_owner"].id
    assert IncidentTimeline.objects.filter(
        incident=api_inc_link, event_type=TimelineEventType.GROUPED, meta__topology_linked_only=True
    ).exists()
    assert IncidentTimeline.objects.filter(
        incident=dba_inc, event_type=TimelineEventType.GROUPED, meta__linked_incident_id=api_inc_link.id
    ).exists()
    # Close api_inc_link so group_key doesn't interfere with Mode 3/4 tests
    api_inc_link.status = "resolved"
    api_inc_link.resolved_at = timezone.now() - timedelta(hours=2)
    api_inc_link.save(update_fields=["status", "resolved_at"])

    # Mode 3: topology ON + merge_keep_owner -> merges into DBA, API owner does NOT receive extra dispatch
    rule_api.topology_cross_team_policy = TopologyCrossTeamPolicy.MERGE_KEEP_OWNER
    rule_api.save(update_fields=["topology_cross_team_policy"])

    prev_keep = preview_routing_decision(ws.id, api_event)
    assert prev_keep is not None
    assert prev_keep["predicted_action"] == "merge_by_topology"
    assert prev_keep["effective_assignee"] == "DBA负责人"
    assert prev_keep["owner_changed_by_merge"] is True
    assert prev_keep["notification_impact"]["cross_team_extra_channels"] == []
    assert "不会收到独立派单通知" in prev_keep["notification_impact"]["skipped_reason"]

    with patch("apps.notifications.dispatcher.dispatch_channel_notification") as mock_dispatch:
        with django_capture_on_commit_callbacks(execute=True):
            api_alert_keep = _make_alert(
                s15_env, fp="s15-api-keep", title="支付接口 500（保留原主）", service="payment-api"
            )
            merged_inc, created_keep = route_and_group_alert(api_alert_keep)
        assert not created_keep and merged_inc.id == dba_inc.id
        assert mock_dispatch.call_count == 0

    # Mode 4: topology ON + merge_notify_both -> merges into DBA AND dispatches supplementary notification to API channel
    rule_api.topology_cross_team_policy = TopologyCrossTeamPolicy.MERGE_NOTIFY_BOTH
    rule_api.save(update_fields=["topology_cross_team_policy"])

    prev_both = preview_routing_decision(ws.id, api_event)
    assert prev_both is not None
    assert prev_both["predicted_action"] == "merge_by_topology"
    assert prev_both["effective_assignee"] == "DBA负责人"
    assert prev_both["notification_impact"]["will_notify"] is True
    assert "API 告警群" in prev_both["notification_impact"]["cross_team_extra_channels"]
    assert "API负责人" in prev_both["notification_impact"]["cross_team_extra_targets"]

    with patch("apps.notifications.dispatcher.dispatch_channel_notification", return_value=object()) as mock_dispatch:
        with django_capture_on_commit_callbacks(execute=True):
            api_alert_both = _make_alert(
                s15_env, fp="s15-api-both", title="支付接口 500（双通知）", service="payment-api"
            )
            merged_both, created_both = route_and_group_alert(api_alert_both)
        assert not created_both and merged_both.id == dba_inc.id
        assert mock_dispatch.call_count == 1
        called_channel = mock_dispatch.call_args.args[0]
        called_ctx = mock_dispatch.call_args.kwargs["context"]
        assert called_channel.id == s15_env["ch_api"].id
        assert called_ctx["event_type"] == "incident.topology_linked"
        assert IncidentTimeline.objects.filter(
            incident=dba_inc,
            event_type=TimelineEventType.NOTIFIED,
            meta__topology_cross_team_policy=TopologyCrossTeamPolicy.MERGE_NOTIFY_BOTH,
        ).exists()


# ---------------------------------------------------------------------------
# S15-03: Side-Effect-Free Historical Rule Replay & What-If Diff
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_s15_03_historical_replay_coverage_what_if_diff_and_zero_side_effects(s15_env):
    ws = s15_env["ws"]
    now = timezone.now()

    graph = TopologyGraph.objects.create(workspace=ws, name="回放拓扑", is_active=True)
    TopologyEdge.objects.create(
        workspace=ws,
        graph=graph,
        upstream_key="service",
        upstream_value="mysql-core",
        downstream_key="service",
        downstream_value="payment-api",
        relation_type=TopologyRelationType.CALLS,
        is_active=True,
    )

    rule_dba = RoutingRule.objects.create(
        workspace=ws,
        name="DBA 规则",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "mysql-core"}],
        group_by_keys=["service"],
        target_type=RoutingTargetType.TEAM,
        target_team=s15_env["team_dba"],
        notify_channel_ids=[s15_env["ch_dba"].id],
        is_active=True,
    )
    rule_api = RoutingRule.objects.create(
        workspace=ws,
        name="API 规则",
        priority=20,
        matchers=[{"key": "service", "op": "=", "value": "payment-api"}],
        group_by_keys=["service"],
        topology_correlate_enabled=True,
        topology_max_hops=2,
        topology_window_minutes=15,
        topology_cross_team_policy=TopologyCrossTeamPolicy.MERGE_KEEP_OWNER,
        target_type=RoutingTargetType.TEAM,
        target_team=s15_env["team_api"],
        notify_channel_ids=[s15_env["ch_api"].id],
        is_active=True,
    )

    # Seed historical alerts covering: topology pair + silence_expired + inhibit_recovered + flapping + unrouted
    a_dba = _make_alert(
        s15_env, fp="rep-1", title="MySQL 延迟飙升", service="mysql-core", first_fired_at=now - timedelta(minutes=20)
    )
    a_api = _make_alert(
        s15_env, fp="rep-2", title="支付 API 超时", service="payment-api", first_fired_at=now - timedelta(minutes=18)
    )
    a_sil = _make_alert(
        s15_env, fp="rep-3", title="静默到期告警", service="mysql-core", first_fired_at=now - timedelta(minutes=15)
    )
    AlertActionLog.objects.create(
        workspace=ws, alert=a_sil, actor_name="system", action_type=AlertActionType.SILENCED, comment="静默"
    )
    AlertActionLog.objects.create(
        workspace=ws, alert=a_sil, actor_name="system", action_type=AlertActionType.UNSILENCED, comment="到期"
    )

    a_inh = _make_alert(
        s15_env, fp="rep-4", title="抑制恢复告警", service="payment-api", first_fired_at=now - timedelta(minutes=12)
    )
    AlertActionLog.objects.create(
        workspace=ws, alert=a_inh, actor_name="system", action_type=AlertActionType.INHIBITED, comment="抑制"
    )

    a_unrouted = _make_alert(
        s15_env,
        fp="rep-5",
        title="未路由抖动告警",
        service="legacy-cron",
        first_fired_at=now - timedelta(minutes=10),
        is_flapping=True,
        flapping_since=now - timedelta(minutes=8),
    )

    inc_before = Incident.objects.count()
    notif_before = NotificationLog.objects.count()
    rule_before = RoutingRule.objects.count()
    alert_before = Alert.objects.count()

    # What-If #1: Change API rule policy from merge_keep_owner -> link_only
    res1 = s15_env["client"].post(
        "/api/v1/routing-rules/replay/",
        {
            "window_hours": 24,
            "draft_rule": {
                "id": rule_api.id,
                "name": "API 规则（改为仅关联不合并）",
                "priority": 20,
                "is_active": True,
                "matchers": [{"key": "service", "op": "=", "value": "payment-api"}],
                "group_by_keys": ["service"],
                "topology_correlate_enabled": True,
                "topology_max_hops": 2,
                "topology_window_minutes": 15,
                "topology_cross_team_policy": TopologyCrossTeamPolicy.LINK_ONLY,
                "target_type": RoutingTargetType.TEAM,
                "target_team": s15_env["team_api"].id,
                "notify_channel_ids": [s15_env["ch_api"].id],
            },
        },
        format="json",
    )
    assert res1.status_code == 200, res1.data
    body1 = res1.data
    assert body1["dry_run"] is True
    assert body1["persisted"] is False
    assert body1["sample_count"] == 5
    assert body1["coverage"]["silence_expired"] == 1
    assert body1["coverage"]["inhibit_recovered"] == 1
    assert body1["coverage"]["flapping"] == 1
    assert body1["coverage"]["unrouted_baseline"] == 1

    # Baseline merged both payment-api alerts (a_api + a_inh) into mysql-core (cross_team_merge_count=2);
    # proposed link_only creates a separate API incident for a_api, and a_inh merges into that API incident by group_key!
    assert body1["baseline"]["cross_team_merge_count"] == 2
    assert body1["proposed"]["cross_team_merge_count"] == 0
    assert body1["diff_summary"]["cross_team_merge_delta"] == -2
    assert body1["diff_summary"]["incident_delta"] == 1
    assert body1["diff_summary"]["notification_delta"] == 1
    changed_ids = {c["alert_id"] for c in body1["changed_samples"]}
    assert a_api.id in changed_ids
    assert a_inh.id in changed_ids

    # What-If #2: Add a new draft rule covering legacy-cron -> unrouted drops from 1 to 0
    res2 = s15_env["client"].post(
        "/api/v1/routing-rules/replay/",
        {
            "window_hours": 24,
            "draft_rule": {
                "name": "新增 Cron 兜底规则",
                "priority": 30,
                "is_active": True,
                "matchers": [{"key": "service", "op": "=", "value": "legacy-cron"}],
                "group_by_keys": ["service"],
                "target_type": RoutingTargetType.TEAM,
                "target_team": s15_env["team_api"].id,
                "notify_channel_ids": [s15_env["ch_api"].id],
            },
        },
        format="json",
    )
    assert res2.status_code == 200, res2.data
    assert res2.data["diff_summary"]["unrouted_delta"] == -1
    assert res2.data["diff_summary"]["incident_delta"] == 1
    assert any(c["alert_id"] == a_unrouted.id for c in res2.data["changed_samples"])

    # Strictly ZERO DB side effects!
    assert Incident.objects.count() == inc_before
    assert NotificationLog.objects.count() == notif_before
    assert RoutingRule.objects.count() == rule_before
    assert Alert.objects.count() == alert_before


@pytest.mark.django_db
def test_s15_03_replay_rejects_cross_workspace_fk_and_invalid_matchers(s15_env):
    # Cross-workspace team_b must be rejected with 400
    res_fk = s15_env["client"].post(
        "/api/v1/routing-rules/replay/",
        {
            "window_hours": 24,
            "draft_rule": {
                "name": "越权规则",
                "matchers": [{"key": "service", "op": "=", "value": "x"}],
                "target_type": RoutingTargetType.TEAM,
                "target_team": s15_env["team_b"].id,
            },
        },
        format="json",
    )
    assert res_fk.status_code == 400
    assert "target_team" in res_fk.data

    # Cross-workspace channel must be rejected with 400
    res_ch = s15_env["client"].post(
        "/api/v1/routing-rules/replay/",
        {
            "window_hours": 24,
            "draft_rule": {
                "name": "越权渠道",
                "matchers": [{"key": "service", "op": "=", "value": "x"}],
                "notify_channel_ids": [s15_env["ch_b"].id],
            },
        },
        format="json",
    )
    assert res_ch.status_code == 400
    assert "notify_channel_ids" in res_ch.data

    # Invalid matcher op must be rejected with 400
    res_bad = s15_env["client"].post(
        "/api/v1/routing-rules/replay/",
        {
            "window_hours": 24,
            "draft_rule": {
                "name": "非法条件",
                "matchers": [{"key": "service", "op": "INVALID_OP", "value": "x"}],
            },
        },
        format="json",
    )
    assert res_bad.status_code == 400
    assert "matchers" in res_bad.data
