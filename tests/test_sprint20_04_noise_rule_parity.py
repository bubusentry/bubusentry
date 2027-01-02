"""Sprint 20-04 contract tests: canonical `integration_name` & `adapter_type` matcher parity and O(1) scan hygiene."""
from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.alerts.decision_trace import build_alert_decision_trace
from apps.alerts.models import Alert, DropRule, SilenceMode, SilenceRule
from apps.incidents.models import RoutingRule, RoutingTargetType
from apps.incidents.replay import replay_routing_rules_on_history
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import Integration
from apps.integrations.services import run_mapping_pipeline
from apps.pipeline.simulator import simulate_alert_pipeline
from apps.workspace.models import Team, Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()
pytestmark = pytest.mark.django_db


def _make_user(username: str):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="Password123!",
        name=username,
        is_active=True,
    )


def _setup_workspace_and_integration(slug: str):
    owner = _make_user(f"u_{slug}")
    ws = Workspace.objects.create(name=f"WS {slug}", slug=slug)
    WorkspaceMember.objects.create(workspace=ws, user=owner, role_code=WorkspaceRole.OWNER)
    team = Team.objects.create(workspace=ws, name=f"Team {slug}")
    integ = Integration.objects.create(
        workspace=ws,
        name="Prom-Core-Cluster",
        adapter_type="prometheus",
        is_active=True,
    )
    payload = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighCPUUsage",
                    "severity": "warning",
                    "instance": "node-01",
                    "service": "billing",
                },
                "annotations": {"summary": "CPU usage > 90% on node-01"},
            }
        ],
    }
    return owner, ws, team, integ, payload


def test_source_matcher_parity_across_drop_silence_pipeline_and_simulator():
    """
    A DropRule or SilenceRule pre-filled from Top Noise by Integration (`integration_name = <integration.name>`)
    must match identically across live mapping pipeline (`run_mapping_pipeline`) and
    both `integration_payload` & `alert` modes of `simulate_alert_pipeline`.
    """
    owner, ws, _team, integ, payload = _setup_workspace_and_integration("s2004-noise-drop")

    # 1. SilenceRule matching by canonical `integration_name` (not shadowed by Prometheus static_labels.source="prometheus")
    s_rule = SilenceRule.objects.create(
        workspace=ws,
        name="Silence Prom-Core-Cluster",
        mode=SilenceMode.ETERNAL,
        matchers=[{"key": "integration_name", "op": "=", "value": "Prom-Core-Cluster"}],
        reason="Planned noise governance",
        is_active=True,
        creator=owner,
    )
    live_res = run_mapping_pipeline(integ, payload, include_enrichment=True, allow_http_enrichment=False)
    assert live_res["events"][0]["silence_match"] is not None
    assert live_res["events"][0]["silence_match"]["rule_id"] == s_rule.id

    sim_payload = simulate_alert_pipeline(
        ws,
        mode="integration_payload",
        integration=integ,
        payload=payload,
        allow_http_enrichment=False,
    )
    assert sim_payload["events"][0]["stage_3_noise_reduction"]["outcome"] == "silenced"
    assert sim_payload["events"][0]["stage_3_noise_reduction"]["silence_match"]["rule_id"] == s_rule.id

    alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s2004-source-1",
        title="CPU usage > 90% on node-01",
        severity="P2",
        status="firing",
        host="node-01",
        labels_json={"service": "billing"},
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    sim_alert = simulate_alert_pipeline(
        ws,
        mode="alert",
        alert=alert,
        allow_http_enrichment=False,
    )
    assert sim_alert["events"][0]["stage_3_noise_reduction"]["outcome"] == "silenced"
    assert sim_alert["events"][0]["stage_3_noise_reduction"]["silence_match"]["rule_id"] == s_rule.id

    # 2. DropRule matching by `integration_name` takes precedence over SilenceRule in both live & simulator
    d_rule = DropRule.objects.create(
        workspace=ws,
        name="Drop Prom-Core-Cluster",
        priority=10,
        matchers=[{"key": "integration_name", "op": "=", "value": "Prom-Core-Cluster"}],
        is_active=True,
    )
    live_drop = run_mapping_pipeline(integ, payload, include_enrichment=True, allow_http_enrichment=False)
    assert live_drop["events"][0]["drop_match"] is not None
    assert live_drop["events"][0]["drop_match"]["rule_id"] == d_rule.id

    sim_drop = simulate_alert_pipeline(
        ws,
        mode="integration_payload",
        integration=integ,
        payload=payload,
        allow_http_enrichment=False,
    )
    assert sim_drop["events"][0]["stage_3_noise_reduction"]["outcome"] == "dropped"
    assert sim_drop["events"][0]["stage_3_noise_reduction"]["drop_match"]["rule_id"] == d_rule.id


