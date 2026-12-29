import base64
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.alerts.models import Alert, AlertActionLog, AlertHandlingStatus, AlertStatus, RawEvent
from apps.incidents.models import Incident, IncidentStatus, RoutingRule
from apps.integrations.models import AdapterType, Integration
from apps.notifications.crypto_config import encrypt_channel_config
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
    UserNotificationProfile,
)
from apps.notifications.wecom_crypto import compute_wecom_signature, encrypt_wecom_message
from apps.oncall.models import EscalationPolicy, EscalationStep, OnCallLayer, OnCallSchedule
from apps.pipeline.tasks import execute_escalation_step, process_raw_event
from apps.workspace.models import Team, WorkspaceMember, WorkspaceRole


def _mock_http_ok(json_body=None, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = b'{"errcode": 0}'
    resp.text = '{"errcode": 0, "code": 0}'
    resp.json.return_value = json_body if json_body is not None else {"errcode": 0, "code": 0}
    return resp


@pytest.mark.django_db
def test_oncall_schedule_rotation_override_and_calendar(workspace_a, alice, bob, client_for):
    WorkspaceMember.objects.create(workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER)
    client = client_for(alice, workspace_a.id)

    # Create Schedule
    resp = client.post(
        "/api/v1/oncall/schedules/",
        {"name": "Core SRE Primary", "timezone_name": "Asia/Shanghai"},
        format="json",
    )
    assert resp.status_code == 201
    sched_id = resp.data["id"]

    # Add daily rotation layer starting 2 Shanghai-calendar days ago: [alice, bob]
    from zoneinfo import ZoneInfo

    start_dt = (
        timezone.now()
        .astimezone(ZoneInfo("Asia/Shanghai"))
        .replace(hour=0, minute=0, second=0, microsecond=0)
        - timedelta(days=2)
    )
    layer_resp = client.post(
        f"/api/v1/oncall/schedules/{sched_id}/layers/",
        {
            "name": "Daily Layer",
            "rotation_type": "daily",
            "rotation_interval": 1,
            "handoff_hour": 0,
            "start_time": start_dt.isoformat(),
            "user_ids": [alice.id, bob.id],
        },
        format="json",
    )
    assert layer_resp.status_code == 201

    # Day offset 2 -> index 2 % 2 = 0 -> alice
    cur_resp = client.get(f"/api/v1/oncall/schedules/{sched_id}/current/")
    assert cur_resp.status_code == 200
    assert cur_resp.data["current"]["user_id"] == alice.id
    assert cur_resp.data["current"]["source"] == "layer"

    # Add temporary override for bob covering now..+24h
    now = timezone.now()
    ov_resp = client.post(
        f"/api/v1/oncall/schedules/{sched_id}/overrides/",
        {
            "user_id": bob.id,
            "starts_at": (now - timedelta(hours=1)).isoformat(),
            "ends_at": (now + timedelta(hours=24)).isoformat(),
            "reason": "Alice annual leave",
        },
        format="json",
    )
    assert ov_resp.status_code == 201

    # Now current on-call must resolve to bob from override
    cur_after = client.get(f"/api/v1/oncall/schedules/{sched_id}/current/")
    assert cur_after.data["current"]["user_id"] == bob.id
    assert cur_after.data["current"]["source"] == "override"

    # 30-day calendar preview
    cal_resp = client.get(f"/api/v1/oncall/schedules/{sched_id}/calendar/?days=30")
    assert cal_resp.status_code == 200
    assert len(cal_resp.data["days"]) == 30
    override_days = [d for d in cal_resp.data["days"] if d["is_override"] and d["primary_user"]["id"] == bob.id]
    assert override_days
    assert override_days[0]["override_id"] == ov_resp.data["id"]

    # Arbitrary year/month 42-day grid query with YYYY-MM-DD start
    month_resp = client.get(f"/api/v1/oncall/schedules/{sched_id}/calendar/?start=2027-02-01&days=42")
    assert month_resp.status_code == 200
    assert len(month_resp.data["days"]) == 42
    assert month_resp.data["days"][0]["date"] == "2027-02-01"
    assert "handoff_hour" in month_resp.data["days"][0]


@pytest.mark.django_db(transaction=True)
@patch("apps.notifications.notifiers.providers.requests.post")
def test_routing_grouping_and_auto_resolve(mock_post, workspace_a, alice):
    mock_post.return_value = _mock_http_ok()

    integration = Integration.objects.create(
        workspace=workspace_a,
        name="Prom Prod",
        adapter_type=AdapterType.PROMETHEUS,
    )
    channel = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="SRE WeCom Bot",
        channel_type=NotificationChannelType.WECOM_BOT,
        config=encrypt_channel_config({"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test"}),
    )

    RoutingRule.objects.create(
        workspace=workspace_a,
        name="Pay Service Rule",
        priority=10,
        matchers=[{"key": "service", "op": "=", "value": "pay-api"}],
        group_by_keys=["service", "host"],
        group_wait_seconds=0,
        target_type="users",
        target_user_ids=[alice.id],
        notify_channel_ids=[channel.id],
        auto_resolve_on_alerts_resolved=True,
    )

    # Alert 1 (P2)
    payload_1 = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "HighLatency",
                    "severity": "warning",
                    "instance": "pay-01",
                    "service": "pay-api",
                },
                "annotations": {"summary": "High latency on pay-01"},
            }
        ],
    }
    raw1 = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=payload_1)
    res1 = process_raw_event(raw1.id)
    assert res1["event_count"] == 1
    assert Incident.objects.filter(workspace=workspace_a).count() == 1
    inc = Incident.objects.get(workspace=workspace_a)
    assert inc.alert_count == 1
    assert inc.severity == "P2"
    assert inc.assignee_id == alice.id
    assert NotificationLog.objects.filter(incident=inc, status=NotificationLogStatus.SUCCESS).count() == 1

    # Alert 2 (P0) on same service + host -> grouped into SAME Incident and upgrades severity to P0
    payload_2 = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "OOMKilled",
                    "severity": "critical",
                    "instance": "pay-01",
                    "service": "pay-api",
                },
                "annotations": {"summary": "OOM on pay-01"},
            }
        ],
    }
    raw2 = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=payload_2)
    process_raw_event(raw2.id)
    assert Incident.objects.filter(workspace=workspace_a).count() == 1
    inc.refresh_from_db()
    assert inc.alert_count == 2
    assert inc.severity == "P0"

    # Resolve both source alerts -> Incident should auto-resolve
    payload_1["alerts"][0]["status"] = "resolved"
    payload_2["alerts"][0]["status"] = "resolved"
    raw1_res = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=payload_1)
    process_raw_event(raw1_res.id)
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.TRIGGERED  # Still 1 firing alert left

    raw2_res = RawEvent.objects.create(workspace=workspace_a, integration=integration, payload=payload_2)
    process_raw_event(raw2_res.id)
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.RESOLVED
    assert inc.mttr_seconds is not None


