"""
Sprint 20-01 Backend Contract & Dual-Track Consistency Tests:
  1. QA19-06 closure: channel-level `change_window_minutes` override aligns initial send, retry, and live refresh
     (and does NOT mutate shared context across sibling channels).
  2. Read-only Pipeline Simulator (`POST /api/v1/pipeline/simulate/`):
     - Dual-track parity: simulation prediction matches real ingestion + routing + notification execution
     - Zero side effects: zero Alert / Incident / NotificationLog / RawEvent writes
     - Default skips external HTTP enrichment (`allow_http_enrichment=False`); opt-in probes with secret redaction
     - Noise reduction gates (Drop -> Silence -> Inhibit) and resolved events
     - Per-channel preference filtering, disabled channel warnings, missing IM identity warnings, zero secret leakage
     - Strict RBAC (`VIEWER+` allowed, non-member 403) and zero-trust cross-workspace FK rejection (400)
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.utils import timezone
import pytest
from rest_framework.test import APIClient

from apps.alerts.models import Alert, DropRule, InhibitRule, RawEvent, SilenceMode, SilenceRule
from apps.enrichments.models import (
    EnrichmentSource,
    EnrichmentSourceType,
    StaticEnrichmentEntry,
    TagRule,
)
from apps.incidents.models import ChangeEvent, Incident, IncidentStatus, RoutingRule, RoutingTargetType
from apps.incidents.service import route_and_group_alert
from apps.integrations.models import Integration
from apps.integrations.services import run_mapping_pipeline
from apps.notifications.card_sync import sync_incident_cards_impl
from apps.notifications.dispatcher import (
    build_incident_notification_context,
    dispatch_channel_notification,
    execute_retry_notification_log,
)
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserExternalIdentity,
    UserNotificationProfile,
)
from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


def _mk_resp(status_code: int, payload: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = b"1"
    resp.text = str(payload)
    resp.json.return_value = payload
    resp.raise_for_status.side_effect = None if status_code < 400 else Exception(f"HTTP {status_code}")
    return resp


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ws_win,ch_win,expected_visible",
    [(30, 30, True), (30, 5, False), (5, 30, True)],
)
def test_s20_01_qa19_06_channel_change_window_consistency_and_sibling_isolation(ws_win, ch_win, expected_visible):
    ws = Workspace.objects.create(
        name=f"S20 CW {ws_win}-{ch_win}",
        slug=f"s20-cw-{ws_win}-{ch_win}",
        settings={"im_card_policy": {"change_window_minutes": ws_win}},
    )
    user = User.objects.create_user(username=f"s20_cw_{ws_win}_{ch_win}", name="CW Ops", password="pwd")
    WorkspaceMember.objects.create(workspace=ws, user=user, role_code=WorkspaceRole.MEMBER)
    now = timezone.now()
    inc = Incident.objects.create(
        workspace=ws,
        incident_no=f"INC-CW-{ws_win}-{ch_win}",
        title="Checkout latency spike",
        severity="P1",
        status=IncidentStatus.TRIGGERED,
        assignee=user,
        labels_json={"service": "checkout", "env": "prod"},
        triggered_at=now,
    )
    ChangeEvent.objects.create(
        workspace=ws,
        title="CheckoutCanaryDeploy",
        service="checkout",
        env="prod",
        occurred_at=now - timedelta(minutes=15),
    )
    ch_override = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack Override",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config(
            {
                "bot_token": "xoxb_cw_secret",
                "channel_id": "C_CW_1",
                "card_policy": {"change_window_minutes": ch_win},
            }
        ),
        is_active=True,
    )
    ch_default = NotificationChannel.objects.create(
        workspace=ws,
        name="Slack Default",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_cw_secret2", "channel_id": "C_CW_2"}),
        is_active=True,
    )

    shared_ctx = build_incident_notification_context(inc)
    ok_body = {"ok": True, "channel": "C_CW_1", "ts": "1700001001.000100"}
    with patch(
        "apps.notifications.plugins.slack_app.requests.post",
        side_effect=[
            _mk_resp(500, {"ok": False, "error": "server_error"}),
            _mk_resp(200, ok_body),
            _mk_resp(200, ok_body),
            _mk_resp(200, {"ok": True, "channel": "C_CW_2", "ts": "1700001002.000100"}),
        ],
    ) as http:
        failed = dispatch_channel_notification(
            ch_override,
            shared_ctx,
            incident=inc,
            recipients=[user],
            schedule_retry=False,
        )
        assert failed.status == NotificationLogStatus.FAILED
        assert execute_retry_notification_log(failed).status == NotificationLogStatus.SUCCESS
        assert sync_incident_cards_impl(inc.pk)["synced"] == 1
        # Shared context passed to sibling channel must remain unmutated with workspace window!
        sibling = dispatch_channel_notification(
            ch_default,
            shared_ctx,
            incident=inc,
            recipients=[user],
            schedule_retry=False,
        )
        assert sibling.status == NotificationLogStatus.SUCCESS

    override_seen = ["CheckoutCanaryDeploy" in str(c.kwargs["json"]["blocks"]) for c in http.call_args_list[:3]]
    assert override_seen == [expected_visible] * 3
    sibling_seen = "CheckoutCanaryDeploy" in str(http.call_args_list[3].kwargs["json"]["blocks"])
    assert sibling_seen is (ws_win >= 15)


@pytest.mark.django_db
def test_s20_01_pipeline_simulator_dual_track_parity_zero_side_effects_and_security():
    ws_a = Workspace.objects.create(name="Sim WS A", slug="sim-ws-a")
    ws_b = Workspace.objects.create(name="Sim WS B", slug="sim-ws-b")

    viewer = User.objects.create_user(username="sim_viewer", name="Sim Viewer", password="pwd")
    member = User.objects.create_user(username="sim_member", name="Sim Member", password="pwd")
    dnd_user = User.objects.create_user(username="sim_dnd", name="Sim DND", password="pwd")
    outsider = User.objects.create_user(username="sim_outsider", name="Sim Outsider", password="pwd")
    WorkspaceMember.objects.create(workspace=ws_a, user=viewer, role_code=WorkspaceRole.VIEWER)
    WorkspaceMember.objects.create(workspace=ws_a, user=member, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_a, user=dnd_user, role_code=WorkspaceRole.MEMBER)
    WorkspaceMember.objects.create(workspace=ws_b, user=outsider, role_code=WorkspaceRole.OWNER)

    # member binds slack; dnd_user blocks slack for P0 (Prometheus critical -> P0)
    UserExternalIdentity.objects.create(user=member, provider="slack", external_user_id="U_SECRET_EXT_1")
    UserNotificationProfile.objects.create(
        user=dnd_user,
        preferences_json={"severity_channels": {"P0": ["email"]}},
    )

    integ_a = Integration.objects.create(workspace=ws_a, name="Prom A", adapter_type="prometheus")
    integ_b = Integration.objects.create(workspace=ws_b, name="Prom B", adapter_type="prometheus")

    # Static enrichment + HTTP enrichment + TagRule
    src_static = EnrichmentSource.objects.create(
        workspace=ws_a,
        name="Service Owner Table",
        source_type=EnrichmentSourceType.STATIC_TABLE,
        match_label_key="service",
        priority=1,
        is_active=True,
    )
    StaticEnrichmentEntry.objects.create(
        source=src_static,
        lookup_key="payments",
        extra_labels={"cmdb_owner": "alice-sre", "tier": "core"},
    )
    EnrichmentSource.objects.create(
        workspace=ws_a,
        name="Remote CMDB HTTP",
        source_type=EnrichmentSourceType.HTTP_API,
        match_label_key="service",
        priority=2,
        is_active=True,
        config={"url_template": "https://cmdb.example.test/api/{key}", "headers": {"Authorization": "Bearer TOP_SECRET_HDR"}},
    )
    TagRule.objects.create(
        workspace=ws_a,
        name="Tag Core Service",
        matchers=[{"key": "tier", "op": "=", "value": "core"}],
        add_labels={"env": "prod"},
        priority=1,
        is_active=True,
    )

    ch_active = NotificationChannel.objects.create(
        workspace=ws_a,
        name="Ops Slack",
        channel_type=NotificationChannelType.SLACK_APP,
        config=encrypt_channel_config({"bot_token": "xoxb_NEVER_LEAK_TOKEN", "channel_id": "C_OPS_SIM"}),
        is_active=True,
    )
    ch_disabled = NotificationChannel.objects.create(
        workspace=ws_a,
        name="Old Webhook",
        channel_type=NotificationChannelType.WEBHOOK,
        config=encrypt_channel_config({"url": "https://hooks.example.test/secret_path"}),
        is_active=False,
    )
    rule = RoutingRule.objects.create(
        workspace=ws_a,
        name="Payments Route",
        matchers=[{"key": "env", "op": "=", "value": "prod"}],
        group_by_keys=["service"],
        target_type=RoutingTargetType.USERS,
        target_user_ids=[member.id, dnd_user.id],
        notify_channel_ids=[ch_active.id, ch_disabled.id],
        priority=1,
        is_active=True,
    )

    prom_payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "PaymentsHighErrorRate", "severity": "critical", "service": "payments", "instance": "pay-01"},
                "annotations": {"summary": "Payments 5xx > 5%"},
            }
        ]
    }

    cli = APIClient()
    # 1. Outsider is strictly forbidden (403)
    cli.force_authenticate(user=outsider)
    r_403 = cli.post(
        "/api/v1/pipeline/simulate/",
        {"mode": "integration_payload", "integration_id": integ_a.id, "payload": prom_payload},
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws_a.id),
    )
    assert r_403.status_code == 403

    # 2. VIEWER is allowed and cross-workspace integration_id is rejected (400)
    cli.force_authenticate(user=viewer)
    r_cross = cli.post(
        "/api/v1/pipeline/simulate/",
        {"mode": "integration_payload", "integration_id": integ_b.id, "payload": prom_payload},
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws_a.id),
    )
    assert r_cross.status_code == 400

    # 3. Default simulation skips HTTP enrichment, predicts exact routing/preferences/card, zero DB writes, zero secret leaks
    with patch("apps.enrichments.engine.requests.request") as mock_http:
        r_sim = cli.post(
            "/api/v1/pipeline/simulate/",
            {"mode": "integration_payload", "integration_id": integ_a.id, "payload": prom_payload},
            format="json",
            HTTP_X_WORKSPACE_ID=str(ws_a.id),
        )
    assert r_sim.status_code == 200
    assert mock_http.call_count == 0
    body = r_sim.json()
    raw_text = str(body)
    assert "xoxb_NEVER_LEAK_TOKEN" not in raw_text
    assert "U_SECRET_EXT_1" not in raw_text
    assert "TOP_SECRET_HDR" not in raw_text
    assert "secret_path" not in raw_text

    assert body["dry_run"] is True and body["persisted"] is False and body["event_count"] == 1
    ev = body["events"][0]
    assert ev["verdict"] == "create_new"
    assert ev["stage_2_enrichment"]["labels_after"]["cmdb_owner"] == "alice-sre"
    assert ev["stage_2_enrichment"]["labels_after"]["env"] == "prod"
    assert any(t["status"] == "skipped_http_disabled" for t in ev["stage_2_enrichment"]["source_traces"])
    assert ev["stage_3_noise_reduction"]["outcome"] == "passed"
    assert ev["stage_4_routing"]["rule_id"] == rule.id
    assert ev["stage_5_oncall"]["deliverable_channel_count"] == 1
    ch_res_by_id = {c["channel_id"]: c for c in ev["stage_5_oncall"]["channels"]}
    assert ch_res_by_id[ch_active.id]["will_deliver"] is True
    assert ch_res_by_id[ch_active.id]["allowed_recipients"] == ["Sim Member"]
    assert len(ch_res_by_id[ch_active.id]["skipped_by_preferences"]) == 1
    assert ch_res_by_id[ch_disabled.id]["will_deliver"] is False
    assert ev["stage_6_card_preview"]["cmdb_summary"]["cmdb_owner"] == "alice-sre"
    assert Alert.objects.filter(workspace=ws_a).count() == 0
    assert Incident.objects.filter(workspace=ws_a).count() == 0
    assert NotificationLog.objects.filter(workspace=ws_a).count() == 0
    assert RawEvent.objects.filter(workspace=ws_a).count() == 0

    # 4. S20-R02: VIEWER is rejected (403) for opt-in HTTP enrichment; MEMBER can probe read-only
    # without mutating production shared cache / circuit breaker, and secrets are redacted!
    r_viewer_http = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "integration_payload",
            "integration_id": integ_a.id,
            "payload": prom_payload,
            "allow_http_enrichment": True,
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws_a.id),
    )
    assert r_viewer_http.status_code == 403

    cli.force_authenticate(user=member)
    with patch("apps.enrichments.engine.requests.request", side_effect=RuntimeError("boom Bearer TOP_SECRET_HDR")) as mock_http_on:
        for _ in range(6):
            r_sim_http = cli.post(
                "/api/v1/pipeline/simulate/",
                {
                    "mode": "integration_payload",
                    "integration_id": integ_a.id,
                    "payload": prom_payload,
                    "allow_http_enrichment": True,
                },
                format="json",
                HTTP_X_WORKSPACE_ID=str(ws_a.id),
            )
            assert r_sim_http.status_code == 200
            assert "TOP_SECRET_HDR" not in str(r_sim_http.json())
    assert mock_http_on.call_count == 6
    # Production run_enrichment must NOT see circuit_open tripped by simulation!
    from apps.enrichments.engine import run_enrichment

    with patch("apps.enrichments.engine.requests.request", return_value=_mk_resp(200, {"dept": "core"})) as mock_prod_http:
        prod_enrich = run_enrichment(ws_a.id, {"labels": {"service": "payments"}}, allow_http=True)
    assert mock_prod_http.call_count == 1
    assert prod_enrich["added_labels"].get("dept") == "core"
    assert not any(t.get("status") == "circuit_open" for t in prod_enrich["traces"])

    # S20-R06: card preview exposes preview_channel_name
    assert ev["stage_6_card_preview"]["preview_channel_name"] == "Ops Slack"

    cli.force_authenticate(user=viewer)

    # 5. Dual-track parity: run real mapping + real alert routing, confirm exact same rule & assignee
    real_trace = run_mapping_pipeline(integ_a, prom_payload, allow_http_enrichment=False)
    real_norm = real_trace["events"][0]["normalized"]
    real_alert = Alert.objects.create(
        workspace=ws_a,
        integration=integ_a,
        fingerprint=real_norm["fingerprint"],
        title=real_norm["title"],
        severity=real_norm["severity"],
        status=real_norm["status"],
        host=real_norm["host"],
        labels_json=real_norm["labels"],
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    real_inc, created = route_and_group_alert(real_alert)
    assert created and real_inc.routing_rule_id == ev["stage_4_routing"]["rule_id"]
    real_assignee_name = (real_inc.assignee.name or real_inc.assignee.username) if real_inc.assignee else ""
    assert real_assignee_name == ev["stage_5_oncall"]["primary_assignee"]

    # 6. Mode="alert" now sees the live open incident and predicts merge_by_group_key
    r_alert_sim = cli.post(
        "/api/v1/pipeline/simulate/",
        {"mode": "alert", "alert_id": real_alert.id},
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws_a.id),
    )
    assert r_alert_sim.status_code == 200
    assert r_alert_sim.json()["events"][0]["verdict"] == "merge_by_group_key"
    assert r_alert_sim.json()["events"][0]["stage_4_routing"]["target_incident"]["id"] == real_inc.id


@pytest.mark.django_db
def test_s20_01_pipeline_simulator_noise_reduction_and_resolved_verdicts():
    ws = Workspace.objects.create(name="Sim Noise WS", slug="sim-noise-ws")
    viewer = User.objects.create_user(username="sim_noise_v", name="Noise Viewer", password="pwd")
    WorkspaceMember.objects.create(workspace=ws, user=viewer, role_code=WorkspaceRole.VIEWER)
    integ = Integration.objects.create(workspace=ws, name="Webhook Noise", adapter_type="webhook")

    cli = APIClient()
    cli.force_authenticate(user=viewer)

    # Resolved event
    r_res = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "normalized_event",
            "normalized_event": {"title": "CPU OK", "severity": "P2", "status": "resolved", "labels": {"service": "api"}},
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_res.status_code == 200
    assert r_res.json()["events"][0]["verdict"] == "resolved_event"

    # Inhibit hit
    now = timezone.now()
    src_alert = Alert.objects.create(
        workspace=ws,
        integration=integ,
        fingerprint="fp-root-host-down",
        title="Host Down",
        severity="P0",
        status="firing",
        host="node-1",
        labels_json={"alert_type": "host_down", "host": "node-1"},
        first_fired_at=now,
        last_fired_at=now,
    )
    InhibitRule.objects.create(
        workspace=ws,
        name="Host inhibits Pod",
        source_matchers=[{"key": "alert_type", "op": "=", "value": "host_down"}],
        target_matchers=[{"key": "alert_type", "op": "=", "value": "pod_crash"}],
        equal_labels=["host"],
        is_active=True,
    )
    r_inh = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "normalized_event",
            "normalized_event": {
                "title": "Pod CrashLoop",
                "severity": "P2",
                "status": "firing",
                "host": "node-1",
                "labels": {"alert_type": "pod_crash", "host": "node-1"},
            },
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_inh.status_code == 200
    assert r_inh.json()["events"][0]["verdict"] == "inhibited"
    assert r_inh.json()["events"][0]["stage_3_noise_reduction"]["inhibit_match"]["source_alert_id"] == src_alert.id

    # Silence hit (takes priority over inhibit)
    SilenceRule.objects.create(
        workspace=ws,
        name="Maintenance Silence",
        mode=SilenceMode.ETERNAL,
        matchers=[{"key": "host", "op": "=", "value": "node-1"}],
        is_active=True,
    )
    r_sil = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "normalized_event",
            "normalized_event": {
                "title": "Pod CrashLoop",
                "severity": "P2",
                "status": "firing",
                "host": "node-1",
                "labels": {"alert_type": "pod_crash", "host": "node-1"},
            },
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_sil.status_code == 200
    assert r_sil.json()["events"][0]["verdict"] == "silenced"

    # Drop hit (takes priority over silence & inhibit, zero dropped_count increment!)
    drop_rule = DropRule.objects.create(
        workspace=ws,
        name="Drop Healthcheck Noise",
        matchers=[{"key": "host", "op": "=", "value": "node-1"}],
        is_active=True,
    )
    r_drop = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "normalized_event",
            "normalized_event": {
                "title": "Pod CrashLoop",
                "severity": "P2",
                "status": "firing",
                "host": "node-1",
                "labels": {"alert_type": "pod_crash", "host": "node-1"},
            },
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_drop.status_code == 200
    assert r_drop.json()["events"][0]["verdict"] == "dropped"
    drop_rule.refresh_from_db()
    assert drop_rule.dropped_count == 0

    # S20-R03: Resolved event MUST NOT be blocked by SilenceRule (matches live dedup parity),
    # while DropRule still applies to resolved events.
    drop_rule.is_active = False
    drop_rule.save(update_fields=["is_active"])
    r_res_sil = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "normalized_event",
            "normalized_event": {
                "title": "Pod Recovered",
                "severity": "P2",
                "status": "resolved",
                "host": "node-1",
                "labels": {"host": "node-1"},
            },
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_res_sil.status_code == 200
    assert r_res_sil.json()["events"][0]["verdict"] == "resolved_event"
    assert r_res_sil.json()["events"][0]["stage_3_noise_reduction"]["silence_match"] is None

    # S20-R02: Non-readonly HTTP enrichment method (POST) is explicitly skipped in read_only mode
    member = User.objects.create_user(username="sim_noise_m", name="Noise Member", password="pwd")
    WorkspaceMember.objects.create(workspace=ws, user=member, role_code=WorkspaceRole.MEMBER)
    EnrichmentSource.objects.create(
        workspace=ws,
        name="Write HTTP Source",
        source_type=EnrichmentSourceType.HTTP_API,
        match_label_key="host",
        priority=1,
        is_active=True,
        config={"url_template": "https://cmdb.example.test/mutate/{key}", "method": "POST"},
    )
    cli.force_authenticate(user=member)
    with patch("apps.enrichments.engine.requests.request") as mock_post_http:
        r_post_skip = cli.post(
            "/api/v1/pipeline/simulate/",
            {
                "mode": "normalized_event",
                "normalized_event": {"title": "Check POST skip", "severity": "P2", "host": "node-2"},
                "allow_http_enrichment": True,
            },
            format="json",
            HTTP_X_WORKSPACE_ID=str(ws.id),
        )
    assert r_post_skip.status_code == 200
    assert mock_post_http.call_count == 0
    assert any(
        t.get("status") == "skipped_non_readonly_method"
        for t in r_post_skip.json()["events"][0]["stage_2_enrichment"]["source_traces"]
    )

    # S20-R05: Disabled integration emits explicit warning
    integ.is_active = False
    integ.save(update_fields=["is_active"])
    r_inactive_int = cli.post(
        "/api/v1/pipeline/simulate/",
        {
            "mode": "integration_payload",
            "integration_id": integ.id,
            "payload": {"title": "Disabled source alert", "severity": "P1", "status": "firing"},
        },
        format="json",
        HTTP_X_WORKSPACE_ID=str(ws.id),
    )
    assert r_inactive_int.status_code == 200
    assert any("已停用" in w for w in r_inactive_int.json()["events"][0]["warnings"])

    # S20-R06: Unexpected adapter exception & ValueError on malformed payload return sanitized 400 (never bare 500 or secret echo)
    for exc_cls in (TypeError, ValueError):
        with patch(
            "apps.integrations.adapters.webhook.GenericWebhookAdapter.split_events",
            side_effect=exc_cls("bad frame Bearer SUPER_SECRET_ERR"),
        ):
            r_bad = cli.post(
                "/api/v1/pipeline/simulate/",
                {
                    "mode": "integration_payload",
                    "integration_id": integ.id,
                    "payload": {"title": "Broken"},
                },
                format="json",
                HTTP_X_WORKSPACE_ID=str(ws.id),
            )
        assert r_bad.status_code == 400
        assert "SUPER_SECRET_ERR" not in str(r_bad.json())
