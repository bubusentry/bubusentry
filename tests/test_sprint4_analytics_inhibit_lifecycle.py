"""Sprint 4 comprehensive tests: InhibitRule, Incident snooze/wake/unack/reopen/merge/manual-create, group_interval summary, Analytics KPIs/CSV, and batched cleanup."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertHandlingStatus, AlertStatus, InhibitRule, RawEvent
from apps.incidents.models import Incident, IncidentStatus, RoutingRule
from apps.integrations.models import AdapterType, Integration
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import NotificationChannel, NotificationChannelType, NotificationLog, NotificationLogStatus
from apps.pipeline.tasks import (
    cleanup_historical_data,
    dispatch_incident_group_summary,
    execute_escalation_step,
    process_raw_event,
    wake_expired_snoozed_incidents,
)
from apps.workspace.models import Team, WorkspaceMember, WorkspaceRole


def _mock_http_ok():
    resp = MagicMock()
    resp.status_code = 200
    resp.content = b'{"errcode": 0}'
    resp.text = '{"errcode": 0}'
    resp.json.return_value = {"errcode": 0}
    return resp


@pytest.mark.django_db(transaction=True)
def test_inhibit_rule_suppresses_symptom_alert_and_dry_run(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    integration = Integration.objects.create(
        workspace=workspace_a,
        name="Prom Prod",
        adapter_type=AdapterType.PROMETHEUS,
    )
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="Default Route",
        is_default=True,
        group_by_keys=["host", "alertname"],
        group_wait_seconds=0,
        target_type="users",
        target_user_ids=[alice.id],
    )

    # Create InhibitRule via API: P0 suppresses P1/P2 on the same host
    rule_resp = client.post(
        "/api/v1/inhibits/",
        {
            "name": "HostDown suppresses lower severity",
            "priority": 10,
            "source_matchers": [{"key": "severity", "op": "=", "value": "P0"}],
            "target_matchers": [{"key": "severity", "op": "in", "value": "P1,P2"}],
            "equal_labels": ["host"],
        },
        format="json",
    )
    assert rule_resp.status_code == 201, rule_resp.data

    # 1. Fire P0 root cause alert on node-01
    ev_root = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "HostDown", "severity": "critical", "instance": "node-01:9100"},
                    "annotations": {"summary": "Host node-01 is down"},
                }
            ],
        },
    )
    res_root = process_raw_event(ev_root.id)
    assert res_root["status"] == "done"
    assert len(res_root["incident_ids"]) == 1
    root_alert = Alert.objects.get(pk=res_root["alert_ids"][0])
    assert root_alert.is_inhibited is False

    # 2. Dry-Run predicts inhibition for P2 symptom on same host
    symptom_payload = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "NginxDown", "severity": "warning", "instance": "node-01:9100"},
                "annotations": {"summary": "Nginx process down on node-01"},
            }
        ],
    }
    dry_resp = client.post(
        f"/api/v1/integrations/{integration.id}/dry-run/",
        {"payload": symptom_payload},
        format="json",
    )
    assert dry_resp.status_code == 200
    assert dry_resp.data["events"][0]["inhibit_match"]["rule_id"] == rule_resp.data["id"]
    assert dry_resp.data["events"][0]["inhibit_match"]["source_alert_id"] == root_alert.id

    # 3. Actual ingestion marks symptom alert inhibited and skips creating a duplicate Incident
    ev_sym = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=symptom_payload)
    res_sym = process_raw_event(ev_sym.id)
    assert res_sym["status"] == "done"
    assert res_sym["incident_ids"] == []
    sym_alert = Alert.objects.get(pk=res_sym["alert_ids"][0])
    assert sym_alert.is_inhibited is True
    assert sym_alert.inhibited_by_alert_id == root_alert.id

    # 4. Resolving the root-cause alert automatically releases inhibition on the still-firing symptom alert
    ev_root_resolved = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "resolved",
            "alerts": [
                {
                    "status": "resolved",
                    "labels": {"alertname": "HostDown", "severity": "critical", "instance": "node-01:9100"},
                    "annotations": {"summary": "Host node-01 recovered"},
                }
            ],
        },
    )
    res_root_rec = process_raw_event(ev_root_resolved.id)
    assert res_root_rec["status"] == "done"
    root_alert.refresh_from_db()
    sym_alert.refresh_from_db()
    assert root_alert.status == AlertStatus.RESOLVED
    assert sym_alert.is_inhibited is False
    assert sym_alert.inhibited_by_rule_id is None
    assert sym_alert.inhibited_by_alert_id is None
    assert sym_alert.incident_id is not None

    # 5. source_max_age_minutes expires stale root alert and releases inhibition automatically
    rule_id = rule_resp.data["id"]
    upd = client.patch(f"/api/v1/inhibits/{rule_id}/", {"source_max_age_minutes": 60}, format="json")
    assert upd.status_code == 200 and upd.data["source_max_age_minutes"] == 60

    ev_root2 = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "HostDown2", "severity": "critical", "instance": "node-02:9100"},
                    "annotations": {"summary": "Host node-02 down"},
                }
            ],
        },
    )
    r_root2 = process_raw_event(ev_root2.id)
    root2 = Alert.objects.get(pk=r_root2["alert_ids"][0])

    ev_sym2 = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "NginxDown2", "severity": "warning", "instance": "node-02:9100"},
                    "annotations": {"summary": "Nginx down on node-02"},
                }
            ],
        },
    )
    r_sym2 = process_raw_event(ev_sym2.id)
    sym2 = Alert.objects.get(pk=r_sym2["alert_ids"][0])
    assert sym2.is_inhibited is True and sym2.inhibited_by_alert_id == root2.id

    # Age root2 past 60 minutes -> reconcile releases sym2 & fresh symptom is no longer inhibited
    Alert.objects.filter(pk=root2.id).update(last_fired_at=timezone.now() - timedelta(minutes=90))
    from apps.alerts.inhibit import reconcile_inhibited_alerts

    rec = reconcile_inhibited_alerts(workspace_id=workspace_a.id)
    assert rec["uninhibited"] >= 1
    sym2.refresh_from_db()
    assert sym2.is_inhibited is False
    assert sym2.inhibited_by_alert_id is None

    dry_stale = client.post(
        f"/api/v1/integrations/{integration.id}/dry-run/",
        {
            "payload": {
                "status": "firing",
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {"alertname": "RedisDown2", "severity": "warning", "instance": "node-02:9100"},
                        "annotations": {"summary": "Redis down on node-02"},
                    }
                ],
            }
        },
        format="json",
    )
    assert dry_stale.status_code == 200
    assert dry_stale.data["events"][0]["inhibit_match"] is None


@pytest.mark.django_db(transaction=True)
@patch("apps.notifications.notifiers.providers.requests.post")
def test_incident_snooze_wake_unack_reopen_merge_and_group_summary(mock_post, workspace_a, alice, bob, client_for):
    mock_post.return_value = _mock_http_ok()
    WorkspaceMember.objects.create(workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER)
    client = client_for(alice, workspace_a.id)

    integration = Integration.objects.create(workspace=workspace_a, name="Prom", adapter_type=AdapterType.PROMETHEUS)
    channel = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="Ops Bot",
        channel_type=NotificationChannelType.WECOM_BOT,
        config=encrypt_channel_config({"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=s4"}),
    )
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="Group + Reopen Rule",
        is_default=True,
        group_by_keys=["service"],
        group_wait_seconds=0,
        group_interval_seconds=60,
        reopen_window_minutes=30,
        target_type="users",
        target_user_ids=[alice.id],
        notify_channel_ids=[channel.id],
    )

    # 1. Manual Incident create
    manual = client.post(
        "/api/v1/incidents/",
        {"title": "Manual DB Failover", "severity": "P1", "description": "Planned drill", "assignee_id": alice.id},
        format="json",
    )
    assert manual.status_code == 201, manual.data
    inc_id = manual.data["id"]

    # 2. Ack -> Unack
    assert client.post(f"/api/v1/incidents/{inc_id}/ack/", {}, format="json").data["status"] == "acknowledged"
    assert client.post(f"/api/v1/incidents/{inc_id}/unack/", {}, format="json").data["status"] == "triggered"

    # 3. Snooze -> Wake -> Expired Wake Beat
    sn = client.post(f"/api/v1/incidents/{inc_id}/snooze/", {"minutes": 60, "comment": "Investigating"}, format="json")
    assert sn.status_code == 200 and sn.data["is_snoozed"] is True

    wk = client.post(f"/api/v1/incidents/{inc_id}/wake/", {}, format="json")
    assert wk.status_code == 200 and wk.data["is_snoozed"] is False

    # Force expired snooze and verify beat task wakes it
    Incident.objects.filter(pk=inc_id).update(snoozed_until=timezone.now() - timedelta(minutes=5))
    assert wake_expired_snoozed_incidents()["woken_count"] == 1
    assert Incident.objects.get(pk=inc_id).snoozed_until is None

    # 4. Resolve -> Manual Reopen
    client.post(f"/api/v1/incidents/{inc_id}/resolve/", {"comment": "Fixed"}, format="json")
    reopened = client.post(f"/api/v1/incidents/{inc_id}/reopen/", {"comment": "Recurred"}, format="json")
    assert reopened.status_code == 200 and reopened.data["status"] == "triggered"

    # 4b. Comment + Auditable Timeline Edit (admin allowed, history preserved)
    cm = client.post(f"/api/v1/incidents/{inc_id}/comments/", {"content": "Initial typo note"}, format="json")
    assert cm.status_code == 201
    tl_id = cm.data["id"]
    ed = client.patch(
        f"/api/v1/incidents/{inc_id}/timelines/{tl_id}/",
        {"content": "Corrected remediation note"},
        format="json",
    )
    assert ed.status_code == 200
    assert ed.data["content"] == "Corrected remediation note"
    assert ed.data["meta"]["edited"] is True
    assert ed.data["meta"]["edit_history"][0]["old_content"] == "Initial typo note"

    # 5. Auto-Reopen within reopen_window_minutes + group_interval incremental summary
    ev1 = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "Api5xx", "severity": "critical", "service": "checkout", "instance": "n1"},
                    "annotations": {"summary": "Checkout 5xx"},
                }
            ],
        },
    )
    r1 = process_raw_event(ev1.id)
    auto_inc_id = r1["incident_ids"][0]

    # Group a second alert into auto_inc_id and verify throttled incremental summary notification
    Incident.objects.filter(pk=auto_inc_id).update(last_notified_at=timezone.now() - timedelta(seconds=120))
    ev2 = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "ApiLatency", "severity": "warning", "service": "checkout", "instance": "n2"},
                    "annotations": {"summary": "Checkout latency"},
                }
            ],
        },
    )
    r2 = process_raw_event(ev2.id)
    assert r2["incident_ids"] == [auto_inc_id]
    assert Incident.objects.get(pk=auto_inc_id).pending_group_alerts == 0
    assert Incident.objects.get(pk=auto_inc_id).last_group_notified_at is not None

    # Resolve auto_inc_id, then trigger same group within 30m -> must reopen SAME incident!
    client.post(f"/api/v1/incidents/{auto_inc_id}/resolve/", {"comment": "Temp fix"}, format="json")
    assert Incident.objects.get(pk=auto_inc_id).status == IncidentStatus.RESOLVED

    ev3 = RawEvent.objects.create(
        workspace=workspace_a,
        integration=integration,
        payload={
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "Api5xxAgain", "severity": "critical", "service": "checkout", "instance": "n3"},
                    "annotations": {"summary": "Checkout 5xx recurred"},
                }
            ],
        },
    )
    r3 = process_raw_event(ev3.id)
    assert r3["incident_ids"] == [auto_inc_id]
    assert Incident.objects.get(pk=auto_inc_id).status == IncidentStatus.TRIGGERED

    # 6. Merge manual incident into auto_inc_id
    merge_resp = client.post(
        "/api/v1/incidents/merge/",
        {"target_incident_id": auto_inc_id, "source_incident_ids": [inc_id], "comment": "Same root cause"},
        format="json",
    )
    assert merge_resp.status_code == 200
    assert Incident.objects.get(pk=inc_id).status == IncidentStatus.RESOLVED

    # 7. Manually escalate standalone Alert -> Incident via alert_ids
    standalone = Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        fingerprint="fp-standalone",
        title="Manual Escalation Alert",
        severity="P1",
        host="host-99",
        status=AlertStatus.FIRING,
        handling_status=AlertHandlingStatus.UNHANDLED,
        labels_json={"env": "prod"},
        first_fired_at=timezone.now(),
        last_fired_at=timezone.now(),
    )
    esc = client.post(
        "/api/v1/incidents/",
        {"title": standalone.title, "severity": standalone.severity, "alert_ids": [standalone.id]},
        format="json",
    )
    assert esc.status_code == 201
    assert esc.data["alert_count"] == 1
    standalone.refresh_from_db()
    assert standalone.incident_id == esc.data["id"]


@pytest.mark.django_db
def test_analytics_kpis_csv_export_and_batched_cleanup(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    team = Team.objects.create(workspace=workspace_a, name="Core SRE")
    integration = Integration.objects.create(workspace=workspace_a, name="Zabbix", adapter_type=AdapterType.ZABBIX)

    now = timezone.now()
    old_ts = now - timedelta(days=200)

    ev_new = RawEvent.objects.create(workspace=workspace_a, integration=integration, event_count=4)
    ev_old = RawEvent.objects.create(workspace=workspace_a, integration=integration, event_count=2)
    RawEvent.objects.filter(pk=ev_old.pk).update(received_at=old_ts)

    Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        fingerprint="fp-active",
        title="CPU High",
        severity="P0",
        host="host-01",
        status=AlertStatus.FIRING,
        handling_status=AlertHandlingStatus.UNHANDLED,
        trigger_count=5,
        first_fired_at=now,
        last_fired_at=now,
    )
    old_closed = Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        fingerprint="fp-old-closed",
        title="Old Disk Alert",
        severity="P2",
        host="host-02",
        status=AlertStatus.RESOLVED,
        handling_status=AlertHandlingStatus.CLOSED,
        closed_at=old_ts,
        trigger_count=2,
        first_fired_at=old_ts,
        last_fired_at=old_ts,
    )

    Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261127-9001",
        group_key="gk-1",
        title="CPU High",
        severity="P0",
        status=IncidentStatus.RESOLVED,
        team=team,
        assignee=alice,
        alert_count=1,
        triggered_at=now - timedelta(minutes=10),
        acknowledged_at=now - timedelta(minutes=8),
        resolved_at=now,
        mtta_seconds=120,
        mttr_seconds=600,
    )

    old_log = NotificationLog.objects.create(
        workspace=workspace_a,
        channel_type=NotificationChannelType.WEBHOOK,
        recipient="ops",
        status=NotificationLogStatus.SUCCESS,
    )
    NotificationLog.objects.filter(pk=old_log.pk).update(created_at=old_ts)

    # Overview, Trend, Top Noise, Team Performance & CSV export
    ov = client.get("/api/v1/analytics/overview/?days=30")
    assert ov.status_code == 200
    assert ov.data["avg_mtta_seconds"] == 120
    assert ov.data["avg_mttr_seconds"] == 600
    assert ov.data["noise_reduction_rate"] > 0

    tr = client.get("/api/v1/analytics/trend/?days=7")
    assert tr.status_code == 200 and len(tr.data["series"]) == 7

    tn = client.get("/api/v1/analytics/top-noise/?days=30")
    assert tn.status_code == 200 and tn.data["top_titles"][0]["title"] == "CPU High"

    tp = client.get("/api/v1/analytics/team-performance/?days=30")
    assert tp.status_code == 200 and tp.data["teams"][0]["name"] == "Core SRE"

    csv_resp = client.get("/api/v1/analytics/team-performance/?days=30&export=csv")
    assert csv_resp.status_code == 200
    assert "Core SRE" in csv_resp.content.decode("utf-8-sig")

    # Available users endpoint for workspace member invitation
    users_resp = client.get("/api/v1/workspaces/available-users/")
    assert users_resp.status_code == 200 and len(users_resp.data["results"]) >= 1

    # Batched lock-free cleanup removes old records while preserving recent ones
    cleanup_res = cleanup_historical_data(
        raw_event_days=30,
        notification_log_days=90,
        closed_alert_days=180,
        batch_size=2,
        workspace_id=workspace_a.id,
    )
    assert cleanup_res["raw_events_deleted"] == 1
    assert cleanup_res["notification_logs_deleted"] == 1
    assert cleanup_res["closed_alerts_deleted"] == 1
    assert RawEvent.objects.filter(pk=ev_new.pk).exists()
    assert not Alert.objects.filter(pk=old_closed.pk).exists()