@pytest.mark.django_db
def test_incident_state_machine_ack_reassign_resolve_sync_close_and_batch(workspace_a, alice, bob, client_for):
    WorkspaceMember.objects.create(workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER)
    team = Team.objects.create(workspace=workspace_a, name="DBA Team")
    integration = Integration.objects.create(
        workspace=workspace_a, name="Zabbix", adapter_type=AdapterType.ZABBIX
    )

    inc1 = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261126-0001",
        group_key="grp-1",
        title="DB Primary Down",
        severity="P0",
        assignee=alice,
        alert_count=1,
        triggered_at=timezone.now(),
    )
    now = timezone.now()
    alert1 = Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        incident=inc1,
        fingerprint="fp-db-1",
        title="MySQL port unreachable",
        severity="P0",
        status=AlertStatus.FIRING,
        handling_status=AlertHandlingStatus.UNHANDLED,
        first_fired_at=now,
        last_fired_at=now,
    )

    inc2 = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261126-0002",
        group_key="grp-2",
        title="Redis Latency Spike",
        severity="P1",
        assignee=alice,
        alert_count=1,
        triggered_at=now,
    )
    alert2 = Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        incident=inc2,
        fingerprint="fp-redis-2",
        title="Redis slowlog > 200ms",
        severity="P1",
        status=AlertStatus.FIRING,
        handling_status=AlertHandlingStatus.UNHANDLED,
        first_fired_at=now,
        last_fired_at=now,
    )

    client = client_for(alice, workspace_a.id)

    # 1. Ack inc1
    r_ack = client.post(f"/api/v1/incidents/{inc1.id}/ack/", {"comment": "Investigating now"}, format="json")
    assert r_ack.status_code == 200
    assert r_ack.data["status"] == IncidentStatus.ACKNOWLEDGED
    assert r_ack.data["mtta_seconds"] is not None

    # 2. Reassign inc1 to bob + DBA team
    r_re = client.post(
        f"/api/v1/incidents/{inc1.id}/reassign/",
        {"assignee_id": bob.id, "team_id": team.id, "comment": "Need DBA"},
        format="json",
    )
    assert r_re.status_code == 200
    assert r_re.data["assignee"] == bob.id
    assert r_re.data["team"] == team.id

    # 3. Comment
    r_cm = client.post(f"/api/v1/incidents/{inc1.id}/comments/", {"content": "Failover completed"}, format="json")
    assert r_cm.status_code == 201

    # 4. Resolve inc1 with default sync_close_alerts=True
    r_res = client.post(f"/api/v1/incidents/{inc1.id}/resolve/", {"comment": "Recovered"}, format="json")
    assert r_res.status_code == 200
    assert r_res.data["status"] == IncidentStatus.RESOLVED
    assert r_res.data["mttr_seconds"] is not None
    alert1.refresh_from_db()
    assert alert1.handling_status == AlertHandlingStatus.CLOSED
    assert AlertActionLog.objects.filter(alert=alert1, action_type="close").exists()

    # 5. Linked alerts & timeline APIs
    assert client.get(f"/api/v1/incidents/{inc1.id}/alerts/").data["count"] == 1
    assert client.get(f"/api/v1/incidents/{inc1.id}/timelines/").data["count"] >= 4

    # 6. Resolve inc2 via batch-action with sync_close_alerts=False
    r_batch = client.post(
        "/api/v1/incidents/batch-action/",
        {
            "incident_ids": [inc2.id],
            "action": "resolve",
            "comment": "Close incident only",
            "sync_close_alerts": False,
        },
        format="json",
    )
    assert r_batch.status_code == 200
    assert r_batch.data["processed_count"] == 1
    inc2.refresh_from_db()
    alert2.refresh_from_db()
    assert inc2.status == IncidentStatus.RESOLVED
    assert alert2.handling_status == AlertHandlingStatus.UNHANDLED