def test_source_matcher_parity_across_routing_replay_and_decision_trace():
    """
    A RoutingRule pre-filled with `integration_name = <integration.name>` must match consistently across:
      - `run_mapping_pipeline` routing preview
      - `route_and_group_alert` live routing execution
      - `replay_routing_rules_on_history` historical what-if replay
      - `build_alert_decision_trace` explainability
    """
    _owner, ws, team, integ, payload = _setup_workspace_and_integration("s2004-noise-route")

    r_rule = RoutingRule.objects.create(
        workspace=ws,
        name="Route Prom-Core-Cluster",
        priority=20,
        matchers=[{"key": "integration_name", "op": "=", "value": "Prom-Core-Cluster"}],
        target_type=RoutingTargetType.TEAM,
        target_team=team,
        is_active=True,
    )

    live_res = run_mapping_pipeline(integ, payload, include_enrichment=True, allow_http_enrichment=False)
    assert live_res["events"][0]["routing_preview"] is not None
    assert live_res["events"][0]["routing_preview"]["rule_id"] == r_rule.id

    alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-s2004-route-1",
        title="CPU usage > 90% on node-01",
        severity="P2",
        status="firing",
        host="node-01",
        labels_json={"service": "billing"},
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    inc, created = route_and_group_alert(alert)
    assert created is True and inc is not None and inc.team_id == team.id

    replay = replay_routing_rules_on_history(ws.id, alert_ids=[alert.id])
    assert replay["baseline"]["incident_count"] == 1
    assert replay["baseline"]["unrouted_count"] == 0

    trace = build_alert_decision_trace(alert)
    routing_stage = next(s for s in trace["stages"] if s["key"] == "routing_grouping")
    assert routing_stage["outcome"] in ("routed", "matched", "passed")