@pytest.mark.django_db
@patch("apps.notifications.notifiers.providers.requests.request")
def test_multi_level_escalation_and_stop_on_ack(mock_request, workspace_a, alice, bob, make_user, client_for):
    mock_request.return_value = _mock_http_ok()
    charlie = make_user("charlie")

    ch = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="Escalation Webhook",
        channel_type=NotificationChannelType.WEBHOOK,
        config=encrypt_channel_config({"webhook_url": "https://hooks.example.com/alert"}),
    )

    policy = EscalationPolicy.objects.create(workspace=workspace_a, name="P0 3-Step Policy")
    EscalationStep.objects.create(
        policy=policy, step_order=1, delay_minutes=0, target_type="users", target_user_ids=[alice.id], notify_channel_ids=[ch.id]
    )
    EscalationStep.objects.create(
        policy=policy, step_order=2, delay_minutes=5, target_type="users", target_user_ids=[bob.id], notify_channel_ids=[ch.id]
    )
    EscalationStep.objects.create(
        policy=policy, step_order=3, delay_minutes=10, target_type="users", target_user_ids=[charlie.id], notify_channel_ids=[ch.id]
    )

    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261126-9901",
        group_key="esc-test",
        title="Payment Gateway Down",
        severity="P0",
        assignee=alice,
        escalation_policy=policy,
        current_escalation_level=1,
        triggered_at=timezone.now(),
    )

    # Simulate timeout firing L2 while incident is still triggered
    r_l2 = execute_escalation_step(inc.id, 2)
    assert r_l2["step_order"] == 2
    assert r_l2["sent_count"] == 1
    inc.refresh_from_db()
    assert inc.current_escalation_level == 2
    assert inc.assignee_id == bob.id
    assert NotificationLog.objects.filter(incident=inc).count() == 1

    # Duplicate L2 execution is idempotent
    r_l2_dup = execute_escalation_step(inc.id, 2)
    assert r_l2_dup["status"] == "already_executed"
    assert NotificationLog.objects.filter(incident=inc).count() == 1

    # Bob acknowledges the incident
    WorkspaceMember.objects.create(workspace=workspace_a, user=bob, role_code=WorkspaceRole.MEMBER)
    client_for(bob, workspace_a.id).post(f"/api/v1/incidents/{inc.id}/ack/", {}, format="json")

    # Now L3 timer fires -> MUST stop immediately and send nothing
    r_l3 = execute_escalation_step(inc.id, 3)
    assert r_l3["status"] == "already_handled"
    inc.refresh_from_db()
    assert inc.current_escalation_level == 2
    assert NotificationLog.objects.filter(incident=inc).count() == 1


@pytest.mark.django_db
@patch("apps.notifications.notifiers.providers.smtplib.SMTP_SSL")
@patch("apps.notifications.notifiers.providers.requests.request")
@patch("apps.notifications.notifiers.providers.requests.get")
@patch("apps.notifications.notifiers.providers.requests.post")
def test_six_notification_channels_encryption_test_and_retry(
    mock_post, mock_get, mock_request, mock_smtp, workspace_a, alice, client_for
):
    mock_get.return_value = _mock_http_ok({"errcode": 0, "access_token": "tok_123", "expires_in": 7200})
    mock_post.return_value = _mock_http_ok({"errcode": 0, "code": 0})
    mock_request.return_value = _mock_http_ok({"ok": True})
    mock_smtp.return_value = MagicMock()

    client = client_for(alice, workspace_a.id)

    configs = [
        ("wecom_bot", {"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc"}),
        ("wecom_app", {"corp_id": "ww123", "agent_id": 100001, "corp_secret": "supersecret_app_key", "default_touser": "alice_wx"}),
        ("dingtalk", {"webhook_url": "https://oapi.dingtalk.com/robot/send?access_token=xyz", "secret": "SEC123456"}),
        ("feishu", {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/xyz", "secret": "FS_SEC_999"}),
        ("email", {"smtp_host": "smtp.example.com", "smtp_port": 465, "smtp_user": "a@example.com", "smtp_password": "pw"}),
        ("webhook", {"webhook_url": "https://hooks.example.com/out", "authorization": "Bearer topsecret"}),
    ]

    created_ids = {}
    for ctype, cfg in configs:
        r = client.post(
            "/api/v1/notifications/channels/",
            {"name": f"Ch {ctype}", "channel_type": ctype, "config": cfg},
            format="json",
        )
        assert r.status_code == 201, r.data
        created_ids[ctype] = r.data["id"]

        # Test send each channel (SMTP MTA 250 OK = accepted; IM/Webhook with confirmed errcode=0 = success)
        t = client.post(f"/api/v1/notifications/channels/{r.data['id']}/test/")
        assert t.status_code == 200
        expected_st = NotificationLogStatus.ACCEPTED if ctype == "email" else NotificationLogStatus.SUCCESS
        assert t.data["status"] == expected_st

    # Verify Fernet encryption in DB & masking in API
    app_ch = NotificationChannel.objects.get(pk=created_ids["wecom_app"])
    assert str(app_ch.config["corp_secret"]).startswith("enc::")
    get_res = client.get(f"/api/v1/notifications/channels/{app_ch.id}/")
    assert "supersecret_app_key" not in str(get_res.data["masked_config"])
    assert "****" in get_res.data["masked_config"]["corp_secret"]

    # Simulate failure -> manual retry succeeds
    mock_post.return_value = _mock_http_ok({"errcode": 40001, "errmsg": "bad key"}, status_code=200)
    fail_res = client.post(f"/api/v1/notifications/channels/{created_ids['wecom_bot']}/test/")
    assert fail_res.data["status"] == NotificationLogStatus.FAILED
    failed_log_id = fail_res.data["id"]

    mock_post.return_value = _mock_http_ok({"errcode": 0})
    retry_res = client.post(f"/api/v1/notifications/logs/{failed_log_id}/retry/")
    assert retry_res.status_code == 200
    assert retry_res.data["status"] == NotificationLogStatus.SUCCESS
    assert retry_res.data["retry_count"] == 1


@pytest.mark.django_db
@patch("apps.notifications.notifiers.providers.WeComAppNotifier.update_card_status")
def test_wecom_callback_get_verify_and_post_interactive_ack_resolve(mock_update_card, workspace_a, alice, client_for):
    # Bind alice's WeCom UserID via profile API
    client = client_for(alice, workspace_a.id)
    prof_res = client.post("/api/v1/notifications/profiles/", {"wecom_userid": "alice_wx_001"}, format="json")
    assert prof_res.status_code == 201
    assert UserNotificationProfile.objects.get(user=alice).wecom_userid == "alice_wx_001"

    corp_id = "ww_corp_test_01"
    token = "wecom_cb_token_99"
    aes_key = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("utf-8").rstrip("=")

    ch = NotificationChannel.objects.create(
        workspace=workspace_a,
        name="WeCom Interactive App",
        channel_type=NotificationChannelType.WECOM_APP,
        config=encrypt_channel_config(
            {
                "corp_id": corp_id,
                "agent_id": 1000002,
                "corp_secret": "app_secret_1",
                "token": token,
                "encoding_aes_key": aes_key,
            }
        ),
    )

    # 1. GET URL verification
    anon_client = client_for(None)
    ts, nonce = "1732600000", "nonce123"
    echostr_plain = "hello_wecom_verify_888"
    echostr_enc = encrypt_wecom_message(aes_key, corp_id, echostr_plain)
    sig = compute_wecom_signature(token, ts, nonce, echostr_enc)

    get_ok = anon_client.get(
        f"/api/v1/callbacks/wecom/{ch.id}/",
        {"msg_signature": sig, "timestamp": ts, "nonce": nonce, "echostr": echostr_enc},
    )
    assert get_ok.status_code == 200
    assert get_ok.content.decode("utf-8") == echostr_plain

    # Bad signature rejected
    get_bad = anon_client.get(
        f"/api/v1/callbacks/wecom/{ch.id}/",
        {"msg_signature": "deadbeef", "timestamp": ts, "nonce": nonce, "echostr": echostr_enc},
    )
    assert get_bad.status_code == 403

    # 2. POST interactive button click: ack:<incident_id> then resolve:<incident_id>
    integration = Integration.objects.create(
        workspace=workspace_a, name="Prom", adapter_type=AdapterType.PROMETHEUS
    )
    inc = Incident.objects.create(
        workspace=workspace_a,
        incident_no="INC-20261126-7777",
        group_key="wecom-cb",
        title="Gateway 502 Storm",
        severity="P0",
        triggered_at=timezone.now(),
    )
    now = timezone.now()
    linked_alert = Alert.objects.create(
        workspace=workspace_a,
        integration=integration,
        incident=inc,
        fingerprint="fp-502",
        title="Nginx 502 > 10%",
        severity="P0",
        status=AlertStatus.FIRING,
        handling_status=AlertHandlingStatus.UNHANDLED,
        first_fired_at=now,
        last_fired_at=now,
    )

    def _post_card_event(event_key: str):
        inner_xml = f"""<xml>
            <ToUserName><![CDATA[{corp_id}]]></ToUserName>
            <FromUserName><![CDATA[alice_wx_001]]></FromUserName>
            <CreateTime>1732600010</CreateTime>
            <MsgType><![CDATA[event]]></MsgType>
            <Event><![CDATA[template_card_event]]></Event>
            <EventKey><![CDATA[{event_key}]]></EventKey>
            <ResponseCode><![CDATA[resp_code_xyz]]></ResponseCode>
        </xml>"""
        enc = encrypt_wecom_message(aes_key, corp_id, inner_xml)
        s = compute_wecom_signature(token, ts, nonce, enc)
        body = f"<xml><ToUserName><![CDATA[{corp_id}]]></ToUserName><Encrypt><![CDATA[{enc}]]></Encrypt></xml>"
        return anon_client.post(
            f"/api/v1/callbacks/wecom/{ch.id}/?msg_signature={s}&timestamp={ts}&nonce={nonce}",
            data=body,
            content_type="application/xml",
        )

    r_ack = _post_card_event(f"ack:{inc.id}")
    assert r_ack.status_code == 200
    inc.refresh_from_db()
    assert inc.status == IncidentStatus.ACKNOWLEDGED
    assert inc.assignee_id == alice.id
    assert mock_update_card.called

    r_resolve = _post_card_event(f"resolve:{inc.id}")
    assert r_resolve.status_code == 200
    inc.refresh_from_db()
    linked_alert.refresh_from_db()
    assert inc.status == IncidentStatus.RESOLVED
    assert linked_alert.handling_status == AlertHandlingStatus.CLOSED


@pytest.mark.django_db
def test_dry_run_includes_routing_preview_without_creating_incident(workspace_a, alice, client_for):
    client = client_for(alice, workspace_a.id)
    integration = Integration.objects.create(
        workspace=workspace_a, name="Prom DryRun", adapter_type=AdapterType.PROMETHEUS
    )
    sched = OnCallSchedule.objects.create(workspace=workspace_a, name="DryRun Schedule")
    OnCallLayer.objects.create(
        schedule=sched,
        name="Layer 1",
        rotation_type="daily",
        handoff_hour=0,
        start_time=timezone.now() - timedelta(days=1),
        user_ids=[alice.id],
    )
    policy = EscalationPolicy.objects.create(workspace=workspace_a, name="DryRun Policy")
    EscalationStep.objects.create(policy=policy, step_order=1, delay_minutes=0, target_type="schedule", schedule=sched)
    RoutingRule.objects.create(
        workspace=workspace_a,
        name="Catch All DryRun",
        priority=100,
        is_default=True,
        group_by_keys=["service"],
        target_type="escalation_policy",
        escalation_policy=policy,
    )

    resp = client.post(
        f"/api/v1/integrations/{integration.id}/dry-run/",
        {
            "payload": {
                "status": "firing",
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {"alertname": "DiskFull", "severity": "critical", "service": "order-svc"},
                        "annotations": {"summary": "Disk > 95%"},
                    }
                ],
            }
        },
        format="json",
    )
    assert resp.status_code == 200
    event = resp.data["events"][0]
    rp = event["routing_preview"]
    assert rp is not None
    assert rp["rule_name"] == "Catch All DryRun"
    assert rp["primary_assignee"] == (alice.name or alice.username)
    # Side-effect free: no Incident created in DB
    assert Incident.objects.count() == 0