def test_apply_silence_and_sync_tag_rule_avoid_integration_n_plus_1():
    """S20-04-R02: Retroactive silence scan and tag rule sync must not trigger per-alert Integration queries."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.alerts.silence import apply_silence_rule_to_existing_alerts
    from apps.enrichments.models import TagRule
    from apps.enrichments.services import sync_tag_rule_to_active_alerts

    owner, ws, _team, integ, _payload = _setup_workspace_and_integration("s2004-nplus1")
    for idx in range(6):
        Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint=f"fp-s2004-n1-{idx}",
            title=f"Noisy alert #{idx}",
            severity="P2",
            status="firing",
            host=f"host-{idx}",
            labels_json={"env": "prod"},
            first_fired_at=timezone.now(),
            last_fired_at=timezone.now(),
        )

    tag_rule = TagRule.objects.create(
        workspace=ws,
        name="Tag Prom-Core-Cluster",
        matchers=[{"key": "integration_name", "op": "=", "value": "Prom-Core-Cluster"}],
        add_labels={"governed": "yes"},
        is_active=True,
    )
    with CaptureQueriesContext(connection) as tag_ctx:
        tagged_count = sync_tag_rule_to_active_alerts(tag_rule)
    assert tagged_count == 6
    integ_selects_tag = [
        q["sql"] for q in tag_ctx.captured_queries if "FROM" in q["sql"] and "integrations_integration" in q["sql"] and "JOIN" not in q["sql"]
    ]
    assert len(integ_selects_tag) == 0, f"Unexpected standalone Integration N+1 queries in sync_tag_rule: {integ_selects_tag}"

    s_rule = SilenceRule.objects.create(
        workspace=ws,
        name="Silence Prom-Core-Cluster Batch",
        mode=SilenceMode.ETERNAL,
        matchers=[{"key": "integration_name", "op": "=", "value": "Prom-Core-Cluster"}],
        reason="Batch silence hygiene check",
        is_active=True,
        creator=owner,
    )
    with CaptureQueriesContext(connection) as sil_ctx:
        silenced_ids = apply_silence_rule_to_existing_alerts(s_rule, actor=owner)
    assert len(silenced_ids) == 6
    integ_selects_sil = [
        q["sql"] for q in sil_ctx.captured_queries if "FROM" in q["sql"] and "integrations_integration" in q["sql"] and "JOIN" not in q["sql"]
    ]
    assert len(integ_selects_sil) == 0, f"Unexpected standalone Integration N+1 queries in apply_silence: {integ_selects_sil}"


def test_integration_id_isolates_duplicate_named_integrations_and_preview_parity():
    """S20-04-R01 & R03: `integration_id` isolates same-name integrations across Drop/Silence/Routing & preview API."""
    from rest_framework.test import APIClient

    owner, ws, team, integ_a, payload = _setup_workspace_and_integration("s2004-dup-name")
    integ_b = Integration.objects.create(
        workspace=ws,
        name=integ_a.name,
        adapter_type="prometheus",
        is_active=True,
    )

    # 1. DropRule scoped by integration_id=integ_a.id must NOT drop integ_b
    d_rule = DropRule.objects.create(
        workspace=ws,
        name="Drop only A",
        priority=10,
        matchers=[{"key": "integration_id", "op": "=", "value": str(integ_a.id)}],
        is_active=True,
    )
    res_a = run_mapping_pipeline(integ_a, payload, include_enrichment=True, allow_http_enrichment=False)
    res_b = run_mapping_pipeline(integ_b, payload, include_enrichment=True, allow_http_enrichment=False)
    assert res_a["events"][0]["drop_match"]["rule_id"] == d_rule.id
    assert res_b["events"][0]["drop_match"] is None
    d_rule.delete()

    # 2. RoutingRule scoped by integration_id / integration_name / adapter_type matches both live & /routing-rules/preview/
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    for field, val in (
        ("integration_id", str(integ_a.id)),
        ("integration_name", integ_a.name),
        ("adapter_type", "prometheus"),
    ):
        rule = RoutingRule.objects.create(
            workspace=ws,
            name=f"Route by {field}",
            priority=5,
            matchers=[{"key": field, "op": "=", "value": val}],
            target_type=RoutingTargetType.TEAM,
            target_team=team,
            is_active=True,
        )
        live_ev = run_mapping_pipeline(integ_a, payload, include_enrichment=True, allow_http_enrichment=False)["events"][0]
        assert live_ev["routing_preview"]["rule_id"] == rule.id
        preview_resp = client.post("/api/v1/routing-rules/preview/", live_ev["normalized"], format="json")
        assert preview_resp.status_code == 200
        assert preview_resp.json()["matched"] is True
        assert preview_resp.json()["routing_preview"]["rule_id"] == rule.id
        if field == "integration_id":
            live_b = run_mapping_pipeline(integ_b, payload, include_enrichment=True, allow_http_enrichment=False)["events"][0]
            assert live_b["routing_preview"] is None
            preview_b = client.post("/api/v1/routing-rules/preview/", live_b["normalized"], format="json")
            assert preview_b.status_code == 200 and preview_b.json()["matched"] is False
        rule.delete()


@pytest.mark.django_db
def test_routing_rule_notify_channels_info_exposes_is_active():
    """UX-02: RoutingRuleSerializer.notify_channels_info must expose is_active for disabled channel badges."""
    from rest_framework.test import APIClient
    from apps.notifications.models import NotificationChannel

    owner, ws, team, _integ, _payload = _setup_workspace_and_integration("ux02-ch")
    ch_on = NotificationChannel.objects.create(
        workspace=ws,
        name="Active Webhook",
        channel_type="webhook",
        config={"url": "https://example.invalid/on"},
        is_active=True,
    )
    ch_off = NotificationChannel.objects.create(
        workspace=ws,
        name="Disabled Webhook",
        channel_type="webhook",
        config={"url": "https://example.invalid/off"},
        is_active=False,
    )
    rule = RoutingRule.objects.create(
        workspace=ws,
        name="UX-02 Channel Rule",
        priority=10,
        is_default=True,
        matchers=[],
        target_type=RoutingTargetType.TEAM,
        target_team=team,
        notify_channel_ids=[ch_on.id, ch_off.id],
        is_active=True,
    )
    client = APIClient()
    client.force_authenticate(user=owner)
    client.credentials(HTTP_X_WORKSPACE_ID=str(ws.id))
    resp = client.get(f"/api/v1/routing-rules/{rule.id}/")
    assert resp.status_code == 200
    info = {c["id"]: c for c in resp.json()["notify_channels_info"]}
    assert info[ch_on.id]["is_active"] is True
    assert info[ch_off.id]["is_active"] is False

    # Same contract for OnCallSchedule list & retrieve (both context cache and serializer fallback)
    from apps.oncall.models import OnCallSchedule

    sched = OnCallSchedule.objects.create(
        workspace=ws,
        name="UX-02 Schedule",
        team=team,
        notify_channel_ids=[ch_on.id, ch_off.id],
        is_active=True,
    )
    list_resp = client.get("/api/v1/oncall/schedules/")
    assert list_resp.status_code == 200
    rows = list_resp.json().get("results", list_resp.json())
    row = next(r for r in rows if r["id"] == sched.id)
    s_info = {c["id"]: c for c in row["notify_channels_info"]}
    assert s_info[ch_on.id]["is_active"] is True
    assert s_info[ch_off.id]["is_active"] is False

    detail_resp = client.get(f"/api/v1/oncall/schedules/{sched.id}/")
    assert detail_resp.status_code == 200
    d_info = {c["id"]: c for c in detail_resp.json()["notify_channels_info"]}
    assert d_info[ch_on.id]["is_active"] is True
    assert d_info[ch_off.id]["is_active"] is False
